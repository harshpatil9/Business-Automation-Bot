"""FastAPI backend for the Business Process Automation Bot."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import google_sync

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=True)
DB_PATH = BASE_DIR / "bot.db"
LOG_DIR = BASE_DIR / "logs"
LOG_PATH = LOG_DIR / "bot.jsonl"
SOP_PATH = BASE_DIR / "sops" / "vendor_policy.md"
INDEX_HTML = BASE_DIR / "static" / "index.html"

APPROVAL_THRESHOLD_INR = 25000.0

DRY_RUN_SAMPLES = [
    {
        "thread_id": "dry-inv-3091",
        "sender": "billing@kaverilogistics.in",
        "subject": "Invoice #KL-3091 — Freight Charges (₹31,200)",
        "snippet": "Dear Accounts Team, please find attached invoice #KL-3091 from Kaveri Logistics for ₹31,200 covering monthly warehouse freight.",
    },
    {
        "thread_id": "dry-sales-4420",
        "sender": "priya@meridianretail.co",
        "subject": "Sales Inquiry: Inventory Dashboard Automation",
        "snippet": "Hi team, Meridian Retail would like to scope an automated inventory dashboard. Our estimated budget is ₹19,500.",
    },
    {
        "thread_id": "dry-inv-3095",
        "sender": "accounts@pixelprint.in",
        "subject": "Invoice #PP-884 — Packaging Labels (₹14,800)",
        "snippet": "Hello, submitting invoice #PP-884 from PixelPrint Studio for ₹14,800 for Q4 thermal packaging labels.",
    },
]

app = FastAPI(title="Business Process Automation Bot")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_event(event: str, details: dict[str, Any] | None = None) -> None:
    """Append a structured JSONL audit record to logs/bot.jsonl."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": utc_now_iso(),
        "event": event,
        "details": details or {},
    }
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS queue_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id TEXT UNIQUE NOT NULL,
            sender TEXT NOT NULL,
            subject TEXT NOT NULL,
            snippet TEXT NOT NULL,
            entity TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            category TEXT NOT NULL,
            status TEXT NOT NULL,
            sop_note TEXT NOT NULL,
            reply_draft TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS owner_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thread_id TEXT UNIQUE NOT NULL,
            entity TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            category TEXT NOT NULL,
            status TEXT NOT NULL,
            synced_at TEXT NOT NULL
        )
        """
    )

    # Seed realistic demo data on first boot
    queue_count = cur.execute("SELECT COUNT(*) FROM queue_items").fetchone()[0]
    if queue_count == 0:
        now = utc_now_iso()
        seed_items = [
            (
                "seed-inv-2041",
                "finance@apexcloud.in",
                "Invoice #INV-2041 — Annual Cloud Hosting",
                "Please process invoice #INV-2041 from Apex Cloud Services for ₹42,500 due this cycle.",
                "Apex Cloud Services",
                42500.0,
                "Vendor Invoice",
                "Needs Approval",
                "Policy: Exceeds ₹25,000 threshold — manager review required before payment.",
                (
                    "Hi Apex Cloud Services Team,\n\n"
                    "Thank you for sending Invoice #INV-2041 for ₹42,500. "
                    "Per our vendor policy, invoices exceeding ₹25,000 require manager review before scheduling payment. "
                    "We have flagged it for approval and will share an update shortly.\n\n"
                    "Best regards,\nOperations Team"
                ),
                now,
                now,
            ),
            (
                "seed-sales-1108",
                "arjun@horizonretail.in",
                "Inquiry: Automated Order Reconciliation",
                "Hello, Horizon Retail is exploring workflow automation for order reconciliation. Estimated budget is ₹22,000.",
                "Horizon Retail",
                22000.0,
                "Sales Inquiry",
                "Ready",
                "Policy: Acknowledge within 24 hours and log client, budget, and status to Owner Sheet.",
                (
                    "Hi Arjun,\n\n"
                    "Thank you for reaching out about automated order reconciliation for Horizon Retail. "
                    "We have logged your inquiry and estimated budget of ₹22,000. "
                    "Could we schedule a quick 20-minute discovery call this week to review your workflow?\n\n"
                    "Best regards,\nSales Team"
                ),
                now,
                now,
            ),
            (
                "seed-inv-2048",
                "billing@novacouriers.in",
                "Invoice #NC-412 — Regional Dispatch",
                "Attached invoice #NC-412 from Nova Couriers for ₹18,500 covering regional shipments.",
                "Nova Couriers",
                18500.0,
                "Vendor Invoice",
                "Ready",
                "Policy: <= ₹25,000 — eligible for standard 14-day disbursement schedule.",
                (
                    "Hi Nova Couriers Team,\n\n"
                    "We have received Invoice #NC-412 for ₹18,500. "
                    "It meets our standard approval threshold and will be queued on our 14-day disbursement schedule.\n\n"
                    "Best regards,\nAccounts Team"
                ),
                now,
                now,
            ),
        ]
        cur.executemany(
            """
            INSERT OR IGNORE INTO queue_items (
                thread_id, sender, subject, snippet, entity, amount,
                category, status, sop_note, reply_draft, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_items,
        )

    ledger_count = cur.execute("SELECT COUNT(*) FROM owner_ledger").fetchone()[0]
    if ledger_count == 0:
        cur.execute(
            """
            INSERT OR IGNORE INTO owner_ledger (
                thread_id, entity, amount, category, status, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "seed-ledger-0901",
                "Brightline Design Co.",
                16000.0,
                "Vendor Invoice",
                "Approved",
                utc_now_iso(),
            ),
        )

    conn.commit()
    conn.close()


def load_sop_policy() -> str:
    if SOP_PATH.exists():
        return SOP_PATH.read_text(encoding="utf-8")
    return (
        "Approval Threshold: Vendor invoices > ₹25,000 must be flagged Needs Approval. "
        "Approved invoices <= ₹25,000 follow a 14-day disbursement schedule. "
        "Sales inquiries: acknowledge within 24 hours and log client, budget, status. "
        "Always stage a Gmail draft; never auto-send."
    )


def _extract_amount(text: str) -> float:
    match = re.search(r"(?:₹|Rs\.?|INR)\s*([0-9][0-9,]*(?:\.\d{1,2})?)", text, re.IGNORECASE)
    if not match:
        return 0.0
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return 0.0


def _infer_entity(sender: str, subject: str, snippet: str) -> str:
    from_match = re.search(r"from\s+([A-Z][A-Za-z0-9&\s\.]{2,35}?)(?:\s+for|\.|,|$)", snippet)
    if from_match:
        return from_match.group(1).strip()
    local_domain = sender.split("@")[-1].split(".")[0] if "@" in sender else sender
    cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", local_domain).strip()
    return cleaned.title() if cleaned else "Unknown Entity"


def _format_inr(amount: float) -> str:
    return f"₹{amount:,.0f}"


def _dedupe_currency_in_draft(text: str) -> str:
    """Collapse repeated adjacent (₹...) currency strings like '(₹14,800) (₹14,800)'."""
    return re.sub(
        r"(\(₹\s*[0-9][0-9,]*(?:\.\d{1,2})?\))(?:\s+\1)+",
        r"\1",
        text,
    )


def _apply_sop_rules(
    category: str,
    entity: str,
    amount: float,
    subject: str,
) -> tuple[str, str, str]:
    """Enforce deterministic SOP rules regardless of LLM output."""
    amount_display = _format_inr(amount)
    subject_has_amount = bool(re.search(r"\(₹\s*[0-9][0-9,]*(?:\.\d{1,2})?\)", subject))
    subject_ref = subject if subject_has_amount else f"{subject} ({amount_display})"

    if category == "Vendor Invoice":
        if amount > APPROVAL_THRESHOLD_INR:
            status = "Needs Approval"
            sop_note = (
                f"Policy: {amount_display} exceeds ₹25,000 threshold — "
                "manager review required before payment."
            )
            draft = (
                f"Hi {entity} Team,\n\n"
                f"Thank you for sending {subject_ref}. "
                "Per our vendor policy, invoices exceeding ₹25,000 require manager review before payment. "
                "We have flagged it for approval and will follow up shortly.\n\n"
                "Best regards,\nOperations Team"
            )
        else:
            status = "Ready"
            sop_note = (
                f"Policy: {amount_display} <= ₹25,000 — "
                "eligible for standard 14-day disbursement schedule."
            )
            draft = (
                f"Hi {entity} Team,\n\n"
                f"Thank you for submitting {subject_ref}. "
                "This invoice is within our standard approval threshold and will follow our 14-day disbursement schedule.\n\n"
                "Best regards,\nAccounts Team"
            )
    else:
        status = "Ready"
        sop_note = (
            "Policy: Acknowledge within 24 hours and log client, estimated budget, and status to Owner Sheet."
        )
        draft = (
            f"Hi {entity} Team,\n\n"
            f"Thank you for your inquiry regarding {subject}. "
            f"We have logged your request (estimated budget: {amount_display}) and will follow up within 24 hours to schedule a quick discussion.\n\n"
            "Best regards,\nSales Team"
        )
    return status, sop_note, _dedupe_currency_in_draft(draft)


def analyze_email_with_sop(email: dict[str, str]) -> dict[str, Any]:
    """Classify and draft a response using Gemini (if configured) or regex fallback."""
    sop_text = load_sop_policy()
    combined = f"{email['subject']}\n{email['snippet']}"
    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    entity = _infer_entity(email["sender"], email["subject"], email["snippet"])
    amount = _extract_amount(combined)
    category = (
        "Vendor Invoice"
        if re.search(r"\b(invoice|inv|bill|payment|freight|charges)\b", combined, re.IGNORECASE)
        else "Sales Inquiry"
    )
    status, sop_note, reply_draft = _apply_sop_rules(category, entity, amount, email["subject"])
    engine = "regex-fallback"

    if api_key:
        prompt = (
            "You are a business operations assistant. Follow this SOP strictly:\n"
            f"{sop_text}\n\n"
            "Analyze the email below and return ONLY valid JSON with keys: "
            'entity (string), amount (number), category ("Vendor Invoice" or "Sales Inquiry"), '
            "reply_draft (string, concise professional reply suitable for a Gmail draft).\n\n"
            f"From: {email['sender']}\n"
            f"Subject: {email['subject']}\n"
            f"Snippet: {email['snippet']}\n"
        )
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.5-flash:generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(text)
                entity = str(parsed.get("entity") or entity).strip()
                amount = float(parsed.get("amount") if parsed.get("amount") is not None else amount)
                raw_cat = str(parsed.get("category") or category)
                category = "Vendor Invoice" if "invoice" in raw_cat.lower() else "Sales Inquiry"
                status, sop_note, default_draft = _apply_sop_rules(
                    category, entity, amount, email["subject"]
                )
                reply_draft = str(parsed.get("reply_draft") or default_draft).strip()
                engine = "gemini-2.5-flash"
        except Exception as exc:
            log_event("gemini_fallback", {"thread_id": email["thread_id"], "error": str(exc)})

    reply_draft = _dedupe_currency_in_draft(reply_draft)

    return {
        "entity": entity,
        "amount": amount,
        "amount_display": _format_inr(amount),
        "category": category,
        "status": status,
        "sop_note": sop_note,
        "reply_draft": reply_draft,
        "engine": engine,
    }


class ApprovePayload(BaseModel):
    entity: str | None = None
    amount: float | None = None
    status: str | None = None
    reply_draft: str | None = None


@app.on_event("startup")
def on_startup() -> None:
    load_dotenv(BASE_DIR / ".env", override=True)
    init_db()
    log_event("server_started", {"dry_run": os.getenv("DRY_RUN", "false").strip().lower() == "true"})


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(INDEX_HTML)


@app.get("/api/queue")
def get_queue() -> dict[str, Any]:
    conn = get_db()
    rows = conn.execute(
        """
        SELECT id, thread_id, sender, subject, snippet, entity, amount,
               category, status, sop_note, reply_draft, created_at, updated_at
        FROM queue_items
        WHERE status NOT IN ('Approved', 'Skipped')
        ORDER BY
            CASE WHEN status = 'Needs Approval' THEN 0 ELSE 1 END,
            id ASC
        """
    ).fetchall()
    conn.close()
    items = []
    for r in rows:
        item = dict(r)
        item["amount_display"] = _format_inr(item["amount"])
        item["reply_draft"] = _dedupe_currency_in_draft(item["reply_draft"])
        items.append(item)
    return {"items": items, "count": len(items)}


@app.get("/api/sheet")
def get_sheet() -> dict[str, Any]:
    conn = get_db()
    rows = conn.execute(
        """
        SELECT id, thread_id, entity, amount, category, status, synced_at
        FROM owner_ledger
        ORDER BY synced_at DESC, id DESC
        """
    ).fetchall()
    conn.close()
    items = []
    for r in rows:
        item = dict(r)
        item["amount_display"] = _format_inr(item["amount"])
        items.append(item)
    return {"rows": items, "count": len(items)}


@app.post("/api/run-bot")
def run_bot() -> dict[str, Any]:
    load_dotenv(BASE_DIR / ".env", override=True)
    dry_run = os.getenv("DRY_RUN", "false").strip().lower() == "true"
    mode = "dry_run" if dry_run else "live_gmail"
    raw_emails: list[dict[str, str]]

    fetch_error: str | None = None
    if dry_run:
        raw_emails = DRY_RUN_SAMPLES
    else:
        try:
            raw_emails = google_sync.fetch_unread_emails(max_results=20)
        except Exception as exc:
            fetch_error = str(exc)
            log_event("gmail_fetch_failed", {"error": fetch_error})
            raw_emails = []

    conn = get_db()
    cur = conn.cursor()
    added = 0
    skipped_duplicates = 0
    now = utc_now_iso()

    for email in raw_emails:
        existing = cur.execute(
            "SELECT 1 FROM queue_items WHERE thread_id = ?",
            (email["thread_id"],),
        ).fetchone()
        if existing:
            skipped_duplicates += 1
            continue

        analysis = analyze_email_with_sop(email)
        cur.execute(
            """
            INSERT INTO queue_items (
                thread_id, sender, subject, snippet, entity, amount,
                category, status, sop_note, reply_draft, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email["thread_id"],
                email["sender"],
                email["subject"],
                email["snippet"],
                analysis["entity"],
                analysis["amount"],
                analysis["category"],
                analysis["status"],
                analysis["sop_note"],
                analysis["reply_draft"],
                now,
                now,
            ),
        )
        added += 1

    conn.commit()
    conn.close()

    log_event(
        "run_bot",
        {
            "mode": mode,
            "fetched": len(raw_emails),
            "added": added,
            "skipped_duplicates": skipped_duplicates,
        },
    )
    result: dict[str, Any] = {
        "mode": mode,
        "fetched": len(raw_emails),
        "added": added,
        "skipped_duplicates": skipped_duplicates,
    }
    if fetch_error:
        result["error"] = fetch_error
    return result


