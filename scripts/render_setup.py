"""
scripts/render_setup.py
One-shot database setup for Render (and any fresh environment).
Every step is idempotent — safe to run on every deploy.

Set this as your Render Release Command:
    python scripts/render_setup.py

Requires env vars:
    DATABASE_URL        (Render sets this automatically for linked Postgres)
    ANTHROPIC_API_KEY   (used by validate_invoice during step 4)
    JWT_SECRET_KEY      (used at runtime, not here — but set it before first deploy)
"""

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

import psycopg2

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("render_setup")


# ---------------------------------------------------------------------------
# Connection helper — DATABASE_URL takes precedence over individual vars
# ---------------------------------------------------------------------------

def _conn():
    url = os.getenv("DATABASE_URL")
    if url:
        return psycopg2.connect(url)
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", 5432)),
        dbname=os.getenv("DB_NAME", "ap_studio"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
    )


# ---------------------------------------------------------------------------
# Step 1 — base schema (all CREATE TABLE IF NOT EXISTS — fully idempotent)
# ---------------------------------------------------------------------------

def step_schema():
    log.info("Step 1/5 — applying base schema...")
    conn = _conn()
    cur = conn.cursor()
    cur.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
    conn.commit()
    cur.close()
    conn.close()
    log.info("  done")


# ---------------------------------------------------------------------------
# Step 2 — additive migrations (all IF NOT EXISTS / DROP+ADD — idempotent)
# The migrate_*.py files execute at import time so we inline the SQL here.
# ---------------------------------------------------------------------------

def step_migrations():
    log.info("Step 2/5 — applying additive column migrations...")
    conn = _conn()
    cur = conn.cursor()

    # migrate_validation.py: confidence_score, rationale, extended status constraint
    cur.execute("ALTER TABLE invoice_status DROP CONSTRAINT IF EXISTS invoice_status_status_check")
    cur.execute("""
        ALTER TABLE invoice_status ADD CONSTRAINT invoice_status_status_check
        CHECK (status IN (
            'ingested', 'extracting', 'extracted', 'extraction_failed',
            'validating', 'validated', 'validation_failed',
            'pending_approval', 'approved', 'rejected', 'paid',
            'flagged', 'escalated', 'query_raised'
        ))
    """)
    cur.execute("ALTER TABLE invoice_status ADD COLUMN IF NOT EXISTS confidence_score NUMERIC(5,2)")
    cur.execute("ALTER TABLE invoice_status ADD COLUMN IF NOT EXISTS rationale TEXT")
    # Required for ON CONFLICT (invoice_id) in validation_agent._write_result
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS invoice_status_invoice_id_key ON invoice_status(invoice_id)")
    log.info("  invoice_status columns, constraint, and unique index: ok")

    # migrate_coding.py: GL/CC/PC coding columns on invoice_line_items
    for col, typ in [
        ("gl_code",          "VARCHAR(20)"),
        ("cc_code",          "VARCHAR(20)"),
        ("pc_code",          "VARCHAR(20)"),
        ("gl_cc_confidence", "INTEGER"),
        ("gl_cc_reasoning",  "TEXT"),
        ("gl_cc_tier",       "VARCHAR(20)"),
    ]:
        cur.execute(f"ALTER TABLE invoice_line_items ADD COLUMN IF NOT EXISTS {col} {typ}")
    log.info("  invoice_line_items GL coding columns: ok")

    # migrate_api.py: password_hash on users
    cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)")
    log.info("  users.password_hash: ok")

    # vendors extra columns (seed_acme step 0)
    cur.execute("ALTER TABLE vendors ADD COLUMN IF NOT EXISTS is_trusted BOOLEAN NOT NULL DEFAULT TRUE")
    cur.execute("ALTER TABLE vendors ADD COLUMN IF NOT EXISTS notes TEXT")
    log.info("  vendors.is_trusted / notes: ok")

    # vendor_users table (new — idempotent via CREATE TABLE IF NOT EXISTS)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS vendor_users (
            id            SERIAL PRIMARY KEY,
            vendor_id     INTEGER NOT NULL REFERENCES vendors(id),
            email         VARCHAR(255) NOT NULL,
            full_name     VARCHAR(255),
            password_hash VARCHAR(255),
            is_active     BOOLEAN NOT NULL DEFAULT TRUE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    # vendor_user_id on invoices
    cur.execute("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS vendor_user_id INTEGER REFERENCES vendor_users(id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_vendor_users_vendor ON vendor_users(vendor_id)")
    log.info("  vendor_users table and invoices.vendor_user_id: ok")

    conn.commit()
    cur.close()
    conn.close()


