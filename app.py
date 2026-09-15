"""
Smart EMI Reminder & Auto Notification System for TallyPrime
============================================================
Flask app: Tally import, EMI reminder engine (SMS/WhatsApp/Email),
two-way collection assistant, AI risk scoring, NL search, reports.

Run:  python3 app.py   ->  http://127.0.0.1:5001
"""

import io
import os
from datetime import datetime, date, timedelta

from flask import (Flask, render_template, redirect, url_for, request, flash,
                   jsonify, Response, abort, session, send_from_directory)
from flask_login import (LoginManager, login_user, logout_user,
                         login_required, current_user)
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy.exc import IntegrityError

from models import (db, User, Customer, Loan, Installment, Payment, Receipt,
                    ReminderLog, InboundMessage, ExtensionRequest, Task,
                    Setting, customer_for_phone, build_installments, add_months)
import ai
import branding
import engine
import ui_i18n
import channels
import nlq
import inbound as inbound_mod
import reports
import security
from schema import ensure_schema
from seed_demo import seed_demo
from customer_portal import portal_bp

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
    "DATABASE_URL", "sqlite:///database.db")
app.config["SESSION_COOKIE_NAME"] = "emi_session"

if app.config["SECRET_KEY"] == "dev-only-change-me":
    app.logger.warning("SECRET_KEY is the development fallback — set SECRET_KEY "
                       "in the environment before going live.")

db.init_app(app)

login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.login_message = "Please sign in to continue."
login_manager.session_protection = "strong"
login_manager.init_app(app)

# CSRF, hardening headers, session invalidation and audit hooks.
security.init_security(app)

# The customer portal is a separate blueprint living in customer_portal/.
app.register_blueprint(portal_bp)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ---------------------------------------------------------------------------
# Interface language + branding, shared by every template
# ---------------------------------------------------------------------------

def current_language():
    """The owner's saved language, else this session's, else English."""
    if current_user.is_authenticated:
        return ui_i18n.resolve(current_user.ui_language or session.get("lang"))
    return ui_i18n.resolve(session.get("lang"))


@app.context_processor
def interface_context():
    lang = current_language()
    owner = current_user if current_user.is_authenticated else None
    return {
        "t": lambda key: ui_i18n.t(lang, key),
        "lang": lang,
        "languages": ui_i18n.LANGUAGES,
        "brand": branding.for_user(owner),
        "brand_presets": branding.swatches(),
    }


# ---------------------------------------------------------------------------
# APScheduler: hourly tick drives each owner's daily reminder run
# ---------------------------------------------------------------------------

def _start_scheduler():
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(daemon=True)
        sched.add_job(engine.scheduled_tick, "cron", minute=5)
        sched.start()
        return sched
    except Exception as e:                       # e.g. apscheduler missing
        print(f"[scheduler disabled] {e}")
        return None


scheduler = None


# Init at import time: create tables, upgrade old databases, start scheduler.
# (Flask 3 removed before_first_request; this runs for both `python app.py`
# and the preview launcher.)
with app.app_context():
    db.create_all()
    ensure_schema(app)          # add new columns to an existing SQLite file

scheduler = _start_scheduler()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

EMAIL_PATTERN = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_registration(username, email, password):
    if not username or not email or not password:
        return "All fields are required."
    if not (3 <= len(username) <= 100):
        return "Username must be between 3 and 100 characters."
    if not EMAIL_PATTERN.match(email):
        return "Please enter a valid email address."
    return security.password_problems(password, username, email)


@app.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        error = validate_registration(username, email, password)
        if error:
            flash(error, "error")
            return render_template("register.html", username=username,
                                   email=email), 400

        user = User(username=username, email=email,
                    password=generate_password_hash(password, method="pbkdf2:sha256"),
                    business_name=f"{username}'s Finance",
                    password_changed_at=datetime.utcnow())
        try:
            db.session.add(user)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("An account with that username or email already exists.", "error")
            return render_template("register.html", username=username,
                                   email=email), 409

        security.record_event("account_created", f"new account {email}", user=user,
                              email=email)
        flash("Registration successful! Please log in.", "success")
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not email or not password:
            flash("Please enter both email and password.", "error")
            return render_template("login.html", email=email), 400

        locked, minutes = security.lockout_state(email)
        if locked:
            security.record_event("login_locked", f"locked out {email}", email=email)
            flash(f"Too many failed attempts. Try again in {minutes} minute(s).",
                  "error")
            return render_template("login.html", email=email), 429

        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password, password):
            security.record_attempt(email, success=True)
            if user.totp_enabled:
                login_user(user)
                # Drop the half-authenticated session and re-issue after TOTP.
                session.clear()
                session["pending_2fa_user"] = user.id
                session["pending_2fa_at"] = datetime.utcnow().isoformat()
                security.record_event("login_2fa_challenge",
                                      "password accepted, TOTP required", user=user)
                return redirect(url_for("two_factor"))
            login_user(user)
            security.complete_login(user)
            flash(f"Welcome back, {user.username}.", "success")
            return redirect(url_for("dashboard"))

        security.record_attempt(email, success=False)
        security.record_event("login_failed", f"bad credentials for {email}",
                              email=email)
        flash("Invalid credentials.", "error")
        return render_template("login.html", email=email), 401
    return render_template("login.html", email=email)


