"""
api/main.py
AP Studio — FastAPI backend.

Endpoints
---------
POST /auth/login
GET  /invoices
GET  /invoices/{invoice_id}
POST /invoices/{invoice_id}/approve
POST /invoices/{invoice_id}/reject
POST /invoices/{invoice_id}/query
GET  /dashboard/summary
GET  /audit-log
GET  /api/telemetry/tokens
GET  /api/telemetry/exceptions

Authentication: JWT (HS256).  Roles: clerk (read-only), ap_manager, admin.
DB connection is read from environment variables — no hardcoded localhost.
"""

import os, sys, logging, tempfile
from datetime import datetime, date, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import psycopg2
import yaml
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordBearer
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
import bcrypt as _bcrypt
from psycopg2.extras import Json, RealDictCursor
from pydantic import BaseModel
from api.vendor import router as vendor_router
from api.admin import router as admin_router
from api.telemetry import router as telemetry_router

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit
from api.connectors.outbound import send_notification
from ingestion.watcher import SUPPORTED_EXT
from ingestion.s3_utils import upload_to_s3, send_sqs_message

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

JWT_SECRET     = os.getenv("JWT_SECRET_KEY", "change-me-in-production")
JWT_ALGORITHM  = "HS256"
JWT_EXPIRE_H   = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

def _hash_pw(password: str) -> str:
    return _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()

def _verify_pw(password: str, hashed: str) -> bool:
    try:
        return _bcrypt.checkpw(password.encode(), hashed.encode())
    except Exception:
        return False

oauth2_scheme  = OAuth2PasswordBearer(tokenUrl="/auth/login")

AGENT = "api"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(AGENT)

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

if JWT_SECRET == "change-me-in-production":
    log.warning(
        "JWT_SECRET_KEY is using the insecure default value. "
        "Set JWT_SECRET_KEY in .env before deploying to production."
    )

app = FastAPI(title="AP Studio", version="1.0.0", docs_url="/docs")

_cors_origins_raw = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:8000")
_allowed_origins = [o.strip() for o in _cors_origins_raw.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(vendor_router)
app.include_router(admin_router)
app.include_router(telemetry_router)

DASHBOARD_DIR = ROOT / "dashboard"
_assets_dir = DASHBOARD_DIR / "assets"
if _assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=_assets_dir), name="frontend-assets")

# ---------------------------------------------------------------------------
# DB dependency
# ---------------------------------------------------------------------------

def get_db():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Serialisation helper
# ---------------------------------------------------------------------------

def _s(obj):
    """Recursively make psycopg2 result types JSON-serialisable."""
    if isinstance(obj, dict):
        return {k: _s(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_s(i) for i in obj]
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj

# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    email: str
    password: str

class RejectRequest(BaseModel):
    reason: str

class QueryRequest(BaseModel):
    message: str

# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _create_token(data: dict) -> str:
    payload = {**data, "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_H)}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db=Depends(get_db),
) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        email: str = payload.get("sub")
        if not email:
            raise HTTPException(status_code=401, detail="Invalid token")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, email, role, full_name, tenant_id FROM users WHERE email = %s AND is_active = true",
            (email,),
        )
        user = cur.fetchone()

    if not user:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    return dict(user)


def require_ap_staff(user: dict = Depends(get_current_user)) -> dict:
    """Allows clerk and ap_manager only. Admin role is restricted to system administration."""
    if user["role"] == "admin":
        raise HTTPException(status_code=403, detail="Admin accounts cannot access invoice data")
    return user


def require_manager(user: dict = Depends(require_ap_staff)) -> dict:
    if user["role"] not in ("ap_manager",):
        raise HTTPException(status_code=403, detail="Requires ap_manager role")
    return user

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@app.post("/auth/login")
def login(body: LoginRequest, db=Depends(get_db)):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT id, email, role, full_name, password_hash, tenant_id
               FROM users WHERE email = %s AND is_active = true""",
            (body.email,),
        )
        user = cur.fetchone()

    if not user or not user.get("password_hash"):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not _verify_pw(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = _create_token({
        "sub":       user["email"],
        "role":      user["role"],
        "user_id":   user["id"],
        "tenant_id": user["tenant_id"],
    })
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id":        user["id"],
            "email":     user["email"],
            "role":      user["role"],
            "full_name": user["full_name"],
            "tenant_id": user["tenant_id"],
        },
    }

# ---------------------------------------------------------------------------
# Invoice list
# ---------------------------------------------------------------------------

_LATEST_LATERAL = """
    LEFT JOIN LATERAL (
        SELECT status, confidence_score, validation_result, rationale
        FROM invoice_status
        WHERE invoice_id = i.id
        ORDER BY id DESC LIMIT 1
    ) s ON true
