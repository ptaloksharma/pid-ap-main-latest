"""
db/seed_vendor_users.py
Seeds 4 vendor portal users — one contact per key vendor.
Safe to re-run: skips existing emails.

Usage: python db/seed_vendor_users.py
"""

import os, sys
import bcrypt as _bcrypt
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

VENDOR_USERS = [
    # (email, full_name, vendor_name, default_password)
    # --- PDF invoice vendors ---
    ("alice.chen@polychemtex.com",             "Alice Chen",   "Polychemtex Inc.",        "Vendor123!"),
    ("james.hunt@anconia.com",                 "James Hunt",   "Anconia Corp",            "Vendor123!"),
    ("wei.zhang@contoso-asia.com",             "Wei Zhang",    "Contoso Asia",            "Vendor123!"),
    ("sarah.burns@profileconstruction.co.uk",  "Sarah Burns",  "Profile Construction",    "Vendor123!"),
    # --- Netherlands-based vendors (EUR) ---
    ("tom.berg@veldhuis-industrie.nl",         "Tom Berg",     "Veldhuis Industrie B.V.", "Vendor123!"),
    ("nina.bakker@rijnport.nl",                "Nina Bakker",  "Rijnport Logistiek N.V.", "Vendor123!"),
]


def seed(conn=None):
    """
    Seed vendor_users. Pass conn for test isolation (caller owns transaction).
    If conn is None, opens and commits its own connection.
    """
    owned = conn is None
    if owned:
        url = os.getenv("DATABASE_URL")
        conn = psycopg2.connect(url) if url else psycopg2.connect(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", 5432)),
            dbname=os.getenv("DB_NAME", "ap_studio"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD", ""),
        )

    cur = conn.cursor()
    print("[seed_vendor_users] Seeding vendor portal users...")

    for email, full_name, vendor_name, password in VENDOR_USERS:
        cur.execute("SELECT id, tenant_id FROM vendors WHERE name = %s", (vendor_name,))
        row = cur.fetchone()
        if not row:
            print(f"[seed_vendor_users]   WARNING: vendor '{vendor_name}' not found — skipping {email}")
            continue
        vendor_id, vendor_tenant_id = row[0], row[1]

        pw_hash = _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()
        password = None  # drop plaintext immediately

        cur.execute("SELECT id, password_hash FROM vendor_users WHERE email = %s", (email,))
        existing = cur.fetchone()
        if existing:
            if not existing[1]:
                cur.execute(
                    "UPDATE vendor_users SET password_hash = %s WHERE email = %s",
                    (pw_hash, email),
                )
                print(f"[seed_vendor_users]   {email} — password set.")
            else:
                print(f"[seed_vendor_users]   {email} already exists — skipped.")
        else:
            cur.execute(
                """INSERT INTO vendor_users (email, full_name, vendor_id, password_hash, tenant_id)
                   VALUES (%s, %s, %s, %s, %s)""",
                (email, full_name, vendor_id, pw_hash, vendor_tenant_id),
            )
            print(f"[seed_vendor_users]   Inserted {email} ({vendor_name})")

    if owned:
        conn.commit()
        cur.close()
        conn.close()
    print("[seed_vendor_users] Done.")


def main():
    if not os.getenv("DATABASE_URL") and not os.getenv("DB_PASSWORD"):
        print("[seed_vendor_users] ERROR: No DB connection configured.")
        sys.exit(1)
    try:
        seed()
    except Exception as e:
        print(f"[seed_vendor_users] ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
