"""
Reminder engine
===============
One function, run_daily(), that the APScheduler heartbeat calls every day
(and that /run-reminders can trigger manually):

  for every instalment that is 7/3/1 days out, due today, or overdue:
    - pick channels (SMS + WhatsApp on due-day, SMS otherwise, e-mail if known)
    - compose the message from templates (multi-language aware)
    - send via channels.py (live if credentials, else SIMULATED)
    - log to ReminderLog with lead days so AI can learn best hours

Also closes the loop: if a payment lands after a reminder, the log entry
is flagged, which trains best_reminder_hour.
"""

from datetime import date, datetime, timedelta

from models import db, Customer, Installment, ReminderLog, Setting
from channels import send_sms, send_whatsapp, send_email
from i18n import t

LEAD_DEFAULT = [7, 3, 1]


def lead_days_for(user):
    raw = (user.reminder_lead_days or "").strip() or "7,3,1"
    out = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out or LEAD_DEFAULT


def compose_message(user, customer, inst, kind, lang="en"):
    """Build the reminder text shown in the demo WhatsApp preview."""
    business = user.business_name or "ABC Finance"
    due = (f"{inst.due_date.day} {inst.due_date.strftime('%B %Y')}"
           if hasattr(inst.due_date, "strftime") else str(inst.due_date))
    amt = f"Rs.{inst.amount - inst.paid_amount:,.0f}"

    if kind == "overdue":
        days = (date.today() - inst.due_date).days
        body = (t(lang, "overdue").format(
            name=customer.name.split(" ")[0], amount=amt,
            due=due, days=days, business=business))
    elif kind == "due":
        body = (t(lang, "due").format(
            name=customer.name.split(" ")[0], amount=amt,
            due=due, business=business))
    else:
        body = (t(lang, "upcoming").format(
            name=customer.name.split(" ")[0], amount=amt,
            due=due, days=inst.days_until_due(), business=business))
    return body


def classify(inst, lead_days, on=None):
    """upcoming | due | overdue | None for a given date."""
    d = inst.days_until_due(on)
    if inst.status == "paid":
        return None
    if d < 0:
        return "overdue"
    if d == 0:
        return "due"
    if d in lead_days:
        return "upcoming"
    return None


def run_daily(on=None, dry_run=False, force=False, only_user=None):
    """
    Scan every user's instalments and send today's reminders.
    force=True bypasses the once-per-day heartbeat (manual button).
    only_user limits the run to a single tenant (manual / scheduler).
    Returns a summary dict for the UI.
    """
    on = on or date.today()
    summary = {"sent": 0, "skipped": 0, "failed": 0, "by_kind": {},
               "details": []}

    from models import User
    users = [only_user] if only_user is not None else User.query.all()
    for user in users:
        lead = lead_days_for(user)
        hour = user.default_send_hour or 19
        # Skip if the scheduler already ran today (manual runs always proceed)
        already = Setting.query.get(f"heartbeat:{user.id}:{on.isoformat()}")
        if already and not dry_run and not force:
            summary["skipped"] += 1
            continue

        for customer in user.customers:
            for loan in customer.loans:
                for inst in loan.installments:
                    kind = classify(inst, lead, on)
                    if not kind:
                        continue
                    # due-day => SMS + WhatsApp; other days => SMS; e-mail too
                    plan = [("sms", send_sms, customer.phone)]
                    if kind == "due":
                        plan.append(("whatsapp", send_whatsapp, customer.phone))
                    if customer.email:
                        plan.append(("email", send_email, customer.email))

                    sent_any = False
                    for ch_name, fn, target in plan:
                        if not target:
                            continue
                        body = compose_message(user, customer, inst, kind)
                        if dry_run:
                            status = "simulated"
                        else:
                            res = fn(target, body)
                            status = res.status
                        db.session.add(ReminderLog(
                            installment_id=inst.id,
                            channel=ch_name,
                            kind=kind,
                            message=body[:990],
                            status=status,
                            created_at=datetime(on.year, on.month, on.day, hour),
                        ))
                        if status == "failed":
                            summary["failed"] += 1
                        else:
                            summary["sent"] += 1
                            sent_any = True
                        summary["by_kind"][kind] = summary["by_kind"].get(kind, 0) + 1
                        summary["details"].append({
                            "customer": customer.name,
                            "emi": inst.seq,
                            "kind": kind,
                            "channel": ch_name,
                            "status": status,
                            "message": body,
                        })
                    if sent_any:
                        summary["details"][-1]["batch"] = True

        if not dry_run:
            # merge (not add): the key may already exist from an earlier run today
            db.session.merge(Setting(key=f"heartbeat:{user.id}:{on.isoformat()}",
                                     value=datetime.utcnow().isoformat()))
    if dry_run:
        db.session.rollback()      # discard the preview logs
    else:
        db.session.commit()
    return summary


def scheduled_tick(now=None):
    """
    Called hourly by APScheduler. Runs run_daily() for each user whose
    preferred send hour it is (and a 09:00 catch-up for anyone not yet
    run today), so each owner gets reminders at *their* chosen time.
    """
    from models import User
    now = now or datetime.now()
    for user in User.query.all():
        key = f"heartbeat:{user.id}:{now.date().isoformat()}"
        if Setting.query.get(key):
            continue
        preferred = user.default_send_hour or 19
        if now.hour == preferred or (now.hour == 9 and now.hour < preferred):
            run_daily(on=now.date(), only_user=user)


def mark_payment_followed(inst):
    """Close the loop: payment after reminder => train the AI signals."""
    window = datetime.utcnow() - timedelta(days=10)
    for r in inst.reminders:
        if r.created_at >= window:
            r.payment_followed = True
    db.session.commit()
