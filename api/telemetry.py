"""
api/telemetry.py
Platform telemetry endpoints — token spend and intercepted exceptions,
correlated via the correlation_id written by db/telemetry.py.

GET /api/telemetry/tokens      — token consumption grouped by tenant, plus
                                  a recent time series for charting.
GET /api/telemetry/exceptions  — recent intercepted errors with stack traces.

Both routes require role = 'admin' (stack traces and per-tenant spend are
sensitive). Auth follows the same JWT guard pattern as api/admin.py.
"""

import logging
import os
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from psycopg2.extras import RealDictCursor

log = logging.getLogger("telemetry_api")

JWT_SECRET    = os.getenv("JWT_SECRET_KEY", "change-me-in-production")
JWT_ALGORITHM = "HS256"

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])
_oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")


def _get_db():
    from db.connection import get_conn
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


def _require_admin(token: str = Depends(_oauth2), db=Depends(_get_db)) -> dict:
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        email = payload.get("sub")
        if not email:
            raise HTTPException(status_code=401, detail="Invalid token")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, email, role, tenant_id FROM users WHERE email = %s AND is_active = true",
            (email,),
        )
        user = cur.fetchone()

    if not user:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Requires admin role")
    return dict(user)


@router.get("/tokens")
def get_token_telemetry(
    hours: int = Query(24, ge=1, le=720, description="Time series window, in hours"),
    _admin=Depends(_require_admin),
    db=Depends(_get_db),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT
                COALESCE(SUM(input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(estimated_cost_usd), 0) AS estimated_cost_usd,
                COUNT(*) AS request_count
            FROM token_usage_log
        """)
        summary = dict(cur.fetchone())

        cur.execute("""
            SELECT
                t.id                          AS tenant_id,
                COALESCE(t.name, 'Unassigned') AS tenant_name,
                COALESCE(SUM(l.input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(l.output_tokens), 0) AS output_tokens,
                COALESCE(SUM(l.estimated_cost_usd), 0) AS estimated_cost_usd,
                COUNT(l.id) AS request_count
            FROM token_usage_log l
            LEFT JOIN tenants t ON t.id = l.tenant_id
            GROUP BY t.id, t.name
            ORDER BY estimated_cost_usd DESC
        """)
        by_tenant = [dict(row) for row in cur.fetchall()]

        cur.execute("""
            SELECT
                date_trunc('hour', created_at) AS bucket,
                COALESCE(SUM(input_tokens), 0)  AS input_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens
            FROM token_usage_log
            WHERE created_at >= NOW() - (%s || ' hours')::interval
            GROUP BY bucket
            ORDER BY bucket ASC
        """, (hours,))
        timeseries = [dict(row) for row in cur.fetchall()]

    return {
        "summary": summary,
        "by_tenant": by_tenant,
        "timeseries": timeseries,
    }


@router.get("/exceptions")
def get_exception_telemetry(
    limit: int = Query(100, ge=1, le=500),
    tenant_id: Optional[int] = Query(None),
    _admin=Depends(_require_admin),
    db=Depends(_get_db),
):
    query = """
        SELECT
            e.id, e.correlation_id, e.tenant_id, t.name AS tenant_name,
            e.agent_module, e.error_type, e.error_message, e.stack_trace,
            e.created_at
        FROM exception_log e
        LEFT JOIN tenants t ON t.id = e.tenant_id
    """
    params = []
    if tenant_id is not None:
        query += " WHERE e.tenant_id = %s"
        params.append(tenant_id)
    query += " ORDER BY e.created_at DESC LIMIT %s"
    params.append(limit)

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        rows = [dict(row) for row in cur.fetchall()]

    return {"exceptions": rows, "count": len(rows)}
