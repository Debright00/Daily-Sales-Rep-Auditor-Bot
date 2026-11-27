"""
AI Sales Rep Auditor & Daily 9:00 PM Revenue Summary Bot  (#S2)

Reads a chat log (Google Sheet published as CSV, or a local CSV),
builds an Owner Audit Summary, and sends it to Telegram every day at 9:00 PM WAT.

Usage:
    python audit_bot.py --dry-run     # print the message only (good for testing)
    python audit_bot.py --now         # send to Telegram immediately
    python audit_bot.py               # stay running; send daily at 9:00 PM WAT
"""
import argparse
import csv
import io
import os
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

TZ = ZoneInfo("Africa/Lagos")  # WAT
SLOW_REPLY_FLAG_MINUTES = 30   # rep average above this gets flagged

# --- Config (set as environment variables, never hard-code your token) ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SHEET_CSV_URL = os.getenv("SHEET_CSV_URL", "")  # Google Sheet export link
LOCAL_CSV = os.path.join(os.path.dirname(__file__), "sample_chats.csv")


def load_rows():
    """Load rows from the Google Sheet (if SHEET_CSV_URL is set) or the local CSV."""
    if SHEET_CSV_URL:
        resp = requests.get(SHEET_CSV_URL, timeout=20)
        resp.raise_for_status()
        text = resp.text
    else:
        with open(LOCAL_CSV, encoding="utf-8-sig") as f:
            text = f.read()

    reader = csv.DictReader(io.StringIO(text))
    # Normalise headers: "First Message" / " first_message " -> "first_message"
    reader.fieldnames = [h.strip().lower().replace(" ", "_") for h in reader.fieldnames]

    required = {"customer", "rep", "first_message", "first_reply",
                "status", "amount_ngn", "potential_ngn"}
    missing = required - set(reader.fieldnames)
    if missing:
        raise SystemExit(
            f"Your sheet is missing columns: {sorted(missing)}\n"
            f"Columns found: {reader.fieldnames}"
        )

    rows = []
    for r in reader:
        fmt = "%Y-%m-%d %H:%M"
        first_msg = datetime.strptime(r["first_message"].strip(), fmt)
        first_reply = datetime.strptime(r["first_reply"].strip(), fmt)
        rows.append({
            "customer": r["customer"].strip(),
            "rep": r["rep"].strip(),
            "status": r["status"].strip(),
            "amount": int(float(r["amount_ngn"] or 0)),
            "potential": int(float(r["potential_ngn"] or 0)),
            "reply_min": int((first_reply - first_msg).total_seconds() // 60),
        })
    return rows


def naira(n):
    return f"₦{n:,.0f}"


def fmt_minutes(m):
    m = round(m)
    if m < 60:
        return f"{m}m"
    return f"{m // 60}h {m % 60:02d}m"


def build_summary(rows):
    closed = [r for r in rows if r["status"] == "Closed Sale"]
    ignored = [r for r in rows if r["status"] == "Ignored Lead"]
    lost = [r for r in rows if r["status"] == "Lost - Slow Reply"]

    revenue = sum(r["amount"] for r in closed)
    missed_value = sum(r["potential"] for r in ignored + lost)
    times = [r["reply_min"] for r in rows]
    avg_all = sum(times) / len(times)
    conversion = len(closed) / len(rows) * 100

    # Per-rep response speed
    by_rep = defaultdict(list)
    for r in rows:
        by_rep[r["rep"]].append(r["reply_min"])
    rep_stats = sorted(
        ((rep, sum(t) / len(t), len(t)) for rep, t in by_rep.items()),
        key=lambda x: x[1],
    )

    today = datetime.now(TZ).strftime("%a, %d %b %Y")
    lines = [
        "📊 OWNER AUDIT SUMMARY",
        f"🗓 {today} • 9:00 PM WAT",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "💰 REVENUE",
        f"• Total revenue: {naira(revenue)}",
        f"• Closed sales: {len(closed)} of {len(rows)} chats ({conversion:.0f}% conversion)",
        "",
        "🚨 MISSED LEADS",
        f"• Ignored leads (2h+ wait): {len(ignored)}",
        f"• Lost to slow replies: {len(lost)}",
        f"• Estimated revenue missed: {naira(missed_value)}",
    ]
    for r in ignored + lost:
        lines.append(f"   – {r['customer']} ({r['rep']}): {fmt_minutes(r['reply_min'])} wait, {naira(r['potential'])}")

    lines += ["", "⏱ REP RESPONSE SPEED", f"• Team average: {fmt_minutes(avg_all)}"]
    for rep, avg, n in rep_stats:
        flag = " 🚩 TOO SLOW" if avg > SLOW_REPLY_FLAG_MINUTES else " ✅"
        lines.append(f"   – {rep}: {fmt_minutes(avg)} avg over {n} chats{flag}")

    slowest = max(rows, key=lambda r: r["reply_min"])
    lines += [
        "",
        f"⚠️ Slowest reply: {slowest['rep']} to {slowest['customer']} ({fmt_minutes(slowest['reply_min'])})",
        "",
        f"👉 Action: coach {rep_stats[-1][0]} on reply speed; follow up ignored leads tomorrow morning.",
    ]
    return "\n".join(lines)


def send_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID first.")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    resp = requests.post(url, data={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=20)
    resp.raise_for_status()
    print("Sent to Telegram at", datetime.now(TZ).strftime("%H:%M:%S WAT"))


def run_job():
    message = build_summary(load_rows())
    send_telegram(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="print the summary, don't send")
    parser.add_argument("--now", action="store_true", help="send immediately")
    args = parser.parse_args()

    if args.dry_run:
        print(build_summary(load_rows()))
        return
    if args.now:
        run_job()
        return

    scheduler = BlockingScheduler(timezone=TZ)
    scheduler.add_job(run_job, CronTrigger(hour=21, minute=0, timezone=TZ), id="daily_audit")
    print("Scheduler ACTIVE: daily audit at 21:00 WAT (Africa/Lagos). Press Ctrl+C to stop.")
    print("Next run:", scheduler.get_job("daily_audit").trigger.get_next_fire_time(None, datetime.now(TZ)))
    scheduler.start()


if __name__ == "__main__":
    main()
