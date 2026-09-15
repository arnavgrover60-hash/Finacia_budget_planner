"""
Notification channels: SMS (Twilio / Fast2SMS / MSG91), WhatsApp
(Meta Cloud API / Twilio) and E-mail (SMTP). Everything falls back to
SIMULATION when credentials are missing — so the whole system runs in
demo mode with a visible outbox, and switches to live sends the moment
environment variables are provided.

Environment variables
---------------------
SMS_PROVIDER            twilio | fast2sms | msg91   (else simulate)
TWILIO_ACCOUNT_SID      TWILIO_AUTH_TOKEN TWILIO_FROM_NUMBER
FAST2SMS_API_KEY
MSG91_AUTH_KEY          MSG91_SENDER_ID      MSG91_ROUTE
WA_PROVIDER             meta | twilio        (else simulate)
META_WA_TOKEN           META_WA_PHONE_ID
(uses TWILIO_* for wa via twilio)
SMTP_HOST               SMTP_PORT SMTP_USER SMTP_PASS SMTP_FROM
"""

import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import requests

import models
from models import db


# ---------------------------------------------------------------------------
# SMS
# ---------------------------------------------------------------------------

def send_sms(phone, body):
    provider = (os_env("SMS_PROVIDER") or "").lower()
    try:
        if provider == "twilio":
            return _twilio_sms(phone, body)
        if provider == "fast2sms":
            return _fast2sms(phone, body)
        if provider == "msg91":
            return _msg91(phone, body)
    except Exception as e:                                  # noqa: BLE001
        return models.ReminderLog(channel="sms", status="failed", message=f"SMS error: {e}")
    return models.ReminderLog(channel="sms", status="simulated",
                              message="[SIMULATED SMS] " + body)


def _twilio_sms(phone, body):
    sid = os_env("TWILIO_ACCOUNT_SID")
    token = os_env("TWILIO_AUTH_TOKEN")
    sender = os_env("TWILIO_FROM_NUMBER")
    r = requests.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        auth=(sid, token),
        data={"To": phone, "From": sender, "Body": body},
        timeout=15,
    )
    ok = r.status_code in (200, 201)
    return models.ReminderLog(channel="sms", status="sent" if ok else "failed",
                              message="" if ok else f"Twilio {r.status_code}: {r.text[:200]}")


def _fast2sms(phone, body):
    r = requests.post(
        "https://www.fast2sms.com/dev/bulkV2",
        headers={"authorization": os_env("FAST2SMS_API_KEY")},
        data={"route": "q", "message": body, "language": "english",
              "numbers": phone.lstrip("+")},
        timeout=15,
    )
    ok = r.status_code == 200
    return models.ReminderLog(channel="sms", status="sent" if ok else "failed",
                              message="" if ok else f"Fast2SMS {r.status_code}")


def _msg91(phone, body):
    r = requests.post(
        "https://control.msg91.com/api/v5/flow/",
        headers={"authkey": os_env("MSG91_AUTH_KEY")},
        json={"template_id": os_env("MSG91_TEMPLATE_ID", ""),
              "short_url": "0", "recipients": [
                  {"mobiles": phone.lstrip("+"), "MESSAGE": body}]},
        timeout=15,
    )
    ok = r.status_code == 200
    return models.ReminderLog(channel="sms", status="sent" if ok else "failed",
                              message="" if ok else f"MSG91 {r.status_code}")


# ---------------------------------------------------------------------------
# WhatsApp
# ---------------------------------------------------------------------------

def send_whatsapp(phone, body):
    provider = (os_env("WA_PROVIDER") or "").lower()
    try:
        if provider == "meta":
            return _meta_wa(phone, body)
        if provider == "twilio":
            return _twilio_wa(phone, body)
    except Exception as e:                                  # noqa: BLE001
        return models.ReminderLog(channel="whatsapp", status="failed", message=f"WhatsApp error: {e}")
    return models.ReminderLog(channel="whatsapp", status="simulated",
                              message="[SIMULATED WHATSAPP] " + body)


def _meta_wa(phone, body):
    token = os_env("META_WA_TOKEN")
    phone_id = os_env("META_WA_PHONE_ID")
    r = requests.post(
        f"https://graph.facebook.com/v19.0/{phone_id}/messages",
        headers={"Authorization": f"Bearer {token}"},
        json={"messaging_product": "whatsapp", "to": phone.lstrip("+"),
              "type": "text", "text": {"body": body}},
        timeout=15,
    )
    ok = r.status_code == 200
    return models.ReminderLog(channel="whatsapp",
                              status="sent" if ok else "failed",
                              message="" if ok else f"Meta WA {r.status_code}")


def _twilio_wa(phone, body):
    sid = os_env("TWILIO_ACCOUNT_SID")
    token = os_env("TWILIO_AUTH_TOKEN")
    sender = os_env("TWILIO_WA_FROM", "whatsapp:+14155238886")
    r = requests.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        auth=(sid, token),
        data={"To": f"whatsapp:{phone}", "From": sender, "Body": body},
        timeout=15,
    )
    ok = r.status_code in (200, 201)
    return models.ReminderLog(channel="whatsapp",
                              status="sent" if ok else "failed",
                              message="" if ok else f"Twilio WA {r.status_code}")


# ---------------------------------------------------------------------------
# E-mail
# ---------------------------------------------------------------------------

def send_email(to, body, subject=None):
    subject = subject or "EMI payment reminder"
    host = os_env("SMTP_HOST")
    if not host or not to:
        return models.ReminderLog(channel="email", status="simulated",
                                  message=f"[SIMULATED EMAIL to {to}] {subject}")
    try:
        msg = MIMEMultipart()
        msg["From"] = os_env("SMTP_FROM", os_env("SMTP_USER", ""))
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))

        port = int(os_env("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls()
            s.login(os_env("SMTP_USER"), os_env("SMTP_PASS"))
            s.send_message(msg)
        return models.ReminderLog(channel="email", status="sent", message=subject)
    except Exception as e:                                  # noqa: BLE001
        return models.ReminderLog(channel="email", status="failed",
                                  message=f"SMTP error: {e}")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def os_env(key, default=None):
    import os
    return os.environ.get(key, default)


def channels_configured():
    """What is live vs simulated — shown on the dashboard."""
    return {
        "sms": bool(os_env("SMS_PROVIDER")),
        "whatsapp": bool(os_env("WA_PROVIDER")),
        "email": bool(os_env("SMTP_HOST")),
    }
