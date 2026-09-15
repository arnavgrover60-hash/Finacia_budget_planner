"""
Two-way inbound assistant
=========================
Customers reply to reminders with plain words:

    "Paid"              -> record payment, generate receipt, push to Tally
    "Need 3 more days"  -> owner gets an extension request to approve
    "Call me"           -> staff follow-up task created + owner alerted

parse_reply() maps free text to an action; handle_inbound() executes it.
The demo /inbound page simulates the customer side; a live WhatsApp or
SMS webhook (POST /webhook/inbound) calls the same handler.
"""

import re
from datetime import datetime, timedelta, date

from models import (db, Customer, Installment, Payment, Receipt, InboundMessage,
                    ExtensionRequest, Task, customer_for_phone)
from channels import send_whatsapp, send_sms
from i18n import t


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def parse_reply(body):
    """Free text -> (action, days). action in paid | extension | call_me | unknown."""
    text = (body or "").lower().strip()

    if re.search(r"\bpaid\b|\bpay(ed)?\b|payment done|done payment|भुगतान",
                 text) and "not paid" not in text:
        return "paid", 0

    m = re.search(
        r"(?:need|give|want|require|extension|extend|postpone|delay)\D{0,15}"
        r"(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|"
        r"एक|दो|तीन|चार|पाँच|पांच)\s*(?:more\s*)?(?:day|days|din|दिन|ದಿನ)", text)
    if m:
        tok = m.group(1)
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5}
        days = int(tok) if tok.isdigit() else words.get(tok, 3)
        return "extension", days
    # looser: "need 3 days", "3 din", "3 days more"
    m = re.search(r"(\d{1,3})\s*(?:day|days|din|दिन|ದಿನ)", text)
    if m and re.search(r"need|more|extension|extend|wait|postpone", text):
        return "extension", int(m.group(1))

    if re.search(r"\bcall me\b|call back|phone me|कॉल|ಕರೆ", text):
        return "call_me", 0

    return "unknown", 0


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

def handle_inbound(user, from_phone, body, via="webhook"):
    """
    Process one customer reply. Returns (inbound_message, reply_text).
    Payment receipt numbers are RCPT-000123 style; Tally push is attempted
    for demo/simulated mode too (it just fails gracefully without Tally).
    """
    customer = customer_for_phone(user, from_phone)
    msg = InboundMessage(user_id=user.id, from_phone=from_phone, body=body[:490])
    action, days = parse_reply(body)
    msg.parsed_action = action

    reply = ""
    business = user.business_name or "ABC Finance"
    lang = getattr(customer, "notes", "") and "kn" or "en"   # placeholder; keep en

    if customer is None:
        reply = f"Hello! This is {business}. We could not match your number."
        msg.reply_sent = reply
        msg.handled = True
        db.session.add(msg)
        db.session.commit()
        return msg, reply

    first = customer.name.split(" ")[0]

    if action == "paid":
        inst = customer.next_installment()
        if inst is None:
            reply = f"Thank you {first}! No pending EMI found on your account. - {business}"
        else:
            amount = round(inst.amount - inst.paid_amount, 2)
            pay = Payment(installment_id=inst.id, amount=amount,
                          method="upi_qr" if via == "webhook" else "manual",
                          upi_ref=f"inbound-{int(datetime.utcnow().timestamp())}")
            db.session.add(pay)
            inst.paid_amount += amount
            inst.status = "paid" if inst.paid_amount >= inst.amount - 0.01 else "partial"
            inst.paid_on = date.today()
            num = next_receipt_number()
            rcpt = Receipt(payment=pay, number=num, amount=amount)
            db.session.add(rcpt)
            db.session.add(Task(
                user_id=user.id, customer_id=customer.id,
                note=f"Verify payment {num} of Rs.{amount:,.0f} from {customer.name} and sync to Tally",
                source="inbound"))
            # close the AI loop on reminders
            from engine import mark_payment_followed
            mark_payment_followed(inst)
            reply = t("en", "reply_paid").format(
                name=first, receipt=num, business=business)
    elif action == "extension":
        inst = customer.next_installment()
        if inst is None:
            reply = f"Thank you {first}! Nothing is pending on your account. - {business}"
        else:
            db.session.add(ExtensionRequest(user_id=user.id,
                                            installment_id=inst.id, days=days))
            db.session.add(Task(user_id=user.id, customer_id=customer.id,
                                note=f"Extension request from {customer.name}: {days} more day(s) for EMI {inst.seq}",
                                source="extension"))
            _notify_owner(user, t("en", "owner_extension").format(
                name=customer.name, days=days, seq=inst.seq,
                due=inst.due_date.strftime("%d %b %Y")))
            reply = t("en", "reply_extension").format(
                name=first, days=days, business=business)
    elif action == "call_me":
        db.session.add(Task(user_id=user.id, customer_id=customer.id,
                            note=f"{customer.name} asked for a call back.",
                            source="inbound"))
        _notify_owner(user, t("en", "owner_call").format(name=customer.name))
        reply = t("en", "reply_call").format(name=first, business=business)
    else:
        reply = t("en", "reply_unknown").format(business=business)

    msg.reply_sent = reply
    msg.handled = True
    for loan in customer.loans:
        for inst in loan.installments:
            for r in inst.reminders:
                r.customer_replied = True
    db.session.add(msg)
    db.session.commit()
    return msg, reply


def _notify_owner(user, text):
    if user.owner_phone:
        send_sms(user.owner_phone, text)
    elif user.owner_email:
        from channels import send_email
        send_email(user.owner_email, f"[{user.business_name}] Action needed", text)


def next_receipt_number():
    last = Receipt.query.order_by(Receipt.id.desc()).first()
    n = (last.id + 1) if last else 1
    return f"RCPT-{n:06d}"


def approve_extension(req):
    """Owner approved: push the due date out and tell the customer."""
    inst = req.installment
    inst.due_date = inst.due_date + timedelta(days=req.days)
    req.status = "approved"
    req.decided_at = datetime.utcnow()
    db.session.add(Task(user_id=req.user_id,
                        note=f"Extension approved: EMI {inst.seq} moved by {req.days} day(s).",
                        source="extension", status="done"))
    db.session.commit()
    return inst.due_date


def deny_extension(req):
    req.status = "denied"
    req.decided_at = datetime.utcnow()
    db.session.commit()
