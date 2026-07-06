"""
db/connection.py
Shared database connection helper used by all agents.
"""

import os
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def get_conn():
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


def write_audit(conn, *, agent, action, entity_type=None, entity_id=None,
                payload=None, status="ok", error_message=None, commit=True,
                tenant_id=None):
    """
    Write one row to audit_log. Commits by default.
    Pass commit=False when the caller owns the transaction (e.g. in tests).
    Never raises — logs to stderr on failure.
    """
    from psycopg2.extras import Json
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO audit_log
                    (agent, action, entity_type, entity_id, payload, status,
                     error_message, tenant_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    agent, action, entity_type, entity_id,
                    Json(payload) if payload is not None else None,
                    status, error_message, tenant_id,
                ),
            )
        if commit:
            conn.commit()
    except Exception as exc:
        import sys
        print(f"[audit] WARNING: could not write audit row: {exc}", file=sys.stderr)
