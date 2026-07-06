"""
db/migrate.py
Creates the ap_studio database (if absent) and applies schema.sql.
Usage: python db/migrate.py
"""

import os
import sys
import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
from dotenv import load_dotenv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")
DB_NAME = os.getenv("DB_NAME", "ap_studio")
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", 5432))
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_admin_conn():
    """Connect to the postgres system database to create ap_studio if needed."""
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname="postgres",
        user=DB_USER,
        password=DB_PASSWORD,
    )


def ensure_database_exists():
    conn = get_admin_conn()
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DB_NAME,))
    exists = cur.fetchone()
    if not exists:
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DB_NAME)))
        print(f"[migrate] Database '{DB_NAME}' created.")
    else:
        print(f"[migrate] Database '{DB_NAME}' already exists.")
    cur.close()
    conn.close()


def apply_schema():
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    conn = psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
    )
    cur = conn.cursor()

    tables = [
        "users",
        "vendors",
        "purchase_orders",
        "po_line_items",
        "goods_receipts",
        "goods_receipt_items",
        "invoices",
        "invoice_line_items",
        "invoice_status",
        "audit_log",
    ]

    cur.execute(schema_sql)
    conn.commit()

    for table in tables:
        cur.execute(
            "SELECT to_regclass(%s)",
            (f"public.{table}",),
        )
        result = cur.fetchone()[0]
        if result:
            print(f"[migrate]   table '{table}' ... OK")
        else:
            print(f"[migrate]   table '{table}' ... MISSING (check schema.sql)")

    cur.close()
    conn.close()


def main():
    print("[migrate] Starting database migration...")

    if not DB_PASSWORD or DB_PASSWORD == "PASSWORD":
        print("[migrate] ERROR: DB_PASSWORD is not set in .env — please fill it in before running.")
        sys.exit(1)

    try:
        ensure_database_exists()
        apply_schema()
        print("[migrate] Migration complete.")
    except psycopg2.OperationalError as e:
        print(f"[migrate] ERROR: Could not connect to PostgreSQL.\n  {e}")
        print("  Check that PostgreSQL is running and your .env credentials are correct.")
        sys.exit(1)
    except Exception as e:
        print(f"[migrate] ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
