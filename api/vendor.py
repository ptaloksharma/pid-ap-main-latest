"""
api/vendor.py
Vendor-facing API router for AP Studio.

Endpoints:
  POST /vendor/auth/login
  GET  /vendor/invoices
  GET  /vendor/invoices/{invoice_id}
  POST /vendor/invoices/upload
"""

import logging
import os
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

import bcrypt as _bcrypt
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from pydantic import BaseModel
from psycopg2.extras import RealDictCursor

log = logging.getLogger("vendor_api")

JWT_SECRET    = os.getenv("JWT_SECRET_KEY", "change-me-in-production")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_H  = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

router = APIRouter(prefix="/vendor", tags=["vendor"])
oauth2_vendor = OAuth2PasswordBearer(tokenUrl="/vendor/auth/login", auto_error=False)


# ---------------------------------------------------------------------------
# DB dependency (mirrors api/main.py — kept local to avoid circular import)
# ---------------------------------------------------------------------------

def get_db():
    from db.connection import get_conn
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Serialisation helper
# ---------------------------------------------------------------------------

def _s(obj):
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
# Auth helpers
# ---------------------------------------------------------------------------

class VendorLoginRequest(BaseModel):
    email: str
    password: str


def _create_vendor_token(vu: dict) -> str:
    payload = {
        "sub":            vu["email"],
        "role":           "vendor",
        "vendor_user_id": vu["id"],
        "vendor_id":      vu["vendor_id"],
        "vendor_name":    vu.get("vendor_name", ""),
        "full_name":      vu.get("full_name", ""),
        "tenant_id":      vu.get("tenant_id"),
        "exp":            datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_H),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def get_current_vendor_user(
    token: str = Depends(oauth2_vendor),
    db=Depends(get_db),
) -> dict:
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        if payload.get("role") != "vendor":
            raise HTTPException(status_code=403, detail="Vendor portal access only")
        vendor_user_id = payload.get("vendor_user_id")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT vu.id, vu.email, vu.full_name, vu.vendor_id,
                      v.name AS vendor_name, v.tenant_id
               FROM vendor_users vu
               JOIN vendors v ON vu.vendor_id = v.id
               WHERE vu.id = %s AND vu.is_active = true""",
            (vendor_user_id,),
        )
        vu = cur.fetchone()

    if not vu:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    return dict(vu)


# ---------------------------------------------------------------------------
# POST /vendor/auth/login
# ---------------------------------------------------------------------------

@router.post("/auth/login")
def vendor_login(body: VendorLoginRequest, db=Depends(get_db)):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT vu.id, vu.email, vu.full_name, vu.vendor_id, vu.password_hash,
                      v.name AS vendor_name, v.tenant_id
               FROM vendor_users vu
               JOIN vendors v ON vu.vendor_id = v.id
               WHERE vu.email = %s AND vu.is_active = true""",
            (body.email,),
        )
        vu = cur.fetchone()

    if not vu or not vu.get("password_hash"):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    try:
        ok = _bcrypt.checkpw(body.password.encode(), vu["password_hash"].encode())
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = _create_vendor_token(dict(vu))
    return {
        "access_token": token,
        "token_type":   "bearer",
        "user": {
            "id":          vu["id"],
            "email":       vu["email"],
            "full_name":   vu["full_name"],
            "vendor_id":   vu["vendor_id"],
            "vendor_name": vu["vendor_name"],
            "role":        "vendor",
        },
    }


# ---------------------------------------------------------------------------
# GET /vendor/invoices
# ---------------------------------------------------------------------------

_VENDOR_LATERAL = """
    LEFT JOIN LATERAL (
        SELECT status, confidence_score, notes
        FROM invoice_status
        WHERE invoice_id = i.id
        ORDER BY id DESC LIMIT 1
    ) s ON true
"""


@router.get("/invoices")
def list_vendor_invoices(db=Depends(get_db), vu=Depends(get_current_vendor_user)):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"""
            SELECT
                i.id              AS invoice_id,
                i.invoice_number,
                i.total_amount,
                i.currency,
                i.invoice_date,
                i.due_date,
                i.created_at,
                i.vendor_user_id,
                s.status,
                s.confidence_score,
                s.notes
            FROM invoices i
            {_VENDOR_LATERAL}
            WHERE i.vendor_id = %s AND i.tenant_id = %s
            ORDER BY i.created_at DESC
            """,
            (vu["vendor_id"], vu["tenant_id"]),
        )
        rows = [dict(r) for r in cur.fetchall()]
    return _s({"items": rows})


