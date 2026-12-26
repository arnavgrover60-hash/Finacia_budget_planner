"""
Security centre
===============
Everything security related, shared by the staff app and the customer portal:

* password policy + strength meter          ``password_problems`` / ``password_strength``
* TOTP two-factor auth (RFC 6238)           stdlib only — no pyotp dependency
* recovery / backup codes                   ``generate_backup_codes``
* CSRF protection                           session token + form field or header
* hardening response headers                CSP with nonce, HSTS, frame-deny …
* login throttling / lockout                ``login_attempts`` table
* security audit trail                      ``security_events`` table
* session invalidation                      ``session_version`` on the user row

Call :func:`init_security` once, after Flask-Login is initialised.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
from datetime import datetime, timedelta

from flask import (abort, current_app, flash, g, redirect, request, session,
                   url_for)
from flask_login import current_user, logout_user
from werkzeug.security import generate_password_hash

from models import LoginAttempt, SecurityEvent, db

# ---------------------------------------------------------------------------
# Tunables (env-overridable so a deployment can tighten them without a patch)
# ---------------------------------------------------------------------------

PASSWORD_MIN_LENGTH = int(os.environ.get("PASSWORD_MIN_LENGTH", "8"))
LOCKOUT_THRESHOLD = int(os.environ.get("LOCKOUT_THRESHOLD", "5"))
LOCKOUT_MINUTES = int(os.environ.get("LOCKOUT_MINUTES", "15"))
SESSION_MINUTES = int(os.environ.get("SESSION_MINUTES", "120"))

TOTP_DIGITS = 6
TOTP_STEP = 30
TOTP_WINDOW = 1                      # accept ±30s clock drift
BACKUP_CODE_COUNT = 10

CSRF_SESSION_KEY = "_csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}

# Endpoints that legitimately POST without our session cookie (providers).
CSRF_EXEMPT_ENDPOINTS = {"webhook_inbound", "static"}

_COMMON_PASSWORDS = {
    "password", "password1", "passw0rd", "12345678", "123456789", "qwertyui",
    "qwerty123", "admin123", "letmein1", "welcome1", "iloveyou", "india123",
    "abcd1234", "finance1",
}


# ---------------------------------------------------------------------------
# Password policy
# ---------------------------------------------------------------------------

def password_problems(password, username="", email=""):
    """Return a human-readable problem, or ``None`` when the password is strong."""
    password = password or ""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
    if len(password) > 200:
        return "Password is too long (200 characters max)."
    if not re.search(r"[a-z]", password):
        return "Password must include a lowercase letter."
    if not re.search(r"[A-Z]", password):
        return "Password must include an uppercase letter."
    if not re.search(r"\d", password):
        return "Password must include a number."
    if re.search(r"(.)\1\1", password):
        return "Password must not repeat the same character three times in a row."
    lowered = password.lower()
    for guess in (username, (email or "").split("@")[0]):
        guess = (guess or "").strip().lower()
        if len(guess) >= 3 and guess in lowered:
            return "Password must not contain your username or email."
    if lowered in _COMMON_PASSWORDS:
        return "That password is too common — pick something unique."
    return None


def password_strength(password):
    """0-100 score used by the UI meter."""
    p = password or ""
    if not p:
        return 0
    score = min(len(p) * 6, 50)
    score += 10 if re.search(r"[a-z]", p) else 0
    score += 12 if re.search(r"[A-Z]", p) else 0
    score += 12 if re.search(r"\d", p) else 0
    score += 16 if re.search(r"[^A-Za-z0-9]", p) else 0
    if re.search(r"(.)\1\1", p):
        score -= 15
    if len(p) >= 14:
        score += 8
    return max(0, min(100, score))


# ---------------------------------------------------------------------------
# TOTP (RFC 6238) — hmac + base32, works with Google Authenticator / Authy
# ---------------------------------------------------------------------------

def generate_totp_secret():
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")


def _totp_key(secret):
    padded = secret + "=" * (-len(secret) % 8)
    return base64.b32decode(padded.upper())


def _hotp(key, counter):
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** TOTP_DIGITS)).zfill(TOTP_DIGITS)


def totp_now(secret, at=None):
    if not secret:
        return ""
    counter = int((at if at is not None else time.time()) // TOTP_STEP)
    return _hotp(_totp_key(secret), counter)


def totp_uri(secret, account, issuer="EMI Assistant"):
    """otpauth:// URI for the authenticator app QR code."""
    from urllib.parse import quote
    label = quote(f"{issuer}:{account}")
    return (f"otpauth://totp/{label}?secret={secret}"
            f"&issuer={quote(issuer)}&algorithm=SHA1"
            f"&digits={TOTP_DIGITS}&period={TOTP_STEP}")


