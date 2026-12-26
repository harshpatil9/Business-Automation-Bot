import base64
import os
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/spreadsheets",
]

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=True)
CREDS_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"


def get_google_credentials() -> Credentials | None:
    if not CREDS_FILE.exists():
        return None
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError:
                TOKEN_FILE.unlink(missing_ok=True)
                flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
                creds = flow.run_local_server(port=0)
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


def fetch_unread_emails(max_results: int = 20) -> list[dict[str, str]]:
    creds = get_google_credentials()
    if not creds:
        return []
    service = build("gmail", "v1", credentials=creds)
    res = service.users().messages().list(userId="me", q="is:unread", maxResults=max_results).execute()
    messages = res.get("messages", [])
    results = []
    for msg in messages:
        detail = service.users().messages().get(userId="me", id=msg["id"], format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in detail.get("payload", {}).get("headers", [])}
        results.append({
            "thread_id": detail.get("threadId", msg["id"]),
            "sender": headers.get("from", "unknown@sender.com"),
            "subject": headers.get("subject", "(No Subject)"),
            "snippet": detail.get("snippet", ""),
        })
    return results


def create_gmail_draft(to_email: str, subject: str, body_text: str, thread_id: str) -> str:
    creds = get_google_credentials()
    if not creds:
        return "dry-run-draft-id"
    service = build("gmail", "v1", credentials=creds)
    message = EmailMessage()
    message.set_content(body_text)
    message["To"] = to_email
    message["Subject"] = f"Re: {subject}" if not subject.lower().startswith("re:") else subject
    encoded = base64.urlsafe_b64encode(message.as_bytes()).decode("utf-8")
    draft = service.users().drafts().create(
        userId="me",
        body={"message": {"raw": encoded, "threadId": thread_id}},
    ).execute()
    return draft.get("id", "created")


def append_to_owner_sheet(row_values: list[Any]) -> str:
    load_dotenv(BASE_DIR / ".env", override=True)
    sheet_id = os.getenv("OWNER_SHEET_ID", "").strip()
    sheet_range = os.getenv("OWNER_SHEET_RANGE", "Sheet1!A:E").strip()
    creds = get_google_credentials()
    if not creds or not sheet_id:
        return "local-sqlite-only"
    service = build("sheets", "v4", credentials=creds)
    service.spreadsheets().values().append(
        spreadsheetId=sheet_id,
        range=sheet_range,
        valueInputOption="USER_ENTERED",
        body={"values": [row_values]},
    ).execute()
    return "synced-to-google-sheets"
