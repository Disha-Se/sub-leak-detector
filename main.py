import io
import json
import logging
import os
import re
import smtplib
import sqlite3
from calendar import monthrange
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from typing import Literal, Optional

import httpx
import pandas as pd
import pdfplumber
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("subleak")

DB_PATH = "subscriptions_v3.db"

# Fallback FX rates to INR (refreshed live on startup when online)
FX_TO_INR = {
    "INR": 1.0,
    "USD": 85.0,
    "EUR": 91.5,
    "GBP": 108.0,
}

CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
}

CANCEL_LINKS = {
    "NETFLIX": "https://www.netflix.com/cancelplan",
    "SPOTIFY": "https://www.spotify.com/account/subscription/",
    "AMAZON PRIME": "https://www.amazon.in/mc/pipelines/cancellation",
    "PRIME": "https://www.amazon.in/mc/pipelines/cancellation",
    "YOUTUBE": "https://www.youtube.com/paid_memberships",
    "APPLE": "https://apps.apple.com/account/subscriptions",
    "ICLOUD": "https://apps.apple.com/account/subscriptions",
    "GOOGLE": "https://play.google.com/store/account/subscriptions",
    "CHATGPT": "https://chatgpt.com/#settings/Subscription",
    "OPENAI": "https://chatgpt.com/#settings/Subscription",
    "ADOBE": "https://account.adobe.com/plans",
    "CANVA": "https://www.canva.com/settings/billing-and-teams",
    "NOTION": "https://www.notion.so/my-account",
    "HOTSTAR": "https://www.hotstar.com/in/mypage",
    "DISNEY": "https://www.hotstar.com/in/mypage",
    "LINKEDIN": "https://www.linkedin.com/mypreferences/d/manage-subscription",
    "MICROSOFT": "https://account.microsoft.com/services",
}


# --- Live FX Rate Sync ---
def refresh_fx_rates():
    try:
        resp = httpx.get("https://open.er-api.com/v6/latest/INR", timeout=4.0)
        if resp.status_code == 200:
            rates = resp.json().get("rates", {})
            for code in ["USD", "EUR", "GBP"]:
                if rates.get(code):
                    FX_TO_INR[code] = round(1.0 / float(rates[code]), 2)
            logger.info(f"Synced live FX rates to INR: {FX_TO_INR}")
    except Exception as exc:
        logger.warning(f"Using fallback FX rates (offline or API unavailable): {exc}")


# --- Database Setup ---
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                amount REAL NOT NULL,
                currency TEXT NOT NULL DEFAULT 'INR',
                cycle TEXT NOT NULL,
                category TEXT NOT NULL,
                next_renewal TEXT NOT NULL,
                split_ways INTEGER NOT NULL DEFAULT 1,
                is_trial INTEGER NOT NULL DEFAULT 0,
                payment_method TEXT NOT NULL DEFAULT 'UPI AutoPay',
                last_used TEXT,
                notes TEXT DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('monthly_budget_inr', '2500')"
        )


init_db()


# --- Date Helper ---
def add_billing_cycle(dt: date, cycle: str) -> date:
    if cycle == "yearly":
        try:
            return dt.replace(year=dt.year + 1)
        except ValueError:
            return dt.replace(year=dt.year + 1, day=28)
    month = dt.month + 1
    year = dt.year + (month - 1) // 12
    month = ((month - 1) % 12) + 1
    day = min(dt.day, monthrange(year, month)[1])
    return date(year, month, day)


def find_cancel_url(name: str) -> Optional[str]:
    upper = name.upper()
    for key, url in CANCEL_LINKS.items():
        if key in upper:
            return url
    return None