def verify_totp(secret, code, window=TOTP_WINDOW):
    """Constant-time check of a 6-digit code against a window of time steps."""
    code = (code or "").strip().replace(" ", "").replace("-", "")
    if not secret or not code.isdigit() or len(code) != TOTP_DIGITS:
        return False
    now = time.time()
    for offset in range(-window, window + 1):
        candidate = totp_now(secret, now + offset * TOTP_STEP)
        if hmac.compare_digest(candidate, code):
            return True
    return False


# ---- backup / recovery codes ----------------------------------------------

def _hash_code(code):
    key = (current_app.config.get("SECRET_KEY") or "dev").encode()
    return hmac.new(key, code.strip().upper().encode(), hashlib.sha256).hexdigest()


def generate_backup_codes(user, count=BACKUP_CODE_COUNT):
    """Create fresh one-time codes, store only their hashes, return the plain list."""
    codes = []
    for _ in range(count):
        raw = secrets.token_hex(4).upper()
        codes.append(f"{raw[:4]}-{raw[4:]}")
    user.totp_backup_codes = json.dumps([_hash_code(c) for c in codes])
    return codes


def remaining_backup_codes(user):
    try:
        return len(json.loads(user.totp_backup_codes or "[]"))
    except (TypeError, ValueError):
        return 0


def consume_backup_code(user, code):
    """Return True when the code matched (and remove it from the list)."""
    code = (code or "").strip().upper()
    if not code:
        return False
    try:
        hashes = json.loads(user.totp_backup_codes or "[]")
    except (TypeError, ValueError):
        return False
    target = _hash_code(code)
    for index, stored in enumerate(hashes):
        if hmac.compare_digest(stored, target):
            hashes.pop(index)
            user.totp_backup_codes = json.dumps(hashes)
            return True
    return False


# ---------------------------------------------------------------------------
# Audit trail + request helpers
# ---------------------------------------------------------------------------

def client_ip():
    """Best-effort client IP. X-Forwarded-For is only trusted when configured."""
    if os.environ.get("TRUST_PROXY", "") in ("1", "true", "yes"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:45]
    return (request.remote_addr or "")[:45]


def user_agent():
    return request.headers.get("User-Agent", "")[:200]


def record_event(event, detail="", user=None, email=""):
    """Append to the security audit trail. Never raises."""
    try:
        actor = user or (current_user if current_user.is_authenticated else None)
        db.session.add(SecurityEvent(
            user_id=getattr(actor, "id", None),
            email=email or getattr(actor, "email", "") or "",
            event=event,
            detail=detail[:300],
            ip=client_ip(),
            user_agent=user_agent(),
        ))
        db.session.commit()
    except Exception as exc:                      # audit must never break a flow
        db.session.rollback()
        current_app.logger.warning("audit log failed: %s", exc)


def security_config():
    """Values shown in the security centre UI."""
    return {
        "password_min_length": PASSWORD_MIN_LENGTH,
        "lockout_threshold": LOCKOUT_THRESHOLD,
        "lockout_minutes": LOCKOUT_MINUTES,
        "session_minutes": SESSION_MINUTES,
    }


def recent_events(limit=25, user_id=None):
    query = SecurityEvent.query
    if user_id is not None:
        query = query.filter(SecurityEvent.user_id == user_id)
    return query.order_by(SecurityEvent.created_at.desc()).limit(limit).all()


# ---------------------------------------------------------------------------
# Login throttling / lockout
# ---------------------------------------------------------------------------

def _prune_attempts():
    cutoff = datetime.utcnow() - timedelta(days=2)
    LoginAttempt.query.filter(LoginAttempt.created_at < cutoff) \
        .delete(synchronize_session=False)


def record_attempt(identifier, success=False):
    record = LoginAttempt(identifier=(identifier or "")[:190],
                          ip=client_ip(), success=success)
    db.session.add(record)
    if secrets.randbelow(20) == 0:            # occasional housekeeping
        _prune_attempts()
    db.session.commit()
    return record


