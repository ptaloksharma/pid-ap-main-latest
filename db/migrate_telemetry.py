"""
db/migrate_telemetry.py
Adds token usage and exception tracking tables for the platform telemetry
dashboard (api/telemetry.py, dashboard/telemetry_monitor.html).
Safe to re-run — all DDL uses IF NOT EXISTS guards.
Usage: python db/migrate_telemetry.py
"""

import os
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

    cur.execute("""
        CREATE TABLE IF NOT EXISTS token_usage_log (
            id                  BIGSERIAL PRIMARY KEY,
            correlation_id      VARCHAR(64) NOT NULL,
            tenant_id           INTEGER REFERENCES tenants(id),
            agent               VARCHAR(100) NOT NULL,
            model               VARCHAR(100) NOT NULL,
            input_tokens        INTEGER NOT NULL DEFAULT 0,
            output_tokens       INTEGER NOT NULL DEFAULT 0,
            estimated_cost_usd  NUMERIC(12, 6),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    print("token_usage_log table: ensured")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS exception_log (
            id              BIGSERIAL PRIMARY KEY,
            correlation_id  VARCHAR(64),
            tenant_id       INTEGER REFERENCES tenants(id),
            agent_module    VARCHAR(150) NOT NULL,
            error_type      VARCHAR(255),
            error_message   TEXT,
            stack_trace     TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    print("exception_log table: ensured")

    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_token_usage_log_created
            ON token_usage_log(created_at DESC)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_token_usage_log_tenant
            ON token_usage_log(tenant_id)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_exception_log_created
            ON exception_log(created_at DESC)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_exception_log_tenant
            ON exception_log(tenant_id)
    """)
    print("indexes: ensured")

    conn.commit()
    cur.close()
    conn.close()
    print("Telemetry migration complete.")


if __name__ == "__main__":
    main()