"""


def _status_filter(status_param: Optional[str]) -> tuple[list, list]:
    """Return (where_clauses, params) for a status param that may be CSV."""
    if not status_param:
        return [], []
    values = [v.strip() for v in status_param.split(",") if v.strip()]
    if len(values) == 1:
        return ["s.status = %s"], [values[0]]
    placeholders = ", ".join(["%s"] * len(values))
    return [f"s.status IN ({placeholders})"], values


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/invoices")
def list_invoices(
    status: Optional[str] = None,
    vendor_id: Optional[int] = None,
    match_type: Optional[str] = None,
    min_confidence: Optional[float] = None,
    max_confidence: Optional[float] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    db=Depends(get_db),
    _user=Depends(require_ap_staff),
):
    where, params = _status_filter(status)
    where.append("i.tenant_id = %s")
    params.append(_user["tenant_id"])

    if vendor_id is not None:
        where.append("i.vendor_id = %s"); params.append(vendor_id)
    if match_type:
        where.append("s.validation_result->>'match_type' = %s"); params.append(match_type)
    if min_confidence is not None:
        where.append("s.confidence_score >= %s"); params.append(min_confidence)
    if max_confidence is not None:
        where.append("s.confidence_score <= %s"); params.append(max_confidence)
    if date_from:
        where.append("i.invoice_date >= %s"); params.append(date_from)
    if date_to:
        where.append("i.invoice_date <= %s"); params.append(date_to)

    where_sql = " AND ".join(where)
    offset    = (page - 1) * page_size

    data_sql = f"""
        SELECT
            i.id              AS invoice_id,
            i.invoice_number,
            COALESCE(v.name, 'Unknown') AS vendor_name,
            po.po_number,
            i.total_amount,
            i.currency,
            s.status,
            s.confidence_score,
            s.validation_result -> 'flags'  AS flags,
            i.due_date,
            i.created_at
        FROM invoices i
        LEFT JOIN vendors v           ON i.vendor_id = v.id
        LEFT JOIN purchase_orders po ON i.po_id   = po.id
        {_LATEST_LATERAL}
        WHERE {where_sql}
        ORDER BY i.created_at DESC
        LIMIT %s OFFSET %s
    """

    count_sql = f"""
        SELECT COUNT(*)
        FROM invoices i
        LEFT JOIN vendors v           ON i.vendor_id = v.id
        LEFT JOIN purchase_orders po ON i.po_id   = po.id
        {_LATEST_LATERAL}
        WHERE {where_sql}
    """

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(count_sql, params)
        total = cur.fetchone()["count"]
        cur.execute(data_sql, params + [page_size, offset])
        rows = [dict(r) for r in cur.fetchall()]

    return _s({"total": total, "page": page, "page_size": page_size, "items": rows})

# ---------------------------------------------------------------------------
# Invoice detail
# ---------------------------------------------------------------------------

@app.get("/invoices/{invoice_id}")
def get_invoice(
    invoice_id: int,
    db=Depends(get_db),
    _user=Depends(require_ap_staff),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT
                i.*,
                COALESCE(v.name, 'Unknown')          AS vendor_name,
                v.email           AS vendor_email,
                v.payment_terms   AS vendor_payment_terms,
                v.is_active       AS vendor_is_active,
                po.po_number,
                po.total_amount   AS po_total_amount,
                po.currency       AS po_currency,
                po.issue_date     AS po_issue_date
            FROM invoices i
            LEFT JOIN vendors v           ON i.vendor_id = v.id
            LEFT JOIN purchase_orders po ON i.po_id   = po.id
            WHERE i.id = %s AND i.tenant_id = %s
            """,
            (invoice_id, _user["tenant_id"]),
        )
        inv = cur.fetchone()

    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    inv = dict(inv)

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT line_number, description, quantity, unit_price, total_price, po_line_item_id,
                      gl_code, cc_code, pc_code, gl_cc_confidence, gl_cc_tier
               FROM invoice_line_items
               WHERE invoice_id = %s ORDER BY line_number""",
            (invoice_id,),
        )
        line_items = [dict(r) for r in cur.fetchall()]

        cur.execute(
            """SELECT status, confidence_score, validation_result, rationale, created_at
               FROM invoice_status
               WHERE invoice_id = %s ORDER BY id DESC LIMIT 1""",
            (invoice_id,),
        )
        latest_status = cur.fetchone()

        cur.execute(
            """SELECT event_time, agent, action, payload, status, error_message
               FROM audit_log
               WHERE entity_id = %s AND entity_type = 'invoice'
                 AND tenant_id = %s
               ORDER BY event_time DESC LIMIT 50""",
            (invoice_id, _user["tenant_id"]),
        )
        audit_entries = [dict(r) for r in cur.fetchall()]

    return _s({
        **inv,
        "line_items":    line_items,
        "latest_status": dict(latest_status) if latest_status else None,
        "vendor_trust":  "active" if inv.get("vendor_is_active") else "inactive",
        "audit_log":     audit_entries,
    })

# ---------------------------------------------------------------------------
# Approve / Reject / Query
# ---------------------------------------------------------------------------

def _require_invoice(invoice_id: int, db, tenant_id) -> dict:
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, invoice_number FROM invoices WHERE id = %s AND tenant_id = %s",
            (invoice_id, tenant_id),
        )
        inv = cur.fetchone()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return dict(inv)


def _insert_status(db, invoice_id: int, new_status: str, notes: str = None):
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO invoice_status (invoice_id, status, notes)
            VALUES (%s, %s, %s)
            ON CONFLICT (invoice_id) DO UPDATE
                SET status     = EXCLUDED.status,
                    notes      = EXCLUDED.notes,
                    created_at = NOW()
            """,
            (invoice_id, new_status, notes),
        )
    db.commit()