# --- Background Reminder Job ---
def check_upcoming_renewals() -> list[str]:
    today = date.today()
    reminders = []
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM subscriptions").fetchall()

    for r in rows:
        renewal_dt = datetime.strptime(r["next_renewal"], "%Y-%m-%d").date()
        days_left = (renewal_dt - today).days
        sym = CURRENCY_SYMBOLS.get(r["currency"], "₹")
        if 0 <= days_left <= 3:
            prefix = "TRIAL ENDING" if r["is_trial"] else "Renewal"
            msg = f"{prefix}: {r['name']} ({sym}{r['amount']}) via {r['payment_method']} in {days_left} day(s)."
            reminders.append(msg)
            logger.info(f"[AUTO-REMINDER] {msg}")

    smtp_to = os.getenv("REMINDER_EMAIL_TO")
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASS")
    if reminders and smtp_to and smtp_user and smtp_pass:
        try:
            email = EmailMessage()
            email["Subject"] = "SubLeak: Upcoming Renewals & Trial Deadlines"
            email["From"] = smtp_user
            email["To"] = smtp_to
            email.set_content("\n".join(reminders))
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
                smtp.login(smtp_user, smtp_pass)
                smtp.send_message(email)
        except Exception as exc:
            logger.error(f"Email dispatch failed: {exc}")

    return reminders


scheduler = BackgroundScheduler()
scheduler.add_job(check_upcoming_renewals, "interval", hours=24)
scheduler.add_job(refresh_fx_rates, "interval", hours=24)


@asynccontextmanager
async def lifespan(app: FastAPI):
    refresh_fx_rates()
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="SubLeak v3", lifespan=lifespan)


# --- Pydantic Schemas ---
class SubscriptionIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    amount: float = Field(..., gt=0)
    currency: Literal["INR", "USD", "EUR", "GBP"] = "INR"
    cycle: Literal["monthly", "yearly"]
    category: str = Field(default="General", max_length=50)
    next_renewal: date
    split_ways: int = Field(default=1, ge=1, le=20)
    is_trial: bool = False
    payment_method: str = Field(default="UPI AutoPay", max_length=60)
    last_used: Optional[date] = None
    notes: str = Field(default="", max_length=300)


class BudgetIn(BaseModel):
    monthly_budget_inr: float = Field(..., gt=0)


