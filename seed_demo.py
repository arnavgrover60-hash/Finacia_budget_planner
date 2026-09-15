"""
Demo data seeder
================
Creates a realistic book of business for the logged-in user so the
dashboard, AI scores and reports have something to show:

  * customers in every risk band (green / yellow / red)
  * EMI schedules spanning paid, due-today, due-tomorrow, upcoming and
    deeply overdue instalments
  * payments + receipts, reminder logs with reply/payment signals so the
    "best time to remind" learner has data

Re-running RESETS the current user's demo data.
"""

import random
from datetime import datetime, timedelta, date

from models import (db, Customer, Loan, Installment, Payment, Receipt,
                    ReminderLog, InboundMessage, ExtensionRequest, Task,
                    add_months, build_installments)

FIRST_NAMES = ["Arnav", "Rahul", "Priya", "Sneha", "Vikram", "Meera",
               "Karthik", "Ananya", "Rohan", "Divya", "Manoj", "Lakshmi"]
LAST_NAMES = ["Sharma", "Patel", "Reddy", "Iyer", "Gupta", "Naik",
              "Kulkarni", "Verma"]

# name -> (risk band, n_paid_on_time, n_paid_late, n_overdue, next_due_offset)
PROFILES = [
    ("green",  4, 0, 0, 5),    # model payer
    ("green",  3, 0, 0, 12),
    ("yellow", 2, 1, 0, 1),    # due tomorrow, was late once
    ("yellow", 1, 1, 1, 20),   # one overdue + history of lateness
    ("red",    0, 0, 3, -6),   # habitual defaulter, 3 overdue EMIs
    ("red",    1, 2, 2, 0),    # due TODAY and already overdue twice
    ("yellow", 2, 0, 1, 3),    # due in 3 days, one overdue
    ("green",  2, 1, 0, 7),    # usually good, one late
]


def seed_demo(user):
    """Wipe the user's data and rebuild a demo book. Returns counts."""
    # --- wipe ---------------------------------------------------------------
    for c in list(user.customers):
        db.session.delete(c)
    InboundMessage.query.filter_by(user_id=user.id).delete()
    ExtensionRequest.query.filter_by(user_id=user.id).delete()
    Task.query.filter_by(user_id=user.id).delete()
    db.session.flush()

    random.seed(42)
    n_cust = len(PROFILES)
    today = date.today()

    for idx, (band, n_ok, n_late, n_over, next_off) in enumerate(PROFILES):
        name = f"{FIRST_NAMES[idx % len(FIRST_NAMES)]} {LAST_NAMES[idx % len(LAST_NAMES)]}"
        phone = f"98{random.randint(10000000, 99999999)}"
        email = f"{name.split()[0].lower()}.{name.split()[1].lower()}@example.com"

        c = Customer(user_id=user.id, name=name, phone=phone, email=email,
                     tally_ledger=f"{name.replace(' ', '')} Traders",
                     imported_from_tally=(idx % 2 == 0),
                     notes=f"demo:{band}")
        db.session.add(c)
        db.session.flush()

        emi = random.choice([5000, 7500, 10000, 12500])
        tenure = 12
        start = add_months(today, -(n_ok + n_late + n_over + 1))
        loan = Loan(customer_id=c.id, principal=emi * tenure * 0.92,
                    interest_rate=12.0, tenure_months=tenure,
                    emi_amount=emi, start_date=start,
                    tally_synced=True)
        c.loans.append(loan)
        build_installments(loan)
        db.session.flush()          # give loans + instalments real ids
        insts = sorted(loan.installments, key=lambda i: i.seq)

        seq = 0
        # paid on time
        for _ in range(n_ok):
            inst = insts[seq]; seq += 1
            _record_payment(inst, inst.amount, inst.due_date, method="upi_qr")
        # paid late
        for _ in range(n_late):
            inst = insts[seq]; seq += 1
            late_days = random.choice([3, 5, 9])
            _record_payment(inst, inst.amount,
                            inst.due_date + timedelta(days=late_days))
        # overdue, unpaid
        for k in range(n_over):
            inst = insts[seq]; seq += 1
            # ensure due in the past
            inst.due_date = today - timedelta(days=(k + 1) * random.choice([4, 7, 11]))
            _seed_reminders(loan, inst, user, band)

        # the "next" instalment gets the profile offset (can be today/tomorrow)
        if seq < len(insts):
            inst = insts[seq]
            inst.due_date = today + timedelta(days=next_off)
            if next_off <= 10:
                _seed_reminders(loan, inst, user, band, replied=(band != "red"))

    db.session.add(Task(user_id=user.id,
                        note="Call the bank manager about the new loan file.",
                        source="manual"))
    db.session.commit()
    return {"customers": n_cust}


def _record_payment(inst, amount, on, method="cash"):
    inst.paid_amount = amount
    inst.status = "paid"
    inst.paid_on = on
    pay = Payment(installment_id=inst.id, amount=amount, method=method,
                  received_on=on,
                  created_at=datetime(on.year, on.month, on.day, 19, 5))
    db.session.add(pay)
    db.session.flush()                      # ensure inst/pay get real ids
    rcpt = Receipt(payment=pay, number=f"RCPT-{pay.id:06d}", amount=amount,
                   created_at=datetime(on.year, on.month, on.day, 19, 6))
    db.session.add(rcpt)


def _seed_reminders(loan, inst, user, band, replied=False):
    """A few reminder logs in the past; non-red customers sometimes replied."""
    base = inst.due_date - timedelta(days=7)
    for off, ch, hour in ((0, "sms", 10), (4, "whatsapp", 19), (7, "email", 11)):
        when = base + timedelta(days=off)
        if datetime(when.year, when.month, when.day) > datetime.now():
            continue
        db.session.add(ReminderLog(
            installment_id=inst.id, channel=ch, kind="upcoming",
            message=f"[SIMULATED {ch.upper()}] EMI reminder to {loan.customer.name}",
            status="simulated",
            created_at=datetime(when.year, when.month, when.day, hour),
            customer_replied=(replied and off == 4),
            payment_followed=(band == "green" and off == 4),
        ))
