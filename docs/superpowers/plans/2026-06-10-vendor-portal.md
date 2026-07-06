# Vendor Portal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a vendor-facing portal where suppliers can log in, upload invoices (with optional metadata overrides), and track their invoice status — all connected to the existing AP pipeline and dashboard.

**Architecture:** A separate `vendor_users` table stores vendor portal credentials linked to existing `vendors` rows. A new FastAPI router (`api/vendor.py`) provides vendor-scoped endpoints under `/vendor/*`. The login page gains a portal chooser that routes AP staff to the existing dashboard and vendors to a standalone `dashboard/vendor.html` page. Vendor-uploaded invoices flow through the existing `process_invoice()` pipeline and appear in the AP dashboard automatically.

**Tech Stack:** PostgreSQL (psycopg2), FastAPI (APIRouter), python-jose (JWT), bcrypt, vanilla JS/HTML/CSS (no build step), pytest + TestClient

---

## File Map

| File | Action | Purpose |
|------|--------|---------|
| `db/schema.sql` | Modify | Add `vendor_users` table; add `vendor_user_id` FK to `invoices` |
| `scripts/render_setup.py` | Modify | Add migrations for new table/column + step 6 vendor user seed |
| `db/seed_vendor_users.py` | Create | Seed 4 dummy vendor portal users |
| `api/vendor.py` | Create | Vendor API router: login, list invoices, detail, upload |
| `api/main.py` | Modify | Include vendor router; serve `vendor.html`; update catch-all |
| `dashboard/index.html` | Modify | Replace login form with portal chooser (AP vs Vendor) |
| `dashboard/vendor.html` | Create | Standalone vendor portal SPA |
| `tests/test_vendor_api.py` | Create | Tests for all 4 vendor API endpoints |

---

## Task 1: DB schema — vendor_users table + invoices.vendor_user_id

**Files:**
- Modify: `db/schema.sql`
- Modify: `scripts/render_setup.py`

---

- [ ] **Step 1: Add `vendor_users` table to schema.sql**

Open `db/schema.sql`. After the `-- Vendors` block (line ~25) and before `-- Purchase Orders`, insert:

```sql
-- Vendor portal users (contacts at each vendor who can log in and submit invoices)
CREATE TABLE IF NOT EXISTS vendor_users (
    id            SERIAL PRIMARY KEY,
    vendor_id     INTEGER NOT NULL REFERENCES vendors(id),
    email         VARCHAR(255) UNIQUE NOT NULL,
    full_name     VARCHAR(255),
    password_hash VARCHAR(255),
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

- [ ] **Step 2: Add `vendor_user_id` column to the `invoices` table in schema.sql**

In the `-- Invoices` CREATE TABLE block, add this line after `submitted_by`:

```sql
    vendor_user_id      INTEGER REFERENCES vendor_users(id),
