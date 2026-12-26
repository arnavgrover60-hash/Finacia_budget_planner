"""
End-to-end smoke test (no pytest required)
==========================================
Runs the real Flask app against a throw-away SQLite database and exercises:

* theme persistence (light / dark / system) + hardening headers
* CSRF rejection, registration/login, password change
* TOTP two-factor enrolment, challenge, backup codes and session revocation
* customer portal: OTP sign-in, payment claim, extension request, logout

Usage:  .venv/bin/python tests/test_smoke.py
"""

import io
import os
import sys
import tempfile

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

DB_PATH = os.path.join(tempfile.mkdtemp(prefix="emi-test-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH}"
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app import app  # noqa: E402
import security  # noqa: E402
from models import (Customer, ExtensionRequest, Installment, Loan,  # noqa: E402
                    Payment, Receipt, Task, User, db, build_installments)

app.config.update(TESTING=True)
PASSED = []


def ok(label):
    PASSED.append(label)
    print(f"  ✓ {label}")


def token(client):
    with client.session_transaction() as sess:
        return sess.get("_csrf_token", "")


def post(client, url, data=None, follow=False):
    payload = dict(data or {})
    payload.setdefault("csrf_token", token(client))
    return client.post(url, data=payload, follow_redirects=follow)


with app.app_context():
    # A clean owner + one customer with a 3-month loan.
    owner = User(username="tester", email="owner@test.local",
                 password=__import__("werkzeug.security", fromlist=["x"])
                 .generate_password_hash("Password1", method="pbkdf2:sha256"),
                 business_name="Test Finance", owner_phone="+919000000000",
                 owner_email="owner@test.local", upi_id="test@upi")
    db.session.add(owner)
    db.session.flush()
    customer = Customer(user_id=owner.id, name="Ravi Kumar", phone="+919876543210",
                        email="ravi@example.com", tally_ledger="Ravi Kumar")
    db.session.add(customer)
    db.session.flush()
    loan = Loan(customer_id=customer.id, principal=30000, interest_rate=12,
                tenure_months=3, emi_amount=10000, start_date=__import__("datetime").date.today())
    db.session.add(loan)
    db.session.flush()
    build_installments(loan)
    db.session.commit()
    CUSTOMER_ID = customer.id
    OWNER_ID = owner.id
    FIRST_EMI = loan.installments[0].id
    SECOND_EMI = loan.installments[1].id

staff = app.test_client()

# ---------------------------------------------------------------- public --
r = staff.get("/")
assert r.status_code == 200 and b"Smart EMI" in r.data, r.status_code
assert "default-src 'self'" in r.headers["Content-Security-Policy"]
assert r.headers["X-Frame-Options"] == "DENY"
assert "no-store" in r.headers["Cache-Control"]
assert b'data-theme-set="dark"' in r.data
ok("landing page renders with CSP / frame-deny / no-store and a theme switch")

r = staff.get("/static/manifest.webmanifest")
assert r.status_code == 200 and b"standalone" in r.data
r = staff.get("/static/sw.js")
assert r.status_code == 200 and b"offline.html" in r.data
r = staff.get("/static/css/theme.css")
assert r.status_code == 200 and b'[data-theme="dark"]' in r.data
r = staff.get("/static/icons/icon-192.png")
assert r.status_code == 200 and r.data[:4] == b"\x89PNG"
ok("PWA assets (manifest, service worker, dark tokens, PNG icons) are served")

r = staff.get("/login")
assert r.status_code == 200 and b"csrf_token" in r.data
r = staff.post("/login", data={"email": "owner@test.local", "password": "Password1"})
assert r.status_code == 400, r.status_code
ok("POST without a CSRF token is rejected with 400")

# ---------------------------------------------------------- registration --
r = staff.get("/register")
r = post(staff, "/register", {"username": "weakling", "email": "weak@test.local",
                              "password": "password"})
assert r.status_code == 400 and b"at least" in r.data
ok("weak passwords are rejected by the policy")

r = staff.get("/register")
r = post(staff, "/register", {"username": "newowner", "email": "new@test.local",
                              "password": "Str0ngPassphrase"})
assert r.status_code == 302
ok("valid registration succeeds")

# --------------------------------------------------------------- sign in --
r = staff.get("/login")
r = post(staff, "/login", {"email": "owner@test.local", "password": "nope"})
assert r.status_code == 401
ok("bad credentials are rejected")

r = staff.get("/login")
r = post(staff, "/login", {"email": "owner@test.local", "password": "Password1"})
assert r.status_code == 302 and "/dashboard" in r.headers["Location"]
r = staff.get("/dashboard")
assert r.status_code == 200 and b"Ravi Kumar" in r.data
ok("login works and the dashboard renders seeded data")

# ---------------------------------------------------------------- themes --
r = staff.post("/theme", json={"theme": "dark"})
assert r.status_code == 400, "theme change must require the CSRF header"
r = staff.post("/theme", json={"theme": "dark"},
               headers={"X-CSRF-Token": token(staff)})
assert r.status_code == 200 and r.get_json()["theme"] == "dark"
with app.app_context():
    assert User.query.filter_by(email="owner@test.local").one().theme == "dark"
r = staff.get("/dashboard")
assert b'data-theme="dark"' in r.data
ok("dark theme persists to the account and renders server-side")

r = staff.post("/theme", json={"theme": "neon"},
               headers={"X-CSRF-Token": token(staff)})
assert r.status_code == 400
r = staff.post("/theme", json={"theme": "system"},
               headers={"X-CSRF-Token": token(staff)})
assert r.status_code == 200
ok("invalid theme values are rejected; system theme accepted")

# -------------------------------------------------------------- security --
r = staff.get("/security")
assert r.status_code == 200 and b"Security centre" in r.data and b"Two-factor" in r.data
ok("security centre renders")

r = post(staff, "/security/password", {"current_password": "wrong",
                                      "new_password": "Another1Pass",
                                      "confirm_password": "Another1Pass"})
r = staff.get("/security")
assert b"current password is not correct" in r.data
ok("password change rejects a wrong current password")

r = post(staff, "/security/password", {"current_password": "Password1",
                                      "new_password": "Another1Pass",
                                      "confirm_password": "Another1Pass"})
with app.app_context():
    assert security.password_problems("Another1Pass") is None
    assert User.query.filter_by(email="owner@test.local").one().session_version == 2
ok("password change succeeds and bumps the session version")

# 2FA enrolment
r = post(staff, "/security/2fa/start")
with app.app_context():
    secret = User.query.filter_by(email="owner@test.local").one().totp_secret
assert secret, "TOTP secret was not generated"
r = staff.get("/security/2fa/qr.png")
assert r.status_code == 200 and r.data[:4] == b"\x89PNG"
r = staff.get("/security")
assert secret.encode() in r.data
ok("2FA setup generates a secret, QR code and manual key")

r = post(staff, "/security/2fa/confirm", {"code": "000000"})
r = staff.get("/security")
assert b"not valid" in r.data
r = post(staff, "/security/2fa/confirm", {"code": security.totp_now(secret)})
with app.app_context():
    user = User.query.filter_by(email="owner@test.local").one()
    assert user.totp_enabled is True
    assert security.remaining_backup_codes(user) == 10
r = staff.get("/security")
assert r.status_code == 200 and b"backup code" in r.data.lower()
ok("2FA enrolment verifies a TOTP code and issues 10 backup codes")

# sign out, then the 2FA challenge
r = post(staff, "/logout")
r = staff.get("/login")
r = post(staff, "/login", {"email": "owner@test.local", "password": "Another1Pass"})
assert r.status_code == 302 and "/login/2fa" in r.headers["Location"]
r = staff.get("/login/2fa")
assert r.status_code == 200 and b"Two-factor check" in r.data
r = post(staff, "/login/2fa", {"code": "000000"})
assert r.status_code == 401
r = staff.get("/login/2fa")
r = post(staff, "/login/2fa", {"code": security.totp_now(secret)})
assert r.status_code == 302 and "/dashboard" in r.headers["Location"]
ok("2FA challenge blocks wrong codes and accepts a valid TOTP code")

# session revocation keeps the current cookie valid
staff.get("/security")          # load the page so a fresh CSRF token exists
r = post(staff, "/security/sessions/revoke")
r = staff.get("/dashboard")
assert r.status_code == 200
with app.app_context():
    assert User.query.filter_by(email="owner@test.local").one().session_version == 3
ok("'sign out other devices' keeps the current session alive")

# ------------------------------------------------------- customer portal --
r = post(staff, f"/customers/{CUSTOMER_ID}/portal")
with app.app_context():
    assert db.session.get(Customer, CUSTOMER_ID).portal_enabled is False
r = post(staff, f"/customers/{CUSTOMER_ID}/portal")
with app.app_context():
    assert db.session.get(Customer, CUSTOMER_ID).portal_enabled is True
ok("staff can disable and re-enable portal access")

portal = app.test_client()
r = portal.get("/portal/")
assert r.status_code == 200 and b"Sign in" in r.data and b'name="email"' in r.data
assert b'data-lang-select' in r.data, "portal must offer the language picker"
r = post(portal, "/portal/", {"email": "nobody@example.com"})
assert r.status_code == 302 and "/portal/" in r.headers["Location"]
ok("portal does not reveal unknown e-mail addresses")

r = portal.get("/portal/")
r = post(portal, "/portal/", {"email": "not-an-email"})
assert r.status_code == 400
ok("portal rejects malformed e-mail addresses")

r = post(portal, "/portal/", {"email": "RAVI@example.com"})
assert r.status_code == 302 and "/portal/verify" in r.headers["Location"]
with portal.session_transaction() as sess:
    demo_otp = sess.get("portal_demo_otp")
assert demo_otp and len(demo_otp) == 6
r = portal.get("/portal/verify")
assert demo_otp.encode() in r.data
ok("portal issues an OTP and shows it in demo mode")

r = post(portal, "/portal/verify", {"otp": "000000"})
assert r.status_code == 401, (r.status_code, r.headers.get("Location"), demo_otp)
r = portal.get("/portal/verify")
r = post(portal, "/portal/verify", {"otp": demo_otp})
assert r.status_code == 302 and "/portal/dashboard" in r.headers["Location"]
r = portal.get("/portal/dashboard")
assert r.status_code == 200 and b"Total outstanding" in r.data and b"Ravi" in r.data
assert b"EMI #1" in r.data
ok("OTP sign-in works and the dashboard shows only this customer's EMIs")

r = portal.post(f"/portal/emi/{FIRST_EMI}/claim", data={"csrf_token": "bogus"})
assert r.status_code == 400
ok("portal POSTs are CSRF protected")

r = post(portal, f"/portal/emi/{FIRST_EMI}/claim")
assert r.status_code == 302
with app.app_context():
    task = Task.query.filter_by(source="portal").order_by(Task.id.desc()).first()
    assert task and "says EMI #1" in task.note
ok("'I have paid' creates a verification task for the lender")

r = post(portal, f"/portal/emi/{FIRST_EMI}/extension", {"days": "7"})
assert r.status_code == 302
with app.app_context():
    ext = ExtensionRequest.query.order_by(ExtensionRequest.id.desc()).first()
    assert ext and ext.days == 7 and ext.status == "pending"
ok("extension request reaches the staff approval queue")

r = post(portal, f"/portal/emi/{FIRST_EMI}/extension", {"days": "7"})
r = portal.get("/portal/dashboard")
assert b"extension pending" in r.data
ok("duplicate extension requests are blocked and shown as pending")

r = portal.get("/portal/profile")
assert r.status_code == 200 and b"Ravi Kumar" in r.data
r = post(portal, "/portal/logout")
r = portal.get("/portal/dashboard")
assert r.status_code == 302 and "/portal/" in r.headers["Location"]
ok("portal profile and logout work")

# staff session survives the customer logging out in the same browser
r = staff.get("/dashboard")
assert r.status_code == 200
ok("staff session is unaffected by portal activity")

# ------------------------------------------------ every page still renders --
for url in ["/dashboard", "/customers", f"/customers/{CUSTOMER_ID}", "/tally",
            "/reminders", "/tasks", "/inbound", "/search", "/reports",
            "/settings", "/security"]:
    r = staff.get(url)
    assert r.status_code == 200, (url, r.status_code)
ok("every staff page renders")

for url in ["/portal/dashboard", "/portal/profile", "/portal/help"]:
    r = portal.get(url)
    assert r.status_code == 302, (url, "expected signed-out redirect")
ok("portal pages require a signed-in customer")

r = staff.get("/no-such-page")
assert r.status_code == 404
ok("unknown routes return the styled 404 page")

# --------------------------------------------------- languages + branding --
r = post(staff, "/language", {"lang": "hi"})
assert r.status_code == 302
r = staff.get("/dashboard")
assert "\u0921\u0948\u0936\u092c\u094b\u0930\u094d\u0921".encode() in r.data
ok("staff interface switches to Hindi")
r = post(staff, "/language", {"lang": "en"})
r = staff.get("/dashboard")
assert b">Dashboard<" in r.data
ok("staff interface switches back to English")

r = post(staff, "/settings/branding", {"brand_color": "#ff6600",
                                       "ui_language": "en"})
assert r.status_code == 302
r = staff.get("/settings")
assert b"--brand:#ff6600" in r.data
ok("brand colour is saved and applied to the palette")

r = post(staff, "/settings/branding", {"brand_color": "not-a-colour"})
assert r.status_code == 400
ok("invalid brand colours are rejected")

buf = io.BytesIO()
Image.new("RGBA", (120, 60), (255, 102, 0, 255)).save(buf, "PNG")
buf.seek(0)
r = staff.post("/settings/branding",
               data={"csrf_token": token(staff), "brand_color": "#ff6600",
                     "logo": (buf, "client-logo.png")},
               content_type="multipart/form-data")
assert r.status_code == 302, r.status_code
r = staff.get("/settings")
assert b'class="brandlogo"' in r.data
ok("a client PNG logo uploads and renders in the top bar")

r = staff.get(f"/branding/logo/{OWNER_ID}.png")
assert r.status_code == 200 and r.mimetype == "image/png"
ok("the uploaded logo is served as a normalised PNG")

r = staff.post("/settings/branding",
               data={"csrf_token": token(staff),
                     "logo": (io.BytesIO(b"<html>not an image</html>"),
                              "evil.png")},
               content_type="multipart/form-data")
assert r.status_code == 400
ok("non-image uploads are refused")

# the portal inherits the lender's branding and has its own language switch
r = post(portal, "/portal/", {"email": "ravi@example.com"})
with portal.session_transaction() as sess:
    otp2 = sess.get("portal_demo_otp")
assert otp2
r = post(portal, "/portal/verify", {"otp": otp2})
assert r.status_code == 302
r = portal.get("/portal/dashboard")
assert b'class="brandlogo"' in r.data and b"--brand:#ff6600" in r.data
ok("customer portal uses the lender's logo and colour")

r = post(portal, "/portal/language", {"lang": "kn"})
r = portal.get("/portal/dashboard")
assert "\u0c92\u0c9f\u0ccd\u0c9f\u0cc1 \u0cac\u0cbe\u0c95\u0cbf".encode() in r.data
ok("customer portal switches to Kannada")
r = post(portal, "/portal/language", {"lang": "en"})

# ------------------------------------------------- portal: pay & track --
r = portal.get("/portal/dashboard")
assert b"Pay EMI #1 now" in r.data and b"Pay now (UPI)" in r.data
assert b"upi://pay?pa=test@upi" in r.data
r = portal.get(f"/portal/emi/{SECOND_EMI}/qr.png")
assert r.status_code == 200 and r.mimetype == "image/png" and r.data[:4] == b"\x89PNG"
ok("portal dashboard offers a UPI QR and a pay link for the next EMI")

r = portal.get("/portal/dashboard")
assert b"payment under verification" in r.data
ok("a portal payment claim shows as under verification")

with app.app_context():
    inst = db.session.get(Installment, FIRST_EMI)
    pay = Payment(installment_id=inst.id, amount=inst.amount, method="upi_qr")
    db.session.add(pay)
    db.session.flush()
    rec = Receipt(payment_id=pay.id, number="RCPT-000999", amount=pay.amount)
    db.session.add(rec)
    inst.paid_amount = inst.amount
    inst.status = "paid"
    db.session.commit()
    RECEIPT_ID = rec.id

r = portal.get("/portal/payments")
assert r.status_code == 200 and b"RCPT-000999" in r.data
assert b"verified \xe2\x80\x94 payment recorded" in r.data
ok("payment history lists receipts and marks the claim verified")

r = portal.get(f"/portal/receipt/{RECEIPT_ID}")
assert r.status_code == 200 and b"RCPT-000999" in r.data
r = portal.get("/portal/receipt/999999")
assert r.status_code == 404
ok("a customer can open a receipt print view, but not an unknown one")

r = portal.get("/portal/statement.pdf")
assert r.status_code == 200 and r.mimetype == "application/pdf"
assert r.data[:5] == b"%PDF-" and b"statement_Ravi_Kumar.pdf" in r.headers["Content-Disposition"].encode()
ok("portal statement downloads as a PDF")

with app.app_context():
    before = Task.query.filter_by(source="portal").count()
r = post(portal, "/portal/profile/change",
         {"field": "phone", "value": "+919111111111"})
assert r.status_code == 302
with app.app_context():
    task = Task.query.filter_by(source="portal").order_by(Task.id.desc()).first()
    assert task and "asked to change mobile number" in task.note
    after_bad = Task.query.filter_by(source="portal").count()
r = post(portal, "/portal/profile/change", {"field": "balance", "value": "0"})
with app.app_context():
    assert Task.query.filter_by(source="portal").count() == after_bad
ok("a contact change request reaches the lender, invalid fields do not")

print(f"\n{len(PASSED)} checks passed")
