"""
Natural-language search for the owner.

Examples
--------
    Show customers with pending EMI above 10000
    Who has missed more than 3 payments?
    List overdue customers
    Customers at high risk
    Due today / due tomorrow
    Expected collection this month

Parses to a structured filter dict:
    {"min_pending": 10000} | {"min_missed": 3} | {"status": "overdue"}
    {"risk": "red"} | {"due_on": date} | {"expected": True}
Returns (filters, human_summary) so the UI can show *how* it understood.
"""

import re
from datetime import date, timedelta

NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
             "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _number(text, pattern):
    m = re.search(pattern, text, re.I)
    if not m:
        return None
    tok = m.group(1).strip().replace(",", "")
    if tok.isdigit():
        return int(tok)
    return NUM_WORDS.get(tok.lower())


def parse_query(q):
    """Return (filters, explanation) for a natural-language question."""
    text = (q or "").lower().strip()
    f, expl = {}, []

    # --- amount thresholds -------------------------------------------------
    m = re.search(r"(?:pending|emi|balance)[^\d]{0,30}(?:above|over|more than|greater than|>)\s*(?:rs\.?|₹|inr)?\s*([\d,]+)", text)
    if m:
        f["min_pending"] = int(m.group(1).replace(",", ""))
        expl.append(f"pending amount > ₹{f['min_pending']:,}")

    m = re.search(r"(?:pending|emi|balance)[^\d]{0,30}(?:below|under|less than|<)\s*(?:rs\.?|₹|inr)?\s*([\d,]+)", text)
    if m:
        f["max_pending"] = int(m.group(1).replace(",", ""))
        expl.append(f"pending amount < ₹{f['max_pending']:,}")

    # --- missed payments ---------------------------------------------------
    m = re.search(r"(?:missed|miss|late|defaulted)[^\d]{0,20}(?:more than|over|above|>)?\s*(\d+|one|two|three|four|five|six|seven|eight|nine|ten)?", text)
    if m and ("miss" in text or "late" in text or "default" in text):
        n = m.group(1)
        n = int(n) if n and n.isdigit() else (NUM_WORDS.get(n or "", 1) if n else 1)
        f["min_missed"] = n
        expl.append(f"missed/late payments > {n}")

    # --- status ------------------------------------------------------------
    if re.search(r"\boverdue\b|behind schedule", text):
        f["status"] = "overdue"
        expl.append("status = overdue")
    elif re.search(r"\bpaid\b|cleared", text) and "unpaid" not in text:
        f["status"] = "paid"
        expl.append("status = paid")

    # --- due dates ---------------------------------------------------------
    today = date.today()
    if re.search(r"due (?:today|now)", text):
        f["due_on"] = today
        expl.append("due today")
    elif re.search(r"due tomorrow", text):
        f["due_on"] = today + timedelta(days=1)
        expl.append("due tomorrow")
    elif re.search(r"due this week|due in .*week", text):
        f["due_within"] = 7
        expl.append("due within 7 days")

    # --- risk --------------------------------------------------------------
    if re.search(r"\bhigh risk|red\b|risky|defaulters?\b", text):
        f["risk"] = "red"
        expl.append("risk = red (high)")
    elif re.search(r"\byellow\b|medium risk", text):
        f["risk"] = "yellow"
        expl.append("risk = yellow")
    elif re.search(r"\bgreen\b|good payers?\b|low risk", text):
        f["risk"] = "green"
        expl.append("risk = green")

    # --- meta answers ------------------------------------------------------
    if re.search(r"expected collection|collect this month|this month.?s collection", text):
        f["expected"] = True
        expl.append("expected collection this month")
    if re.search(r"miss probability|likely to miss|may miss|might miss", text):
        f["miss_risk_list"] = True
        expl.append("customers ranked by miss probability")

    if not f:
        expl.append("showing all customers (no filter recognised)")
    return f, "; ".join(expl)


def apply_filters(user, filters, risk_fn):
    """Run parsed filters against the tenant's customers.

    risk_fn(customer) -> (label, score, reasons); passed in to avoid a
    circular import with ai.py.
    """
    from datetime import date as _date

    if filters.get("expected"):
        return None          # caller answers this with a number, not a table

    rows = []
    for c in user.customers:
        insts = [i for l in c.loans for i in l.installments]
        pending = sum(i.amount - i.paid_amount for i in insts if i.status != "paid")
        missed = sum(1 for i in insts
                     if i.status != "paid" and i.due_date < _date.today())
        paid_count = sum(1 for i in insts if i.status == "paid")
        label, score, reasons = risk_fn(c)

        if "min_pending" in filters and pending < filters["min_pending"]:
            continue
        if "max_pending" in filters and pending > filters["max_pending"]:
            continue
        if "min_missed" in filters and missed <= filters["min_missed"]:
            continue
        if "risk" in filters and label != filters["risk"]:
            continue
        if "status" in filters:
            if filters["status"] == "overdue" and missed == 0:
                continue
            if filters["status"] == "paid" and any(i.status != "paid" for i in insts):
                continue
        if "due_on" in filters:
            if not any(i.due_date == filters["due_on"] for i in insts
                       if i.status != "paid"):
                continue
        if "due_within" in filters:
            horizon = _date.today() + timedelta(days=filters["due_within"])
            if not any(i.status != "paid" and _date.today() <= i.due_date <= horizon
                       for i in insts):
                continue

        rows.append({"customer": c, "pending": pending, "missed": missed,
                     "paid": paid_count, "risk": label, "score": score})

    if filters.get("miss_risk_list"):
        from ai import miss_probability
        rows.sort(key=lambda r: -miss_probability(r["customer"]))
    else:
        rows.sort(key=lambda r: -r["pending"])
    return rows
