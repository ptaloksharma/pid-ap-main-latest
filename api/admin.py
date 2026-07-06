"""
api/admin.py
Super-admin endpoints for tenant and user management.
All routes require role = 'admin'.

POST  /admin/tenants                     — create a new client company (tenant)
GET   /admin/tenants                     — list all tenants + user counts
POST  /admin/tenants/{tenant_id}/users   — create a login user inside a tenant
GET   /admin/tenants/{tenant_id}/users   — list users in a tenant
PATCH /admin/users/{user_id}/deactivate  — disable a user's access
PATCH /admin/users/{user_id}/activate    — re-enable a user's access
"""

import logging
import os
import re
from typing import Optional

import bcrypt as _bcrypt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel

log = logging.getLogger("admin_api")

JWT_SECRET    = os.getenv("JWT_SECRET_KEY", "change-me-in-production")
JWT_ALGORITHM = "HS256"

router = APIRouter(prefix="/admin", tags=["admin"])
_oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/login")

VALID_ROLES = {"clerk", "ap_manager", "admin"}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_db():
    from db.connection import get_conn
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


def _require_admin(token: str = Depends(_oauth2), db=Depends(_get_db)) -> dict:
    """JWT auth guard — only the 'admin' role may call these endpoints."""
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
            "SELECT id, email, role, full_name, tenant_id FROM users WHERE email = %s AND is_active = true",
            (email,),
        )
        user = cur.fetchone()

    if not user:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Requires admin role")
    return dict(user)


def _slugify(name: str) -> str:
    slug = name.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return slug.strip("-")[:100]


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class CreateTenantRequest(BaseModel):
    name: str
    slug: Optional[str] = None  # auto-derived from name if omitted


class CreateUserRequest(BaseModel):
    email: str
    password: str
    full_name: str
    role: str  # clerk | ap_manager | admin


class CreateVendorRequest(BaseModel):
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    tax_id: Optional[str] = None
    address: Optional[str] = None
    payment_terms: Optional[int] = 30