# --- Analytics & Leak Engine ---
def analyze_subscriptions(rows: list[sqlite3.Row], budget_inr: float) -> dict:
    today = date.today()
    items = []
    trials = []
    monthly_total_inr = 0.0
    category_counts = {}
    category_spend_inr = {}
    alerts = []

    # Cash-flow forecast buckets (in INR)
    cashflow = {"next_7d": 0.0, "next_30d": 0.0, "next_90d": 0.0}

    for r in rows:
        item = dict(r)
        fx = FX_TO_INR.get(item["currency"], 1.0)
        split = max(1, int(item["split_ways"]))

        full_inr = item["amount"] * fx
        my_share_inr = full_inr / split

        monthly_equiv_inr = (
            my_share_inr if item["cycle"] == "monthly" else my_share_inr / 12.0
        )
        yearly_equiv_inr = (
            my_share_inr * 12.0 if item["cycle"] == "monthly" else my_share_inr
        )

        item["symbol"] = CURRENCY_SYMBOLS.get(item["currency"], "₹")
        item["my_share_inr"] = round(my_share_inr, 2)
        item["monthly_equiv_inr"] = round(monthly_equiv_inr, 2)
        item["yearly_equiv_inr"] = round(yearly_equiv_inr, 2)
        item["cancel_url"] = find_cancel_url(item["name"])

        renewal_dt = datetime.strptime(item["next_renewal"], "%Y-%m-%d").date()
        days_left = (renewal_dt - today).days
        item["days_left"] = days_left

        # Dormancy check (unused for 30+ days)
        days_unused = None
        if item.get("last_used"):
            used_dt = datetime.strptime(item["last_used"], "%Y-%m-%d").date()
            days_unused = (today - used_dt).days
        item["days_unused"] = days_unused

        if item["is_trial"]:
            trials.append(item)
            if days_left <= 3:
                alerts.append(
                    f"Trial kill-switch: Cancel {item['name']} ({item['payment_method']}) in {max(0, days_left)} day(s) to avoid {item['symbol']}{item['amount']} charge."
                )
        else:
            monthly_total_inr += monthly_equiv_inr
            cat_label = item["category"].strip() or "General"
            category_spend_inr[cat_label] = round(
                category_spend_inr.get(cat_label, 0.0) + monthly_equiv_inr, 2
            )

            # Cash-flow timeline projection
            if 0 <= days_left <= 7:
                cashflow["next_7d"] += my_share_inr
            if 0 <= days_left <= 30:
                cashflow["next_30d"] += my_share_inr
            if 0 <= days_left <= 90:
                if item["cycle"] == "monthly":
                    # Up to 3 monthly charges in 90 days
                    occurrences = 1 + max(0, (90 - days_left) // 30)
                    cashflow["next_90d"] += my_share_inr * min(3, occurrences)
                else:
                    cashflow["next_90d"] += my_share_inr

            if days_unused is not None and days_unused >= 30:
                alerts.append(
                    f"Dormant leak: {item['name']} hasn't been used in {days_unused} days (wasting ₹{round(monthly_equiv_inr, 2)}/mo)."
                )

            if 0 <= days_left <= 7:
                alerts.append(
                    f"Upcoming renewal: {item['name']} (₹{round(my_share_inr, 2)} via {item['payment_method']}) in {days_left} day(s)."
                )
            elif days_left < 0:
                alerts.append(
                    f"Overdue date: {item['name']} ({item['next_renewal']}) — click 'Renewed' if charged."
                )

            cat_key = cat_label.lower()
            category_counts.setdefault(cat_key, []).append(item["name"])

        items.append(item)

    for cat, names in category_counts.items():
        if cat != "general" and len(names) > 1:
            alerts.append(f"Duplicate category '{cat.title()}': {', '.join(names)}.")

    if monthly_total_inr > budget_inr:
        over = round(monthly_total_inr - budget_inr, 2)
        alerts.insert(
            0,
            f"Budget exceeded by ₹{over} (Current: ₹{round(monthly_total_inr, 2)} / Cap: ₹{budget_inr}).",
        )

    breakdown = [
        {
            "category": k,
            "monthly_inr": v,
            "pct": round((v / monthly_total_inr) * 100, 1) if monthly_total_inr > 0 else 0,
        }
        for k, v in sorted(category_spend_inr.items(), key=lambda x: x[1], reverse=True)
    ]

    return {
        "subscriptions": sorted(items, key=lambda x: x["days_left"]),
        "trials": sorted(trials, key=lambda x: x["days_left"]),
        "monthly_burn_inr": round(monthly_total_inr, 2),
        "yearly_burn_inr": round(monthly_total_inr * 12, 2),
        "budget_inr": budget_inr,
        "budget_pct": round((monthly_total_inr / budget_inr) * 100, 1) if budget_inr > 0 else 0,
        "cashflow": {k: round(v, 2) for k, v in cashflow.items()},
        "category_breakdown": breakdown,
        "alerts": alerts,
        "fx_rates": FX_TO_INR,
    }


# --- API Routes ---
@app.get("/api/subscriptions")
def list_subscriptions():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM subscriptions").fetchall()
        budget_row = conn.execute(
            "SELECT value FROM settings WHERE key = 'monthly_budget_inr'"
        ).fetchone()
    budget = float(budget_row["value"]) if budget_row else 2500.0
    return analyze_subscriptions(rows, budget)


@app.post("/api/subscriptions", status_code=201)
def add_subscription(sub: SubscriptionIn):
    last_used_str = sub.last_used.isoformat() if sub.last_used else date.today().isoformat()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO subscriptions (
                name, amount, currency, cycle, category, next_renewal,
                split_ways, is_trial, payment_method, last_used, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sub.name.strip(),
                sub.amount,
                sub.currency,
                sub.cycle,
                sub.category.strip() or "General",
                sub.next_renewal.isoformat(),
                sub.split_ways,
                1 if sub.is_trial else 0,
                sub.payment_method.strip() or "UPI AutoPay",
                last_used_str,
                sub.notes.strip(),
            ),
        )
    return {"message": "Subscription added"}