@app.route("/login/2fa", methods=["GET", "POST"])
def two_factor():
    """Second factor step: authenticator code or a one-time backup code."""
    uid = session.get("pending_2fa_user")
    if not uid:
        return redirect(url_for("login"))
    user = db.session.get(User, uid)
    if user is None or not user.totp_enabled:
        session.clear()
        return redirect(url_for("login"))
    started = session.get("pending_2fa_at", "")
    try:
        too_old = datetime.utcnow() - datetime.fromisoformat(started) > timedelta(minutes=10)
    except (TypeError, ValueError):
        too_old = True
    if too_old:
        session.clear()
        flash("That sign-in attempt expired. Please log in again.", "error")
        return redirect(url_for("login"))

    if request.method == "POST":
        code = request.form.get("code", "")
        backup = request.form.get("backup_code", "")
        identifier = f"2fa:{user.email}"
        locked, minutes = security.lockout_state(identifier)
        if locked:
            flash(f"Too many invalid codes. Try again in {minutes} minute(s).",
                  "error")
            return render_template("two_factor.html", email=user.email), 429

        ok = security.verify_totp(user.totp_secret, code)
        if not ok and backup:
            ok = security.consume_backup_code(user, backup)
        if ok:
            security.record_attempt(identifier, success=True)
            db.session.commit()
            session.clear()
            login_user(user)
            security.complete_login(user)
            if backup:
                security.record_event("login_backup_code",
                                      "signed in with a backup code", user=user)
                flash(f"Backup code used. {security.remaining_backup_codes(user)} "
                      f"left — generate a new set soon.", "warning")
            else:
                flash("Two-factor authentication verified.", "success")
            return redirect(url_for("dashboard"))

        security.record_attempt(identifier, success=False)
        security.record_event("2fa_failed", "invalid authenticator code", user=user)
        flash("That code is not valid. Codes change every 30 seconds.", "error")
        return render_template("two_factor.html", email=user.email), 401
    return render_template("two_factor.html", email=user.email)


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    security.record_event("logout", "signed out")
    logout_user()
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():
    stats = ai.dashboard_stats(current_user)
    risk_rows = ai.risk_table(current_user)[:6]
    chans = channels.channels_configured()
    tasks = Task.query.filter_by(user_id=current_user.id, status="open") \
                      .order_by(Task.created_at.desc()).limit(5).all()
    ext_pending = ExtensionRequest.query.filter_by(user_id=current_user.id,
                                                   status="pending").all()
    lang = request.args.get("lang", "en")
    sample = None
    if stats["due_today"]:
        c, i = stats["due_today"][0]
        sample = engine.compose_message(current_user, c, i, "due", lang)
    elif stats["due_tomorrow"]:
        c, i = stats["due_tomorrow"][0]
        sample = engine.compose_message(current_user, c, i, "upcoming", lang)
    elif stats["overdue"]:
        c, i = stats["overdue"][0]
        sample = engine.compose_message(current_user, c, i, "overdue", lang)
    today = date.today()
    return render_template("dashboard.html", stats=stats, risk_rows=risk_rows,
                           chans=chans, tasks=tasks, ext_pending=ext_pending,
                           sample=sample, lang=lang, now=datetime.now(),
                           today=today,
                           due_today_amt=sum(i.amount - i.paid_amount
                                             for _, i in stats["due_today"]),
                           due_tomorrow_amt=sum(i.amount - i.paid_amount
                                                for _, i in stats["due_tomorrow"]),
                           overdue_amt=sum(i.amount - i.paid_amount
                                           for _, i in stats["overdue"]),
                           miss=ai.miss_probability)


@app.route("/run-reminders", methods=["POST"])
@login_required
def run_reminders():
    """Run the reminder engine now for this owner (manual button)."""
    summary = engine.run_daily(only_user=current_user, force=True)
    if summary["sent"]:
        flash(f"Reminder run complete: {summary['sent']} message(s) sent, "
              f"{summary['failed']} failed.", "success")
    else:
        flash("Nothing to send right now — every EMI is up to date.", "info")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------

def _customer_or_404(cid):
    c = db.session.get(Customer, cid)
    if c is None or c.user_id != current_user.id:
        abort(404)
    return c


@app.route("/customers")
@login_required
def customers():
    q = request.args.get("q", "").strip()
    rows = []
    for c in current_user.customers:
        if q and q.lower() not in c.name.lower() and q not in (c.phone or ""):
            continue
        label, score, reasons = ai.customer_risk_score(c)
        rows.append({"c": c, "pending": c.pending_amount,
                     "overdue": c.overdue_amount, "risk": label,
                     "score": score, "reasons": reasons,
                     "miss": ai.miss_probability(c)})
    rows.sort(key=lambda r: -r["score"])
    return render_template("customers.html", rows=rows, q=q,
                           chans=channels.channels_configured())


