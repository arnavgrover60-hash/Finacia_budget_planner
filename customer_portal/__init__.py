"""
Customer portal
===============
A separate, self-service surface for borrowers — kept in its own folder and
registered on the main app as a blueprint at ``/portal``.

Design notes
------------
* Customers never see staff routes or other customers' data.
* Sign-in is e-mail address + a one-time code (OTP). The code is delivered
  with nodemailer through the Node bridge in ``services/nodemailer_mail.js``
  (Python cannot import a Node library, so it shells out to ``node`` with a
  JSON payload and reads back one JSON line).
* In demo mode (no SMTP provider configured) the code is shown on screen so
  the flow can be tested end-to-end without sending real mail.
* Every OTP attempt is throttled through the shared ``login_attempts`` table
  and recorded in the security audit trail.
* A portal session is independent from a staff session in the same browser:
  signing out of the portal does not sign the owner out of the back office.
"""

import hashlib
import hmac
import io
import json
import os
import secrets
import subprocess
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Blueprint, Response, abort, current_app, flash, redirect,
                   render_template, request, session, url_for)

import branding
import reports
import security
import ui_i18n
from models import (Customer, ExtensionRequest, Installment, PaymentClaim,
                    Receipt, Task, db)

portal_bp = Blueprint("portal", __name__, url_prefix="/portal",
                      template_folder="templates")

OTP_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_MAX_PER_HOUR = 6
PORTAL_KEY = "portal_customer_id"
PENDING_KEY = "portal_pending_email"

# Path of the Node mail bridge, relative to the project root.
MAILER_JS = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "services", "nodemailer_mail.js")
NODE_BIN = os.environ.get("NODE_BIN", "node")

EMAIL_PATTERN = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalise_email(value):
    return (value or "").strip().lower()


def find_customer(email):
    """Find an enabled portal customer by e-mail address (case-insensitive)."""
    addr = normalise_email(email)
    if "@" not in addr:
        return None
    for customer in Customer.query.filter(Customer.portal_enabled.is_(True)).all():
        if normalise_email(customer.email) == addr:
            return customer
    return None


def mask_email(email):
    """ra•••@example.com — shown instead of the full address after sending."""
    addr = normalise_email(email)
    if "@" not in addr:
        return addr
    local, domain = addr.split("@", 1)
    head = local[:2] if len(local) > 2 else local[:1]
    return f"{head}•••@{domain}"


def _otp_hash(customer_id, otp):
    key = (current_app.config.get("SECRET_KEY") or "dev").encode()
    message = f"{customer_id}:{otp}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def demo_mode():
    """No SMTP provider configured → show the OTP so the demo works."""
    return not (os.environ.get("SMTP_HOST") or os.environ.get("SMTP_SERVICE"))


def _send_otp_email(to, otp, business):
    """Deliver the OTP through the nodemailer bridge. Returns (ok, error)."""
    subject = f"Your sign-in code for {business}"
    text = (
        f"Your one-time verification code is:\n\n"
        f"    {otp}\n\n"
        f"It expires in {OTP_MINUTES} minutes. If you did not request this "
        f"code, you can ignore this e-mail — nobody can sign in without it.\n\n"
        f"{business}\n"
    )
    payload = json.dumps({"to": to, "subject": subject, "text": text})
    try:
        proc = subprocess.run(
            [NODE_BIN, MAILER_JS],
            input=payload, capture_output=True, text=True, timeout=30,
        )
    except FileNotFoundError:
        return False, f"{NODE_BIN} not found — install Node.js to send e-mail"
    except subprocess.TimeoutExpired:
        return False, "the mail service timed out"

    line = (proc.stdout or "").strip().splitlines()
    try:
        result = json.loads(line[-1]) if line else {}
    except (ValueError, IndexError):
        result = {}
    if proc.returncode == 0 and result.get("ok"):
        return True, ""
    return False, result.get("error") or (proc.stderr or "").strip()[:200] \
        or "the mail service did not accept the message"