# ---------------------------------------------------------------------------
# Step 3 — multi-tenancy migration (creates tenants table, adds tenant_id)
# ---------------------------------------------------------------------------

def step_tenant_migration():
    log.info("Step 3/6 — applying multi-tenancy migration...")
    from db.migrate_tenants import main as migrate_tenants
    migrate_tenants()
    log.info("  done")


# ---------------------------------------------------------------------------
# Step 4 — seed users (skips existing emails — idempotent)
# ---------------------------------------------------------------------------

def step_seed_users():
    log.info("Step 3/5 — seeding users...")
    from db.seed_users import seed
    seed()


# ---------------------------------------------------------------------------
# Step 4 — seed ACME data
# Calls validate_invoice() + apply_coding_to_invoice() per invoice.
# run_pipeline() skips any invoice that already has an invoice_status row,
# so re-running this step never re-calls the Claude API for existing data.
# Allow ~5 minutes on a cold database.
# ---------------------------------------------------------------------------

def step_seed_data():
    log.info("Step 4/5 — seeding ACME vendors / POs / GRs / invoices...")
    log.info("  (validate + GL-code calls Claude API for new invoices — allow ~5 min)")

    import data.seed_acme as sa

    conn = _conn()

    # get default tenant id
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE slug = 'default'")
        tenant_id = cur.fetchone()[0]

    # vendors
    vendor_ids = sa.insert_vendors(conn, tenant_id)

    # users needed for FK columns
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE role='admin' LIMIT 1")
        row = cur.fetchone()
        if not row:
            log.error("  No admin user found — run step 3 first.")
            conn.close()
            sys.exit(1)
        admin_id = row[0]
        cur.execute("SELECT id FROM users WHERE role='clerk' LIMIT 1")
        clerk_id = cur.fetchone()[0]

    # POs, GRs
    pos_list = sa.build_pos(vendor_ids)
    po_data  = sa.insert_pos(conn, pos_list, vendor_ids, admin_id, tenant_id)
    sa.insert_grs(conn, po_data, vendor_ids, clerk_id)

    # Invoices — insert then run pipeline (validate + code)
    all_invoices = sa.build_invoices(po_data, vendor_ids)
    non_dupes = [i for i in all_invoices if int(i["invoice_number"].split("-")[-1]) <= 45]
    dupes     = [i for i in all_invoices if int(i["invoice_number"].split("-")[-1]) >= 46]

    ok, skipped, failed = 0, 0, []
    for batch in [non_dupes, dupes]:
        for inv_dict in batch:
            inv_dict["tenant_id"] = tenant_id
            num = inv_dict["invoice_number"]
            try:
                invoice_id = sa.insert_invoice(conn, inv_dict, clerk_id)
                result = sa.run_pipeline(invoice_id)
                if result:
                    ok += 1
                    log.info(f"  {num}  id={invoice_id}  pipeline complete")
                else:
                    skipped += 1
                    log.info(f"  {num}  already processed — skipped")
            except Exception as exc:
                failed.append((num, str(exc)))
                log.warning(f"  {num}  ERROR: {exc}")

    sa.print_summary(conn)
    conn.close()

    if failed:
        log.warning(f"  {len(failed)} invoice(s) failed: {[n for n, _ in failed]}")


# ---------------------------------------------------------------------------
# Step 5 — backfill rationale (fills invoice_status.rationale via Claude Haiku)
# Only processes rows where rationale IS NULL — idempotent.
# ---------------------------------------------------------------------------

def step_backfill_rationale():
    log.info("Step 5/5 — backfilling AI rationale text...")
    from db.backfill_rationale import run
    run()


# ---------------------------------------------------------------------------
# Step 6 — seed vendor portal users (skips existing emails — idempotent)
# ---------------------------------------------------------------------------

def step_seed_vendor_users():
    log.info("Step 6/6 — seeding vendor portal users...")
    from db.seed_vendor_users import seed
    seed()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if not os.getenv("DATABASE_URL") and not os.getenv("DB_PASSWORD"):
        log.error("Neither DATABASE_URL nor DB_PASSWORD is set — cannot connect.")
        sys.exit(1)

    try:
        step_schema()
        step_migrations()
        step_tenant_migration()
        step_seed_users()
        step_seed_data()
        step_backfill_rationale()
        step_seed_vendor_users()
        log.info("render_setup complete — database is ready.")
    except Exception as exc:
        log.error(f"Setup failed: {exc}", exc_info=True)
        sys.exit(1)