def lockout_state(identifier):
    """Return (locked: bool, minutes_left: int) for an email/phone identifier."""
    since = datetime.utcnow() - timedelta(minutes=LOCKOUT_MINUTES)
    failures = (LoginAttempt.query
                .filter(LoginAttempt.identifier == (identifier or "")[:190],
                        LoginAttempt.success.is_(False),
                        LoginAttempt.created_at >= since)
                .order_by(LoginAttempt.created_at.desc())
                .all())
    if len(failures) < LOCKOUT_THRESHOLD:
        return False, 0
    newest = failures[0].created_at
    unlock_at = newest + timedelta(minutes=LOCKOUT_MINUTES)
    seconds = (unlock_at - datetime.utcnow()).total_seconds()
    return True, max(1, int(seconds // 60) + 1)


def clear_attempts(identifier):
    LoginAttempt.query.filter(LoginAttempt.identifier == (identifier or "")[:190]) \
        .delete(synchronize_session=False)
    db.session.commit()


# ---------------------------------------------------------------------------
# Login / session helpers
# ---------------------------------------------------------------------------

def complete_login(user):
    """Stamp the user row and bind the session to its current version."""
    user.last_login_at = datetime.utcnow()
    user.last_login_ip = client_ip()
    db.session.commit()
    session.permanent = True
    session["sv"] = user.session_version or 1
    session["auth_at"] = datetime.utcnow().isoformat()
    session.pop("pending_2fa_user", None)
    record_event("login_ok", f"signed in as {user.email}", user=user)


def revoke_other_sessions(user):
    """Invalidate every other cookie for this user, keep the current one."""
    user.session_version = (user.session_version or 1) + 1
    db.session.commit()
    session["sv"] = user.session_version
    record_event("sessions_revoked", "all other sessions signed out", user=user)


def logout_everywhere(user):
    logout_user()
    session.clear()


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------

def get_csrf_token():
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    g.csrf_token = token
    return token


def _submitted_csrf_token():
    return (request.form.get(CSRF_FORM_FIELD)
            or request.headers.get(CSRF_HEADER)
            or (request.get_json(silent=True) or {}).get(CSRF_FORM_FIELD)
            or "")


def csrf_protect():
    if request.method in SAFE_METHODS:
        return None
    if request.endpoint in CSRF_EXEMPT_ENDPOINTS:
        return None
    expected = session.get(CSRF_SESSION_KEY) or get_csrf_token()
    submitted = _submitted_csrf_token()
    if not submitted or not hmac.compare_digest(str(submitted), str(expected)):
        current_app.logger.warning("CSRF rejection on %s (%s)",
                                   request.path, request.endpoint)
        record_event("csrf_blocked", f"blocked {request.method} {request.path}")
        abort(400, description="Your form session expired. Please reload the "
                               "page and try again.")
    return None


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def init_security(app):
    app.config.setdefault("PERMANENT_SESSION_LIFETIME",
                          timedelta(minutes=SESSION_MINUTES))
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("SESSION_COOKIE_SECURE",
                          os.environ.get("COOKIE_SECURE", "") == "1")
    app.config.setdefault("MAX_CONTENT_LENGTH", 8 * 1024 * 1024)

    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.jinja_env.globals["csp_nonce"] = lambda: getattr(g, "csp_nonce", "")
    app.jinja_env.globals["password_strength"] = password_strength
    app.jinja_env.globals["security_config"] = security_config()

    @app.before_request
    def _before():
        g.csp_nonce = secrets.token_urlsafe(16)
        get_csrf_token()

        # Session invalidation ("sign out of all devices") + portal sessions.
        if not request.endpoint or request.endpoint == "static":
            return None
        if current_user.is_authenticated:
            if session.get("sv") != (current_user.session_version or 1):
                logout_user()
                session.clear()
                flash("Your session was ended for security reasons. "
                      "Please sign in again.", "error")
                return redirect(url_for("login"))
        return csrf_protect()

    @app.after_request
    def _headers(response):
        nonce = getattr(g, "csp_nonce", "")
        csp = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "font-src 'self' data:; "
            "connect-src 'self'; "
            "manifest-src 'self'; "
            "worker-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "object-src 'none'"
        )
        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(self)")
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if request.is_secure:
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains")
        if not request.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    return app