@app.post("/invoices/{invoice_id}/approve")
def approve_invoice(
    invoice_id: int,
    db=Depends(get_db),
    user=Depends(require_manager),
):
    _require_invoice(invoice_id, db, user["tenant_id"])
    _insert_status(db, invoice_id, "approved")
    write_audit(
        db,
        agent=AGENT,
        action="manual_approval",
        entity_type="invoice",
        entity_id=invoice_id,
        payload={"actor": user["email"], "invoice_id": invoice_id},
        tenant_id=user["tenant_id"],
        commit=True,
    )
    send_notification(invoice_id, "approved", {"actor": user["email"]}, db)
    log.info(f"Invoice {invoice_id} approved by {user['email']}")
    return {"status": "approved", "invoice_id": invoice_id}


@app.post("/invoices/{invoice_id}/reject")
def reject_invoice(
    invoice_id: int,
    body: RejectRequest,
    db=Depends(get_db),
    user=Depends(require_manager),
):
    _require_invoice(invoice_id, db, user["tenant_id"])
    _insert_status(db, invoice_id, "rejected", notes=body.reason)
    write_audit(
        db,
        agent=AGENT,
        action="manual_rejection",
        entity_type="invoice",
        entity_id=invoice_id,
        payload={"actor": user["email"], "reason": body.reason, "invoice_id": invoice_id},
        tenant_id=user["tenant_id"],
        commit=True,
    )
    send_notification(invoice_id, "rejected", {"actor": user["email"], "reason": body.reason}, db)
    log.info(f"Invoice {invoice_id} rejected by {user['email']}: {body.reason}")
    return {"status": "rejected", "invoice_id": invoice_id}


@app.post("/invoices/{invoice_id}/query")
def query_invoice(
    invoice_id: int,
    body: QueryRequest,
    db=Depends(get_db),
    user=Depends(require_manager),
):
    _require_invoice(invoice_id, db, user["tenant_id"])
    _insert_status(db, invoice_id, "query_raised", notes=body.message)
    write_audit(
        db,
        agent=AGENT,
        action="query_raised",
        entity_type="invoice",
        entity_id=invoice_id,
        payload={"actor": user["email"], "message": body.message, "invoice_id": invoice_id},
        tenant_id=user["tenant_id"],
        commit=True,
    )
    send_notification(invoice_id, "query_raised", {"actor": user["email"], "message": body.message}, db)
    log.info(f"Query raised on invoice {invoice_id} by {user['email']}")
    return {"status": "query_raised", "invoice_id": invoice_id}

# ---------------------------------------------------------------------------
# Client-side invoice upload
# ---------------------------------------------------------------------------

import uuid as _uuid