@app.route("/customers/add", methods=["POST"])
@login_required
def customers_add():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Customer name is required.", "error")
        return redirect(url_for("customers"))
    c = Customer(user_id=current_user.id,
                 name=name,
                 phone=request.form.get("phone", "").strip(),
                 email=request.form.get("email", "").strip(),
                 tally_ledger=request.form.get("tally_ledger", "").strip(),
                 notes=request.form.get("lang_pref", "").strip())
    db.session.add(c)
    db.session.commit()
    flash(f"Customer {name} added.", "success")
    return redirect(url_for("customers"))


@app.route("/customers/<int:cid>")
@login_required
def customer_detail(cid):
    c = _customer_or_404(cid)
    label, score, reasons = ai.customer_risk_score(c)
    upi = (current_user.upi_id or "abcfinance@upi").replace(" ", "")
    pending = c.pending_amount
    upi_link = (f"upi://pay?pa={upi}&pn={current_user.business_name}"
                f"&am={pending:.0f}&cu=INR"
                f"&tn=EMI {c.name}") if pending > 0 else None
    logs = (ReminderLog.query.join(Installment, ReminderLog.installment_id == Installment.id)
            .join(Loan, Installment.loan_id == Loan.id)
            .join(Customer, Loan.customer_id == Customer.id)
            .filter(Customer.id == c.id)
            .order_by(ReminderLog.created_at.desc()).limit(25).all())
    return render_template("customer_detail.html", c=c, risk=label,
                           score=score, reasons=reasons,
                           miss=ai.miss_probability(c),
                           best_hour=ai.best_reminder_hour(c),
                           upi_link=upi_link, logs=logs, today=date.today(),
                           chans=channels.channels_configured())


@app.route("/customers/<int:cid>/edit", methods=["POST"])
@login_required
def customer_edit(cid):
    c = _customer_or_404(cid)
    c.name = request.form.get("name", c.name).strip() or c.name
    c.phone = request.form.get("phone", "").strip()
    c.email = request.form.get("email", "").strip()
    c.tally_ledger = request.form.get("tally_ledger", "").strip()
    c.notes = request.form.get("lang_pref", "").strip()
    db.session.commit()
    flash("Customer updated.", "success")
    return redirect(url_for("customer_detail", cid=c.id))


@app.route("/customers/<int:cid>/delete", methods=["POST"])
@login_required
def customer_delete(cid):
    c = _customer_or_404(cid)
    db.session.delete(c)
    db.session.commit()
    flash("Customer deleted.", "success")
    return redirect(url_for("customers"))


# ---------------------------------------------------------------------------
# Loans
# ---------------------------------------------------------------------------

@app.route("/customers/<int:cid>/loans/add", methods=["POST"])
@login_required
def loans_add(cid):
    c = _customer_or_404(cid)
    try:
        principal = float(request.form.get("principal", 0))
        rate = float(request.form.get("interest_rate", 0))
        tenure = int(request.form.get("tenure_months", 0))
    except ValueError:
        flash("Loan numbers were invalid.", "error")
        return redirect(url_for("customer_detail", cid=cid))
    if principal <= 0 or tenure <= 0:
        flash("Principal and tenure must be positive.", "error")
        return redirect(url_for("customer_detail", cid=cid))
    emi = round(principal * (1 + rate / 100 * tenure / 12) / tenure, 2)
    start = request.form.get("start_date", "")
    start_d = date.fromisoformat(start) if start else date.today()
    loan = Loan(customer_id=c.id, principal=principal, interest_rate=rate,
                tenure_months=tenure, emi_amount=emi, start_date=start_d)
    c.loans.append(loan)
    db.session.flush()
    build_installments(loan)
    db.session.commit()
    flash(f"Loan created: Rs.{principal:,.0f} x {tenure} months, "
          f"EMI Rs.{emi:,.0f}.", "success")
    return redirect(url_for("customer_detail", cid=cid))


@app.route("/loans/<int:lid>/installments/<int:iid>/pay", methods=["POST"])
@login_required
def installment_pay(lid, iid):
    inst = db.session.get(Installment, iid)
    if inst is None or inst.loan.customer.user_id != current_user.id:
        abort(404)
    try:
        amount = float(request.form.get("amount", 0))
    except ValueError:
        amount = 0
    amount = round(min(max(amount, 0), inst.amount - inst.paid_amount), 2)
    if amount <= 0:
        flash("Nothing left to pay on this EMI.", "error")
        return redirect(url_for("customer_detail",
                                cid=inst.loan.customer_id))
    pay = Payment(installment_id=inst.id, amount=amount,
                  method=request.form.get("method", "manual"))
    db.session.add(pay)
    inst.paid_amount = round(inst.paid_amount + amount, 2)
    inst.status = "paid" if inst.paid_amount >= inst.amount - 0.01 else "partial"
    inst.paid_on = date.today()
    num = inbound_mod.next_receipt_number()
    db.session.add(Receipt(payment=pay, number=num, amount=amount))
    engine.mark_payment_followed(inst)
    db.session.commit()

    tally_note = ""
    if request.form.get("push_tally") == "on":
        ok = services_tally_push(pay.receipt, inst.loan.customer)
        tally_note = " Pushed to Tally." if ok else " Tally push failed (is TallyPrime running?)."
    flash(f"Payment of Rs.{amount:,.0f} recorded. Receipt {num}.{tally_note}",
          "success")
    return redirect(url_for("customer_detail", cid=inst.loan.customer_id))