def current_customer():
    customer_id = session.get(PORTAL_KEY)
    if not customer_id:
        return None
    customer = db.session.get(Customer, customer_id)
    if customer is None or not customer.portal_enabled:
        return None
    return customer


def portal_login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        customer = current_customer()
        if customer is None:
            session.pop(PORTAL_KEY, None)
            flash("Please sign in with your registered e-mail address.", "info")
            return redirect(url_for("portal.login"))
        return view(*args, **kwargs)
    return wrapped


def _issue_code(customer):
    otp = f"{secrets.randbelow(1_000_000):06d}"
    customer.portal_otp_hash = _otp_hash(customer.id, otp)
    customer.portal_otp_expires = datetime.utcnow() + timedelta(minutes=OTP_MINUTES)
    customer.portal_otp_attempts = 0
    db.session.commit()
    return otp


def _own_installment(iid):
    customer = current_customer()
    inst = db.session.get(Installment, iid)
    if inst is None or inst.loan.customer_id != customer.id:
        abort(404)
    return inst


def _upi_link(customer, inst):
    """UPI deep link for the unpaid part of one EMI ('' when no UPI ID)."""
    upi = (customer.owner.upi_id or "").replace(" ", "")
    if not upi or inst is None:
        return ""
    amount = max(inst.amount - inst.paid_amount, 0)
    name = customer.owner.business_name or "Lender"
    return (f"upi://pay?pa={upi}&pn={name}&am={amount:.0f}&cu=INR"
            f"&tn=EMI {inst.seq} {customer.name}")


def _claim_status(claim):
    """A pending claim becomes 'verified' once the EMI is marked paid."""
    if claim.status == "pending" and claim.installment.status == "paid":
        return "verified"
    return claim.status


@portal_bp.context_processor
def _portal_context():
    """Portal-facing branding + language. The owner's logo/colour is used, so
    the portal looks like the lender's product rather than ours."""
    customer = current_customer()
    owner = customer.owner if customer else None

    # Before sign-in we only know the e-mail being verified — use its owner so
    # the verification screen is already branded.
    if owner is None:
        pending = session.get(PENDING_KEY)
        if pending:
            found = find_customer(pending)
            owner = found.owner if found else None

    lang = ui_i18n.resolve(session.get("portal_lang")
                           or (owner.ui_language if owner else None))
    return {
        "portal_customer": customer,
        "portal_business": (owner.business_name if owner else "EMI Assistant"),
        "portal_owner": owner,
        "today": date.today(),
        "t": lambda key: ui_i18n.t(lang, key),
        "lang": lang,
        "languages": ui_i18n.LANGUAGES,
        "brand": branding.for_user(owner),
    }


@portal_bp.route("/language", methods=["POST"])
def set_language():
    """Customers choose their own portal language; it follows their session."""
    lang = ui_i18n.resolve(request.form.get("lang") or request.form.get("language"))
    session["portal_lang"] = lang
    target = request.referrer or ""
    if not target.startswith(request.host_url):
        target = url_for("portal.dashboard" if current_customer()
                         else "portal.login")
    return redirect(target)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