class UpdateVendorRequest(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    tax_id: Optional[str] = None
    address: Optional[str] = None
    payment_terms: Optional[int] = None


# ---------------------------------------------------------------------------
# POST /admin/tenants — add a new client company
# ---------------------------------------------------------------------------

@router.post("/tenants", status_code=201)
def create_tenant(
    body: CreateTenantRequest,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    slug = (body.slug or _slugify(body.name))
    if not slug:
        raise HTTPException(status_code=400, detail="Cannot derive a slug from that name. Provide one explicitly.")

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        try:
            cur.execute(
                """
                INSERT INTO tenants (name, slug)
                VALUES (%s, %s)
                RETURNING id, name, slug, is_active, created_at
                """,
                (body.name, slug),
            )
            tenant = dict(cur.fetchone())
        except Exception as exc:
            if "unique" in str(exc).lower():
                raise HTTPException(
                    status_code=409,
                    detail=f"Slug '{slug}' is already taken. Pass a different slug.",
                )
            raise
    db.commit()

    log.info(f"Tenant created: '{tenant['name']}' id={tenant['id']} by {_admin['email']}")
    return tenant


# ---------------------------------------------------------------------------
# GET /admin/tenants — list all tenants with their active user counts
# ---------------------------------------------------------------------------

@router.get("/tenants")
def list_tenants(db=Depends(_get_db), _admin=Depends(_require_admin)):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT t.id, t.name, t.slug, t.is_active, t.created_at,
               COUNT(DISTINCT u.id) AS active_users,
               COUNT(DISTINCT v.id) AS vendor_count
            FROM tenants t
            LEFT JOIN users u ON u.tenant_id = t.id AND u.is_active = true
            LEFT JOIN vendors v ON v.tenant_id = t.id
            GROUP BY t.id
            ORDER BY t.created_at DESC
        """)
        rows = [dict(r) for r in cur.fetchall()]
    return {"items": rows}


# ---------------------------------------------------------------------------
# POST /admin/tenants/{tenant_id}/users — create a user inside a tenant
# ---------------------------------------------------------------------------

@router.post("/tenants/{tenant_id}/users", status_code=201)
def create_user(
    tenant_id: int,
    body: CreateUserRequest,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    if body.role not in VALID_ROLES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid role '{body.role}'. Allowed: {', '.join(sorted(VALID_ROLES))}",
        )

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, name FROM tenants WHERE id = %s AND is_active = true", (tenant_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Tenant not found")

    pw_hash = _bcrypt.hashpw(body.password.encode(), _bcrypt.gensalt()).decode()

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        try:
            cur.execute(
                """
                INSERT INTO users (email, role, full_name, password_hash, tenant_id)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, email, role, full_name, is_active, tenant_id, created_at
                """,
                (body.email, body.role, body.full_name, pw_hash, tenant_id),
            )
            user = dict(cur.fetchone())
        except Exception as exc:
            if "unique" in str(exc).lower():
                raise HTTPException(
                    status_code=409,
                    detail=f"Email '{body.email}' is already registered.",
                )
            raise
    db.commit()

    log.info(f"User created: {user['email']} role={user['role']} tenant_id={tenant_id} by {_admin['email']}")
    return user


# ---------------------------------------------------------------------------
# GET /admin/tenants/{tenant_id}/users — list all users in a tenant
# ---------------------------------------------------------------------------

@router.get("/tenants/{tenant_id}/users")
def list_tenant_users(
    tenant_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id FROM tenants WHERE id = %s", (tenant_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Tenant not found")

        cur.execute(
            """
            SELECT id, email, role, full_name, is_active, created_at
            FROM users
            WHERE tenant_id = %s
            ORDER BY created_at DESC
            """,
            (tenant_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    return {"items": rows}


# ---------------------------------------------------------------------------
# GET /admin/tenants/{tenant_id}/vendors — list vendors for a tenant
# ---------------------------------------------------------------------------

@router.get("/tenants/{tenant_id}/vendors")
def list_tenant_vendors(
    tenant_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id FROM tenants WHERE id = %s", (tenant_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Tenant not found")

        cur.execute(
            """
            SELECT id, name, email, phone, tax_id, address, payment_terms,
                   is_active, created_at
            FROM vendors
            WHERE tenant_id = %s
            ORDER BY created_at DESC
            """,
            (tenant_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    return {"items": rows}


# ---------------------------------------------------------------------------
# POST /admin/tenants/{tenant_id}/vendors — add a vendor to a tenant
# ---------------------------------------------------------------------------

@router.post("/tenants/{tenant_id}/vendors", status_code=201)
def create_vendor(
    tenant_id: int,
    body: CreateVendorRequest,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id FROM tenants WHERE id = %s AND is_active = true", (tenant_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Tenant not found")

        cur.execute(
            """
            INSERT INTO vendors (name, email, phone, tax_id, address, payment_terms, tenant_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, name, email, phone, tax_id, address, payment_terms, is_active, created_at
            """,
            (
                body.name,
                body.email,
                body.phone,
                body.tax_id,
                body.address,
                body.payment_terms,
                tenant_id,
            ),
        )
        vendor = dict(cur.fetchone())
    db.commit()
    log.info(f"Vendor created: '{vendor['name']}' id={vendor['id']} tenant_id={tenant_id} by {_admin['email']}")
    return vendor


# ---------------------------------------------------------------------------
# PATCH /admin/vendors/{vendor_id}/deactivate — remove a vendor from active roster
# ---------------------------------------------------------------------------

@router.patch("/vendors/{vendor_id}/deactivate")
def deactivate_vendor(
    vendor_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE vendors SET is_active = false WHERE id = %s RETURNING id, name, email, is_active",
            (vendor_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Vendor not found")
    db.commit()

    log.info(f"Vendor deactivated: id={vendor_id} ({row['name']}) by {_admin['email']}")
    return dict(row)


# ---------------------------------------------------------------------------
# PATCH /admin/vendors/{vendor_id}/activate — restore a vendor's active status
# ---------------------------------------------------------------------------

@router.patch("/vendors/{vendor_id}/activate")
def activate_vendor(
    vendor_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE vendors SET is_active = true WHERE id = %s RETURNING id, name, email, is_active",
            (vendor_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Vendor not found")
    db.commit()

    log.info(f"Vendor activated: id={vendor_id} ({row['name']}) by {_admin['email']}")
    return dict(row)


# ---------------------------------------------------------------------------
# PATCH /admin/vendors/{vendor_id} — update vendor details
# ---------------------------------------------------------------------------

@router.patch("/vendors/{vendor_id}")
def update_vendor(
    vendor_id: int,
    body: UpdateVendorRequest,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    # Build dynamic UPDATE statement with only non-None fields
    updates = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.email is not None:
        updates["email"] = body.email
    if body.phone is not None:
        updates["phone"] = body.phone
    if body.tax_id is not None:
        updates["tax_id"] = body.tax_id
    if body.address is not None:
        updates["address"] = body.address
    if body.payment_terms is not None:
        updates["payment_terms"] = body.payment_terms

    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")

    set_clause = ", ".join([f"{k} = %s" for k in updates.keys()])
    values = list(updates.values()) + [vendor_id]

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"UPDATE vendors SET {set_clause} WHERE id = %s RETURNING id, name, email, phone, tax_id, address, payment_terms, is_active, created_at",
            values,
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Vendor not found")
    db.commit()

    log.info(f"Vendor updated: id={vendor_id} ({row['name']}) by {_admin['email']}")
    return dict(row)


# ---------------------------------------------------------------------------
# PATCH /admin/users/{user_id}/deactivate — remove a user's access
# ---------------------------------------------------------------------------

@router.patch("/users/{user_id}/deactivate")
def deactivate_user(
    user_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE users SET is_active = false WHERE id = %s RETURNING id, email, is_active",
            (user_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    db.commit()

    log.info(f"User deactivated: id={user_id} ({row['email']}) by {_admin['email']}")
    return dict(row)


# ---------------------------------------------------------------------------
# PATCH /admin/users/{user_id}/activate — restore a user's access
# ---------------------------------------------------------------------------

@router.patch("/users/{user_id}/activate")
def activate_user(
    user_id: int,
    db=Depends(_get_db),
    _admin=Depends(_require_admin),
):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE users SET is_active = true WHERE id = %s RETURNING id, email, is_active",
            (user_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="User not found")
    db.commit()

    log.info(f"User activated: id={user_id} ({row['email']}) by {_admin['email']}")
    return dict(row)