def services_tally_push(receipt, customer):
    from services.tally import push_receipt_to_tally
    return push_receipt_to_tally(receipt, customer,
                                 company=current_user.business_name)


@app.route("/loans/<int:lid>/installments/<int:iid>/remind", methods=["POST"])
@login_required
def installment_remind(lid, iid):
    inst = db.session.get(Installment, iid)
    if inst is None or inst.loan.customer.user_id != current_user.id:
        abort(404)
    c = inst.loan.customer
    kind = "due" if inst.days_until_due() == 0 else (
        "overdue" if inst.days_until_due() < 0 else "upcoming")
    body = engine.compose_message(current_user, c, inst, kind)
    for ch_name, fn, target in (("sms", channels.send_sms, c.phone),
                                ("whatsapp", channels.send_whatsapp, c.phone),
                                ("email", channels.send_email, c.email)):
        if not target:
            continue
        res = fn(target, body)
        db.session.add(ReminderLog(installment_id=inst.id, channel=ch_name,
                                   kind=kind, message=body[:990],
                                   status=res.status))
    db.session.commit()
    flash("Reminder sent (SMS + WhatsApp + email) — see the log below.", "success")
    return redirect(url_for("customer_detail", cid=c.id))


# ---------------------------------------------------------------------------
# Tally import
# ---------------------------------------------------------------------------

@app.route("/tally", methods=["GET", "POST"])
@login_required
def tally_import():
    created = updated = 0
    mode = request.args.get("mode", "")
    xml_in = ""

    if request.method == "POST":
        mode = request.form.get("mode", "demo")
        xml_in = request.form.get("xml", "")

        if mode == "live":
            url = request.form.get("tally_url", "").strip() or None
            ok, data = services_tally_fetch(url)
            if not ok:
                flash(f"Could not reach Tally: {data}", "error")
            else:
                created, updated = services_tally_import(current_user, data)
        else:                                     # demo / paste XML
            if xml_in.strip():
                try:
                    from services.tally import parse_ledgers_xml
                    rows = parse_ledgers_xml(xml_in)
                except Exception as e:            # bad XML
                    flash(f"Could not parse XML: {e}", "error")
                    rows = None
                if rows is not None:
                    created, updated = services_tally_import(current_user, rows)
            else:
                created, updated = services_tally_demo_import(current_user)

        if created or updated:
            flash(f"Tally import done: {created} new customer(s), "
                  f"{updated} updated.", "success")
            return redirect(url_for("customers"))

    return render_template("tally.html", created=created, updated=updated,
                           mode=mode, xml_in=xml_in,
                           env=channel_env_status(),
                           chans=channels.channels_configured())


def services_tally_fetch(url):
    from services.tally import fetch_tally_ledgers
    return fetch_tally_ledgers(url)


def services_tally_import(user, rows):
    from services.tally import import_ledger_rows
    return import_ledger_rows(user, rows)


def services_tally_demo_import(user):
    """Demo import: seed a fresh simulated Tally book."""
    seed_demo(user)
    return len(user.customers), 0


# ---------------------------------------------------------------------------
# Reminders (outbox)
# ---------------------------------------------------------------------------

@app.route("/reminders")
@login_required
def reminders():
    logs = (ReminderLog.query.join(Installment, ReminderLog.installment_id == Installment.id)
            .join(Loan, Installment.loan_id == Loan.id)
            .join(Customer, Loan.customer_id == Customer.id)
            .filter(Customer.user_id == current_user.id)
            .order_by(ReminderLog.created_at.desc()).limit(200).all())
    return render_template("reminders.html", logs=logs,
                           chans=channels.channels_configured())


# ---------------------------------------------------------------------------
# Tasks & extension approvals (two-way assistant)
# ---------------------------------------------------------------------------

@app.route("/tasks")
@login_required
def tasks():
    open_t = Task.query.filter_by(user_id=current_user.id, status="open") \
                       .order_by(Task.created_at.desc()).all()
    done_t = Task.query.filter_by(user_id=current_user.id, status="done") \
                       .order_by(Task.created_at.desc()).limit(30).all()
    exts = (ExtensionRequest.query.filter_by(user_id=current_user.id)
            .order_by(ExtensionRequest.requested_at.desc()).limit(30).all())
    inb = (InboundMessage.query.filter_by(user_id=current_user.id)
           .order_by(InboundMessage.created_at.desc()).limit(50).all())
    return render_template("tasks.html", open_tasks=open_t, done_tasks=done_t,
                           exts=exts, inb=inb,
                           chans=channels.channels_configured())