@portal_bp.route("/", methods=["GET", "POST"])
def login():
    if current_customer() is not None:
        return redirect(url_for("portal.dashboard"))

    if request.method == "POST":
        email = normalise_email(request.form.get("email", ""))
        if not EMAIL_PATTERN.match(email):
            flash("Enter the e-mail address registered with your lender.",
                  "error")
            return render_template("portal_login.html", email=email), 400

        identifier = f"portal:{email}"
        locked, minutes = security.lockout_state(identifier)
        if locked:
            flash(f"Too many attempts. Please try again in {minutes} minute(s).",
                  "error")
            return render_template("portal_login.html", email=email), 429

        customer = find_customer(email)
        if customer is None:
            # Same answer whether or not the address exists (no enumeration).
            security.record_event("portal_login_unknown",
                                  f"no portal account for {mask_email(email)}")
            flash("If that address is registered, a verification code has been "
                  "sent. Ask your lender to enable portal access otherwise.",
                  "info")
            return redirect(url_for("portal.login"))

        business = customer.owner.business_name or "EMI Assistant"
        otp = _issue_code(customer)
        if demo_mode():
            sent, error = False, ""
        else:
            sent, error = _send_otp_email(customer.email, otp, business)

        if not sent and not demo_mode():
            # Sending failed: burn the code so it cannot be used blindly.
            customer.portal_otp_hash = ""
            db.session.commit()
            security.record_event("portal_otp_send_failed",
                                  f"mail error: {error}",
                                  user=customer.owner)
            flash("We could not send the verification code right now — "
                  "please try again in a moment.", "error")
            return render_template("portal_login.html", email=email), 502

        session[PENDING_KEY] = email
        session["portal_otp_sent_at"] = datetime.utcnow().isoformat()
        session["portal_demo_otp"] = otp if demo_mode() else ""
        security.record_event("portal_otp_sent",
                              f"OTP issued to {mask_email(email)}",
                              user=customer.owner)
        if demo_mode():
            flash("Demo mode — no SMTP provider configured, so the code is shown "
                  "on the next screen.", "info")
        else:
            flash(f"A 6-digit verification code has been sent to "
                  f"{mask_email(email)}.", "info")
        return redirect(url_for("portal.verify"))

    return render_template("portal_login.html", email="")


@portal_bp.route("/verify", methods=["GET", "POST"])
def verify():
    email = session.get(PENDING_KEY)
    if not email:
        return redirect(url_for("portal.login"))
    customer = find_customer(email)
    if customer is None:
        session.pop(PENDING_KEY, None)
        return redirect(url_for("portal.login"))

    masked = mask_email(email)

    if request.method == "POST":
        otp = "".join(ch for ch in request.form.get("otp", "") if ch.isdigit())
        identifier = f"portal:{email}"

        expired = (customer.portal_otp_expires is None
                   or customer.portal_otp_expires < datetime.utcnow())
        too_many = (customer.portal_otp_attempts or 0) >= OTP_MAX_ATTEMPTS

        if expired or too_many or not otp:
            if expired:
                flash("That code expired. Request a new one.", "error")
            elif too_many:
                flash("Too many incorrect codes. Request a new one.", "error")
            else:
                flash("Enter the 6-digit code.", "error")
            customer.portal_otp_hash = ""
            db.session.commit()
            return render_template("portal_verify.html", masked=masked,
                                   demo=demo_mode(),
                                   demo_otp=session.get("portal_demo_otp", "")), 401

        expected = customer.portal_otp_hash or ""
        supplied = _otp_hash(customer.id, otp)
        if expected and hmac.compare_digest(expected, supplied):
            # Success: rotate the CSRF token, drop the pending state, sign in.
            session.pop("_csrf_token", None)
            session.pop(PENDING_KEY, None)
            session.pop("portal_otp_sent_at", None)
            session.pop("portal_demo_otp", None)
            session[PORTAL_KEY] = customer.id
            session.permanent = True
            customer.portal_otp_hash = ""
            customer.portal_otp_expires = None
            customer.portal_otp_attempts = 0
            customer.portal_last_login = datetime.utcnow()
            db.session.commit()
            security.record_attempt(identifier, success=True)
            security.record_event("portal_login", "customer signed in",
                                  user=customer.owner)
            return redirect(url_for("portal.dashboard"))

        customer.portal_otp_attempts = (customer.portal_otp_attempts or 0) + 1
        db.session.commit()
        security.record_attempt(identifier, success=False)
        security.record_event("portal_otp_failed",
                              f"bad OTP for {masked}",
                              user=customer.owner)
        flash("That code is not correct.", "error")
        return render_template("portal_verify.html", masked=masked,
                               demo=demo_mode(),
                               demo_otp=session.get("portal_demo_otp", "")), 401

    return render_template("portal_verify.html", masked=masked,
                           demo=demo_mode(),
                           demo_otp=session.get("portal_demo_otp", ""))


