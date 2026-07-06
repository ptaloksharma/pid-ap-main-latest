"""
db/migrate_validation.py
Adds confidence_score and rationale columns to invoice_status.
Extends the status CHECK constraint to include 'flagged' and 'escalated'.
Safe to re-run — all operations are idempotent.
Usage: python db/migrate_validation.py
"""

import os, sys, psycopg2
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

conn = psycopg2.connect(
    host=os.getenv("DB_HOST", "localhost"),
    port=int(os.getenv("DB_PORT", 5432)),
    dbname=os.getenv("DB_NAME", "ap_studio"),
    user=os.getenv("DB_USER", "postgres"),
    password=os.getenv("DB_PASSWORD", ""),
)
cur = conn.cursor()

# 1. Extend status CHECK constraint to include flagged / escalated
cur.execute("""
    ALTER TABLE invoice_status
    DROP CONSTRAINT IF EXISTS invoice_status_status_check
""")
cur.execute("""
    ALTER TABLE invoice_status
    ADD CONSTRAINT invoice_status_status_check
    CHECK (status IN (
        'ingested', 'extracting', 'extracted', 'extraction_failed',
        'validating', 'validated', 'validation_failed',
        'pending_approval', 'approved', 'rejected', 'paid',
        'flagged', 'escalated'
    ))
""")
print("invoice_status.status constraint updated: added 'flagged', 'escalated'")

# 2. Add confidence_score column
cur.execute("""
    ALTER TABLE invoice_status
    ADD COLUMN IF NOT EXISTS confidence_score NUMERIC(5, 2)
""")
print("invoice_status.confidence_score: added (NUMERIC 5,2)")

# 3. Add rationale column
cur.execute("""
    ALTER TABLE invoice_status
    ADD COLUMN IF NOT EXISTS rationale TEXT
""")
print("invoice_status.rationale: added (TEXT)")

conn.commit()
cur.close()
conn.close()
print("Migration complete.")