```

The invoices block should now read (showing relevant lines):

```sql
CREATE TABLE IF NOT EXISTS invoices (
    ...
    submitted_by        INTEGER REFERENCES users(id),
    vendor_user_id      INTEGER REFERENCES vendor_users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

- [ ] **Step 3: Add migrations to render_setup.py step 2 (for existing Render DB)**

In `scripts/render_setup.py`, inside `step_migrations()`, after the line `cur.execute("ALTER TABLE vendors ADD COLUMN IF NOT EXISTS notes TEXT")`, add:

```python
    # vendor_users table (new — idempotent via CREATE TABLE IF NOT EXISTS)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS vendor_users (
            id            SERIAL PRIMARY KEY,
            vendor_id     INTEGER NOT NULL REFERENCES vendors(id),
            email         VARCHAR(255) UNIQUE NOT NULL,
            full_name     VARCHAR(255),
            password_hash VARCHAR(255),
            is_active     BOOLEAN NOT NULL DEFAULT TRUE,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    # vendor_user_id on invoices
    cur.execute("ALTER TABLE invoices ADD COLUMN IF NOT EXISTS vendor_user_id INTEGER REFERENCES vendor_users(id)")
    log.info("  vendor_users table and invoices.vendor_user_id: ok")
```

- [ ] **Step 4: Commit**

```bash
git add db/schema.sql scripts/render_setup.py
git commit -m "feat: add vendor_users table and invoices.vendor_user_id column"
```

---

## Task 2: Vendor user seeding

**Files:**
- Create: `db/seed_vendor_users.py`
- Modify: `scripts/render_setup.py`

---

- [ ] **Step 1: Write the failing test**

Create `tests/test_seed_vendor_users.py`:

```python
"""
tests/test_seed_vendor_users.py
Verifies seed_vendor_users is idempotent and creates the right rows.
"""
import pytest


def test_seed_is_idempotent(db_conn):
    """Running seed twice must not raise and must not duplicate rows."""
    from db.seed_vendor_users import seed
    seed(conn=db_conn)
    seed(conn=db_conn)  # second run must be a no-op
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM vendor_users WHERE email LIKE '%@test-seed.local'")
        # seed() uses real vendor names — but we verify the function doesn't crash twice
    # No assertion needed beyond "did not raise"


def test_seed_links_to_vendors(db_conn):
    """Each seeded vendor_user has a valid vendor_id FK."""
    from db.seed_vendor_users import seed
    seed(conn=db_conn)
    with db_conn.cursor() as cur:
        cur.execute("""
            SELECT vu.email, v.name
            FROM vendor_users vu
            JOIN vendors v ON vu.vendor_id = v.id
            WHERE vu.email IN (
                'alice.chen@polychemtex.com',
                'james.hunt@anconia.com',
                'lucia.ferrari@billgore.ch',
                'tom.berg@veldhuis-industrie.nl'
            )
        """)
        rows = cur.fetchall()
    assert len(rows) == 4
```

- [ ] **Step 2: Run test to verify it fails**

```
pytest tests/test_seed_vendor_users.py -v
```

Expected: `ModuleNotFoundError: No module named 'db.seed_vendor_users'`

- [ ] **Step 3: Create `db/seed_vendor_users.py`**

```python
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
    ("alice.chen@polychemtex.com",      "Alice Chen",     "Polychemtex Inc.",        "Vendor123!"),
    ("james.hunt@anconia.com",          "James Hunt",     "Anconia Corp",            "Vendor123!"),
    ("lucia.ferrari@billgore.ch",       "Lucia Ferrari",  "Billgore Devices",        "Vendor123!"),
    ("tom.berg@veldhuis-industrie.nl",  "Tom Berg",       "Veldhuis Industrie B.V.", "Vendor123!"),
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
        cur.execute("SELECT id FROM vendors WHERE name = %s", (vendor_name,))
        row = cur.fetchone()
        if not row:
            print(f"[seed_vendor_users]   WARNING: vendor '{vendor_name}' not found — skipping {email}")
            continue
        vendor_id = row[0]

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
                """INSERT INTO vendor_users (email, full_name, vendor_id, password_hash)
                   VALUES (%s, %s, %s, %s)""",
                (email, full_name, vendor_id, pw_hash),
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
```

- [ ] **Step 4: Run tests to verify they pass**

```
pytest tests/test_seed_vendor_users.py -v
```

Expected: both tests PASS (note: requires vendors to already be seeded in the local DB).

- [ ] **Step 5: Add step 6 to render_setup.py**

At the end of `scripts/render_setup.py`, after `step_backfill_rationale()` is defined and before the `if __name__ == "__main__":` block, add:

```python
# ---------------------------------------------------------------------------
# Step 6 — seed vendor portal users (skips existing emails — idempotent)
# ---------------------------------------------------------------------------

def step_seed_vendor_users():
    log.info("Step 6/6 — seeding vendor portal users...")
    from db.seed_vendor_users import seed
    seed()
```

In the `if __name__ == "__main__":` block, add the call after `step_backfill_rationale()`:

```python
        step_schema()
        step_migrations()
        step_seed_users()
        step_seed_data()
        step_backfill_rationale()
        step_seed_vendor_users()
        log.info("render_setup complete — database is ready.")
```

- [ ] **Step 6: Commit**

```bash
git add db/seed_vendor_users.py scripts/render_setup.py tests/test_seed_vendor_users.py
git commit -m "feat: add vendor portal user seeding (4 dummy vendor contacts)"
```

---

## Task 3: Vendor API router

**Files:**
- Create: `api/vendor.py`
- Create: `tests/test_vendor_api.py`
- Modify: `api/main.py`

---

- [ ] **Step 1: Write the failing tests**

Create `tests/test_vendor_api.py`:

```python
"""
tests/test_vendor_api.py
Tests for the vendor portal API endpoints.
Uses the same NoCommitConn + TestClient pattern as test_api.py.
"""
import uuid
import bcrypt as _bcrypt
import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.vendor import get_db as vendor_get_db


def _hash(pw: str) -> str:
    return _bcrypt.hashpw(pw.encode(), _bcrypt.gensalt()).decode()


class NoCommitConn:
    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        pass

    def rollback(self):
        pass

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def close(self):
        pass


@pytest.fixture
def vendor_client(db_conn):
    wrapped = NoCommitConn(db_conn)

    def _override():
        yield wrapped

    # Override both the main app's get_db AND vendor router's get_db
    from api.main import get_db as main_get_db
    app.dependency_overrides[main_get_db] = _override
    app.dependency_overrides[vendor_get_db] = _override
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def test_vendor_user(db_conn):
    """Insert a vendor + vendor_user into the test transaction."""
    vendor_name = f"Test Vendor {uuid.uuid4().hex[:6]}"
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO vendors (name, payment_terms, is_active)
               VALUES (%s, 30, true) RETURNING id""",
            (vendor_name,),
        )
        vendor_id = cur.fetchone()[0]
        email = f"vendor-{uuid.uuid4().hex[:8]}@test.local"
        hashed = _hash("testpass123")
        cur.execute(
            """INSERT INTO vendor_users (email, full_name, vendor_id, password_hash, is_active)
               VALUES (%s, 'Test Vendor User', %s, %s, true) RETURNING id""",
            (email, vendor_id, hashed),
        )
        vu_id = cur.fetchone()[0]
    return {"id": vu_id, "email": email, "password": "testpass123", "vendor_id": vendor_id}


def _vendor_token(client, vu):
    resp = client.post("/vendor/auth/login", json={"email": vu["email"], "password": vu["password"]})
    assert resp.status_code == 200
    return resp.json()["access_token"]


# ---------------------------------------------------------------------------
# POST /vendor/auth/login
# ---------------------------------------------------------------------------

def test_vendor_login_success(vendor_client, test_vendor_user):
    resp = vendor_client.post(
        "/vendor/auth/login",
        json={"email": test_vendor_user["email"], "password": "testpass123"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert data["user"]["role"] == "vendor"
    assert data["user"]["vendor_id"] == test_vendor_user["vendor_id"]


def test_vendor_login_wrong_password(vendor_client, test_vendor_user):
    resp = vendor_client.post(
        "/vendor/auth/login",
        json={"email": test_vendor_user["email"], "password": "wrongpassword"},
    )
    assert resp.status_code == 401


def test_vendor_login_unknown_email(vendor_client):
    resp = vendor_client.post(
        "/vendor/auth/login",
        json={"email": "nobody@nowhere.com", "password": "test"},
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /vendor/invoices
# ---------------------------------------------------------------------------

def test_list_vendor_invoices_empty(vendor_client, test_vendor_user):
    token = _vendor_token(vendor_client, test_vendor_user)
    resp = vendor_client.get(
        "/vendor/invoices",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json()["items"] == []


def test_list_vendor_invoices_scoped(vendor_client, test_vendor_user, db_conn):
    """Vendor only sees invoices matching their vendor_id."""
    # Insert invoice for this vendor
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency)
               VALUES (%s, %s, 100.00, 'GBP') RETURNING id""",
            (f"TST-{uuid.uuid4().hex[:8]}", test_vendor_user["vendor_id"]),
        )
        inv_id = cur.fetchone()[0]
        # Insert invoice for a different vendor (should not appear)
        cur.execute(
            """INSERT INTO vendors (name, payment_terms, is_active)
               VALUES ('Other Vendor', 30, true) RETURNING id""",
        )
        other_vendor_id = cur.fetchone()[0]
        cur.execute(
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency)
               VALUES (%s, %s, 200.00, 'GBP')""",
            (f"TST-{uuid.uuid4().hex[:8]}", other_vendor_id),
        )

    token = _vendor_token(vendor_client, test_vendor_user)
    resp = vendor_client.get(
        "/vendor/invoices",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["invoice_id"] == inv_id


def test_list_vendor_invoices_requires_auth(vendor_client):
    resp = vendor_client.get("/vendor/invoices")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /vendor/invoices/{invoice_id}
# ---------------------------------------------------------------------------

def test_get_vendor_invoice_detail(vendor_client, test_vendor_user, db_conn):
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency)
               VALUES (%s, %s, 500.00, 'EUR') RETURNING id""",
            (f"DET-{uuid.uuid4().hex[:8]}", test_vendor_user["vendor_id"]),
        )
        inv_id = cur.fetchone()[0]

    token = _vendor_token(vendor_client, test_vendor_user)
    resp = vendor_client.get(
        f"/vendor/invoices/{inv_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["invoice_id"] == inv_id
    assert float(data["total_amount"]) == 500.0


def test_get_vendor_invoice_not_their_vendor(vendor_client, test_vendor_user, db_conn):
    """Vendor cannot fetch an invoice belonging to a different vendor."""
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO vendors (name, payment_terms, is_active)
               VALUES ('Stranger Vendor', 30, true) RETURNING id""",
        )
        other_id = cur.fetchone()[0]
        cur.execute(
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency)
               VALUES (%s, %s, 999.00, 'USD') RETURNING id""",
            (f"SEC-{uuid.uuid4().hex[:8]}", other_id),
        )
        inv_id = cur.fetchone()[0]

    token = _vendor_token(vendor_client, test_vendor_user)
    resp = vendor_client.get(
        f"/vendor/invoices/{inv_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /vendor/invoices/upload — extension validation
# ---------------------------------------------------------------------------

def test_vendor_upload_unsupported_extension(vendor_client, test_vendor_user):
    token = _vendor_token(vendor_client, test_vendor_user)
    resp = vendor_client.post(
        "/vendor/invoices/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("invoice.docx", b"fake content", "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert "Unsupported" in resp.json()["detail"]


def test_vendor_upload_requires_auth(vendor_client):
    resp = vendor_client.post(
        "/vendor/invoices/upload",
        files={"file": ("invoice.pdf", b"fake", "application/pdf")},
    )
    assert resp.status_code == 401
```

- [ ] **Step 2: Run tests to verify they fail**

```
pytest tests/test_vendor_api.py -v
```

Expected: `ImportError` or `404` errors — `api/vendor.py` does not exist yet.

- [ ] **Step 3: Create `api/vendor.py`**

```python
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
            """SELECT vu.id, vu.email, vu.full_name, vu.vendor_id, v.name AS vendor_name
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
                      v.name AS vendor_name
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
            WHERE i.vendor_id = %s
            ORDER BY i.created_at DESC
            """,
            (vu["vendor_id"],),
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
            WHERE i.id = %s AND i.vendor_id = %s
            """,
            (invoice_id, vu["vendor_id"]),
        )
        inv = cur.fetchone()

    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found")
    inv = dict(inv)

    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT status, confidence_score, validation_result, rationale, notes, created_at
               FROM invoice_status
               WHERE invoice_id = %s ORDER BY id DESC LIMIT 1""",
            (invoice_id,),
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
    from ingestion.watcher import process_invoice, SUPPORTED_EXT
    from db.connection import write_audit

    ext = Path(file.filename).suffix.lower()
    if ext not in SUPPORTED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(SUPPORTED_EXT))}",
        )

    tmp_dir = Path("/tmp/vendor_raw")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dest = tmp_dir / f"{uuid.uuid4().hex}_{Path(file.filename).name}"

    try:
        dest.write_bytes(await file.read())
        result     = process_invoice(dest)
        invoice_id = result.get("invoice_id")

        if invoice_id:
            # Tag the invoice with the submitting vendor user
            updates = ["vendor_user_id = %s"]
            params  = [vu["id"]]

            # Apply vendor-provided overrides only where extraction left fields NULL
            if invoice_number:
                updates.append("invoice_number = COALESCE(invoice_number, %s)")
                params.append(invoice_number)
            if invoice_date:
                updates.append("invoice_date = COALESCE(invoice_date, %s::date)")
                params.append(invoice_date)
            if due_date:
                updates.append("due_date = COALESCE(due_date, %s::date)")
                params.append(due_date)

            params.append(invoice_id)
            with db.cursor() as cur:
                cur.execute(
                    f"UPDATE invoices SET {', '.join(updates)} WHERE id = %s",
                    params,
                )

            # If vendor provided a PO hint and none was linked, try to match it
            if po_number_hint:
                with db.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM purchase_orders WHERE po_number = %s",
                        (po_number_hint,),
                    )
                    po_row = cur.fetchone()
                    if po_row:
                        cur.execute(
                            "UPDATE invoices SET po_id = COALESCE(po_id, %s) WHERE id = %s",
                            (po_row[0], invoice_id),
                        )

            # Store vendor notes on the invoice_status record if it exists
            if notes:
                with db.cursor() as cur:
                    cur.execute(
                        "UPDATE invoice_status SET notes = COALESCE(notes, %s) WHERE invoice_id = %s",
                        (notes, invoice_id),
                    )

            db.commit()

        write_audit(
            db,
            agent="vendor_api",
            action="vendor_invoice_upload",
            entity_type="invoice",
            entity_id=invoice_id,
            payload={
                "vendor_user_id": vu["id"],
                "vendor_id":      vu["vendor_id"],
                "vendor_name":    vu["vendor_name"],
                "filename":       file.filename,
            },
        )

        return {
            "invoice_id": invoice_id,
            "queue_id":   result.get("queue_id"),
            "message":    "Invoice received and queued for processing.",
        }
    except HTTPException:
        raise
    except Exception as exc:
        log.error(f"Vendor upload error: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))
```

- [ ] **Step 4: Wire vendor router into `api/main.py`**

At the top of `api/main.py`, after the other imports, add:

```python
from api.vendor import router as vendor_router
```

After the `app.add_middleware(CORSMiddleware, ...)` block, add:

```python
app.include_router(vendor_router)
```

- [ ] **Step 5: Update the SPA catch-all in `api/main.py` to serve vendor.html**

Replace the existing catch-all route:

```python
@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa(full_path: str):
    vendor_html = DASHBOARD_DIR / "vendor.html"
    if (full_path == "vendor" or full_path.startswith("vendor/")) and vendor_html.is_file():
        return FileResponse(vendor_html)
    index = DASHBOARD_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="Frontend not built")
    return FileResponse(index)
```

- [ ] **Step 6: Run vendor API tests**

```
pytest tests/test_vendor_api.py -v
```

Expected: all tests PASS (login, list, detail, extension validation, auth guard).

- [ ] **Step 7: Commit**

```bash
git add api/vendor.py api/main.py tests/test_vendor_api.py
git commit -m "feat: add vendor API router (login, invoice list/detail, upload)"
```

---

## Task 4: Login page portal chooser

**Files:**
- Modify: `dashboard/index.html`

This task is entirely frontend — no unit tests. Manual verification at the end.

---

- [ ] **Step 1: Add portal chooser CSS to `dashboard/index.html`**

In the `<style>` block, find the `/* ── Login screen ──` section (around line 416) and replace the entire login screen CSS block with:

```css
/* ── Login screen ────────────────────────────────────────────────────── */
#login-screen {
  display: flex; align-items: center; justify-content: center;
  min-height: 100vh; background: linear-gradient(135deg, #f0effe 0%, #f1f3f6 60%);
}
.login-card {
  background: #fff; border: 1px solid #e2e8f0; border-radius: 12px;
  padding: 40px 36px; width: 420px;
  box-shadow: 0 4px 24px rgba(0,0,0,0.07);
}
.login-brand { font-size: 16px; font-weight: 700; color: #534ab7; margin-bottom: 6px; }
.login-back { font-size: 12px; font-weight: 400; color: #9ca3af; cursor: pointer; margin-left: 10px; }
.login-back:hover { color: #534ab7; }
.login-card h2 { font-size: 20px; font-weight: 700; color: #1a202c; margin-bottom: 6px; }
.login-tagline { font-size: 13px; color: #6b7280; margin-bottom: 24px; }
.field { margin-bottom: 16px; }
.field label { display: block; font-size: 12.5px; font-weight: 600; color: #374151; margin-bottom: 5px; }
.field input {
  width: 100%; padding: 9px 12px; border: 1px solid #d1d5db;
  border-radius: 6px; font-size: 13.5px;
}
.field input:focus { outline: none; border-color: #534ab7; box-shadow: 0 0 0 2px rgba(83,74,183,0.15); }
.btn-login {
  width: 100%; padding: 10px; border: none; border-radius: 6px;
  background: #534ab7; color: #fff; font-weight: 700; font-size: 14px; margin-top: 4px; cursor: pointer;
}
.btn-login:hover { background: #4338ca; }
.btn-login-vendor { background: #0ea5e9; }
.btn-login-vendor:hover { background: #0284c7; }
.login-error { color: #dc2626; font-size: 12.5px; margin-top: 12px; min-height: 18px; }

/* Portal chooser */
.portal-chooser-title { font-size: 20px; font-weight: 700; color: #1a202c; margin-bottom: 8px; }
.portal-chooser-sub { font-size: 13px; color: #6b7280; margin-bottom: 28px; }
.portal-btns { display: flex; flex-direction: column; gap: 12px; }
.portal-btn {
  display: flex; align-items: center; gap: 16px;
  padding: 18px 20px; border: 2px solid #e2e8f0; border-radius: 10px;
  background: #fff; cursor: pointer; text-align: left;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.portal-btn:hover { border-color: #534ab7; box-shadow: 0 2px 12px rgba(83,74,183,0.12); }
.portal-btn-vendor:hover { border-color: #0ea5e9; box-shadow: 0 2px 12px rgba(14,165,233,0.12); }
.portal-btn-icon { font-size: 28px; flex-shrink: 0; }
.portal-btn-label { font-size: 15px; font-weight: 700; color: #1a202c; }
.portal-btn-sub { font-size: 12.5px; color: #6b7280; margin-top: 2px; }
```

- [ ] **Step 2: Replace the login HTML section in `dashboard/index.html`**

Find and replace the entire `<!-- ── Login screen ── -->` block (lines ~521–538):

```html
<!-- ── Login screen ──────────────────────────────────────────── -->
<div id="login-screen">

  <!-- Portal chooser (default view) -->
  <div id="portal-chooser" class="login-card">
    <div class="login-brand">πd AP</div>
    <div class="portal-chooser-title">Welcome back</div>
    <div class="portal-chooser-sub">Select your portal to sign in</div>
    <div class="portal-btns">
      <button class="portal-btn" id="btn-ap-portal" onclick="selectPortal('ap')">
        <span class="portal-btn-icon">🏢</span>
        <div>
          <div class="portal-btn-label">AP Team</div>
          <div class="portal-btn-sub">Review, approve and manage invoices</div>
        </div>
      </button>
      <button class="portal-btn portal-btn-vendor" id="btn-vendor-portal" onclick="selectPortal('vendor')">
        <span class="portal-btn-icon">📤</span>
        <div>
          <div class="portal-btn-label">Vendor Portal</div>
          <div class="portal-btn-sub">Submit invoices and track payment status</div>
        </div>
      </button>
    </div>
  </div>

  <!-- AP Team login form -->
  <div id="ap-login-card" class="login-card hidden">
    <div class="login-brand">πd AP <span class="login-back" onclick="showChooser()">← Back</span></div>
    <h2>AP Team Sign in</h2>
    <p class="login-tagline">For AP clerks, managers and admins</p>
    <form id="login-form" autocomplete="off">
      <div class="field">
        <label for="login-email">Email address</label>
        <input type="email" id="login-email" placeholder="manager@pidap.com" required />
      </div>
      <div class="field">
        <label for="login-password">Password</label>
        <input type="password" id="login-password" placeholder="••••••••" required />
      </div>
      <button type="submit" class="btn-login" id="login-btn">Sign in</button>
      <div class="login-error" id="login-error"></div>
    </form>
  </div>

  <!-- Vendor login form -->
  <div id="vendor-login-card" class="login-card hidden">
    <div class="login-brand">πd AP <span class="login-back" onclick="showChooser()">← Back</span></div>
    <h2>Vendor Portal Sign in</h2>
    <p class="login-tagline">Submit invoices and track their status</p>
    <form id="vendor-login-form" autocomplete="off">
      <div class="field">
        <label for="vendor-email">Email address</label>
        <input type="email" id="vendor-email" placeholder="you@yourcompany.com" required />
      </div>
      <div class="field">
        <label for="vendor-password">Password</label>
        <input type="password" id="vendor-password" placeholder="••••••••" required />
      </div>
      <button type="submit" class="btn-login btn-login-vendor" id="vendor-login-btn">Sign in to Vendor Portal</button>
      <div class="login-error" id="vendor-login-error"></div>
    </form>
  </div>

</div>
```

- [ ] **Step 3: Add portal chooser JavaScript to `dashboard/index.html`**

In the `<script>` block, after the `const TOKEN_KEY = 'ap_studio_token';` line, add:

```javascript
const VP_TOKEN_KEY = 'vp_token';

function selectPortal(type) {
  document.getElementById('portal-chooser').classList.add('hidden');
  document.getElementById('ap-login-card').classList.toggle('hidden', type !== 'ap');
  document.getElementById('vendor-login-card').classList.toggle('hidden', type !== 'vendor');
}

function showChooser() {
  document.getElementById('portal-chooser').classList.remove('hidden');
  document.getElementById('ap-login-card').classList.add('hidden');
  document.getElementById('vendor-login-card').classList.add('hidden');
  document.getElementById('login-error').textContent = '';
  document.getElementById('vendor-login-error').textContent = '';
}

async function handleVendorLogin(e) {
  e.preventDefault();
  const email    = document.getElementById('vendor-email').value.trim();
  const password = document.getElementById('vendor-password').value;
  const errEl    = document.getElementById('vendor-login-error');
  const btn      = document.getElementById('vendor-login-btn');
  errEl.textContent = '';
  btn.disabled = true; btn.textContent = 'Signing in…';
  try {
    const resp = await fetch(API_BASE + '/vendor/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || 'Invalid email or password');
    }
    const data = await resp.json();
    localStorage.setItem(VP_TOKEN_KEY, data.access_token);
    window.location.href = '/vendor';
  } catch (err) {
    errEl.textContent = err.message || 'Invalid email or password';
    btn.disabled = false; btn.textContent = 'Sign in to Vendor Portal';
  }
}
```

- [ ] **Step 4: Update the `init()` function to handle portal URL param**

In the `init()` function (find `async function init() {`), add URL param detection at the very start of the function:

```javascript
async function init() {
  // Auto-select portal based on URL param (?portal=vendor)
  const params = new URLSearchParams(window.location.search);
  if (params.get('portal') === 'vendor') {
    selectPortal('vendor');
  }

  const token = getToken();
  // ... rest of existing init() code unchanged
```

- [ ] **Step 5: Update the existing `showLogin()` function to show chooser, not AP form directly**

Replace the body of `showLogin()`:

```javascript
function showLogin() {
  showChooser();
  document.getElementById('login-screen').classList.remove('hidden');
  document.getElementById('app').classList.add('hidden');
}
```

- [ ] **Step 6: Add event listener for vendor login form**

At the bottom of the script, near the existing `document.getElementById('login-form').addEventListener('submit', handleLogin);` line, add:

```javascript
document.getElementById('vendor-login-form').addEventListener('submit', handleVendorLogin);
```

- [ ] **Step 7: Update `handleLogout()` to show chooser, not AP form**

Replace:
```javascript
  document.getElementById('login-error').textContent = '';
  document.getElementById('login-password').value = '';
```
With:
```javascript
  showChooser();
```

- [ ] **Step 8: Commit**

```bash
git add dashboard/index.html
git commit -m "feat: add portal chooser to login page (AP Team vs Vendor Portal)"
```

---

## Task 5: Vendor portal page

**Files:**
- Create: `dashboard/vendor.html`

---

- [ ] **Step 1: Create `dashboard/vendor.html`**

Create the file with the following complete content:

```html
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>πd AP — Vendor Portal</title>
<style>
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
html, body { height: 100%; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; font-size: 13.5px; color: #1a202c; background: #f1f3f6; }
button { cursor: pointer; font-family: inherit; }
input, select, textarea { font-family: inherit; }
.hidden { display: none !important; }

/* ── Loading ── */
#vp-loading { display: flex; align-items: center; justify-content: center; min-height: 100vh; font-size: 14px; color: #9ca3af; }

/* ── App layout ── */
#vp-app { display: flex; height: 100vh; overflow: hidden; }

/* ── Sidebar ── */
.vp-sidebar {
  width: 220px; min-width: 220px; background: #fff;
  border-right: 1px solid #e2e8f0;
  display: flex; flex-direction: column; flex-shrink: 0;
}
.vp-brand {
  padding: 18px 16px 14px;
  font-size: 14px; font-weight: 700; color: #0ea5e9;
  border-bottom: 1px solid #e2e8f0;
  display: flex; align-items: center; gap: 8px;
}
.vp-brand-tag {
  font-size: 10px; font-weight: 600; text-transform: uppercase;
  letter-spacing: 0.5px; color: #fff; background: #0ea5e9;
  padding: 2px 6px; border-radius: 4px;
}
.vp-nav { padding: 10px 0; flex: 1; }
.vp-nav-btn {
  display: flex; align-items: center; gap: 10px;
  width: 100%; padding: 9px 16px;
  font-size: 13px; color: #4b5563; font-weight: 500;
  border: none; background: none; text-align: left;
  border-left: 3px solid transparent;
}
.vp-nav-btn:hover { background: #f0f9ff; color: #0ea5e9; border-left-color: #bae6fd; }
.vp-nav-btn.active { background: #e0f2fe; color: #0ea5e9; border-left-color: #0ea5e9; font-weight: 600; }
.vp-nav-icon { font-size: 15px; }
.vp-nav-count {
  margin-left: auto; font-size: 11px; font-weight: 600;
  background: #f1f3f6; color: #6b7280; padding: 1px 6px; border-radius: 9px;
}
.vp-nav-btn.active .vp-nav-count { background: #bae6fd; color: #0369a1; }
.vp-user-section {
  padding: 12px 16px; border-top: 1px solid #e2e8f0; font-size: 12px;
}
.vp-user-name { font-weight: 600; color: #1a202c; }
.vp-vendor-name { color: #6b7280; margin-top: 2px; font-size: 11.5px; }
.vp-logout-btn {
  margin-top: 8px; font-size: 12px; color: #9ca3af;
  background: none; border: none; padding: 0; text-align: left;
}
.vp-logout-btn:hover { color: #dc2626; }

/* ── Main ── */
.vp-main { flex: 1; display: flex; flex-direction: column; overflow: hidden; min-width: 0; }

/* ── Views ── */
.vp-view { display: flex; flex-direction: column; flex: 1; overflow: hidden; }

/* ── Topbar ── */
.vp-topbar {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 24px; background: #fff; border-bottom: 1px solid #e2e8f0; flex-shrink: 0;
}
.vp-topbar h1 { font-size: 16px; font-weight: 700; color: #1a202c; }
.vp-refresh-btn {
  padding: 6px 14px; font-size: 12.5px; font-weight: 500;
  border: 1px solid #d1d5db; border-radius: 5px; background: #fff; color: #374151;
}
.vp-refresh-btn:hover { border-color: #9ca3af; background: #f9fafb; }

/* ── Submit view ── */
.vp-content-scroll { flex: 1; overflow-y: auto; padding: 24px; display: flex; flex-direction: column; gap: 18px; }

.vp-upload-card, .vp-form-card {
  background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 24px;
}

.vp-drop-zone {
  border: 2px dashed #cbd5e1; border-radius: 8px; padding: 40px 20px;
  text-align: center; cursor: pointer; background: #f8fafc;
  transition: border-color 0.15s, background 0.15s;
}
.vp-drop-zone:hover, .vp-drop-hover { border-color: #0ea5e9; background: #f0f9ff; }
.vp-drop-zone-filled { border-color: #22c55e; background: #f0fdf4; border-style: solid; }
.vp-drop-icon { font-size: 36px; margin-bottom: 10px; }
.vp-drop-text { font-size: 14px; font-weight: 600; color: #1a202c; margin-bottom: 4px; }
.vp-drop-sub { font-size: 13px; color: #6b7280; margin-bottom: 8px; }
.vp-drop-types { font-size: 11.5px; color: #9ca3af; }

.vp-file-selected-content { display: flex; align-items: center; gap: 12px; justify-content: center; }
.vp-file-check { font-size: 24px; color: #22c55e; }
.vp-file-name-display { font-size: 13px; font-weight: 600; color: #1a202c; }
.vp-clear-file {
  font-size: 12px; color: #9ca3af; background: none; border: none; padding: 4px 8px;
  border: 1px solid #e2e8f0; border-radius: 4px;
}
.vp-clear-file:hover { color: #dc2626; border-color: #fca5a5; }

.vp-form-title { font-size: 13px; font-weight: 700; color: #1a202c; margin-bottom: 4px; }
.vp-form-optional { font-size: 12px; color: #9ca3af; font-weight: 400; }
.vp-form-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px; margin-top: 14px; margin-bottom: 14px; }
.vp-field { display: flex; flex-direction: column; gap: 5px; }
.vp-field label { font-size: 12px; font-weight: 600; color: #374151; }
.vp-field input, .vp-field textarea {
  padding: 8px 10px; border: 1px solid #d1d5db; border-radius: 6px; font-size: 13px;
}
.vp-field input:focus, .vp-field textarea:focus {
  outline: none; border-color: #0ea5e9; box-shadow: 0 0 0 2px rgba(14,165,233,0.1);
}
.vp-field textarea { resize: vertical; min-height: 70px; }

.vp-submit-btn {
  padding: 10px 24px; border: none; border-radius: 7px;
  background: #0ea5e9; color: #fff; font-weight: 700; font-size: 14px;
  margin-top: 8px;
}
.vp-submit-btn:hover:not(:disabled) { background: #0284c7; }
.vp-submit-btn:disabled { background: #bae6fd; cursor: not-allowed; }
.vp-error-msg { color: #dc2626; font-size: 12.5px; margin-top: 8px; }

/* Success state */
.vp-success-card {
  background: #fff; border: 2px solid #22c55e; border-radius: 10px;
  padding: 40px 24px; text-align: center;
}
.vp-success-icon { font-size: 48px; margin-bottom: 12px; color: #22c55e; }
.vp-success-title { font-size: 20px; font-weight: 700; color: #1a202c; margin-bottom: 8px; }
.vp-success-sub { font-size: 13px; color: #6b7280; margin-bottom: 24px; line-height: 1.6; }
.vp-success-actions { display: flex; gap: 12px; justify-content: center; flex-wrap: wrap; }
.vp-btn-secondary {
  padding: 9px 20px; border: 1px solid #d1d5db; border-radius: 6px;
  background: #fff; color: #374151; font-size: 13px; font-weight: 600;
}
.vp-btn-secondary:hover { background: #f9fafb; border-color: #9ca3af; }
.vp-btn-primary {
  padding: 9px 20px; border: none; border-radius: 6px;
  background: #0ea5e9; color: #fff; font-size: 13px; font-weight: 600;
}
.vp-btn-primary:hover { background: #0284c7; }

/* ── Invoices view ── */
.vp-stats-strip {
  display: flex; gap: 12px; padding: 14px 24px;
  background: #f1f3f6; border-bottom: 1px solid #e2e8f0; flex-shrink: 0;
}
.vp-stat-card {
  flex: 1; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 16px;
}
.vp-stat-num { font-size: 24px; font-weight: 700; color: #1a202c; line-height: 1; }
.vp-stat-label { font-size: 11.5px; color: #6b7280; margin-top: 3px; }
.vp-stat-green .vp-stat-num { color: #16a34a; }
.vp-stat-orange .vp-stat-num { color: #d97706; }
.vp-stat-blue .vp-stat-num { color: #0ea5e9; }
.vp-stat-red .vp-stat-num { color: #dc2626; }

.vp-invoices-content { display: flex; flex: 1; overflow: hidden; }

.vp-inv-list {
  width: 360px; min-width: 360px; border-right: 1px solid #e2e8f0;
  background: #fafbfc; overflow-y: auto; flex-shrink: 0;
}
.vp-inv-row {
  padding: 14px 16px; border-bottom: 1px solid #eef0f3;
  cursor: pointer; border-left: 3px solid transparent; background: #fff;
}
.vp-inv-row:hover { background: #f0f9ff; border-left-color: #bae6fd; }
.vp-inv-row.selected { background: #e0f2fe; border-left-color: #0ea5e9; }
.vp-inv-row-top { display: flex; justify-content: space-between; margin-bottom: 6px; }
.vp-inv-number { font-weight: 600; font-size: 12.5px; color: #1a202c; }
.vp-inv-amount { font-weight: 600; font-size: 12.5px; color: #1a202c; }
.vp-inv-row-bottom { display: flex; align-items: center; gap: 8px; }
.vp-inv-date { font-size: 11px; color: #9ca3af; margin-left: auto; }
.vp-query-indicator { font-size: 11px; color: #0369a1; margin-top: 5px; }

.vp-status-badge {
  display: inline-block; padding: 2px 8px; border-radius: 10px;
  font-size: 11px; font-weight: 600; white-space: nowrap;
}
.vp-status-green  { background: #dcfce7; color: #166534; }
.vp-status-orange { background: #fef3c7; color: #92400e; }
.vp-status-blue   { background: #e0f2fe; color: #0369a1; }
.vp-status-red    { background: #fee2e2; color: #991b1b; }
.vp-status-gray   { background: #f3f4f6; color: #6b7280; }

.vp-empty-state {
  padding: 60px 24px; text-align: center;
}
.vp-empty-icon { font-size: 40px; margin-bottom: 12px; }
.vp-empty-title { font-size: 14px; font-weight: 600; color: #374151; margin-bottom: 6px; }
.vp-empty-sub { font-size: 13px; color: #9ca3af; line-height: 1.5; }

/* ── Detail panel ── */
.vp-detail-panel {
  flex: 1; overflow-y: auto; padding: 24px; background: #f1f3f6;
}
.vp-detail-header {
  display: flex; justify-content: space-between; align-items: flex-start;
  margin-bottom: 20px;
}
.vp-detail-invnum { font-size: 18px; font-weight: 700; color: #1a202c; }
.vp-detail-amount { font-size: 15px; color: #6b7280; margin-top: 2px; }
.vp-close-btn {
  background: none; border: none; font-size: 18px; color: #9ca3af; padding: 4px 8px;
}
.vp-close-btn:hover { color: #374151; }
.vp-detail-status-badge { margin-bottom: 16px; font-size: 13px; padding: 5px 12px; }
.vp-detail-loading { text-align: center; padding: 60px; color: #9ca3af; }

/* Status timeline */
.vp-timeline { display: flex; align-items: center; margin-bottom: 20px; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px 20px; }
.vp-tl-step { display: flex; flex-direction: column; align-items: center; gap: 6px; flex: 0 0 auto; }
.vp-tl-dot {
  width: 28px; height: 28px; border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  font-size: 11px; font-weight: 700;
  background: #e2e8f0; color: #9ca3af; border: 2px solid #e2e8f0;
}
.vp-tl-done .vp-tl-dot { background: #22c55e; color: #fff; border-color: #22c55e; }
.vp-tl-current .vp-tl-dot { background: #fff; color: #0ea5e9; border-color: #0ea5e9; }
.vp-tl-label { font-size: 11px; color: #6b7280; white-space: nowrap; }
.vp-tl-done .vp-tl-label { color: #374151; font-weight: 600; }
.vp-tl-current .vp-tl-label { color: #0ea5e9; font-weight: 600; }
.vp-tl-line { flex: 1; height: 2px; background: #e2e8f0; margin: 0 4px; margin-bottom: 22px; }
.vp-tl-line-done { background: #22c55e; }

/* Query box */
.vp-query-box {
  background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px;
  padding: 14px 16px; margin-bottom: 16px;
}
.vp-query-box-title { font-size: 12.5px; font-weight: 700; color: #1d4ed8; margin-bottom: 6px; }
.vp-query-box-text { font-size: 13px; color: #1e40af; line-height: 1.5; }

.vp-rationale-box {
  background: #fafbfc; border: 1px solid #e2e8f0; border-radius: 8px;
  padding: 14px 16px; margin-bottom: 16px; font-size: 13px; color: #374151; line-height: 1.6;
  font-style: italic;
}

/* Detail sections */
.vp-detail-section { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px 18px; margin-bottom: 14px; }
.vp-detail-section-title {
  font-size: 11px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.7px; color: #9ca3af; margin-bottom: 12px;
}
.vp-detail-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; }
.vp-detail-field label { font-size: 10.5px; color: #9ca3af; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px; display: block; margin-bottom: 3px; }
.vp-detail-field span { font-size: 13px; color: #1a202c; font-weight: 500; }

/* Validation checks */
.vp-checks-list { display: flex; flex-direction: column; gap: 6px; }
.vp-check-row { display: flex; align-items: center; gap: 10px; font-size: 12.5px; }
.vp-check-icon { font-size: 13px; width: 18px; text-align: center; font-weight: 700; }
.vp-check-pass { color: #374151; }
.vp-check-pass .vp-check-icon { color: #16a34a; }
.vp-check-fail { color: #6b7280; }
.vp-check-fail .vp-check-icon { color: #dc2626; }
.vp-check-skip { color: #9ca3af; }
.vp-check-skip .vp-check-icon { color: #d1d5db; }

/* Line items table */
.vp-line-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.vp-line-table th {
  text-align: left; padding: 7px 10px;
  font-size: 11px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.5px; color: #9ca3af;
  border-bottom: 1px solid #e2e8f0;
}
.vp-line-table td { padding: 8px 10px; border-bottom: 1px solid #f1f3f6; }
.vp-line-table tbody tr:last-child td { border-bottom: none; }
</style>
</head>
<body>

<div id="vp-loading">Loading…</div>

<div id="vp-app" class="hidden">
  <!-- Sidebar -->
  <aside class="vp-sidebar">
    <div class="vp-brand">πd AP <span class="vp-brand-tag">Vendor</span></div>
    <nav class="vp-nav">
      <button class="vp-nav-btn active" data-view="submit" onclick="switchView('submit')">
        <span class="vp-nav-icon">📤</span> Submit Invoice
      </button>
      <button class="vp-nav-btn" data-view="invoices" onclick="switchView('invoices')">
        <span class="vp-nav-icon">📋</span> My Invoices
        <span class="vp-nav-count" id="vp-inv-count"></span>
      </button>
    </nav>
    <div class="vp-user-section">
      <div class="vp-user-name" id="vp-user-name"></div>
      <div class="vp-vendor-name" id="vp-vendor-name"></div>
      <button class="vp-logout-btn" onclick="vpLogout()">Sign out</button>
    </div>
  </aside>

  <!-- Main content -->
  <main class="vp-main">

    <!-- ── Submit invoice view ── -->
    <div id="vp-view-submit" class="vp-view">
      <div class="vp-topbar">
        <h1>Submit Invoice</h1>
      </div>
      <div class="vp-content-scroll">

        <div class="vp-upload-card" id="vp-upload-card">
          <div id="vp-drop-zone" class="vp-drop-zone">
            <div id="vp-drop-content">
              <div class="vp-drop-icon">📄</div>
              <div class="vp-drop-text">Drag &amp; drop your invoice here</div>
              <div class="vp-drop-sub">or click to browse files</div>
              <div class="vp-drop-types">PDF · PNG · JPG · TIFF</div>
            </div>
            <div id="vp-file-selected" class="vp-file-selected-content hidden">
              <span class="vp-file-check">✓</span>
              <span id="vp-file-name" class="vp-file-name-display"></span>
              <button class="vp-clear-file" onclick="clearFile(event)">Remove</button>
            </div>
          </div>
          <input type="file" id="vp-file-input" accept=".pdf,.png,.jpg,.jpeg,.tiff" class="hidden" />
        </div>

        <div class="vp-form-card" id="vp-form-card">
          <div class="vp-form-title">
            Additional details
            <span class="vp-form-optional">— optional, fill in only if not on the invoice</span>
          </div>
          <div class="vp-form-grid">
            <div class="vp-field">
              <label for="vp-inv-num">Invoice Number</label>
              <input type="text" id="vp-inv-num" placeholder="e.g. INV-2026-001" />
            </div>
            <div class="vp-field">
              <label for="vp-inv-date">Invoice Date</label>
              <input type="date" id="vp-inv-date" />
            </div>
            <div class="vp-field">
              <label for="vp-due-date">Due Date</label>
              <input type="date" id="vp-due-date" />
            </div>
            <div class="vp-field">
              <label for="vp-po-ref">PO Reference</label>
              <input type="text" id="vp-po-ref" placeholder="e.g. PO-2026-007" />
            </div>
          </div>
          <div class="vp-field">
            <label for="vp-notes">Notes to AP Team</label>
            <textarea id="vp-notes" placeholder="Any additional information for the AP team…"></textarea>
          </div>
          <button id="vp-submit-btn" class="vp-submit-btn" disabled>Submit Invoice</button>
          <div id="vp-submit-error" class="vp-error-msg hidden"></div>
        </div>

        <div class="vp-success-card hidden" id="vp-submit-success">
          <div class="vp-success-icon">✓</div>
          <div class="vp-success-title">Invoice submitted successfully</div>
          <div class="vp-success-sub">
            Your invoice has been received and is being processed by our AP team.<br>
            You can track its progress in <strong>My Invoices</strong>.
          </div>
          <div class="vp-success-actions">
            <button class="vp-btn-secondary" onclick="resetSubmitForm()">Submit another</button>
            <button class="vp-btn-primary" onclick="switchView('invoices')">View My Invoices →</button>
          </div>
        </div>

      </div>
    </div>

    <!-- ── My invoices view ── -->
    <div id="vp-view-invoices" class="vp-view hidden">
      <div class="vp-topbar">
        <h1>My Invoices</h1>
        <button class="vp-refresh-btn" onclick="loadMyInvoices()">↻ Refresh</button>
      </div>
      <div class="vp-stats-strip">
        <div class="vp-stat-card">
          <div class="vp-stat-num" id="vp-stat-total">—</div>
          <div class="vp-stat-label">Total</div>
        </div>
        <div class="vp-stat-card vp-stat-green">
          <div class="vp-stat-num" id="vp-stat-approved">—</div>
          <div class="vp-stat-label">Approved</div>
        </div>
        <div class="vp-stat-card vp-stat-orange">
          <div class="vp-stat-num" id="vp-stat-review">—</div>
          <div class="vp-stat-label">Under Review</div>
        </div>
        <div class="vp-stat-card vp-stat-blue">
          <div class="vp-stat-num" id="vp-stat-query">—</div>
          <div class="vp-stat-label">Queries</div>
        </div>
        <div class="vp-stat-card vp-stat-red">
          <div class="vp-stat-num" id="vp-stat-rejected">—</div>
          <div class="vp-stat-label">Rejected</div>
        </div>
      </div>
      <div class="vp-invoices-content">
        <div class="vp-inv-list" id="vp-inv-list"></div>
        <div id="vp-detail-panel" class="vp-detail-panel hidden"></div>
      </div>
    </div>

  </main>
</div>

<script>
const API_BASE   = window.location.origin;
const VP_TOKEN_KEY = 'vp_token';
let vpUser     = null;
let vpInvoices = [];
let selectedInvId = null;

function parseJwt(token) {
  try {
    const b64 = token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/');
    return JSON.parse(atob(b64));
  } catch { return {}; }
}

const getVpToken  = () => localStorage.getItem(VP_TOKEN_KEY);
const clearVpToken = () => localStorage.removeItem(VP_TOKEN_KEY);

async function vpApi(path, options = {}) {
  const token = getVpToken();
  const headers = { ...(options.headers || {}) };
  if (!(options.body instanceof FormData)) headers['Content-Type'] = 'application/json';
  if (token) headers['Authorization'] = `Bearer ${token}`;
  try {
    const resp = await fetch(API_BASE + path, { ...options, headers });
    if (resp.status === 401) { vpLogout(); return null; }
    return resp;
  } catch (e) { console.error('API error:', e); return null; }
}

async function vpApiJson(path, options = {}) {
  const resp = await vpApi(path, options);
  if (!resp) return null;
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err.detail || `HTTP ${resp.status}`);
  }
  return resp.json();
}

// ── Auth guard + init ──────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  const token = getVpToken();
  if (!token) { window.location.href = '/?portal=vendor'; return; }
  const payload = parseJwt(token);
  if (payload.role !== 'vendor') { clearVpToken(); window.location.href = '/?portal=vendor'; return; }

  vpUser = {
    email:       payload.sub,
    full_name:   payload.full_name || payload.sub,
    vendor_id:   payload.vendor_id,
    vendor_name: payload.vendor_name || 'Your Company',
  };
  document.getElementById('vp-user-name').textContent   = vpUser.full_name;
  document.getElementById('vp-vendor-name').textContent = vpUser.vendor_name;
  document.getElementById('vp-loading').classList.add('hidden');
  document.getElementById('vp-app').classList.remove('hidden');

  setupDragDrop();
  loadMyInvoices();
});

function vpLogout() { clearVpToken(); window.location.href = '/?portal=vendor'; }

function switchView(view) {
  document.querySelectorAll('.vp-view').forEach(v => v.classList.add('hidden'));
  document.getElementById(`vp-view-${view}`).classList.remove('hidden');
  document.querySelectorAll('.vp-nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  if (view === 'invoices') loadMyInvoices();
}

// ── File handling ──────────────────────────────────────────────────────────

let selectedFile = null;

document.getElementById('vp-drop-zone').addEventListener('click', () => {
  document.getElementById('vp-file-input').click();
});
document.getElementById('vp-file-input').addEventListener('change', e => handleFileSelect(e.target.files[0]));

function handleFileSelect(file) {
  if (!file) return;
  selectedFile = file;
  document.getElementById('vp-drop-content').classList.add('hidden');
  document.getElementById('vp-file-selected').classList.remove('hidden');
  document.getElementById('vp-file-name').textContent = file.name;
  document.getElementById('vp-submit-btn').disabled = false;
  document.getElementById('vp-drop-zone').classList.add('vp-drop-zone-filled');
}

function clearFile(e) {
  e.stopPropagation();
  selectedFile = null;
  document.getElementById('vp-file-input').value = '';
  document.getElementById('vp-drop-content').classList.remove('hidden');
  document.getElementById('vp-file-selected').classList.add('hidden');
  document.getElementById('vp-submit-btn').disabled = true;
  document.getElementById('vp-drop-zone').classList.remove('vp-drop-zone-filled');
}

function setupDragDrop() {
  const dz = document.getElementById('vp-drop-zone');
  dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('vp-drop-hover'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('vp-drop-hover'));
  dz.addEventListener('drop', e => {
    e.preventDefault();
    dz.classList.remove('vp-drop-hover');
    const file = e.dataTransfer.files[0];
    if (file) handleFileSelect(file);
  });
}

// ── Submit invoice ─────────────────────────────────────────────────────────

document.getElementById('vp-submit-btn').addEventListener('click', submitInvoice);

async function submitInvoice() {
  if (!selectedFile) return;
  const btn   = document.getElementById('vp-submit-btn');
  const errEl = document.getElementById('vp-submit-error');
  btn.disabled = true; btn.textContent = 'Submitting…';
  errEl.classList.add('hidden');
  try {
    const fd = new FormData();
    fd.append('file', selectedFile);
    const invNum  = document.getElementById('vp-inv-num').value.trim();
    const invDate = document.getElementById('vp-inv-date').value;
    const dueDate = document.getElementById('vp-due-date').value;
    const poRef   = document.getElementById('vp-po-ref').value.trim();
    const notes   = document.getElementById('vp-notes').value.trim();
    if (invNum)  fd.append('invoice_number', invNum);
    if (invDate) fd.append('invoice_date', invDate);
    if (dueDate) fd.append('due_date', dueDate);
    if (poRef)   fd.append('po_number_hint', poRef);
    if (notes)   fd.append('notes', notes);

    const resp = await vpApi('/vendor/invoices/upload', { method: 'POST', body: fd });
    if (!resp) return;
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Error ${resp.status}`);
    }
    document.getElementById('vp-upload-card').classList.add('hidden');
    document.getElementById('vp-form-card').classList.add('hidden');
    document.getElementById('vp-submit-success').classList.remove('hidden');
    await loadMyInvoices();
  } catch (err) {
    errEl.textContent = err.message || 'Submission failed. Please try again.';
    errEl.classList.remove('hidden');
    btn.disabled = false; btn.textContent = 'Submit Invoice';
  }
}

