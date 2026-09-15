"""
AI module
=========
Small, explainable, dependency-free "AI" layer that makes the assistant
intelligent:

1. customer_risk_score   -> green / yellow / red badge
2. miss_probability      -> % chance the customer misses the NEXT EMI
3. best_reminder_hour    -> hour of day when this customer historically
                            responds (from ReminderLog reply/payment signals)
4. monthly_expected      -> expected collection for a month

All heuristics are deterministic and explainable — suitable for a final
year project demo and easy to swap for an ML model later.
"""

from datetime import date, datetime, timedelta
from collections import Counter

from models import db, Customer, Installment, ReminderLog, month_bounds


# ---------------------------------------------------------------------------
# 1. Risk score
# ---------------------------------------------------------------------------

def customer_risk_score(customer):
    """
    Returns (label, score, reasons) where label in {green, yellow, red}
    and score is 0 (best) .. 100 (worst).
    """
    today = date.today()
    reasons = []
    score = 0

    insts = [i for l in customer.loans for i in l.installments]
    paid = [i for i in insts if i.status == "paid"]
    overdue = [i for i in insts if i.status != "paid" and i.due_date < today]

    # payment history vs what has actually fallen due so far
    due_so_far = [i for i in insts if i.due_date <= today]
    if due_so_far:
        on_time = len([i for i in due_so_far if i.status == "paid"
                       and i.paid_on and i.paid_on <= i.due_date])
        ratio = on_time / len(due_so_far)
        if ratio < 0.5:
            score += 40
            reasons.append(f"only {on_time}/{len(due_so_far)} EMIs paid on time")
        elif ratio < 0.8:
            score += 20
            reasons.append(f"{on_time}/{len(due_so_far)} EMIs paid on time")
        else:
            reasons.append(f"{on_time}/{len(due_so_far)} EMIs paid on time")

    # late payments (paid but after due date)
    late = [i for i in paid if i.paid_on and i.paid_on > i.due_date]
    if late:
        score += min(30, 10 * len(late))
        reasons.append(f"{len(late)} late payment(s)")

    # currently overdue instalments
    if overdue:
        score += min(35, 15 + 5 * len(overdue))
        worst = max((today - i.due_date).days for i in overdue)
        reasons.append(f"{len(overdue)} overdue EMI(s), worst {worst}d late")

    # engagement with reminders (no replies => riskier)
    logs = [r for i in insts for r in i.reminders]
    if logs:
        replied = sum(1 for r in logs if r.customer_replied)
        if replied == 0 and len(logs) >= 3:
            score += 10
            reasons.append("never replied to reminders")

    # no phone => unreachable
    if not customer.phone:
        score += 10
        reasons.append("no phone number on file")

    score = min(100, score)
    label = "green" if score < 30 else ("yellow" if score < 60 else "red")
    if not reasons:
        reasons.append("pays on time")
    return label, score, reasons


def risk_table(user):
    """All customers with risk info, sorted worst-first for the dashboard."""
    rows = []
    for c in user.customers:
        label, score, reasons = customer_risk_score(c)
        rows.append({"customer": c, "label": label, "score": score,
                     "reasons": reasons})
    rows.sort(key=lambda r: -r["score"])
    return rows


# ---------------------------------------------------------------------------
# 2. Miss probability for the NEXT EMI
# ---------------------------------------------------------------------------

def miss_probability(customer):
    """
    Probability (0-100) the customer misses their next EMI.
    Blend of: historical miss ratio, current overdue state, risk score.
    """
    label, score, _ = customer_risk_score(customer)
    insts = [i for l in customer.loans for i in l.installments]
    paid = [i for i in insts if i.status == "paid"]
    late_paid = [i for i in paid if i.paid_on and i.paid_on > i.due_date]
    overdue = [i for i in insts
               if i.status != "paid" and i.due_date < date.today()]

    hist = 0.0
    if insts:
        hist = (0.5 * len(late_paid) + 1.0 * len(overdue)) / max(1, len(insts))
        hist = min(1.0, hist * 2)

    next_inst = customer.next_installment()
    due_soon = 0
    if next_inst:
        d = next_inst.days_until_due()
        if d <= 3:
            due_soon = 0.15

    p = 0.55 * (score / 100.0) + 0.30 * hist + due_soon
    return int(round(min(0.97, max(0.02, p)) * 100))


# ---------------------------------------------------------------------------
# 3. Best reminder hour (closed-loop learning)
# ---------------------------------------------------------------------------

def best_reminder_hour(customer, default_hour=19):
    """
    Hour-of-day when this customer historically responded (replied or paid
    within the follow-up window). Needs >= 2 signals; else the owner default.
    """
    hours = []
    for loan in customer.loans:
        for inst in loan.installments:
            for r in inst.reminders:
                if r.customer_replied or r.payment_followed:
                    hours.append(r.created_at.hour)
    if len(hours) >= 2:
        # modal hour, ties broken by most recent
        common = Counter(hours).most_common()
        top = common[0][1]
        best = [h for h, n in common if n == top]
        return max(best)
    return default_hour


# ---------------------------------------------------------------------------
# 4. Expected vs collected for a month
# ---------------------------------------------------------------------------

def monthly_expected(user, month=None, year=None):
    start, nxt = month_bounds(month, year)
    total = 0.0
    for c in user.customers:
        for l in c.loans:
            for i in l.installments:
                if start <= i.due_date < nxt:
                    total += i.amount
    return round(total, 2)


def monthly_collected(user, month=None, year=None):
    start, nxt = month_bounds(month, year)
    total = 0.0
    for c in user.customers:
        for l in c.loans:
            for i in l.installments:
                for p in i.payments:
                    if start <= p.received_on < nxt:
                        total += p.amount
    return round(total, 2)


def dashboard_stats(user):
    """Everything the dashboard header needs."""
    today = date.today()
    tomorrow = today + timedelta(days=1)
    start, nxt = month_bounds()

    due_today, due_tomorrow, overdue, paid_this_month = [], [], [], []
    total_pending = 0.0

    for c in user.customers:
        for l in c.loans:
            for i in l.installments:
                if i.status == "paid":
                    if i.paid_on and start <= i.paid_on < nxt:
                        paid_this_month.append((c, i))
                    continue
                total_pending += i.amount - i.paid_amount
                if i.due_date == today:
                    due_today.append((c, i))
                elif i.due_date == tomorrow:
                    due_tomorrow.append((c, i))
                elif i.due_date < today:
                    overdue.append((c, i))

    return {
        "due_today": due_today,
        "due_tomorrow": due_tomorrow,
        "overdue": overdue,
        "paid_this_month": paid_this_month,
        "pending_amount": round(total_pending, 2),
        "expected": monthly_expected(user),
        "collected": monthly_collected(user),
        "customers": len(user.customers),
        "active_loans": sum(1 for c in user.customers for l in c.loans
                            if l.outstanding > 0),
    }
