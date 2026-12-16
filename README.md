# SubLeak — Subscription, Trial & Mandate Intelligence

SubLeak is a lightweight, full-stack subscription and recurring-expense tracker built with **Python (FastAPI + SQLite + Pandas)** and **Vanilla HTML/CSS/JS**. It helps users uncover forgotten free trials, silent price hikes, duplicate category plans, and dormant subscriptions from manual entries or bank/card statements (`.csv` and `.pdf`).

---

## Key Features

- **Free Trial Kill-Switch:** Track free trials separately from active paid spend with live countdown banners, direct cancellation deep-links, and one-click conversion to paid plans.
- **Multi-Currency & Split Plan Calculator:** Log subscriptions in `INR`, `USD`, `EUR`, or `GBP` (with daily live exchange-rate sync to INR and offline fallback) and divide shared family/team plans (`1x`–`20x`) to calculate your exact personal share.
- **Smart Statement Scanner (CSV & PDF):** Upload bank or credit card statements (including password-protected PDFs via `pdfplumber`) to automatically normalize messy merchant names, detect recurring charges, flag price hikes, and import plans in one click.
- **Leak & Dormancy Radar:**
  - Flags upcoming renewals within 7 days and overdue billing dates.
  - Detects overlapping subscriptions in the same category (e.g., multiple music or cloud plans).
  - Tracks **"Last Used"** timestamps and flags subscriptions untouched for 30+ days.
- **30 / 60 / 90-Day Cash-Flow Timeline & Budget Cap:** Set a monthly subscription budget cap with a live progress bar, category spend breakdown, and projected cash outflows across 7, 30, and 90 days.
- **Calendar Sync & Data Portability:** Export renewal dates with 2-day alarms directly to Google/Apple Calendar (`.ics`), or export/restore full backups in `.json`.
- **Automated Renewal Reminders:** Background daily checks via `APScheduler` (with optional SMTP email alerts).

---

## Tech Stack

- **Backend:** Python 3.11+, FastAPI, Uvicorn, SQLite3, Pydantic
- **Data & Parsing:** Pandas, pdfplumber, httpx
- **Background Jobs:** APScheduler
- **Frontend:** HTML5, CSS3, Vanilla JavaScript (Fetch API)

---

## Project Structure

```text
sub-leak-detector/
├── main.py                 # FastAPI backend, SQLite layer, analytics & statement scanner
├── requirements.txt        # Python dependencies
├── Procfile                # Production start command for cloud deployment
├── sample_statement.csv    # Sample bank statement for testing CSV imports & price hikes
└── static/
    └── index.html          # Single-page interactive dashboard
```

---

## Local Setup & Installation

### 1. Open the project folder
```bash
cd sub-leak-detector
```

### 2. Create and activate a virtual environment

**Windows:**
```bash
python -m venv venv
venv\Scripts\activate
```

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
```

### 3. Install dependencies
```bash
pip install -r requirements.txt
```

### 4. Run the development server
```bash
uvicorn main:app --reload --port 8000
```

Open **`http://127.0.0.1:8000`** in your browser to use the app, or visit **`http://127.0.0.1:8000/docs`** for the interactive Swagger API documentation.

---

## Testing with Sample Data

1. Start the local server and open `http://127.0.0.1:8000`.
2. In the **Smart Statement Scanner (CSV / PDF)** card, upload `sample_statement.csv`.
3. Click **Scan Statement** to preview detected recurring subscriptions, price-hike alerts (such as Netflix increasing from ₹499 to ₹649), and suggested categories.
4. Click **+ Track** on any detected item to add it straight to your dashboard.

---

## Optional: Email Reminder Configuration

To enable automated email notifications when a subscription or free trial is within 3 days of renewal, set the following environment variables before starting the server:

**macOS / Linux:**
```bash
export REMINDER_EMAIL_TO="you@example.com"
export SMTP_USER="your_gmail@gmail.com"
export SMTP_PASS="your_gmail_app_password"
```

**Windows (Command Prompt):**
```cmd
set REMINDER_EMAIL_TO=you@example.com
set SMTP_USER=your_gmail@gmail.com
set SMTP_PASS=your_gmail_app_password
```

---

## API Endpoints Overview

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/subscriptions` | Fetch all subscriptions, trials, burn metrics, cash-flow forecast, and leak alerts |
| `POST` | `/api/subscriptions` | Add a new subscription or free trial |
| `PUT` | `/api/subscriptions/{id}` | Update an existing subscription |
| `PATCH` | `/api/subscriptions/{id}/renew` | Advance `next_renewal` forward by one billing cycle |
| `PATCH` | `/api/subscriptions/{id}/used` | Log today's date as `last_used` |
| `PATCH` | `/api/subscriptions/{id}/convert-trial` | Convert a free trial into an active paid subscription |
| `DELETE` | `/api/subscriptions/{id}` | Remove a subscription or cancel a trial |
| `POST` | `/api/scan-statement` | Scan an uploaded `.csv` or `.pdf` statement for recurring charges & price hikes |
| `POST` | `/api/settings/budget` | Update the monthly INR budget cap |
| `POST` | `/api/reminders/test` | Manually trigger the upcoming renewal check |
| `GET` | `/api/export/calendar.ics` | Download an `.ics` calendar file with 2-day renewal reminders |
| `GET` | `/api/export/backup.json` | Download a JSON backup of all tracked subscriptions and settings |
| `POST` | `/api/import/backup` | Restore subscriptions and settings from a JSON backup file |

---

## Cloud Deployment (Render / Railway)

1. Push this repository to GitHub (make sure `venv/` and `*.db` are listed in `.gitignore`).
2. Create a `Procfile` in the root directory containing:
   ```text
   web: uvicorn main:app --host 0.0.0.0 --port $PORT
   ```
3. Create a new **Web Service** on Render or Railway connected to your repository and set the start command to:
   ```bash
   uvicorn main:app --host 0.0.0.0 --port $PORT
   ```