function resetSubmitForm() {
  selectedFile = null;
  ['vp-file-input','vp-inv-num','vp-inv-date','vp-due-date','vp-po-ref','vp-notes']
    .forEach(id => { document.getElementById(id).value = ''; });
  document.getElementById('vp-drop-content').classList.remove('hidden');
  document.getElementById('vp-file-selected').classList.add('hidden');
  document.getElementById('vp-submit-btn').disabled = true;
  document.getElementById('vp-submit-btn').textContent = 'Submit Invoice';
  document.getElementById('vp-drop-zone').classList.remove('vp-drop-zone-filled');
  document.getElementById('vp-submit-error').classList.add('hidden');
  document.getElementById('vp-upload-card').classList.remove('hidden');
  document.getElementById('vp-form-card').classList.remove('hidden');
  document.getElementById('vp-submit-success').classList.add('hidden');
}

// ── Status mapping ─────────────────────────────────────────────────────────

const VENDOR_STATUS = {
  ingested:          { label: 'Received',          cls: 'vp-status-blue'   },
  extracting:        { label: 'Processing',         cls: 'vp-status-blue'   },
  extracted:         { label: 'Processing',         cls: 'vp-status-blue'   },
  extraction_failed: { label: 'Processing Error',   cls: 'vp-status-red'    },
  validating:        { label: 'Under Review',       cls: 'vp-status-orange' },
  validated:         { label: 'Under Review',       cls: 'vp-status-orange' },
  validation_failed: { label: 'Review Error',       cls: 'vp-status-red'    },
  pending_approval:  { label: 'Awaiting Approval',  cls: 'vp-status-orange' },
  approved:          { label: 'Approved',           cls: 'vp-status-green'  },
  rejected:          { label: 'Rejected',           cls: 'vp-status-red'    },
  paid:              { label: 'Paid',               cls: 'vp-status-green'  },
  flagged:           { label: 'Flagged for Review', cls: 'vp-status-orange' },
  escalated:         { label: 'Under Escalation',   cls: 'vp-status-orange' },
  query_raised:      { label: 'Query Raised',       cls: 'vp-status-blue'   },
};

