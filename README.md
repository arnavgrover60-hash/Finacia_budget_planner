# Finacia Budget Planner

### Smart EMI Reminder & Collection Assistant

Finacia is a Flask web application for managing customers, loans, EMI schedules, collection follow-ups and payment records. It gives a finance business an owner dashboard and gives borrowers a separate self-service portal for viewing dues, opening UPI payment links, submitting payment claims and downloading statements.

The repository name is **Finacia Budget Planner**; the application also uses **Smart EMI Reminder & Collection Assistant** in its interface and source code. Its implemented scope is **loan repayment planning and collection management**. General household income, expense categorisation and bank-account aggregation are not currently implemented.

**Built with:** Python · Flask · SQLAlchemy · SQLite · Jinja templates · JavaScript · Nodemailer · Docker

[Quick start](#quick-start) · [Features](#features) · [Architecture](#system-architecture) · [Project working](#how-the-project-works) · [Configuration](#configuration) · [Testing and outcomes](#testing-and-outcomes) · [Limitations](#current-limitations) · [Roadmap](#future-development)

---

## Project overview

Managing instalments across spreadsheets, calls and accounting software can make it difficult to identify overdue customers, follow up consistently and reconcile payment records. Finacia brings those activities into one application.

The project aims to:

- Maintain customer records, loan details and monthly instalment schedules.
- Identify upcoming, due-today and overdue EMIs.
- Prepare reminders through SMS, WhatsApp and email integrations.
- Record full or partial payments and generate numbered receipts.
- Organise extension requests, callbacks and verification tasks.
- Give customers access to their own repayment information.
- Provide explainable collection-priority indicators and downloadable reports.
- Demonstrate a connection to TallyPrime through XML import and receipt-voucher export.

The application includes a demonstration mode for exploring workflows without configuring messaging providers. External delivery and accounting integrations require separate setup.

## Users and responsibilities

| User | Main activities |
|---|---|
| Business owner / staff account | Manage customers and loans, review dues, trigger reminders, record payments, approve extensions and export reports |
| Customer / borrower | Sign in with an email OTP, view EMIs, open UPI links, submit payment claims, request extensions and view receipts |
| Developer / deployer | Configure storage, messaging providers, application secrets, runtime and deployment |

Each business account owns its customer records. The customer portal uses a separate login flow from the staff application.

## Features

| Module | Implemented capabilities | Notes |
|---|---|---|
| Dashboard | Customer and active-loan counts; upcoming and overdue dues; pending balances; expected and collected totals; risk-priority list | Totals are calculated from stored records |
| Customer management | Add, search, edit and delete customers; maintain phone, email and Tally ledger name | Customers belong to the signed-in business |
| Loan management | Principal, annual rate, tenure, start date and generated monthly EMI schedule | Uses the flat-interest calculation described below |
| Payment recording | Full and partial payments; payment method; numbered receipts | Staff records confirmed amounts |
| Reminders | Configurable lead days, manual triggers, SMS/WhatsApp/email adapters and an outbox | Unconfigured channels simulate delivery |
| Customer portal | Email OTP, EMI dashboard, payment history, printable receipts and PDF statements | Requires an enabled customer record with an email address |
| UPI support | QR images and deep links for payment in a UPI app | No bank or payment-gateway settlement verification |
| Customer requests | Payment claims, extension requests and contact-change requests | Portal requests create staff work items |
| Collection assistant | Parses replies such as “Paid”, “Need 3 more days” and “Call me” | Rule-based parser; inbound “Paid” has distinct accounting behaviour |
| Risk indicators | Green/yellow/red score, reasons, next-EMI miss estimate and suggested reminder hour | Deterministic heuristics, not a trained ML model |
| Natural-language search | Supported phrases for pending balances, overdue accounts, due dates and risk | Pattern matching rather than an LLM |
| Reports | Collection CSV/XLSX, overdue PDF and customer statement PDF | Generated on demand |
| Tally integration | Live/pasted XML ledger import and optional receipt-voucher push | Requires a reachable TallyPrime instance; imported schedules are provisional |
| Security centre | Password policy, optional TOTP, backup codes, login throttling, session revocation and audit events | Deployment configuration remains necessary |
| Appearance | Light/dark/system themes, brand colour, PNG logo and translated interface labels | Eight interface languages |
| Mobile web support | Responsive screens, web manifest, service worker and offline fallback | Financial pages still require connectivity |

## Interface previews

These screenshots are already included in the repository and illustrate the customer portal.

### Light theme

![Customer portal in light theme](screenshots/portal-light-final.png)

### Dark theme

![Customer portal in dark theme](screenshots/portal-dark-final.png)

## System architecture

```mermaid
flowchart TD
    Staff["Staff browser"] --> App["Flask routes and Jinja views"]
    Borrower["Customer browser"] --> Portal["Customer portal blueprint"]
    Portal --> App
    App --> Logic["Loans, collections and reporting"]
    Logic --> DB[("SQLAlchemy and SQLite")]
    App --> Auth["Sessions, CSRF and audit events"]
    Logic --> Channels["Messaging adapters"]
    Channels --> Providers["SMS, WhatsApp and SMTP providers"]
    Logic --> Tally["Tally XML adapter"]
    Tally --> Books["TallyPrime"]
    Timer["APScheduler heartbeat"] -. "background reminder job" .-> Logic
```

The staff routes are primarily in [app.py](app.py). The customer experience is implemented in [customer_portal/](customer_portal/). Business logic is split into small modules for reminders, reports, reply handling, search and accounting integration.

The scheduler connection above represents the intended automation path. See [current limitations](#current-limitations) before relying on unattended runs.

## How the project works

### 1. Register and configure the business

Create a staff account, sign in and open **Settings**. Set the business name, contact details, UPI ID, reminder lead days, preferred sending hour and appearance. Optional two-factor authentication is managed through the **Security** page.

A new database is created automatically on application startup. Demo customers are loaded separately through the Tally demo-import flow.

### 2. Add customers and generate a loan schedule

Customers can be entered manually or imported through Tally XML. For a manually created loan, the owner supplies:

- Principal amount.
- Annual interest rate as a percentage.
- Tenure in months.
- Start date.

The application calculates a fixed instalment and creates one row per month. The first due date is one month after the start date. Dates are clamped to the final valid day of a month where necessary.

The calculation implemented in `loans_add()` is:

```text
EMI = round(P × (1 + (R / 100) × (N / 12)) / N, 2)
```

Here, **P** is principal, **R** is annual flat interest percentage and **N** is tenure in months.

**Illustrative example:** for ₹12,000 principal, a 12% annual flat rate and 12 months, total scheduled repayment is ₹13,440 and each EMI is ₹1,120.

This is a flat-interest schedule, not the standard reducing-balance annuity EMI formula.

### 3. Track dues and trigger reminders

Default lead days are **7, 3 and 1 days before the due date**. Each unpaid instalment is classified as upcoming, due or overdue. Fully paid instalments are excluded.

```mermaid
flowchart TD
    Start["Manual run or scheduled tick"] --> Scan["Read owner instalments"]
    Scan --> Paid{"Fully paid?"}
    Paid -->|Yes| Skip["Skip instalment"]
    Paid -->|No| Eligible{"Lead day, due or overdue?"}
    Eligible -->|No| Skip
    Eligible -->|Yes| Compose["Compose reminder"]
    Compose --> Plan["Select channels and targets"]
    Plan --> Mode{"Provider configured?"}
    Mode -->|Yes| Send["Attempt provider delivery"]
    Mode -->|No| Simulate["Record simulated delivery"]
    Send --> Log["Save channel status in outbox"]
    Simulate --> Log
```

For a daily batch, SMS is selected for eligible instalments, WhatsApp is added on the due date, and email is added when an address is available. A per-instalment manual reminder attempts all three channels with available contact details.

The outbox stores **sent**, **simulated** or **failed** statuses. The batch summary counts simulated attempts with sent attempts, so the channel status is the useful indicator of whether a real provider was contacted.

The scheduler is registered at minute **05** of each hour and checks each owner's configured hour. It also contains a **09:00 catch-up rule** that can run before a later preferred hour. Dates and hours use server-local time.

### 4. Customer portal and payment handling

A customer signs in at `/portal/` using their registered email and a six-digit OTP. Codes expire after ten minutes. In local demo mode, the verification screen displays the code; with SMTP configured, the Node/Nodemailer bridge emails it.

The customer can open a UPI deep link or scan a QR code. Payment takes place in the external UPI application.

```mermaid
flowchart TD
    Login["Email OTP sign-in"] --> Dues["View own EMI schedule"]
    Dues --> UPI["Open UPI link or scan QR"]
    UPI --> External["Pay using external UPI app"]
    External --> Claim["Select I have paid"]
    Claim --> Task["Create payment claim and staff task"]
    Task --> Verify{"Staff verifies funds?"}
    Verify -->|Not yet| Pending["Keep claim pending"]
    Pending --> Verify
    Verify -->|Yes| Record["Record payment amount"]
    Record --> Amount{"EMI fully covered?"}
    Amount -->|No| Partial["Mark instalment partial"]
    Amount -->|Yes| Paid["Mark instalment paid"]
    Partial --> Receipt["Create numbered receipt"]
    Paid --> Receipt
    Receipt --> Reports["Update balances and reports"]
```

A portal claim does **not** itself mark an EMI paid. Staff must verify the funds separately and record the payment. The portal presents a pending claim as verified when its associated instalment becomes fully paid.

**Inbound-message distinction:** the current `inbound.py` handler treats a recognised “Paid” message differently: it records the remaining amount against the next unpaid EMI immediately, creates a receipt and adds a verification task. This is a prototype shortcut, not proof that funds arrived. Review this workflow before accepting live payment messages.

### 5. Extensions and follow-up tasks

Customers can request an extension from the portal or through a supported inbound phrase. Portal extension requests are limited to 1–30 days.

```mermaid
flowchart TD
    Request["Customer requests more time"] --> Queue["Pending extension and staff task"]
    Queue --> Decision{"Owner decision"}
    Decision -->|Approve| Move["Move EMI due date by requested days"]
    Decision -->|Deny| Keep["Keep original due date"]
    Move --> Status["Save approved status"]
    Keep --> Rejected["Save denied status"]
    Status --> View["Show request status in portal"]
    Rejected --> View
```

“Call me” creates a callback task. A portal contact-change request also creates a task; staff verifies and updates the customer details. These requests do not silently overwrite contact information.

### 6. Collection insights and search

[ai.py](ai.py) calculates a score from repayment history, current overdue instalments, late payments, reminder engagement and missing phone details.

| Risk band | Score |
|---|---|
| Green | Below 30 |
| Yellow | 30–59 |
| Red | 60–100 |

A separate heuristic produces a next-EMI miss estimate between 2% and 97%. These values are prioritisation indicators, not calibrated probabilities or validated credit scores.

The suggested reminder hour is derived from the most common logged hour associated with replies or subsequent payments when at least two signals exist. Otherwise it falls back to the default hour. This suggestion is displayed to staff; the scheduler currently uses the owner's configured hour.

Supported search examples include:

```text
Show customers with pending EMI above 10000
List overdue customers
Show high risk customers
Due today
What is the expected collection this month?
Predict who is likely to miss the next EMI
```

[nlq.py](nlq.py) turns recognised phrases into filters. Unrecognised queries fall back to all customers with an explanatory message.

### 7. Reports and accounting

Reports combine stored loans, instalments and recorded payments:

| Output | Contents |
|---|---|
| Collection CSV | Customer, due date, EMI amount, paid amount, status and Tally ledger |
| Collection XLSX | Collection rows plus an expected/collected/pending summary sheet |
| Overdue PDF | Overdue instalments, balances and days late |
| Customer statement PDF | Customer-specific schedule and payment information |
| Portal receipt | Printable view of an individual numbered receipt |

“Expected this month” means the sum of instalments scheduled in that calendar month. “Collected this month” means recorded payments received in that month. It is not a probabilistic revenue forecast.

The Tally adapter reads ledger names and closing balances from XML. Staff can optionally request a receipt-voucher push when recording a payment. Tally connectivity and voucher acceptance must be verified with the intended accounting setup.

## Data model

The core financial relationships are:

```mermaid
erDiagram
    direction TB
    USER ||--o{ CUSTOMER : owns
    CUSTOMER ||--o{ LOAN : has
    LOAN ||--o{ INSTALLMENT : schedules
    INSTALLMENT ||--o{ PAYMENT : receives
    PAYMENT ||--o| RECEIPT : generates
    INSTALLMENT ||--o{ REMINDER_LOG : records
```

Additional tables support workflow and access management:

| Model | Purpose |
|---|---|
| `PaymentClaim` | Customer-submitted claim against an instalment |
| `ExtensionRequest` | Requested extra days, decision and timestamps |
| `Task` | Staff verification, callback and follow-up work |
| `InboundMessage` | Incoming text, parsed action and generated response |
| `Setting` | Key/value state, including daily reminder heartbeat records |
| `SecurityEvent` | Authentication and account-management audit events |
| `LoginAttempt` | Login and OTP attempt records used for throttling |

The full schema is in [models.py](models.py). [schema.py](schema.py) adds missing columns and backfills basic defaults on startup; it is a lightweight upgrader rather than a complete versioned migration framework.

## Technology stack

| Layer | Technologies |
|---|---|
| Backend and views | Python, Flask, Jinja |
| Authentication | Flask-Login, Werkzeug password hashing, application TOTP and CSRF helpers |
| Data | Flask-SQLAlchemy; SQLite by default |
| Background jobs | APScheduler |
| Web interface | HTML, CSS, JavaScript, responsive themes |
| Messaging | Python SMTP; HTTP provider adapters; Node.js and Nodemailer for portal OTP email |
| Reporting | Python CSV, openpyxl and a small PDF writer |
| QR generation | qrcode and Pillow |
| Deployment | Gunicorn, Docker and a Fly.io configuration |
| Verification | Flask test client and the existing Python smoke-test script |

Python 3.12 is the runtime specified by the Dockerfile. Dependencies are listed in [requirements.txt](requirements.txt) and [package.json](package.json).

## Quick start

### Prerequisites

- Python 3.12 is a practical choice matching the Docker image.
- Git and access to this repository.
- Node.js with npm for real portal OTP email delivery.
- Optional: Docker, messaging-provider accounts and TallyPrime.

### Clone and install

```bash
git clone https://github.com/arnavgrover60-hash/Finacia_budget_planner.git
cd Finacia_budget_planner

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

npm install
```

On Windows PowerShell, activate the environment with:

```powershell
.\.venv\Scripts\Activate.ps1
```

If you already have the project locally, open that folder rather than cloning another copy.

### Configure and start locally

In the activated macOS/Linux terminal:

```bash
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export FLASK_DEBUG=0
python app.py
```

Open **http://127.0.0.1:5001** and create a staff account.

The command above generates a temporary local secret for that shell. For a persistent deployment, generate a secret once and keep it in the hosting environment so restarts do not unexpectedly invalidate sessions.

By default, SQLite uses `instance/database.db`. A fresh checkout does not contain a pre-populated database. Startup creates the tables, but it does not automatically add demo customers.

### Load demonstration data

1. Register and sign in with a dedicated demo account.
2. Open the **Tally** page.
3. Choose its demo-import flow without supplying XML.
4. Inspect the dashboard, customers, loans, tasks and reports.

**Demo import resets the selected account's customer/loan demonstration data and related work items. Use a disposable demo account, not an account holding real records.** Keep messaging providers unconfigured for a simulation-only walkthrough.

## Configuration

The application reads process environment variables. There is no automatic `.env` loader in the current code; export variables in the shell or configure them in the hosting service.

### Core application settings

| Variable | Default / purpose |
|---|---|
| `SECRET_KEY` | Set a strong, stable private value; the code's development fallback must be replaced for deployment |
| `DATABASE_URL` | Defaults to `sqlite:///database.db`; Docker defaults to `sqlite:////data/database.db` |
| `HOST` | `127.0.0.1` for the direct Python launcher |
| `PORT` | `5001` for direct Python; `8080` in Docker |
| `FLASK_DEBUG` | `0`; keep disabled for deployment |
| `INBOUND_TOKEN` | Shared token checked on the inbound webhook when configured |
| `NODE_BIN` | Node executable used by the portal mail bridge; defaults to `node` |
| `PASSWORD_MIN_LENGTH` | Default password minimum: 8 |
| `LOCKOUT_THRESHOLD`, `LOCKOUT_MINUTES` | Default failed-login threshold 5; lockout window 15 minutes |
| `SESSION_MINUTES` | Intended session lifetime setting; default 120 |
| `COOKIE_SECURE` | Intended HTTPS cookie control; validate effective Flask configuration |
| `TRUST_PROXY` | Controls trust of forwarded client-IP information; configure only behind a trusted proxy |

### Messaging providers

| Channel | Configuration |
|---|---|
| SMS through Twilio | `SMS_PROVIDER=twilio`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` |
| SMS through Fast2SMS | `SMS_PROVIDER=fast2sms`, `FAST2SMS_API_KEY` |
| SMS through MSG91 | `SMS_PROVIDER=msg91`, `MSG91_AUTH_KEY`, `MSG91_TEMPLATE_ID` |
| WhatsApp through Meta | `WA_PROVIDER=meta`, `META_WA_TOKEN`, `META_WA_PHONE_ID` |
| WhatsApp through Twilio | `WA_PROVIDER=twilio`, Twilio account credentials and `TWILIO_WA_FROM` |
| Reminder email | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` |
| Portal OTP email | Same SMTP variables through Nodemailer; also accepts `SMTP_SERVICE` and `SMTP_SECURE` |

The Python reminder mailer uses SMTP STARTTLS, with port 587 as its default. The portal's Nodemailer bridge additionally supports implicit TLS. Choose compatible settings if both email paths use the same environment.

Leaving provider selectors and SMTP settings unset gives a local demonstration flow. Selecting a live provider with incomplete credentials can produce failures rather than simulation. Provider accounts, approved senders/templates, current API compatibility and usage charges are external requirements.

Never place real passwords, access tokens, customer databases or private financial exports in the repository.

## Docker and deployment

Build and run the supplied container:

```bash
docker build -t finacia-budget-planner .
docker volume create finacia-data

export SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

docker run --rm --name finacia \
  -p 8080:8080 \
  -e SECRET_KEY \
  -v finacia-data:/data \
  finacia-budget-planner
```

Open **http://localhost:8080**.

The image includes Python, Node.js, npm and application dependencies. It runs Gunicorn as a non-root user, with one worker and eight threads by default. SQLite is stored under `/data`; keep that location on persistent storage.

[fly.toml](fly.toml) is a deployment starting point, not evidence of a running hosted instance. Update its application name, configure secrets and provision the volume before use. Its current configuration allows the machine to stop when idle, so it cannot guarantee timely reminders.

For an unattended deployment:

- Keep the application or a dedicated scheduler running.
- Correct and validate the background job's Flask application context.
- Keep a single scheduler owner to avoid duplicate jobs across workers/replicas.
- Configure server timezone explicitly and test the sending-hour behaviour.
- Use persistent database storage and preserve uploaded branding assets, currently stored under the application's instance directory.
- Verify HTTPS, effective cookie/session settings, provider delivery and backup restoration.
- Remember that a cloud container's `localhost:9000` is not the TallyPrime instance on your personal computer.

## Important routes

| Route | Purpose |
|---|---|
| `/`, `/register`, `/login` | Landing page and staff authentication |
| `/dashboard` | Business overview |
| `/customers` | Customer list and management |
| `/customers/<id>` | Loans, payments and customer detail |
| `/tally` | Live, pasted-XML and demonstration import |
| `/reminders` | Reminder outbox |
| `/tasks` | Follow-ups and extension decisions |
| `/inbound` | Inbound-message simulator |
| `/webhook/inbound` | Generic incoming-message endpoint |
| `/search`, `/api/search` | Supported text queries; JSON search endpoint |
| `/reports` | Downloads and collection summary |
| `/settings`, `/security` | Business configuration and account controls |
| `/portal/` | Customer OTP entry |
| `/portal/dashboard` | Customer's EMI overview |
| `/portal/payments` | Receipts and payment-claim history |
| `/portal/profile` | Contact details and change requests |
| `/portal/statement.pdf` | Customer statement download |

Authenticated JSON POST requests use the same session and CSRF protections as the web application. The inbound webhook is a separate integration surface and needs its own access controls.

## Repository guide

| Path | Responsibility |
|---|---|
| [app.py](app.py) | Staff routes, registration/login, orchestration and scheduler registration |
| [models.py](models.py) | Database entities, relationships and schedule helpers |
| [engine.py](engine.py) | Reminder selection, composition, daily heartbeat and feedback flags |
| [channels.py](channels.py) | SMS, WhatsApp and SMTP adapters |
| [ai.py](ai.py) | Explainable heuristics and dashboard totals |
| [nlq.py](nlq.py) | Text-query parsing and filters |
| [inbound.py](inbound.py) | Reply parsing, tasks, payments and extension decisions |
| [reports.py](reports.py) | Collection exports and PDF generation |
| [security.py](security.py) | Authentication helpers, CSRF, audit events and headers |
| [schema.py](schema.py) | Lightweight schema updates |
| [seed_demo.py](seed_demo.py) | Disposable demonstration dataset |
| [branding.py](branding.py) | Brand colours and uploaded PNG logos |
| [i18n.py](i18n.py), [ui_i18n.py](ui_i18n.py) | Reminder messages and interface translations |
| [customer_portal/](customer_portal/) | Customer blueprint and templates |
| [services/tally.py](services/tally.py) | Tally XML adapter |
| [services/nodemailer_mail.js](services/nodemailer_mail.js) | Portal OTP email bridge |
| [templates/](templates/), [static/](static/) | Staff pages, styling, scripts and PWA assets |
| [screenshots/](screenshots/) | Existing portal screenshots |
| [tests/test_smoke.py](tests/test_smoke.py) | End-to-end Flask smoke checks |
| [Dockerfile](Dockerfile), [entrypoint.sh](entrypoint.sh), [fly.toml](fly.toml) | Container and hosting configuration |

The repository also includes a [project PDF](Smart_EMI_Reminder_Mini_Project.key.pdf) and [presentation](Smart_EMI_Reminder_Presentation.pptx).

## Testing and outcomes

### Run the existing smoke test

From the activated Python environment, in a development shell with real messaging credentials unset:

```bash
python tests/test_smoke.py
```

The script uses a temporary SQLite database and Flask's test client. No pytest installation is required. Preserve the repository's static assets, including PNG icons, when copying it for testing.

**Verification on 27 December 2026:** the existing smoke script completed successfully with **45 checks passed** against a temporary copy of the repository source, using Python 3.14 and no configured live messaging providers.

The checks cover:

- Registration, valid/invalid login and password policy.
- CSRF rejection and selected response headers.
- Password changes, two-factor setup/challenge and session revocation.
- Customer portal access, demo OTP login and authenticated pages.
- Payment claims, extension requests and duplicate-extension handling.
- Receipt views, payment history and customer statement downloads.
- Theme persistence, interface language changes and branding uploads.
- PWA assets, staff-page rendering and styled error pages.

These are application smoke checks, not a full security audit, load test or live integration certification. Live SMS/WhatsApp/email delivery, Tally voucher acceptance, Docker deployment and timed background execution were not exercised in this verification.

### Demonstrable project outcomes

| Outcome | Observable result |
|---|---|
| Centralised repayment view | One dashboard aggregates pending, upcoming and overdue EMIs |
| Structured loan tracking | Each loan has a monthly schedule with payment status and remaining balance |
| Collection follow-up | Reminders are logged and customer requests become actionable tasks |
| Customer self-service | Borrowers view their own dues, receipts, statements and requests |
| Payment accountability | Staff payment entries produce numbered receipts and update reports |
| Explainable prioritisation | Risk indicators include reasons based on existing records |
| Portable reporting | Collection data can be exported as CSV/XLSX and statements as PDF |
| Repeatable demonstration | A demo dataset and smoke-test script support presentation and verification |

No measured reduction in defaults, increase in collections, prediction accuracy or production user count is claimed by this repository.

### Suggested project demonstration

1. Register a disposable business account.
2. Load demo data from the Tally page.
3. Explain the dashboard totals and the customer risk list.
4. Open a customer and inspect the loan schedule.
5. Run a manual reminder with providers unset; inspect simulated statuses.
6. Sign in to the portal with that customer's stored email and the displayed demo OTP.
7. Submit a payment claim and an extension request.
8. Return to staff pages, inspect tasks and record a verified demonstration payment.
9. Open the customer's receipt and export a statement or collection report.
10. Show the light/dark themes, translations and optional account security controls.

## Current limitations

1. **Payment settlement is not verified automatically.** A UPI QR opens a payment flow but does not confirm bank settlement. Inbound “Paid” currently records a payment before external verification, unlike a portal claim.
2. **The scheduler needs additional runtime work.** APScheduler registers a callback that queries Flask-SQLAlchemy without explicitly establishing an application context. Correct that callback before relying on automatic reminders. The 09:00 catch-up rule may also pre-empt a later preferred hour.
3. **Messaging is integration-dependent.** “Configured” badges check environment-variable presence, not credential validity or delivery. The Meta adapter currently hard-codes Graph API v19.0; verify provider compatibility before enabling it.
4. **Tally import is a prototype mapping.** Imported balances generate a fixed six-month starter schedule with simplified instalments. Reconcile those terms against the actual loan agreement; this is not a full accounting synchronisation engine.
5. **Risk and search are rule-based.** There is no trained prediction model, external LLM or validated accuracy benchmark. Suggested reminder hours are not automatically applied per customer.
6. **Money handling is simplified.** Amounts use floating-point fields with rounding; UPI link amounts are formatted to whole rupees. Exact monetary handling and reconciliation need further work.
7. **Deployment controls need validation.** Public registration, demo OTP display when SMTP is absent, and optional webhook-token enforcement are development-oriented behaviours. Some Flask cookie/session values are set using `setdefault`, which may leave pre-existing Flask defaults unchanged.
8. **Background and integration behaviour is not covered by the smoke result.** The generic webhook accepts common flat message fields; complete provider-specific payload handling, signature validation and delivery callbacks are not implemented.
9. **Portal identity and storage need production design.** Portal lookup selects an enabled customer by email across accounts; duplicate emails across businesses need explicit handling. SQLite, in-process scheduling and additive schema updates target a small deployment.
10. **Offline support is limited to presentation assets.** Authenticated financial pages and exports are not cached for offline use. The PDF writer also uses a basic Latin-1 font path, so full multilingual PDF output is not supported.

## Future development

These are proposed improvements, not completed features:

- Verify payments through a payment-gateway or bank-confirmation workflow before updating balances.
- Use decimal monetary values, accurate paise in UPI links and formal reconciliation.
- Introduce a dedicated job queue with application context, retries, idempotency and timezone-aware scheduling.
- Add complete provider webhook adapters, signature checks and delivery-status tracking.
- Replace starter Tally schedules with validated loan mappings and reconciled voucher handling.
- Add versioned database migrations, PostgreSQL support and tested backup/restore procedures.
- Make customer portal identity business-specific and add staff roles/permissions.
- Evaluate any future prediction model against real, consented data before publishing accuracy claims.
- Expand tests for financial calculations, tenant boundaries, scheduling and integration failures.
- Add household budget categories, income/expense tracking and savings goals if the project expands beyond EMI collections.

## Project ownership and reuse

Maintained by [Arnav Grover](https://github.com/arnavgrover60-hash).

No standalone `LICENSE` file is present in this repository. Confirm reuse and distribution permissions with the repository owner rather than assuming an open-source licence.