@app.put("/api/subscriptions/{sub_id}")
def update_subscription(sub_id: int, sub: SubscriptionIn):
    with get_db() as conn:
        cur = conn.execute(
            """
            UPDATE subscriptions
            SET name = ?, amount = ?, currency = ?, cycle = ?, category = ?,
                next_renewal = ?, split_ways = ?, is_trial = ?,
                payment_method = ?, notes = ?
            WHERE id = ?
            """,
            (
                sub.name.strip(),
                sub.amount,
                sub.currency,
                sub.cycle,
                sub.category.strip() or "General",
                sub.next_renewal.isoformat(),
                sub.split_ways,
                1 if sub.is_trial else 0,
                sub.payment_method.strip() or "UPI AutoPay",
                sub.notes.strip(),
                sub_id,
            ),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Subscription not found")
    return {"message": "Updated"}


@app.patch("/api/subscriptions/{sub_id}/renew")
def mark_renewed(sub_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Subscription not found")
        current_dt = datetime.strptime(row["next_renewal"], "%Y-%m-%d").date()
        base_dt = max(current_dt, date.today())
        new_dt = add_billing_cycle(base_dt, row["cycle"])
        conn.execute(
            "UPDATE subscriptions SET next_renewal = ?, is_trial = 0 WHERE id = ?",
            (new_dt.isoformat(), sub_id),
        )
    return {"next_renewal": new_dt.isoformat()}


@app.patch("/api/subscriptions/{sub_id}/used")
def mark_used_today(sub_id: int):
    today_str = date.today().isoformat()
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE subscriptions SET last_used = ? WHERE id = ?",
            (today_str, sub_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Subscription not found")
    return {"last_used": today_str}


@app.patch("/api/subscriptions/{sub_id}/convert-trial")
def convert_trial_to_paid(sub_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Subscription not found")
        next_date = add_billing_cycle(date.today(), row["cycle"]).isoformat()
        conn.execute(
            "UPDATE subscriptions SET is_trial = 0, next_renewal = ? WHERE id = ?",
            (next_date, sub_id),
        )
    return {"message": "Converted to active paid subscription"}


@app.delete("/api/subscriptions/{sub_id}")
def delete_subscription(sub_id: int):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Subscription not found")
    return {"message": "Deleted"}


@app.post("/api/settings/budget")
def update_budget(payload: BudgetIn):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('monthly_budget_inr', ?)",
            (str(payload.monthly_budget_inr),),
        )
    return {"message": "Budget updated"}


@app.post("/api/reminders/test")
def trigger_reminder_check():
    reminders = check_upcoming_renewals()
    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "triggered_count": len(reminders),
        "reminders": reminders,
    }


# --- Calendar (.ics) & Backup Export/Import ---
@app.get("/api/export/calendar.ics")
def export_calendar_ics():
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM subscriptions").fetchall()

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SubLeak//Subscription Renewal Calendar//EN",
        "CALSCALE:GREGORIAN",
    ]
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")

    for r in rows:
        dt_str = r["next_renewal"].replace("-", "")
        sym = CURRENCY_SYMBOLS.get(r["currency"], "₹")
        kind = "FREE TRIAL ENDS" if r["is_trial"] else "Subscription Renewal"
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:subleak-{r['id']}-{dt_str}@subleak.local",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{dt_str}",
            f"SUMMARY:{kind}: {r['name']} ({sym}{r['amount']})",
            f"DESCRIPTION:Payment: {r['payment_method']} | Category: {r['category']} | Split: {r['split_ways']}x",
            "BEGIN:VALARM",
            "TRIGGER:-P2D",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{r['name']} renews in 2 days!",
            "END:VALARM",
            "END:VEVENT",
        ])

    lines.append("END:VCALENDAR")
    return Response(
        content="\r\n".join(lines),
        media_type="text/calendar",
        headers={"Content-Disposition": "attachment; filename=subleak_renewals.ics"},
    )


