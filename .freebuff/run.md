# Run doc — Smart EMI Reminder & Collection Assistant (Flask)

Python/Flask app (Python 3.9, user site-packages). No `.env` files; config is in
`app.py` + environment variables (see below). Replaced the old budget-planner app.

## Reproduce artifacts (fresh checkout)

1. Install dependencies (project has no venv; macOS system Python 3.9 with `--user` pip):

       python3 -m pip install --user -r requirements.txt

   (Flask, Flask-SQLAlchemy, Flask-Login, APScheduler, requests, openpyxl, qrcode, Pillow)

2. No `.env` needed. Optional env vars switch channels from simulated to live:
   `SMS_PROVIDER` (twilio|fast2sms|msg91 + provider keys), `WA_PROVIDER`
   (meta|twilio + keys), `SMTP_*` for email, `INBOUND_TOKEN` for the webhook.
   `SECRET_KEY` has a dev fallback in `app.py`.

3. SQLite DB at `instance/database.db` (auto-created on first run). Delete it for
   a factory reset. Demo log-in after seeding: owner@demo.com / demo123 — or
   register a new account and click "Seed demo customers & loans" on the Tally page.

## Run the server

    cd /Users/arnavgrover60_/Desktop/Finacia_budget_planner
    python3 app.py

- Serves on **port 5001** (hardcoded — port 5000 is AirPlay/ControlCenter on this Mac).
- URL: http://127.0.0.1:5001/

### Detached (for the preview)

The terminal runner reaps plain `nohup ... &` children; `launchctl` jobs are
TCC-blocked from Desktop access. What works is a detached `screen` session:

    screen -dmS buffpreview /bin/sh -c 'exec /Users/arnavgrover60_/Desktop/Finacia_budget_planner/.freebuff/preview_serve.sh > /Users/arnavgrover60_/Desktop/Finacia_budget_planner/.freebuff/preview.log 2>&1'

- Server pid: `lsof -iTCP:5001 -sTCP:LISTEN -n -P` (screen's old pid becomes stale
  after code changes — always re-check with lsof before registering the preview).
- Log: `.freebuff/preview.log`
- Stop: `screen -S buffpreview -X quit` **and** `kill $(lsof -tiTCP:5001 -sTCP:LISTEN)`
  (the python process can survive the screen quit).
- Launcher script: `.freebuff/preview_serve.sh`.

## Code map

- `models.py` — User (tenant), Customer, Loan, Installment, Payment, Receipt,
  ReminderLog (with AI reply/payment signals), InboundMessage, ExtensionRequest, Task
- `engine.py` — daily reminder cycle (7/3/1 lead, due-day SMS+WhatsApp, daily
  overdue), hourly `scheduled_tick` for APScheduler
- `channels.py` — SMS (Twilio/Fast2SMS/MSG91), WhatsApp (Meta/Twilio), SMTP email;
  simulated fallback when env keys are missing
- `ai.py` — risk score (green/yellow/red + reasons), miss probability,
  best-reminder-hour learner, month expected/collected, dashboard stats
- `nlq.py` — natural-language query parser + filter runner ("Ask AI" page)
- `inbound.py` — two-way assistant: "Paid" → payment+receipt+task,
  "Need N days" → extension approval, "Call me" → staff task; owner alerts
- `services/tally.py` — TallyPrime XML gateway import + Receipt voucher push-back
- `reports.py` — CSV, XLSX (openpyxl), dependency-free PDF writer
- `ui_i18n.py` — interface languages (English, Hindi, Kannada, Tamil, Telugu,
  Marathi, Bengali, Gujarati) for the staff shell and the portal
- `branding.py` — client brand colour → palette, PNG logo upload/normalisation,
  served on `/branding/logo/<user>.png`
- `seed_demo.py` — 8-customer demo book across risk bands (idempotent reset)
- `templates/` — base + dashboard, customers, detail, tally, outbox, tasks,
  inbox/simulator, search, reports, settings

## Demo walkthrough

1. Login → Dashboard (due today/tomorrow, overdue, expected vs collected, AI risk board).
2. Tally page → "Seed demo customers & loans".
3. Dashboard → "▶ Run reminders now" → Outbox shows simulated SMS/WhatsApp/email.
4. Inbox → pick a customer → send "Paid" / "Need 3 more days" / "Please call me".
5. Tasks → approve the extension (due date moves) / complete tasks.
6. Ask AI → "Predict who is likely to miss the next EMI" → probability ranking.
7. Reports → CSV/XLSX/PDF downloads; customer page → statement PDF + UPI QR.