@app.post("/api/approve/{item_id}")
def approve_item(item_id: int, payload: ApprovePayload | None = None) -> dict[str, Any]:
    load_dotenv(BASE_DIR / ".env", override=True)
    conn = get_db()
    row = conn.execute("SELECT * FROM queue_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Queue item not found")

    item = dict(row)
    entity = (payload.entity if payload and payload.entity is not None else item["entity"]).strip()
    amount = float(payload.amount if payload and payload.amount is not None else item["amount"])
    reply_draft = (
        payload.reply_draft if payload and payload.reply_draft is not None else item["reply_draft"]
    )
    final_status = "Approved"
    now = utc_now_iso()

    gmail_draft_ok = False
    sheet_append_ok = False
    draft_id = "error"
    sheet_status = "error"
    warnings: list[str] = []

    try:
        draft_id = google_sync.create_gmail_draft(
            to_email=item["sender"],
            subject=item["subject"],
            body_text=reply_draft,
            thread_id=item["thread_id"],
        )
        gmail_draft_ok = bool(draft_id and draft_id != "dry-run-draft-id")
        if not gmail_draft_ok:
            warnings.append("Gmail draft skipped (credentials.json not configured).")
    except Exception as exc:
        warnings.append(f"Gmail draft fallback: {exc}")

    try:
        sheet_status = google_sync.append_to_owner_sheet(
            [item["thread_id"], entity, amount, item["category"], final_status]
        )
        sheet_append_ok = sheet_status == "synced-to-google-sheets"
        if not sheet_append_ok:
            warnings.append("Google Sheet append skipped (OAuth or OWNER_SHEET_ID not configured).")
    except Exception as exc:
        warnings.append(f"Google Sheet fallback: {exc}")

    conn.execute(
        """
        UPDATE queue_items
        SET entity = ?, amount = ?, reply_draft = ?, status = ?, updated_at = ?
        WHERE id = ?
        """,
        (entity, amount, reply_draft, final_status, now, item_id),
    )
    conn.execute(
        """
        INSERT INTO owner_ledger (thread_id, entity, amount, category, status, synced_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(thread_id) DO UPDATE SET
            entity = excluded.entity,
            amount = excluded.amount,
            category = excluded.category,
            status = excluded.status,
            synced_at = excluded.synced_at
        """,
        (item["thread_id"], entity, amount, item["category"], final_status, now),
    )
    conn.commit()
    conn.close()

    log_event(
        "item_approved",
        {
            "item_id": item_id,
            "thread_id": item["thread_id"],
            "entity": entity,
            "amount": amount,
            "draft_id": draft_id,
            "sheet_status": sheet_status,
            "gmail_draft_created": gmail_draft_ok,
            "sheet_appended": sheet_append_ok,
            "warnings": warnings,
        },
    )
    return {
        "ok": True,
        "id": item_id,
        "status": final_status,
        "draft_id": draft_id,
        "sheet_status": sheet_status,
        "gmail_draft_created": gmail_draft_ok,
        "sheet_appended": sheet_append_ok,
        "warnings": warnings,
    }


@app.post("/api/skip/{item_id}")
def skip_item(item_id: int) -> dict[str, Any]:
    conn = get_db()
    row = conn.execute("SELECT thread_id FROM queue_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Queue item not found")

    now = utc_now_iso()
    conn.execute(
        "UPDATE queue_items SET status = 'Skipped', updated_at = ? WHERE id = ?",
        (now, item_id),
    )
    conn.commit()
    conn.close()

    log_event("item_skipped", {"item_id": item_id, "thread_id": row["thread_id"]})
    return {"ok": True, "id": item_id, "status": "Skipped"}