@app.route("/tasks/add", methods=["POST"])
@login_required
def tasks_add():
    note = request.form.get("note", "").strip()
    if note:
        db.session.add(Task(user_id=current_user.id, note=note,
                            source="manual"))
        db.session.commit()
        flash("Task added.", "success")
    return redirect(url_for("tasks"))


@app.route("/tasks/<int:tid>/done", methods=["POST"])
@login_required
def task_done(tid):
    task = db.session.get(Task, tid)
    if task is None or task.user_id != current_user.id:
        abort(404)
    task.status = "done"
    db.session.commit()
    return redirect(url_for("tasks"))


@app.route("/extensions/<int:eid>/<string:decision>", methods=["POST"])
@login_required
def extension_decide(eid, decision):
    req = db.session.get(ExtensionRequest, eid)
    if req is None or req.user_id != current_user.id:
        abort(404)
    if decision == "approve":
        new_due = inbound_mod.approve_extension(req)
        flash(f"Extension approved — EMI now due {new_due}.", "success")
    else:
        inbound_mod.deny_extension(req)
        flash("Extension denied.", "info")
    return redirect(url_for("tasks"))


# ---------------------------------------------------------------------------
# Inbound simulator + webhook (WhatsApp / SMS providers)
# ---------------------------------------------------------------------------

@app.route("/inbound", methods=["GET", "POST"])
@login_required
def inbound_simulator():
    reply = None
    body = ""
    phone = ""
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        body = request.form.get("body", "").strip()
        if phone and body:
            msg, reply = inbound_mod.handle_inbound(current_user, phone, body,
                                                    via="simulator")
            flash(f"Parsed action: {msg.parsed_action}", "success")
        else:
            flash("Enter both phone and message.", "error")
    customers = current_user.customers
    inb = (InboundMessage.query.filter_by(user_id=current_user.id)
           .order_by(InboundMessage.created_at.desc()).limit(20).all())
    return render_template("inbound.html", reply=reply, body=body,
                           phone=phone, customers=customers, inb=inb,
                           chans=channels.channels_configured())


@app.route("/webhook/inbound", methods=["GET", "POST"])
def webhook_inbound():
    """
    Live WhatsApp/SMS webhook. Providers POST here with their own payloads;
    we read the common fields and route by phone. Auth via INBOUND_TOKEN env.
    """
    token = os.environ.get("INBOUND_TOKEN", "")
    if token and request.args.get("token") != token:
        abort(403)
    if request.method == "GET":          # provider verification handshake
        return request.args.get("hub.challenge", "ok")

    data = request.form if request.form else (request.get_json(silent=True) or {})
    from_phone = (data.get("From") or data.get("from") or
                  data.get("WaId") or data.get("sender") or "")
    body = (data.get("Body") or data.get("body") or
            data.get("Text") or data.get("message") or "")
    if not from_phone or not body:
        return jsonify(ok=False, error="missing from/body"), 400

    user = None
    for u in User.query.all():
        if customer_for_phone(u, from_phone):
            user = u
            break
    if user is None:
        return jsonify(ok=False, error="unknown sender"), 404

    msg, reply = inbound_mod.handle_inbound(user, from_phone, body, via="webhook")
    return jsonify(ok=True, action=msg.parsed_action, reply=reply)


# ---------------------------------------------------------------------------
# AI / search
# ---------------------------------------------------------------------------

@app.route("/search", methods=["GET", "POST"])
@login_required
def search():
    q = request.form.get("q", "").strip() or request.args.get("q", "").strip()
    rows, expl, expected, miss_rows = None, "", None, None
    if q:
        filters, expl = nlq.parse_query(q)
        if filters.get("expected"):
            expected = (ai.monthly_expected(current_user),
                        ai.monthly_collected(current_user))
            rows = []
        else:
            rows = nlq.apply_filters(current_user, filters,
                                     ai.customer_risk_score) or []
            for r in rows:
                r["miss"] = ai.miss_probability(r["customer"])
            if filters.get("miss_risk_list"):
                miss_rows = [(r["customer"], r["miss"])
                             for r in sorted(rows, key=lambda r: -r["miss"])]
                rows = None
    examples = [
        "Show customers with pending EMI above ₹10,000",
        "Who has missed more than 3 payments?",
        "List overdue customers",
        "Show high risk customers",
        "Due today",
        "What is the expected collection this month?",
        "Predict who is likely to miss the next EMI",
    ]
    return render_template("search.html", q=q, rows=rows, expl=expl,
                           expected=expected, miss_rows=miss_rows,
                           examples=examples,
                           chans=channels.channels_configured())


