"""
Smart EMI Reminder & Auto Notification System for TallyPrime
============================================================
Database models — multi-tenant: every business (User) owns its own
customers, loans, instalments, reminder logs, tasks and approvals.
"""

from datetime import datetime, date, timedelta

from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin

db = SQLAlchemy()


# ---------------------------------------------------------------------------
# Auth / tenant
# ---------------------------------------------------------------------------

class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password = db.Column(db.String(300), nullable=False)

    business_name = db.Column(db.String(150), default="ABC Finance")
    owner_phone = db.Column(db.String(20), default="")       # inbound sim / owner alerts
    owner_email = db.Column(db.String(150), default="")      # owner alert e-mails
    upi_id = db.Column(db.String(100), default="")           # QR / UPI collect
    reminder_lead_days = db.Column(db.String(30), default="7,3,1")
    default_send_hour = db.Column(db.Integer, default=19)    # 7 PM
    demo_mode = db.Column(db.Boolean, default=True)          # simulate channels

    # ---- appearance ----------------------------------------------------
    theme = db.Column(db.String(10), default="system")       # light | dark | system
    ui_language = db.Column(db.String(8), default="en")      # interface language
    brand_color = db.Column(db.String(9), default="")        # '#2563eb' or ''
    logo_filename = db.Column(db.String(120), default="")    # uploaded PNG

    # ---- security ------------------------------------------------------
    totp_secret = db.Column(db.String(64), default="")
    totp_enabled = db.Column(db.Boolean, default=False)
    totp_backup_codes = db.Column(db.Text, default="")       # JSON list of hashes
    totp_enabled_at = db.Column(db.DateTime, nullable=True)
    password_changed_at = db.Column(db.DateTime, nullable=True)
    last_login_at = db.Column(db.DateTime, nullable=True)
    last_login_ip = db.Column(db.String(45), default="")
    session_version = db.Column(db.Integer, default=1)       # bump = kill sessions

    customers = db.relationship("Customer", backref="owner", lazy=True,
                                cascade="all, delete-orphan")

    @property
    def theme_pref(self):
        return self.theme if self.theme in ("light", "dark", "system") else "system"


# ---------------------------------------------------------------------------
# Customers & loans
# ---------------------------------------------------------------------------

class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(20), default="")
    email = db.Column(db.String(150), default="")
    tally_ledger = db.Column(db.String(150), default="")     # ledger name in TallyPrime
    imported_from_tally = db.Column(db.Boolean, default=False)
    notes = db.Column(db.String(500), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # ---- customer portal ------------------------------------------------
    portal_enabled = db.Column(db.Boolean, default=True)
    portal_last_login = db.Column(db.DateTime, nullable=True)
    portal_otp_hash = db.Column(db.String(128), default="")
    portal_otp_expires = db.Column(db.DateTime, nullable=True)
    portal_otp_attempts = db.Column(db.Integer, default=0)

    loans = db.relationship("Loan", backref="customer", lazy=True,
                            cascade="all, delete-orphan")

    @property
    def portal_ready(self):
        """Portal login needs an enabled account and an e-mail on file."""
        return bool(self.portal_enabled and self.email)

    # ---- derived helpers -------------------------------------------------
    @property
    def pending_amount(self):
        return sum(i.amount - i.paid_amount for l in self.loans
                   for i in l.installments if i.status != "paid")

    @property
    def overdue_amount(self):
        today = date.today()
        return sum(i.amount - i.paid_amount for l in self.loans
                   for i in l.installments
                   if i.status != "paid" and i.due_date < today)

    def next_installment(self):
        pend = [i for l in self.loans for i in l.installments if i.status != "paid"]
        return min(pend, key=lambda i: i.due_date) if pend else None

    def __repr__(self):
        return f"<Customer {self.name}>"


class Loan(db.Model):
    __tablename__ = "loans"

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False)

    principal = db.Column(db.Float, nullable=False)          # loan amount
    interest_rate = db.Column(db.Float, default=0.0)         # % p.a. (flat on reducing kept simple)
    tenure_months = db.Column(db.Integer, nullable=False)
    emi_amount = db.Column(db.Float, nullable=False)
    start_date = db.Column(db.Date, nullable=False, default=date.today)
    tally_synced = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    installments = db.relationship("Installment", backref="loan", lazy=True,
                                   cascade="all, delete-orphan")

    @property
    def outstanding(self):
        return sum(i.amount - i.paid_amount for i in self.installments
                   if i.status != "paid")


class Installment(db.Model):
    """One EMI row. status: pending | partial | paid"""
    __tablename__ = "installments"

    id = db.Column(db.Integer, primary_key=True)
    loan_id = db.Column(db.Integer, db.ForeignKey("loans.id"), nullable=False)

    seq = db.Column(db.Integer, nullable=False)              # EMI number
    due_date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)
    paid_amount = db.Column(db.Float, default=0.0)
    status = db.Column(db.String(10), default="pending")     # pending | partial | paid
    paid_on = db.Column(db.Date, nullable=True)

    reminders = db.relationship("ReminderLog", backref="installment", lazy=True,
                                cascade="all, delete-orphan")
    payments = db.relationship("Payment", backref="installment", lazy=True,
                               cascade="all, delete-orphan")

    # ---- reminders -------------------------------------------------------
    def is_overdue(self, on=None):
        on = on or date.today()
        return self.status != "paid" and self.due_date < on

    def days_until_due(self, on=None):
        return (self.due_date - (on or date.today())).days

    def needs_reminder(self, lead_days, on=None):
        """True when the reminder engine should act on `on` (default today)."""
        d = self.days_until_due(on)
        return self.status != "paid" and (d < 0 or d == 0 or d in lead_days)

    def reminder_sent_today(self, kinds, on=None):
        on = on or date.today()
        return any(r.created_at.date() == on and r.kind in kinds
                   for r in self.reminders)