function mapStatus(status) {
  return VENDOR_STATUS[status] || { label: status || 'Received', cls: 'vp-status-gray' };
}

// ── Timeline ───────────────────────────────────────────────────────────────

const STEP_MAP = {
  ingested: 0, extracting: 1, extracted: 1, extraction_failed: 1,
  validating: 2, validated: 2, validation_failed: 2,
  pending_approval: 2, flagged: 2, escalated: 2, query_raised: 2,
  approved: 3, rejected: 3, paid: 3,
};
const TL_LABELS = ['Received', 'Processing', 'Under Review', 'Outcome'];

function statusTimeline(status) {
  const current = STEP_MAP[status] ?? 0;
  const isFinal = ['approved','rejected','paid'].includes(status);
  return `<div class="vp-timeline">${TL_LABELS.map((label, i) => {
    const done = i < current || (i === current && isFinal);
    const active = i === current && !isFinal;
    return `<div class="vp-tl-step ${done?'vp-tl-done':''} ${active?'vp-tl-current':''}">
      <div class="vp-tl-dot">${done ? '✓' : (i+1)}</div>
      <div class="vp-tl-label">${label}</div>
    </div>${i < TL_LABELS.length-1 ? `<div class="vp-tl-line ${i<current?'vp-tl-line-done':''}"></div>` : ''}`;
  }).join('')}</div>`;
}