@app.route("/api/search", methods=["POST"])
@login_required
def api_search():
    """JSON API version of NL search (for the future mobile app)."""
    q = (request.get_json(silent=True) or {}).get("q", "")
    filters, expl = nlq.parse_query(q)
    if filters.get("expected"):
        return jsonify(q=q, explanation=expl,
                       expected=ai.monthly_expected(current_user),
                       collected=ai.monthly_collected(current_user))
    rows = nlq.apply_filters(current_user, filters, ai.customer_risk_score) or []
    return jsonify(q=q, explanation=expl, results=[
        {"name": r["customer"].name, "phone": r["customer"].phone,
         "pending": r["pending"], "missed": r["missed"], "risk": r["risk"],
         "miss_probability": ai.miss_probability(r["customer"])}
        for r in rows])


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    if request.method == "POST":
        current_user.business_name = request.form.get("business_name", "").strip() or current_user.business_name
        current_user.owner_phone = request.form.get("owner_phone", "").strip()
        current_user.owner_email = request.form.get("owner_email", "").strip()
        current_user.upi_id = request.form.get("upi_id", "").strip()
        current_user.reminder_lead_days = request.form.get("lead_days", "7,3,1").strip() or "7,3,1"
        try:
            current_user.default_send_hour = int(request.form.get("send_hour", 19))
        except ValueError:
            pass
        theme = request.form.get("theme", "")
        if theme in ("light", "dark", "system"):
            current_user.theme = theme
        db.session.commit()
        flash("Settings saved.", "success")
        return redirect(url_for("settings"))
    return render_template("settings.html", chans=channels.channels_configured(),
                           env=channel_env_status())


def channel_env_status():
    return {
        "SMS_PROVIDER": bool(channels.os_env("SMS_PROVIDER")),
        "WA_PROVIDER": bool(channels.os_env("WA_PROVIDER")),
        "SMTP_HOST": bool(channels.os_env("SMTP_HOST")),
    }


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

@app.route("/reports")
@login_required
def reports_page():
    expected, collected, rows = reports.collection_rows(current_user)
    overdue = reports.overdue_rows(current_user)
    return render_template("reports.html", expected=expected,
                           collected=collected, rows=rows[:50],
                           overdue=overdue,
                           chans=channels.channels_configured())


@app.route("/reports/customer/<int:cid>.pdf")
@login_required
def report_customer_pdf(cid):
    c = _customer_or_404(cid)
    return reports.pdf_response(
        f"statement_{c.name.replace(' ', '_')}.pdf",
        f"Customer Statement — {c.name}",
        reports.customer_statement_lines(current_user, c))


@app.route("/reports/collection.csv")
@login_required
def report_collection_csv():
    expected, collected, rows = reports.collection_rows(current_user)
    return reports.csv_response(
        "collection_report.csv",
        ["Customer", "Due date", "Amount", "Paid", "Status", "Tally ledger"],
        rows)


@app.route("/reports/collection.xlsx")
@login_required
def report_collection_xlsx():
    from openpyxl import Workbook
    expected, collected, rows = reports.collection_rows(current_user)
    wb = Workbook()
    ws = wb.active
    ws.title = "Collection"
    ws.append(["Customer", "Due date", "Amount", "Paid", "Status",
               "Tally ledger"])
    for r in rows:
        ws.append(r)
    ws2 = wb.create_sheet("Summary")
    ws2.append(["Expected this month", expected])
    ws2.append(["Collected this month", collected])
    ws2.append(["Pending (all)", sum(float(r[2]) - float(r[3]) for r in rows)])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(buf.read(),
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":
                             "attachment; filename=collection_report.xlsx"})


@app.route("/reports/overdue.pdf")
@login_required
def report_overdue_pdf():
    rows = reports.overdue_rows(current_user)
    lines = [f"{'Customer':<22} {'Phone':<13} {'Due':<12} {'Amount':>10} {'Days':>5}",
             "-" * 62]
    for r in rows:
        lines.append(f"{r[0]:<22} {r[1]:<13} {r[2]:<12} {r[3]:>10} {r[4]:>5}")
    if not rows:
        lines.append("No overdue EMIs. 🎉")
    return reports.pdf_response("overdue_report.pdf",
                                "Overdue EMI Report", lines)


# ---------------------------------------------------------------------------
# QR / UPI
# ---------------------------------------------------------------------------

@app.route("/qr/<int:cid>.png")
@login_required
def qr_upi(cid):
    c = _customer_or_404(cid)
    upi = (current_user.upi_id or "abcfinance@upi").replace(" ", "")
    pending = c.pending_amount
    link = (f"upi://pay?pa={upi}&pn={current_user.business_name}"
            f"&am={pending:.0f}&cu=INR&tn=EMI {c.name}")
    import qrcode
    img = qrcode.make(link)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return Response(buf.read(), mimetype="image/png")


# ---------------------------------------------------------------------------
# Appearance
# ---------------------------------------------------------------------------

