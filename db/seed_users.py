"""
db/seed_users.py
Inserts the three default system users. Safe to re-run — skips existing emails.
Usage: python db/seed_users.py
"""

import os
import sys
import bcrypt as _bcrypt
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", 5432))
DB_NAME = os.getenv("DB_NAME", "ap_studio")
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")


def seed():
    # Plain-text passwords exist only as local variables during execution.
    # They are hashed immediately and never written to disk.
    users = [
        ("clerk@acmecorp.com",   "clerk",      "AP Clerk",     "Clerk123!"),
        ("manager@acmecorp.com", "ap_manager", "AP Manager",   "Manager123!"),
        ("admin@pidap.com",      "admin",      "System Admin", "Admin123!"),
    ]

    url = os.getenv("DATABASE_URL")
    conn = psycopg2.connect(url) if url else psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD,
    )
    cur = conn.cursor()

    # Ensure default tenant exists and get its id
    cur.execute("""
        INSERT INTO tenants (name, slug)
        VALUES ('Default Tenant', 'default')
        ON CONFLICT (slug) DO NOTHING
    """)
    cur.execute("SELECT id FROM tenants WHERE slug = 'default'")
    default_tenant_id = cur.fetchone()[0]

    print("[seed_users] Seeding users...")
    for email, role, full_name, default_pw in users:
        pw_hash = _bcrypt.hashpw(default_pw.encode(), _bcrypt.gensalt()).decode()
        default_pw = None  # drop plain text immediately after hashing

        cur.execute("SELECT id, password_hash FROM users WHERE email = %s", (email,))
        row = cur.fetchone()
        if row:
            if not row[1]:
                cur.execute(
                    "UPDATE users SET password_hash = %s WHERE email = %s",
                    (pw_hash, email),
                )
                print(f"[seed_users]   {email} — password set.")
            else:
                print(f"[seed_users]   {email} already exists — skipped.")
        else:
            cur.execute(
                """INSERT INTO users (email, role, full_name, password_hash, tenant_id)
                   VALUES (%s, %s, %s, %s, %s)""",
                (email, role, full_name, pw_hash, default_tenant_id),
            )
            print(f"[seed_users]   Inserted {email} ({role})")

    conn.commit()
    cur.close()
    conn.close()
    print("[seed_users] Done.")


def main():
    if not DB_PASSWORD or DB_PASSWORD == "PASSWORD":
        print("[seed_users] ERROR: DB_PASSWORD is not set in .env — please fill it in before running.")
        sys.exit(1)

    try:
        seed()
    except psycopg2.OperationalError as e:
        print(f"[seed_users] ERROR: Could not connect to PostgreSQL.\n  {e}")
        sys.exit(1)
    except Exception as e:
        print(f"[seed_users] ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