@app.post("/invoices/upload")
async def client_upload_invoice(
    file:           UploadFile      = File(...),
    po_number_hint: Optional[str]   = None,
    vendor_hint:    Optional[str]   = None,
    notes:          Optional[str]   = None,
    db=Depends(get_db),
    user=Depends(require_ap_staff),
):
    ext = Path(file.filename).suffix.lower()
    if ext not in SUPPORTED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(SUPPORTED_EXT))}",
        )

    sqs_queue_url = os.getenv("AWS_SQS_QUEUE_URL", "")
    if not sqs_queue_url:
        raise HTTPException(status_code=500, detail="AWS_SQS_QUEUE_URL is not configured")

    unique_name = f"{_uuid.uuid4().hex}_{Path(file.filename).name}"
    s3_key      = f"inbox/{unique_name}"
    tmp_path    = Path(tempfile.gettempdir()) / unique_name

    try:
        tmp_path.write_bytes(await file.read())
        upload_to_s3(tmp_path, s3_key)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"S3 upload failed: {exc}")
    finally:
        tmp_path.unlink(missing_ok=True)

    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO ingestion_queue (file_name, file_path, status, tenant_id) VALUES (%s, %s, 'pending', %s) RETURNING id",
            (file.filename, s3_key, user["tenant_id"]),
        )
        queue_id = cur.fetchone()[0]
    db.commit()

    hints = {"uploaded_by": user["email"], "upload_source": "client_portal"}
    if po_number_hint: hints["po_number_hint"] = po_number_hint
    if vendor_hint:    hints["vendor_hint"]    = vendor_hint
    if notes:          hints["notes"]          = notes

    try:
        send_sqs_message(sqs_queue_url, {
            "s3_key":            s3_key,
            "original_filename": file.filename,
            "queue_id":          queue_id,
            "vendor_hints":      hints,
            "tenant_id":         user["tenant_id"],
        })
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"SQS enqueue failed: {exc}")

    write_audit(
        db, agent=AGENT, action="client_invoice_upload",
        entity_type="ingestion_queue", entity_id=queue_id,
        payload={"s3_key": s3_key, "actor": user["email"], "filename": file.filename},
        tenant_id=user["tenant_id"], commit=True,
    )
    return {"status": "queued", "queue_id": queue_id, "message": "Invoice queued for processing."}

# ---------------------------------------------------------------------------
# Dashboard summary
# ---------------------------------------------------------------------------

@app.get("/dashboard/summary")
def dashboard_summary(db=Depends(get_db), _user=Depends(require_ap_staff)):
    tenant_id = _user["tenant_id"]
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (is_.invoice_id)
                    is_.invoice_id, is_.status, is_.confidence_score
                FROM invoice_status is_
                JOIN invoices i ON is_.invoice_id = i.id
                WHERE i.tenant_id = %s
                ORDER BY is_.invoice_id, is_.id DESC
            )
            SELECT
                COUNT(*)                                                                      AS total,
                COUNT(*) FILTER (WHERE status IN ('extracted','pending_approval','flagged'))  AS pending,
                COUNT(*) FILTER (WHERE status = 'flagged')                                   AS flagged,
                COUNT(*) FILTER (WHERE status = 'escalated')                                 AS escalated,
                COUNT(*) FILTER (WHERE status = 'approved')                                  AS approved,
                COUNT(*) FILTER (WHERE status = 'rejected')                                  AS rejected,
                ROUND(AVG(confidence_score)::numeric, 1)                                     AS avg_confidence
            FROM latest
        """, (tenant_id,))
        counts = dict(cur.fetchone())

        cur.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (is_.invoice_id)
                    is_.invoice_id, is_.status
                FROM invoice_status is_
                JOIN invoices i ON is_.invoice_id = i.id
                WHERE i.tenant_id = %s
                ORDER BY is_.invoice_id, is_.id DESC
            )
            SELECT ls.status,
                   COUNT(*)                              AS count,
                   COALESCE(SUM(i.total_amount), 0)     AS total_value
            FROM latest ls
            JOIN invoices i ON ls.invoice_id = i.id
            GROUP BY ls.status
            ORDER BY ls.status
        """, (tenant_id,))
        by_status = [dict(r) for r in cur.fetchall()]

    return _s({**counts, "by_status": by_status})

# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------

