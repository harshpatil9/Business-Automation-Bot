# Business Process Automation Bot

A lightweight FastAPI web application that automates incoming business inquiry and vendor invoice triage by connecting **Gmail API**, **Google Sheets API**, and a configurable **SOP rules engine** with human-in-the-loop approval.

# Features#
- **Live Gmail Triage:** Fetches unread business inquiries and invoices via Google OAuth 2.0 with SQLite deduplication (`bot.db`).
- **SOP-Driven Draft Generation:** Classifies emails (`Vendor Invoice`, `Sales Inquiry`) and generates context-aware reply drafts in Gmail Drafts.
- **One-Click Google Sheets Sync:** Appends approved records directly to an Owner Google Sheet.
- **Clean Dashboard UI:** Review, edit extracted fields/amounts, skip, or approve records from a minimal web interface.

## Tech Stack
- **Backend:** Python, FastAPI, Uvicorn, SQLite
- **Integrations:** Google Gmail API, Google Sheets API (`google-auth-oauthlib`, `google-api-python-client`)
- **Frontend:** HTML, CSS, Vanilla JavaScript

## Quick Setup
1. Clone the repository:
   ```bash
   git clone [https://github.com/harshpatil9/Business-Automation-Bot.git](https://github.com/harshpatil9/Business-Automation-Bot.git)
   cd Business-Automation-Bot