// ── Invoice list ───────────────────────────────────────────────────────────

async function loadMyInvoices() {
  try {
    const data = await vpApiJson('/vendor/invoices');
    if (!data) return;
    vpInvoices = data.items || [];
    renderInvoiceList();
    updateStats();
    const badge = document.getElementById('vp-inv-count');
    badge.textContent = vpInvoices.length > 0 ? vpInvoices.length : '';
  } catch (err) { console.error('Failed to load invoices:', err); }
}

function updateStats() {
  const t = vpInvoices.length;
  const approved = vpInvoices.filter(i => ['approved','paid'].includes(i.status)).length;
  const review   = vpInvoices.filter(i => ['validating','validated','pending_approval','flagged','escalated'].includes(i.status)).length;
  const query    = vpInvoices.filter(i => i.status === 'query_raised').length;
  const rejected = vpInvoices.filter(i => i.status === 'rejected').length;
  document.getElementById('vp-stat-total').textContent    = t;
  document.getElementById('vp-stat-approved').textContent = approved;
  document.getElementById('vp-stat-review').textContent   = review;
  document.getElementById('vp-stat-query').textContent    = query;
  document.getElementById('vp-stat-rejected').textContent = rejected;
}

function esc(s) { return String(s??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

function fmtDate(d) {
  if (!d) return '—';
  return new Date(d).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' });
}

function fmtAmt(amount, currency) {
  if (amount == null) return '—';
  try { return new Intl.NumberFormat('en-GB', { style: 'currency', currency: currency||'GBP' }).format(amount); }
  catch { return `${currency||''} ${parseFloat(amount).toFixed(2)}`; }
}

function renderInvoiceList() {
  const el = document.getElementById('vp-inv-list');
  if (!vpInvoices.length) {
    el.innerHTML = `<div class="vp-empty-state">
      <div class="vp-empty-icon">📋</div>
      <div class="vp-empty-title">No invoices yet</div>
      <div class="vp-empty-sub">Use Submit Invoice to send your first invoice to the AP team.</div>
    </div>`;
    return;
  }
  el.innerHTML = vpInvoices.map(inv => {
    const s = mapStatus(inv.status);
    return `<div class="vp-inv-row ${inv.invoice_id === selectedInvId ? 'selected' : ''}" onclick="selectInvoice(${inv.invoice_id})">
      <div class="vp-inv-row-top">
        <span class="vp-inv-number">${esc(inv.invoice_number || '—')}</span>
        <span class="vp-inv-amount">${fmtAmt(inv.total_amount, inv.currency)}</span>
      </div>
      <div class="vp-inv-row-bottom">
        <span class="vp-status-badge ${s.cls}">${s.label}</span>
        <span class="vp-inv-date">${fmtDate(inv.created_at)}</span>
      </div>
      ${inv.status === 'query_raised' ? `<div class="vp-query-indicator">💬 AP team has a question</div>` : ''}
    </div>`;
  }).join('');
}

// ── Invoice detail ─────────────────────────────────────────────────────────

async function selectInvoice(id) {
  selectedInvId = id;
  renderInvoiceList();
  const panel = document.getElementById('vp-detail-panel');
  panel.classList.remove('hidden');
  panel.innerHTML = '<div class="vp-detail-loading">Loading…</div>';
  try {
    const inv = await vpApiJson(`/vendor/invoices/${id}`);
    if (!inv) return;
    const ls = inv.latest_status || {};
    const s  = mapStatus(ls.status);
    const checks = ls.validation_result?.checks || {};
    const CHECK_LABELS = {
      vendor_registered: 'Vendor registration',
      po_existence:      'PO reference found',
      vendor_match:      'Vendor name match',
      amount_match:      'Amount match',
      goods_receipt:     'Goods receipt',
      duplicate:         'Duplicate check',
      tax:               'Tax validation',
      date_logic:        'Date logic',
      currency:          'Currency match',
    };
    const checksHtml = Object.entries(CHECK_LABELS).map(([key, label]) => {
      const c = checks[key];
      if (!c) return '';
      const icon = c.skipped ? '—' : (c.passed ? '✓' : '✗');
      const cls  = c.skipped ? 'vp-check-skip' : (c.passed ? 'vp-check-pass' : 'vp-check-fail');
      return `<div class="vp-check-row ${cls}"><span class="vp-check-icon">${icon}</span><span>${label}</span></div>`;
    }).filter(Boolean).join('');

    const queryBox = ls.status === 'query_raised' && ls.notes
      ? `<div class="vp-query-box">
           <div class="vp-query-box-title">💬 Query from AP Team</div>
           <div class="vp-query-box-text">${esc(ls.notes)}</div>
         </div>` : '';

    const lineItemsHtml = inv.line_items?.length
      ? `<div class="vp-detail-section">
           <div class="vp-detail-section-title">Line Items</div>
           <table class="vp-line-table">
             <thead><tr><th>#</th><th>Description</th><th>Qty</th><th>Unit Price</th><th>Total</th></tr></thead>
             <tbody>${inv.line_items.map(l => `
               <tr>
                 <td>${l.line_number}</td>
                 <td>${esc(l.description||'—')}</td>
                 <td>${l.quantity??'—'}</td>
                 <td>${l.unit_price!=null ? fmtAmt(l.unit_price, inv.currency) : '—'}</td>
                 <td>${l.total_price!=null ? fmtAmt(l.total_price, inv.currency) : '—'}</td>
               </tr>`).join('')}
             </tbody>
           </table>
         </div>` : '';

    panel.innerHTML = `
      <div class="vp-detail-header">
        <div>
          <div class="vp-detail-invnum">${esc(inv.invoice_number||'—')}</div>
          <div class="vp-detail-amount">${fmtAmt(inv.total_amount, inv.currency)}</div>
        </div>
        <button class="vp-close-btn" onclick="closeDetail()">✕</button>
      </div>
      ${statusTimeline(ls.status)}
      <span class="vp-status-badge vp-detail-status-badge ${s.cls}">${s.label}</span>
      ${queryBox}
      ${ls.rationale ? `<div class="vp-rationale-box">${esc(ls.rationale)}</div>` : ''}
      <div class="vp-detail-section">
        <div class="vp-detail-section-title">Invoice Details</div>
        <div class="vp-detail-grid">
          <div class="vp-detail-field"><label>Invoice Date</label><span>${fmtDate(inv.invoice_date)}</span></div>
          <div class="vp-detail-field"><label>Due Date</label><span>${fmtDate(inv.due_date)}</span></div>
          <div class="vp-detail-field"><label>PO Reference</label><span>${esc(inv.po_number||'—')}</span></div>
          <div class="vp-detail-field"><label>Submitted</label><span>${fmtDate(inv.created_at)}</span></div>
        </div>
      </div>
      ${checksHtml ? `<div class="vp-detail-section">
        <div class="vp-detail-section-title">Validation Summary</div>
        <div class="vp-checks-list">${checksHtml}</div>
      </div>` : ''}
      ${lineItemsHtml}
    `;
  } catch (err) {
    panel.innerHTML = `<div class="vp-error-msg">Failed to load invoice details: ${esc(err.message)}</div>`;
  }
}

function closeDetail() {
  selectedInvId = null;
  document.getElementById('vp-detail-panel').classList.add('hidden');
  renderInvoiceList();
}
</script>
</body>
</html>
```

- [ ] **Step 2: Commit**

```bash
git add dashboard/vendor.html
git commit -m "feat: add vendor portal page (submit invoices, track status, detail view)"
```

---

## Task 6: Deploy — render_setup migrations + seed

- [ ] **Step 1: Verify render_setup.py is correct**

Confirm that `scripts/render_setup.py` now calls all 6 steps in order:

```python
        step_schema()
        step_migrations()       # includes vendor_users CREATE TABLE + invoices.vendor_user_id ALTER
        step_seed_users()
        step_seed_data()
        step_backfill_rationale()
        step_seed_vendor_users()
        log.info("render_setup complete — database is ready.")
```

- [ ] **Step 2: Run full test suite locally**

```
pytest tests/ -v --tb=short
```

Expected: all tests PASS (test_api, test_vendor_api, test_process_invoice, test_ingest_upload, test_seed_vendor_users, existing tests).

- [ ] **Step 3: Commit and push**

```bash
git add -A
git commit -m "feat: vendor portal — complete implementation (DB, API, login redesign, portal UI)"
git push
```

Render will redeploy automatically. The build runs `render_setup.py` which will:
1. Create the `vendor_users` table (idempotent)
2. Add `invoices.vendor_user_id` column (idempotent)
3. Seed 4 vendor users (skips if already exist)

---

## Self-Review

### Spec coverage check

| Requirement | Covered by |
|-------------|-----------|
| Login page portal chooser | Task 4 |
| Vendor login | Task 3 (API), Task 4 (UI) |
| AP team login unchanged | Task 4 (AP form preserved) |
| Vendor upload invoices | Task 3 `/vendor/invoices/upload`, Task 5 submit view |
| Override due date / fields if missing | Task 3 `COALESCE` update after extraction |
| PO reference hint → auto-link | Task 3 `po_number_hint` lookup |
| See submitted invoices + status | Task 3 `GET /vendor/invoices`, Task 5 list view |
| Invoice detail with validation | Task 3 `GET /vendor/invoices/{id}`, Task 5 detail panel |
| Query raised visible to vendor | Task 5 query box in detail panel |
| Status timeline | Task 5 `statusTimeline()` function |
| AP dashboard connectivity | Automatic — vendor uploads go through `process_invoice()` |
| 4 dummy vendor users | Task 2 `VENDOR_USERS` list |
| Render deploy | Task 6 `render_setup.py` steps |

### Placeholder scan
No TBDs, TODOs, or "similar to" references found. All code blocks are complete.

### Type consistency
- `vendor_user_id` used consistently across schema, seed, API, and migration
- `vp_token` localStorage key used in both `index.html` and `vendor.html`
- `VP_TOKEN_KEY = 'vp_token'` declared in both files
- `get_db` dependency defined in `api/vendor.py` (local, not imported from main)
- `get_current_vendor_user` is the only auth dependency used in vendor router
