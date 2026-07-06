# AP Studio — Claude Context

## What This Project Is
AP Studio is an accounts payable automation system. It processes incoming invoices, extracts structured data, validates them against purchase orders and goods receipts, and routes them for human approval before any outbound action is taken.

## Architecture
Multi-agent design with three primary agents:
- **Ingestion Agent** — watches a folder (or future email/API connector) for new invoice files and queues them for processing
- **Extraction Agent** — extracts structured fields (vendor, amount, line items, dates, PO number) from raw invoice files using a swappable model backend
- **Validation Agent** — performs 3-way match (invoice vs PO vs goods receipt) and flags discrepancies

## Database
- PostgreSQL on `localhost:5432`
- Database name: `ap_studio`
- All agent actions (ingestion events, extraction results, validation outcomes, approval decisions) must be written to the `audit_log` table — no exceptions

## Extraction Model
The extraction model is swappable via `config/settings.yaml`:
- **Primary**: Azure Document Intelligence
- **Fallback**: Claude vision (Anthropic API)
- The `active_model` key controls which is used at runtime; no code changes required to switch

## Validation Logic
3-way match rules (each can be toggled in config):
1. Invoice total must match PO amount within tolerance
2. Invoice vendor must match PO vendor
3. Invoice line items must correspond to goods receipt quantities
4. Invoice date must fall within PO validity window

## Human-in-the-Loop
Human approval is required before any outbound action (payment instruction, ERP write, email to vendor). The system surfaces approvals through the dashboard and sends email notifications via SMTP.

## Deployment
- Local-first: runs on a developer machine with PostgreSQL and a watched inbox folder
- Docker-ready: `docker/` contains configuration for containerized deployment
- All secrets are loaded from `.env` — never hardcoded

## Key Conventions
- Every agent writes to `audit_log` before and after each significant action
- Config lives in `config/settings.yaml`; secrets live in `.env`
- Tests live in `tests/`; use pytest
- Mock data generator lives in `data/`