# ---------------------------------------------------------------------------
# GET /vendor/invoices/{invoice_id}
# ---------------------------------------------------------------------------

@router.get("/invoices/{invoice_id}")
def get_vendor_invoice(
    invoice_id: int,
    db=Depends(get_db),
    vu=Depends(get_current_vendor_user),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT i.id AS invoice_id, i.invoice_number, i.total_amount, i.currency,
                   i.invoice_date, i.due_date, i.created_at,
                   po.po_number
            FROM invoices i
            LEFT JOIN purchase_orders po ON i.po_id = po.id
            WHERE i.id = %s AND i.vendor_id = %s AND i.tenant_id = %s
            """,
            (invoice_id, vu["vendor_id"], vu["tenant_id"]),
        )
        inv = cur.fetchone()

    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    inv = dict(inv)

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT status, confidence_score, validation_result, rationale, notes, created_at
               FROM invoice_status
               WHERE invoice_id = %s
                 AND invoice_id IN (SELECT id FROM invoices WHERE vendor_id = %s)
               ORDER BY id DESC LIMIT 1""",
            (invoice_id, vu["vendor_id"]),
        )
        latest_status = cur.fetchone()

        cur.execute(
            """SELECT line_number, description, quantity, unit_price, total_price
               FROM invoice_line_items
               WHERE invoice_id = %s ORDER BY line_number""",
            (invoice_id,),
        )
        line_items = [dict(r) for r in cur.fetchall()]

    return _s({
        **inv,
        "latest_status": dict(latest_status) if latest_status else None,
        "line_items":    line_items,
    })


# ---------------------------------------------------------------------------
# POST /vendor/invoices/upload
# ---------------------------------------------------------------------------

@router.post("/invoices/upload")
async def vendor_upload_invoice(
    file:            UploadFile       = File(...),
    invoice_number:  Optional[str]    = Form(None),
    invoice_date:    Optional[str]    = Form(None),
    due_date:        Optional[str]    = Form(None),
    po_number_hint:  Optional[str]    = Form(None),
    notes:           Optional[str]    = Form(None),
    db=Depends(get_db),
    vu=Depends(get_current_vendor_user),
):
    from ingestion.watcher import SUPPORTED_EXT
    from ingestion.s3_utils import upload_to_s3, send_sqs_message
    from db.connection import write_audit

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
    tmp_path = Path(tempfile.gettempdir()) / unique_name

    try:
        tmp_path.write_bytes(await file.read())
        upload_to_s3(tmp_path, s3_key)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"S3 upload failed: {exc}")
    finally:
        tmp_path.unlink(missing_ok=True)

    # Record in ingestion_queue
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingestion_queue (file_name, file_path, status, tenant_id)
            VALUES (%s, %s, 'pending', %s)
            RETURNING id
            """,
            (file.filename, s3_key, vu.get("tenant_id")),
        )
        queue_id = cur.fetchone()[0]
    db.commit()

    # Include vendor metadata in SQS message so the worker can apply it post-extraction
    vendor_hints = {
        "vendor_user_id": vu["id"],
        "vendor_id":      vu["vendor_id"],
    }
    if invoice_number:
        vendor_hints["invoice_number"] = invoice_number
    if invoice_date:
        vendor_hints["invoice_date"] = invoice_date
    if due_date:
        vendor_hints["due_date"] = due_date
    if po_number_hint:
        vendor_hints["po_number_hint"] = po_number_hint
    if notes:
        vendor_hints["notes"] = notes

    try:
        send_sqs_message(sqs_queue_url, {
            "s3_key":            s3_key,
            "original_filename": file.filename,
            "queue_id":          queue_id,
            "vendor_hints":      vendor_hints,
            "tenant_id":         vu.get("tenant_id"),
        })
    except Exception as exc:
        log.error(f"SQS enqueue failed for queue_id={queue_id}: {exc}")
        raise HTTPException(status_code=500, detail=f"SQS enqueue failed: {exc}")

    write_audit(
        db,
        agent="vendor_api",
        action="vendor_invoice_upload_queued",
        entity_type="ingestion_queue",
        entity_id=queue_id,
        payload={
            "s3_key":         s3_key,
            "vendor_user_id": vu["id"],
            "vendor_id":      vu["vendor_id"],
            "vendor_name":    vu["vendor_name"],
            "filename":       file.filename,
        },
        tenant_id=vu.get("tenant_id"),
        commit=True,
    )

    return {
        "status":   "queued",
        "s3_key":   s3_key,
        "queue_id": queue_id,
        "message":  "Invoice received and queued for processing.",
    }