@app.get("/api/export/backup.json")
def export_backup_json():
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM subscriptions").fetchall()]
        budget = conn.execute(
            "SELECT value FROM settings WHERE key = 'monthly_budget_inr'"
        ).fetchone()
    payload = {
        "exported_at": datetime.now().isoformat(),
        "monthly_budget_inr": float(budget["value"]) if budget else 2500.0,
        "subscriptions": rows,
    }
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=subleak_backup.json"},
    )


@app.post("/api/import/backup")
async def import_backup_json(file: UploadFile = File(...)):
    try:
        raw = await file.read()
        data = json.loads(raw.decode("utf-8"))
        subs = data.get("subscriptions", [])
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON backup file")

    with get_db() as conn:
        if "monthly_budget_inr" in data:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('monthly_budget_inr', ?)",
                (str(data["monthly_budget_inr"]),),
            )
        for s in subs:
            conn.execute(
                """
                INSERT INTO subscriptions (
                    name, amount, currency, cycle, category, next_renewal,
                    split_ways, is_trial, payment_method, last_used, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s["name"],
                    float(s["amount"]),
                    s.get("currency", "INR"),
                    s.get("cycle", "monthly"),
                    s.get("category", "General"),
                    s["next_renewal"],
                    int(s.get("split_ways", 1)),
                    int(s.get("is_trial", 0)),
                    s.get("payment_method", "UPI AutoPay"),
                    s.get("last_used") or date.today().isoformat(),
                    s.get("notes", ""),
                ),
            )
    return {"imported_count": len(subs)}


# --- Fuzzy Merchant Normalizer & CSV / PDF Scanner ---
def normalize_merchant(raw_desc: str) -> str:
    text = raw_desc.upper().strip()
    text = re.sub(r"^(UPI[-/]|POS[-/]|ACH[-/]|SI[-/])", "", text)
    text = re.sub(r"\.(COM|IN|ORG|NET)\b", "", text)
    text = re.sub(r"\b(MUMBAI|BANGALORE|DELHI|INDIA|SUBSCRIPTION|ORDER|#?\d+)\b", "", text)
    text = re.sub(r"[^A-Z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or raw_desc.upper().strip()


def guess_category(merchant: str) -> str:
    m = merchant.upper()
    if any(k in m for k in ["SPOTIFY", "APPLE MUSIC", "GAANA", "WYNK"]):
        return "Music"
    if any(k in m for k in ["NETFLIX", "PRIME", "YOUTUBE", "HOTSTAR", "DISNEY"]):
        return "Entertainment"
    if any(k in m for k in ["ICLOUD", "GOOGLE ONE", "DROPBOX"]):
        return "Cloud Storage"
    if any(k in m for k in ["CHATGPT", "OPENAI", "NOTION", "CANVA", "ADOBE", "MICROSOFT"]):
        return "Productivity"
    if any(k in m for k in ["GYM", "CULT", "STRAVA"]):
        return "Fitness"
    return "General"


def extract_rows_from_pdf(content: bytes, password: Optional[str] = None) -> pd.DataFrame:
    records = []
    try:
        with pdfplumber.open(io.BytesIO(content), password=password or None) as pdf:
            for page in pdf.pages:
                tables = page.extract_tables()
                for tbl in tables:
                    for row in tbl:
                        if not row or len(row) < 2:
                            continue
                        cleaned = [c.strip() if c else "" for c in row]
                        # Find first numeric amount token in the row
                        amt_val = None
                        for cell in reversed(cleaned):
                            num_str = re.sub(r"[^\d.]", "", cell)
                            if num_str and num_str.count(".") <= 1:
                                try:
                                    val = float(num_str)
                                    if val > 0:
                                        amt_val = val
                                        break
                                except ValueError:
                                    pass
                        desc_val = max(cleaned, key=len)
                        if amt_val and len(desc_val) >= 3:
                            records.append({"description": desc_val, "amount": amt_val})
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Could not read PDF (if password-protected, enter PDF password): {exc}",
        )
    if not records:
        raise HTTPException(status_code=400, detail="No transaction rows found in PDF.")
    return pd.DataFrame(records)


@app.post("/api/scan-statement")
async def scan_statement(
    file: UploadFile = File(...),
    pdf_password: Optional[str] = Form(default=None),
):
    fname = (file.filename or "").lower()
    content = await file.read()

    if fname.endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(content))
        except Exception:
            raise HTTPException(status_code=400, detail="Could not parse CSV file")
    elif fname.endswith(".pdf"):
        df = extract_rows_from_pdf(content, pdf_password)
    else:
        raise HTTPException(status_code=400, detail="Upload a .csv or .pdf statement file")

    df.columns = [str(c).strip().lower() for c in df.columns]
    desc_col = next((c for c in df.columns if "desc" in c or "merchant" in c or "narration" in c), None)
    amt_col = next((c for c in df.columns if "amount" in c or "debit" in c), None)
    date_col = next((c for c in df.columns if "date" in c), None)

    if not desc_col or not amt_col:
        raise HTTPException(
            status_code=400,
            detail="Statement must contain Description/Merchant and Amount columns.",
        )

    df[amt_col] = pd.to_numeric(df[amt_col], errors="coerce").abs()
    df = df.dropna(subset=[desc_col, amt_col])
    df["clean_merchant"] = df[desc_col].astype(str).apply(normalize_merchant)

    if date_col:
        df["parsed_date"] = pd.to_datetime(df[date_col], errors="coerce")
        df = df.sort_values("parsed_date")

    known_keywords = [
        "NETFLIX", "SPOTIFY", "AMAZON PRIME", "YOUTUBE", "APPLE", "GOOGLE",
        "ICLOUD", "CHATGPT", "OPENAI", "ADOBE", "CANVA", "NOTION", "HOTSTAR",
        "DISNEY", "GYM", "MICROSOFT", "DROPBOX", "LINKEDIN"
    ]

    candidates = []
    default_next_date = (date.today() + timedelta(days=30)).isoformat()

    for merchant, group in df.groupby("clean_merchant"):
        count = len(group)
        is_known = any(k in merchant for k in known_keywords)
        if count < 2 and not is_known:
            continue

        amounts = group[amt_col].tolist()
        first_amt = float(amounts[0])
        latest_amt = float(amounts[-1])

        price_hike = None
        if count >= 2 and latest_amt > first_amt:
            diff = round(latest_amt - first_amt, 2)
            pct = round(((latest_amt - first_amt) / first_amt) * 100, 1)
            price_hike = f"Price hike: ₹{first_amt} → ₹{latest_amt} (+₹{diff} / +{pct}%)"

        next_est_date = default_next_date
        if date_col and group["parsed_date"].notna().any():
            last_dt = group["parsed_date"].dropna().iloc[-1].date()
            next_est_date = (last_dt + timedelta(days=30)).isoformat()

        candidates.append({
            "merchant": merchant.title(),
            "occurrences": count,
            "latest_amount": round(latest_amt, 2),
            "suggested_category": guess_category(merchant),
            "suggested_renewal": next_est_date,
            "reason": "Known brand" if is_known else "Recurring charge",
            "price_hike": price_hike,
        })

    return {"detected": candidates}

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


@app.get("/")
def serve_home():
    return FileResponse(str(BASE_DIR / "index.html"))