@portal_bp.route("/logout", methods=["POST"])
def logout():
    session.pop(PORTAL_KEY, None)
    session.pop(PENDING_KEY, None)
    session.pop("_csrf_token", None)
    flash("You have signed out of the customer portal.", "success")
    return redirect(url_for("portal.login"))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@portal_bp.route("/dashboard")
@portal_login_required
def dashboard():
    customer = current_customer()
    installments = [i for loan in customer.loans for i in loan.installments]
    pending = sorted([i for i in installments if i.status != "paid"],
                     key=lambda i: i.due_date)
    overdue = [i for i in pending if i.due_date < date.today()]
    next_emi = pending[0] if pending else None
    receipts = [p.receipt for i in installments for p in i.payments if p.receipt]
    receipts.sort(key=lambda r: r.created_at, reverse=True)
    recent_payments = receipts[:6]

    # Extension requests: latest per instalment, with its decision.
    extension_status = {}
    for e in (ExtensionRequest.query.filter_by(user_id=customer.user_id)
              .order_by(ExtensionRequest.requested_at).all()):
        extension_status[e.installment_id] = e
    pending_extension = {iid for iid, e in extension_status.items()
                         if e.status == "pending"}

    # Payment claims: "under verification" until the lender records payment.
    claim_by_emi = {}
    for c in (PaymentClaim.query.filter_by(customer_id=customer.id)
              .order_by(PaymentClaim.created_at).all()):
        claim_by_emi[c.installment_id] = c

    upi_link = _upi_link(customer, next_emi) if next_emi else ""
    return render_template(
        "portal_dashboard.html",
        customer=customer,
        loans=customer.loans,
        pending=pending[:12],
        total_pending=customer.pending_amount,
        total_overdue=customer.overdue_amount,
        next_emi=next_emi,
        overdue_count=len(overdue),
        recent_payments=recent_payments,
        pending_extension=pending_extension,
        extension_status=extension_status,
        claim_by_emi=claim_by_emi,
        claim_status=_claim_status,
        upi_link=upi_link,
        upi_id=(customer.owner.upi_id or ""),
        receipt_count=len(receipts),
    )


@portal_bp.route("/emi/<int:iid>/claim", methods=["POST"])
@portal_login_required
def claim_payment(iid):
    """Customer says they've paid — create a verification task for the lender."""
    inst = _own_installment(iid)
    customer = current_customer()
    amount = inst.amount - inst.paid_amount
    existing = PaymentClaim.query.filter_by(installment_id=inst.id,
                                            status="pending").first()
    if existing:
        flash("You already told us about this payment. Your lender is "
              "checking it.", "info")
        return redirect(url_for("portal.dashboard"))
    note = (f"Portal: {customer.name} says EMI #{inst.seq} "
            f"(₹{amount:,.0f}, due {inst.due_date}) has been paid — verify payment.")
    db.session.add(PaymentClaim(user_id=customer.user_id,
                                customer_id=customer.id,
                                installment_id=inst.id, amount=amount))
    db.session.add(Task(user_id=customer.user_id, customer_id=customer.id,
                        note=note, source="portal"))
    db.session.commit()
    security.record_event("portal_payment_claim",
                          f"customer {customer.id} claimed payment for EMI {inst.id}",
                          user=customer.owner)
    flash("Thanks! Your lender will verify the payment and update your balance.",
          "success")
    return redirect(url_for("portal.dashboard"))