class Payment(db.Model):
    """A received amount against an instalment (cash / UPI-QR / simulated)."""
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    installment_id = db.Column(db.Integer, db.ForeignKey("installments.id"),
                               nullable=False)

    amount = db.Column(db.Float, nullable=False)
    method = db.Column(db.String(20), default="manual")       # manual | upi_qr | simulated
    upi_ref = db.Column(db.String(100), default="")
    received_on = db.Column(db.Date, default=date.today)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    receipt = db.relationship("Receipt", backref="payment", uselist=False,
                              cascade="all, delete-orphan")


class Receipt(db.Model):
    __tablename__ = "receipts"

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=False)
    number = db.Column(db.String(40), unique=True, nullable=False)   # RCPT-000123
    amount = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    tally_pushed = db.Column(db.Boolean, default=False)
    tally_response = db.Column(db.String(300), default="")


# ---------------------------------------------------------------------------
# Reminder log (also powers the AI "best time to remind")
# ---------------------------------------------------------------------------

class PaymentClaim(db.Model):
    """A customer says an EMI is paid from the portal; the lender verifies it."""
    __tablename__ = "payment_claims"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"),
                            nullable=False)
    installment_id = db.Column(db.Integer,
                               db.ForeignKey("installments.id"), nullable=False)

    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(10), default="pending")   # pending | verified
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    installment = db.relationship("Installment", backref="claims")
    customer = db.relationship("Customer", backref="claims")


class ReminderLog(db.Model):
    __tablename__ = "reminder_logs"

    id = db.Column(db.Integer, primary_key=True)
    installment_id = db.Column(db.Integer, db.ForeignKey("installments.id"),
                               nullable=False)

    channel = db.Column(db.String(20), nullable=False)        # sms | whatsapp | email
    kind = db.Column(db.String(20), nullable=False)           # upcoming | due | overdue
    message = db.Column(db.String(1000), default="")
    status = db.Column(db.String(20), default="sent")         # sent | simulated | failed
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # closed-loop learning signals
    customer_replied = db.Column(db.Boolean, default=False)
    payment_followed = db.Column(db.Boolean, default=False)   # payment within window


# ---------------------------------------------------------------------------
# Two-way inbound assistant
# ---------------------------------------------------------------------------

class InboundMessage(db.Model):
    __tablename__ = "inbound_messages"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    from_phone = db.Column(db.String(20), nullable=False)
    body = db.Column(db.String(500), nullable=False)
    parsed_action = db.Column(db.String(30), default="unknown")  # paid | extension | call_me | unknown
    reply_sent = db.Column(db.String(500), default="")
    handled = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ExtensionRequest(db.Model):
    __tablename__ = "extension_requests"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    installment_id = db.Column(db.Integer, db.ForeignKey("installments.id"),
                               nullable=False)

    days = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(10), default="pending")      # pending | approved | denied
    requested_at = db.Column(db.DateTime, default=datetime.utcnow)
    decided_at = db.Column(db.DateTime, nullable=True)

    installment = db.relationship("Installment", backref="extension_requests")


class Task(db.Model):
    """Staff follow-up, e.g. created when a customer replies “Call me”."""
    __tablename__ = "tasks"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"),
                            nullable=True)

    note = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(10), default="open")          # open | done
    source = db.Column(db.String(30), default="manual")        # manual | inbound | extension
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    customer = db.relationship("Customer", backref="tasks")


# ---------------------------------------------------------------------------
# Settings (key/value)
# ---------------------------------------------------------------------------

class Setting(db.Model):
    __tablename__ = "settings"

    key = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.String(500), default="")


# ---------------------------------------------------------------------------
# Security centre: audit trail + login throttling
# ---------------------------------------------------------------------------

class SecurityEvent(db.Model):
    """Append-only security audit trail (logins, 2FA, password changes…)."""
    __tablename__ = "security_events"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    email = db.Column(db.String(150), default="")
    event = db.Column(db.String(60), nullable=False)          # login_ok, login_failed…
    detail = db.Column(db.String(300), default="")
    ip = db.Column(db.String(45), default="")
    user_agent = db.Column(db.String(200), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class LoginAttempt(db.Model):
    """One row per credential / OTP attempt, used for lockout windows."""
    __tablename__ = "login_attempts"

    id = db.Column(db.Integer, primary_key=True)
    identifier = db.Column(db.String(190), default="", index=True)   # email / phone
    ip = db.Column(db.String(45), default="")
    success = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def month_bounds(month=None, year=None):
    """First day and first day of next month for the given (default: current) month."""
    today = date.today()
    month = month or today.month
    year = year or today.year
    start = date(year, month, 1)
    nxt = date(year + (month == 12), (month % 12) + 1, 1)
    return start, nxt


def add_months(d, months):
    """d + months, clamped to end-of-month (e.g. 31 Jan + 1 m = 28/29 Feb)."""
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    # clamp day
    import calendar
    last = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, last))


def build_installments(loan):
    """Create the EMI schedule rows for a loan (idempotent — skips if any exist)."""
    if loan.installments:
        return
    for seq in range(1, loan.tenure_months + 1):
        loan.installments.append(Installment(
            seq=seq,
            due_date=add_months(loan.start_date, seq),
            amount=round(loan.emi_amount, 2),
        ))


def customer_for_phone(user, phone):
    """Find a customer by phone (digits-only compare, tolerates +91 prefixes)."""
    digits = "".join(c for c in (phone or "") if c.isdigit())
    if len(digits) > 10:
        digits = digits[-10:]
    for c in user.customers:
        cd = "".join(x for x in (c.phone or "") if x.isdigit())[-10:]
        if digits and cd == digits:
            return c
    return None