@app.get("/audit-log")
def audit_log_list(
    invoice_id: Optional[int] = None,
    actor: Optional[str] = None,
    action: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=500),
    db=Depends(get_db),
    _user=Depends(require_ap_staff),
):
    where, params = ["tenant_id = %s"], [_user["tenant_id"]]

    if invoice_id is not None:
        where.append("entity_id = %s AND entity_type = 'invoice'")
        params.append(invoice_id)
    if actor:
        where.append("(agent = %s OR payload->>'actor' = %s)")
        params += [actor, actor]
    if action:
        where.append("action = %s"); params.append(action)
    if date_from:
        where.append("event_time >= %s"); params.append(date_from)
    if date_to:
        where.append("event_time < %s"); params.append(date_to + timedelta(days=1))

    offset = (page - 1) * page_size
    sql = f"""
        SELECT id, event_time, agent, action, entity_type, entity_id,
               payload, status, error_message
        FROM audit_log
        WHERE {' AND '.join(where)}
        ORDER BY event_time DESC
        LIMIT %s OFFSET %s
    """
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, params + [page_size, offset])
        rows = [dict(r) for r in cur.fetchall()]

    return _s({"items": rows, "page": page, "page_size": page_size})


# ---------------------------------------------------------------------------
# Ingestion upload
# ---------------------------------------------------------------------------

@app.post("/api/ingest/upload")
async def ingest_upload(
    file: UploadFile = File(...),
    db=Depends(get_db),
    _user: dict = Depends(get_current_user),
):
    import uuid

    ext = Path(file.filename).suffix.lower()
    if ext not in SUPPORTED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(SUPPORTED_EXT))}",
        )

    sqs_queue_url = os.getenv("AWS_SQS_QUEUE_URL", "")
    if not sqs_queue_url:
        raise HTTPException(status_code=500, detail="AWS_SQS_QUEUE_URL is not configured")

    unique_name = f"{uuid.uuid4().hex}_{Path(file.filename).name}"
    s3_key = f"inbox/{unique_name}"

    # Write upload to a temp file then push to S3
    tmp_path = Path(tempfile.gettempdir()) / unique_name
    try:
        tmp_path.write_bytes(await file.read())
        upload_to_s3(tmp_path, s3_key)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"S3 upload failed: {exc}")
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    # Record in ingestion_queue
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingestion_queue (file_name, file_path, status, tenant_id)
            VALUES (%s, %s, 'pending', %s)
            RETURNING id
            """,
            (file.filename, s3_key, _user["tenant_id"]),
        )
        queue_id = cur.fetchone()[0]
    db.commit()

    # Enqueue SQS message for the worker to pick up
    try:
        send_sqs_message(sqs_queue_url, {
            "s3_key":            s3_key,
            "original_filename": file.filename,
            "queue_id":          queue_id,
            "tenant_id":         _user["tenant_id"],
        })
    except Exception as exc:
        log.error(f"SQS enqueue failed for queue_id={queue_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"SQS enqueue failed: {exc}")

    write_audit(
        db,
        agent=AGENT,
        action="invoice_upload_queued",
        entity_type="ingestion_queue",
        entity_id=queue_id,
        payload={"s3_key": s3_key, "filename": file.filename},
        tenant_id=_user["tenant_id"],
        commit=True,
    )

    return {"status": "queued", "s3_key": s3_key, "queue_id": queue_id}

# ---------------------------------------------------------------------------
# SPA catch-all — must be registered last so API routes take precedence
# ---------------------------------------------------------------------------

#: Each of the 4 dashboard views resolves on: its own filename as the final
#: path segment (e.g. "dashboard/admin.html"), or one of its clean-path
#: aliases as the first path segment (e.g. "admin-portal/anything").
_DASHBOARD_VIEWS = (
    ("vendor.html",            ("vendor",)),
    ("admin.html",             ("admin-portal",)),
    ("telemetry_monitor.html", ("telemetry", "telemetry-monitor")),
    ("index.html",             ("index",)),
)


@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa(full_path: str):
    stripped      = full_path.strip("/")
    first_segment = stripped.split("/")[0] if stripped else ""
    last_segment  = stripped.split("/")[-1] if stripped else ""

    for filename, aliases in _DASHBOARD_VIEWS:
        filepath = DASHBOARD_DIR / filename
        if filepath.is_file() and (last_segment == filename or first_segment in aliases):
            return FileResponse(filepath)

    index = DASHBOARD_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="Frontend not built")
    return FileResponse(index)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api.main:app", host="0.0.0.0", port=int(os.getenv("PORT", 8000)), reload=True)