@portal_bp.route("/emi/<int:iid>/extension", methods=["POST"])
@portal_login_required
def request_extension(iid):
    inst = _own_installment(iid)
    customer = current_customer()
    try:
        days = int(request.form.get("days", "3"))
    except ValueError:
        days = 3
    days = max(1, min(days, 30))

    existing = (ExtensionRequest.query
                .filter_by(installment_id=inst.id, status="pending").first())
    if existing:
        flash("You already have an extension request waiting for approval.",
              "info")
        return redirect(url_for("portal.dashboard"))

    db.session.add(ExtensionRequest(user_id=customer.user_id,
                                    installment_id=inst.id, days=days))
    db.session.add(Task(
        user_id=customer.user_id, customer_id=customer.id, source="portal",
        note=(f"Portal: {customer.name} requested {days} extra day(s) for "
              f"EMI #{inst.seq} (due {inst.due_date}).")))
    db.session.commit()
    security.record_event("portal_extension_request",
                          f"customer {customer.id} asked +{days}d on EMI {inst.id}",
                          user=customer.owner)
    flash(f"Request sent — {days} extra day(s) for EMI #{inst.seq}. "
          f"You'll be notified once your lender decides.", "success")
    return redirect(url_for("portal.dashboard"))


# ---------------------------------------------------------------------------
# Profile / help
# ---------------------------------------------------------------------------

@portal_bp.route("/profile")
@portal_login_required
def profile():
    customer = current_customer()
    return render_template("portal_profile.html", customer=customer)


@portal_bp.route("/help")
@portal_login_required
def help_page():
    return render_template("portal_help.html", customer=current_customer())


# ---------------------------------------------------------------------------
# Pay, payments, receipts and statement
# ---------------------------------------------------------------------------

@portal_bp.route("/emi/<int:iid>/qr.png")
@portal_login_required
def emi_qr(iid):
    """UPI QR for the unpaid part of one EMI (only the customer's own EMI)."""
    inst = _own_installment(iid)
    link = _upi_link(current_customer(), inst)
    if not link:
        abort(404)
    import qrcode
    img = qrcode.make(link)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return Response(buf.read(), mimetype="image/png")


@portal_bp.route("/payments")
@portal_login_required
def payments():
    customer = current_customer()
    receipts = [p.receipt for loan in customer.loans for i in loan.installments
                for p in i.payments if p.receipt]
    receipts.sort(key=lambda r: r.created_at, reverse=True)
    claims = (PaymentClaim.query.filter_by(customer_id=customer.id)
              .order_by(PaymentClaim.created_at.desc()).all())
    return render_template("portal_payments.html", customer=customer,
                           receipts=receipts, claims=claims,
                           claim_status=_claim_status,
                           total_paid=sum(r.amount for r in receipts))


@portal_bp.route("/receipt/<int:rid>")
@portal_login_required
def receipt(rid):
    customer = current_customer()
    rec = db.session.get(Receipt, rid)
    if rec is None or rec.payment.installment.loan.customer_id != customer.id:
        abort(404)
    return render_template("portal_receipt.html", customer=customer, receipt=rec)


@portal_bp.route("/statement.pdf")
@portal_login_required
def statement_pdf():
    customer = current_customer()
    return reports.pdf_response(
        f"statement_{customer.name.replace(' ', '_')}.pdf",
        f"Customer Statement — {customer.name}",
        reports.customer_statement_lines(customer.owner, customer))


@portal_bp.route("/profile/change", methods=["POST"])
@portal_login_required
def request_change():
    customer = current_customer()
    field = (request.form.get("field") or "").strip().lower()
    value = (request.form.get("value") or "").strip()
    allowed = {"phone": "mobile number", "email": "e-mail address",
               "name": "name"}
    if field not in allowed or not value or len(value) > 120:
        flash("Choose a detail and enter the new value.", "error")
        return redirect(url_for("portal.profile"))
    note = (f"Portal: {customer.name} asked to change {allowed[field]} "
            f"to {value} — verify and update.")
    db.session.add(Task(user_id=customer.user_id, customer_id=customer.id,
                        note=note, source="portal"))
    db.session.commit()
    security.record_event(
        "portal_change_request",
        f"customer {customer.id} requested a {allowed[field]} change",
        user=customer.owner)
    flash("Request sent. Your lender will verify the new detail before it "
          "is updated.", "success")
    return redirect(url_for("portal.profile"))