@app.route("/theme", methods=["POST"])
def set_theme():
    """Persist the light / dark / system choice (called by the theme switch)."""
    payload = request.get_json(silent=True) or request.form
    theme = (payload.get("theme") or "system").strip().lower()
    if theme not in ("light", "dark", "system"):
        abort(400, description="Unknown theme.")
    if current_user.is_authenticated:
        current_user.theme = theme
        db.session.commit()
    if request.is_json:
        return jsonify(ok=True, theme=theme)
    flash(f"Theme set to {theme}.", "success")
    return redirect(url_for("settings") + "#appearance")


@app.route("/language", methods=["POST"])
def set_language():
    """Switch the interface language (persisted on the owner's account)."""
    lang = ui_i18n.resolve(request.form.get("lang") or request.form.get("language"))
    session["lang"] = lang
    if current_user.is_authenticated:
        current_user.ui_language = lang
        db.session.commit()
    if request.is_json:
        return jsonify(ok=True, lang=lang)
    target = request.referrer or ""
    if not target.startswith(request.host_url):
        target = (url_for("settings") if current_user.is_authenticated
                  else url_for("home"))
    return redirect(target)


@app.route("/settings/branding", methods=["POST"])
@login_required
def save_branding():
    """Save the client's brand colour, interface language and PNG logo."""
    redirect_to = url_for("settings") + "#appearance"

    color = request.form.get("brand_color", "").strip()
    if request.form.get("reset_brand"):
        current_user.brand_color = ""
    elif color:
        normalised = branding.normalise_color(color)
        if not normalised:
            flash("Brand colour must be a hex value such as #2563eb.", "error")
            return redirect(redirect_to), 400
        current_user.brand_color = normalised

    lang = request.form.get("ui_language", "").strip()
    if lang in ui_i18n.CODES:
        current_user.ui_language = lang
        session["lang"] = lang

    if request.form.get("remove_logo"):
        branding.delete_logo(current_user)

    upload = request.files.get("logo")
    if upload and upload.filename:
        filename, error = branding.save_logo(current_user, upload)
        if error:
            db.session.commit()
            flash(error, "error")
            return redirect(redirect_to), 400
        current_user.logo_filename = filename

    db.session.commit()
    flash("Branding saved.", "success")
    return redirect(redirect_to)


@app.route("/branding/logo/<int:uid>.png")
def brand_logo(uid):
    """Serve an uploaded logo. Public: the portal login page shows it too."""
    owner = db.session.get(User, uid)
    path = branding.logo_path(getattr(owner, "logo_filename", "") if owner else "")
    if not path:
        abort(404)
    return send_from_directory(os.path.dirname(path), os.path.basename(path),
                               mimetype="image/png", max_age=86400)


# ---------------------------------------------------------------------------
# Security centre
# ---------------------------------------------------------------------------

@app.route("/security")
@login_required
def security_centre():
    setup_secret = (None if current_user.totp_enabled
                    else (current_user.totp_secret
                          or session.get("_2fa_setup_secret")))
    setup_uri = (security.totp_uri(setup_secret, current_user.email)
                 if setup_secret else None)
    return render_template(
        "security.html",
        events=security.recent_events(30, user_id=current_user.id),
        backup_left=security.remaining_backup_codes(current_user),
        backup_codes=session.pop("_new_backup_codes", None),
        setup_secret=setup_secret,
        setup_uri=setup_uri,
        cfg=security.security_config(),
        today=date.today(),
    )


@app.route("/security/password", methods=["POST"])
@login_required
def security_password():
    current = request.form.get("current_password", "")
    new = request.form.get("new_password", "")
    confirm = request.form.get("confirm_password", "")
    if not check_password_hash(current_user.password, current):
        security.record_event("password_change_failed", "wrong current password")
        flash("Your current password is not correct.", "error")
    elif new != confirm:
        flash("The new passwords do not match.", "error")
    else:
        problem = security.password_problems(new, current_user.username,
                                             current_user.email)
        if problem:
            flash(problem, "error")
        elif check_password_hash(current_user.password, new):
            flash("Choose a password you have not used on this account before.",
                  "error")
        else:
            current_user.password = generate_password_hash(
                new, method="pbkdf2:sha256")
            current_user.password_changed_at = datetime.utcnow()
            db.session.commit()
            security.revoke_other_sessions(current_user)
            security.record_event("password_changed",
                                  "password updated, other sessions revoked")
            flash("Password updated. Other devices were signed out.", "success")
    return redirect(url_for("security_centre") + "#password")


@app.route("/security/2fa/start", methods=["POST"])
@login_required
def security_2fa_start():
    if current_user.totp_enabled:
        flash("Two-factor authentication is already enabled.", "info")
        return redirect(url_for("security_centre") + "#two-factor")
    current_user.totp_secret = security.generate_totp_secret()
    db.session.commit()
    session["_2fa_setup_secret"] = current_user.totp_secret
    security.record_event("2fa_setup_started", "authenticator setup started")
    flash("Scan the QR code with your authenticator app, then confirm a code.",
          "info")
    return redirect(url_for("security_centre") + "#two-factor")


