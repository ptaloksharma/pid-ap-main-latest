# AP Studio — Setup Guide

Everything needed to get the system running from scratch on a new machine.

---

## Requirements

| Tool | Version |
|---|---|
| Python | 3.14 |
| PostgreSQL | 14 or later |

---

## 1. Clone and create a virtual environment

```bash
git clone <repo-url>
cd APStudio

python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

---

## 2. Create your `.env` file

Copy the template below into a file named `.env` in the project root and fill in every value.

```dotenv
# Database
DB_HOST=localhost
DB_PORT=5432
DB_NAME=ap_studio
DB_USER=postgres
DB_PASSWORD=<your postgres password>
DATABASE_URL=postgresql://postgres:<your postgres password>@localhost:5432/ap_studio

# Extraction — Azure Document Intelligence
AZURE_DOC_INTELLIGENCE_ENDPOINT=https://<your-resource>.cognitiveservices.azure.com/
AZURE_DOC_INTELLIGENCE_KEY=<your azure key>

# Extraction — Anthropic (Claude vision fallback)
ANTHROPIC_API_KEY=<your anthropic api key>

# Ingestion
INGESTION_FOLDER_PATH=./data/inbox

# Email (SMTP) — for approval notifications (leave blank to disable)
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
APPROVAL_FROM_EMAIL=
APPROVAL_TO_EMAIL=

# Auth
JWT_SECRET_KEY=<generate a long random string — e.g. openssl rand -hex 32>
JWT_EXPIRE_HOURS=24

# Encoding
PYTHONUTF8=1
```

If you have a `.env` backup, just drop it into the project root as-is.

---

## 3. Create the database and apply the schema

`db/migrate.py` creates the `ap_studio` database if it does not exist, then applies `db/schema.sql` (all tables and indexes). It is safe to re-run — every statement uses `CREATE TABLE IF NOT EXISTS`.

```bash
python db/migrate.py
```

Expected output ends with `[migrate] Migration complete.`

---

## 4. Seed users

Creates the three default system accounts. Safe to re-run — skips any email that already exists.

```bash
python db/seed_users.py
```

Default credentials (change passwords after first login in production):

| Email | Role | Default password |
|---|---|---|
| `clerk@apstudio.com` | clerk | `Clerk123!` |
| `manager@apstudio.com` | ap_manager | `Manager123!` |
| `admin@apstudio.com` | admin | `Admin123!` |

---

## 5. Seed mock data (optional)

Populates the database with 20 vendors, 200 purchase orders, and 500 invoices across realistic validation scenarios (clean matches, amount mismatches, duplicates, etc.). **Clears all existing data first.**

```bash
python data/generate.py
```

To change volumes, edit `VENDOR_COUNT`, `PO_COUNT`, and `INVOICE_COUNT` at the top of `data/generate.py`. Set `RANDOM_SEED = None` to get different data each run.

---

## 6. Start the system

### API server

```bash
# Reads PORT env var, falls back to 8000
python -m api.main

# Or via uvicorn CLI (set PORT env var beforehand if needed)
uvicorn api.main:app --reload --port ${PORT:-8000}
```

API is available at `http://localhost:8000`. Interactive docs at `http://localhost:8000/docs`.

### Dashboard

Open `dashboard/index.html` directly in a browser. It talks to the API on port 8000.

### Ingestion watcher

In a separate terminal, start the folder watcher that picks up new invoice files dropped into `data/inbox/`:

```bash
python ingestion/watcher.py
```

Supported file types: `.pdf`, `.png`, `.jpg`, `.jpeg`, `.tiff`

---

## 7. Switching the extraction model

The active extraction model is controlled by `config/settings.yaml` — no code change required:

```yaml
extraction:
  primary_model: azure_document_intelligence   # change to claude_vision to use Claude
  azure_enabled: true
```

Set `azure_enabled: false` to force fallback to Claude vision at all times.

---

## Environment variable reference

| Variable | Required | Description |
|---|---|---|
| `DB_HOST` | yes | PostgreSQL host |
| `DB_PORT` | yes | PostgreSQL port (default 5432) |
| `DB_NAME` | yes | Database name (`ap_studio`) |
| `DB_USER` | yes | PostgreSQL username |
| `DB_PASSWORD` | yes | PostgreSQL password |
| `DATABASE_URL` | yes | Full connection string (used by SQLAlchemy) |
| `AZURE_DOC_INTELLIGENCE_ENDPOINT` | if using Azure | Azure resource endpoint URL |
| `AZURE_DOC_INTELLIGENCE_KEY` | if using Azure | Azure API key |
| `ANTHROPIC_API_KEY` | if using Claude | Anthropic API key |
| `INGESTION_FOLDER_PATH` | yes | Path the watcher monitors for new files |
| `SMTP_HOST` | no | SMTP server for approval email notifications |
| `SMTP_PORT` | no | SMTP port (default 587) |
| `SMTP_USER` | no | SMTP login username |
| `SMTP_PASSWORD` | no | SMTP login password |
| `APPROVAL_FROM_EMAIL` | no | Sender address for approval notifications |
| `APPROVAL_TO_EMAIL` | no | Recipient address for approval notifications |
| `JWT_SECRET_KEY` | yes | Secret used to sign JWT tokens — keep this private |
| `JWT_EXPIRE_HOURS` | no | Token lifetime in hours (default 24) |
| `PYTHONUTF8` | yes | Set to `1` — ensures consistent encoding on Windows |
