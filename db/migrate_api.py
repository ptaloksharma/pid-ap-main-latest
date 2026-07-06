"""
db/migrate_api.py
API-layer schema additions.
  1. Add password_hash column to users
  2. Extend invoice_status CHECK constraint with 'query_raised'
  3. Set default hashed passwords for the three seed users (dev only)
Safe to re-run — all operations are idempotent.
Usage: python db/migrate_api.py
"""

import os, sys, psycopg2
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def main():
    conn = psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", 5432)),
        dbname=os.getenv("DB_NAME", "ap_studio"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
    )
    cur = conn.cursor()

    # 1. Add password_hash to users
    cur.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)
    """)
    print("users.password_hash: added (VARCHAR 255)")

    # 2. Extend invoice_status CHECK constraint to include query_raised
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
            'flagged', 'escalated', 'query_raised'
        ))
    """)
    print("invoice_status.status constraint updated: added 'query_raised'")

    # 3. Default passwords for seed users (dev only — change in production)
    try:
        import bcrypt as _bcrypt
        SEED_PASSWORDS = {
            "clerk@apstudio.com":   "clerk123",
            "manager@apstudio.com": "manager123",
            "admin@apstudio.com":   "admin123",
        }
        for email, password in SEED_PASSWORDS.items():
            cur.execute(
                "SELECT id FROM users WHERE email = %s AND password_hash IS NULL",
                (email,),
            )
            row = cur.fetchone()
            if row:
                hashed = _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()
                cur.execute(
                    "UPDATE users SET password_hash = %s WHERE email = %s",
                    (hashed, email),
                )
                print(f"users: set default password for {email}")
            else:
                print(f"users: {email} already has a password — skipped")
    except ImportError:
        print("WARNING: bcrypt not installed — seed user passwords not set. Run: pip install bcrypt")

    conn.commit()
    cur.close()
    conn.close()
    print("Migration complete.")


if __name__ == "__main__":
    main()
