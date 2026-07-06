"""
db/migrate_tenants.py
Adds multi-tenancy support (Option 2: tenant_id on every table).
Run ONCE after the base schema is applied. Safe to re-run — all DDL uses
IF NOT EXISTS / IF EXISTS guards.
Usage: python db/migrate_tenants.py
"""

import os
import sys
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def main():
    url = os.getenv("DATABASE_URL")
    conn = psycopg2.connect(url) if url else psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "ap_studio"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
    )
    cur = conn.cursor()

    # ------------------------------------------------------------------
    # 1. Create tenants table
    # ------------------------------------------------------------------
    cur.execute("""
        CREATE TABLE IF NOT EXISTS tenants (
            id         SERIAL PRIMARY KEY,
            name       VARCHAR(255) NOT NULL,
            slug       VARCHAR(100) UNIQUE NOT NULL,
            is_active  BOOLEAN NOT NULL DEFAULT true,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    print("tenants table: ensured")

    # ------------------------------------------------------------------
    # 2. Insert a default tenant (idempotent via ON CONFLICT DO NOTHING)
    # ------------------------------------------------------------------
    cur.execute("""
        INSERT INTO tenants (name, slug)
        VALUES ('Default Tenant', 'default')
        ON CONFLICT (slug) DO NOTHING
    """)
    cur.execute("SELECT id FROM tenants WHERE slug = 'default'")
    default_tenant_id = cur.fetchone()[0]
    print(f"Default tenant id: {default_tenant_id}")

    # ------------------------------------------------------------------
    # 3. Add tenant_id column to all core tables
    # ------------------------------------------------------------------
    tables = [
        "users",
        "vendors",
        "vendor_users",
        "purchase_orders",
        "goods_receipts",
        "invoices",
        "ingestion_queue",
        "audit_log",
    ]
    for table in tables:
        cur.execute(f"""
            ALTER TABLE {table}
            ADD COLUMN IF NOT EXISTS tenant_id INTEGER REFERENCES tenants(id)
        """)
        print(f"  {table}.tenant_id: added")

    # ------------------------------------------------------------------
    # 4. Backfill existing rows to the default tenant
    # ------------------------------------------------------------------
    for table in tables:
        cur.execute(
            f"UPDATE {table} SET tenant_id = %s WHERE tenant_id IS NULL",
            (default_tenant_id,),
        )
        n = cur.rowcount
        if n:
            print(f"  Backfilled {n} rows in {table}")

    # ------------------------------------------------------------------
    # 5. Adjust unique constraints to be scoped per-tenant
    #    (invoice_number and po_number are only unique within a tenant)
    # ------------------------------------------------------------------

    # invoice_number
    cur.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'invoices_invoice_number_key'
            ) THEN
                ALTER TABLE invoices DROP CONSTRAINT invoices_invoice_number_key;
            END IF;
        END$$
    """)
    cur.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'invoices_invoice_number_tenant_key'
            ) THEN
                ALTER TABLE invoices
                ADD CONSTRAINT invoices_invoice_number_tenant_key
                UNIQUE (invoice_number, tenant_id);
            END IF;
        END$$
    """)
    print("invoices: UNIQUE(invoice_number, tenant_id) applied")

    # po_number
    cur.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'purchase_orders_po_number_key'
            ) THEN
                ALTER TABLE purchase_orders DROP CONSTRAINT purchase_orders_po_number_key;
            END IF;
        END$$
    """)
    cur.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'purchase_orders_po_number_tenant_key'
            ) THEN
                ALTER TABLE purchase_orders
                ADD CONSTRAINT purchase_orders_po_number_tenant_key
                UNIQUE (po_number, tenant_id);
            END IF;
        END$$
    """)
    print("purchase_orders: UNIQUE(po_number, tenant_id) applied")

    # ------------------------------------------------------------------
    # 5b. vendor_users email — unique per tenant, not globally
    #     Same vendor contact can supply invoices to multiple clients
    # ------------------------------------------------------------------
    cur.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'vendor_users_email_key'
            ) THEN
                ALTER TABLE vendor_users DROP CONSTRAINT vendor_users_email_key;
            END IF;
        END$$
    """)
    cur.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'vendor_users_email_tenant_unique'
            ) THEN
                ALTER TABLE vendor_users
                ADD CONSTRAINT vendor_users_email_tenant_unique
                UNIQUE (email, tenant_id);
            END IF;
        END$$
    """)
    print("vendor_users: UNIQUE(email, tenant_id) applied")

    # ------------------------------------------------------------------
    # 6. Performance indexes
    # ------------------------------------------------------------------
    indexes = [
        ("idx_invoices_tenant_id",        "invoices",        "tenant_id"),
        ("idx_vendors_tenant_id",         "vendors",         "tenant_id"),
        ("idx_purchase_orders_tenant_id", "purchase_orders", "tenant_id"),
        ("idx_ingestion_queue_tenant_id", "ingestion_queue", "tenant_id"),
        ("idx_audit_log_tenant_id",       "audit_log",       "tenant_id"),
        ("idx_users_tenant_id",           "users",           "tenant_id"),
    ]
    for idx_name, table, col in indexes:
        cur.execute(
            f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table}({col})"
        )
    print("Indexes: created")

    conn.commit()
    cur.close()
    conn.close()
    print("Tenant migration complete.")


if __name__ == "__main__":
    main()