@app.route("/security/2fa/confirm", methods=["POST"])
@login_required
def security_2fa_confirm():
    if current_user.totp_enabled:
        return redirect(url_for("security_centre") + "#two-factor")
    secret = current_user.totp_secret or session.get("_2fa_setup_secret", "")
    if not secret:
        flash("Start the setup again to get a new secret.", "error")
        return redirect(url_for("security_centre") + "#two-factor")
    if not security.verify_totp(secret, request.form.get("code", "")):
        security.record_event("2fa_setup_failed", "first code did not verify")
        flash("That code is not valid yet — wait for the next one and retry.",
              "error")
        return redirect(url_for("security_centre") + "#two-factor")

    current_user.totp_secret = secret
    current_user.totp_enabled = True
    current_user.totp_enabled_at = datetime.utcnow()
    codes = security.generate_backup_codes(current_user)
    db.session.commit()
    session.pop("_2fa_setup_secret", None)
    session["_new_backup_codes"] = codes
    security.record_event("2fa_enabled", "TOTP enabled")
    flash("Two-factor authentication is on. Store these backup codes safely — "
          "they are shown only once.", "success")
    return redirect(url_for("security_centre") + "#two-factor")


@app.route("/security/2fa/disable", methods=["POST"])
@login_required
def security_2fa_disable():
    password = request.form.get("password", "")
    code = request.form.get("code", "")
    if not check_password_hash(current_user.password, password):
        security.record_event("2fa_disable_failed", "wrong password")
        flash("Enter your account password to turn 2FA off.", "error")
    elif not security.verify_totp(current_user.totp_secret, code):
        flash("Enter a valid authenticator code to turn 2FA off.", "error")
    else:
        current_user.totp_enabled = False
        current_user.totp_secret = ""
        current_user.totp_backup_codes = ""
        current_user.totp_enabled_at = None
        db.session.commit()
        security.record_event("2fa_disabled", "TOTP disabled")
        flash("Two-factor authentication is off. Consider turning it back on.",
              "warning")
    return redirect(url_for("security_centre") + "#two-factor")


@app.route("/security/2fa/backup-codes", methods=["POST"])
@login_required
def security_2fa_backup_codes():
    password = request.form.get("password", "")
    code = request.form.get("code", "")
    if not current_user.totp_enabled:
        flash("Turn on two-factor authentication first.", "error")
    elif not check_password_hash(current_user.password, password):
        flash("Password is not correct.", "error")
    elif not security.verify_totp(current_user.totp_secret, code):
        flash("Enter a valid authenticator code.", "error")
    else:
        session["_new_backup_codes"] = security.generate_backup_codes(current_user)
        db.session.commit()
        security.record_event("backup_codes_regenerated", "new recovery codes")
        flash("New backup codes generated. The old set no longer works.", "success")
    return redirect(url_for("security_centre") + "#two-factor")


@app.route("/security/sessions/revoke", methods=["POST"])
@login_required
def security_revoke_sessions():
    security.revoke_other_sessions(current_user)
    flash("All other devices have been signed out.", "success")
    return redirect(url_for("security_centre") + "#sessions")


@app.route("/security/2fa/qr.png")
@login_required
def security_2fa_qr():
    secret = (current_user.totp_secret if not current_user.totp_enabled
              else "")
    if not secret:
        abort(404)
    import qrcode
    img = qrcode.make(security.totp_uri(secret, current_user.email))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return Response(buf.read(), mimetype="image/png",
                    headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Customer portal access (staff side)
# ---------------------------------------------------------------------------

@app.route("/customers/<int:cid>/portal", methods=["POST"])
@login_required
def customer_portal_toggle(cid):
    c = _customer_or_404(cid)
    if not c.email:
        flash("Add an e-mail address before enabling portal access.", "error")
        return redirect(url_for("customer_detail", cid=cid))
    c.portal_enabled = not c.portal_enabled
    db.session.commit()
    state = "enabled" if c.portal_enabled else "disabled"
    security.record_event("portal_access_changed", f"{c.name}: portal {state}")
    flash(f"Customer portal {state} for {c.name}.", "success")
    return redirect(url_for("customer_detail", cid=cid))


# ---------------------------------------------------------------------------
# Error pages / misc
# ---------------------------------------------------------------------------

@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400,
                           msg=getattr(e, "description", "Bad request")), 400


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403,
                           msg="You are not allowed to do that"), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404,
                           msg="Page not found"), 404


@app.errorhandler(429)
def too_many(e):
    return render_template("error.html", code=429,
                           msg="Too many attempts — please wait a moment"), 429


@app.errorhandler(500)
def server_error(e):
    db.session.rollback()
    return render_template("error.html", code=500,
                           msg="Something went wrong"), 500


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        ensure_schema(app)
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1",
            host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "5001")))
