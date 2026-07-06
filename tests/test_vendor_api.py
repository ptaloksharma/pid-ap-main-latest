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


#: Seeded via db/migrate_tenants.py ("Default Tenant") — always present.
#: Used explicitly below so tenant-scoped queries (e.g.
#: "WHERE i.vendor_id = %s AND i.tenant_id = %s") have a real value on both
#: sides of the comparison — SQL NULL never equals NULL.
DEFAULT_TENANT_ID = 1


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
            """INSERT INTO vendors (name, payment_terms, is_active, tenant_id)
               VALUES (%s, 30, true, %s) RETURNING id""",
            (vendor_name, DEFAULT_TENANT_ID),
        )
        vendor_id = cur.fetchone()[0]
        email = f"vendor-{uuid.uuid4().hex[:8]}@test.local"
        hashed = _hash("testpass123")
        cur.execute(
            """INSERT INTO vendor_users (email, full_name, vendor_id, password_hash, is_active, tenant_id)
               VALUES (%s, 'Test Vendor User', %s, %s, true, %s) RETURNING id""",
            (email, vendor_id, hashed, DEFAULT_TENANT_ID),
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
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency, tenant_id)
               VALUES (%s, %s, 100.00, 'GBP', %s) RETURNING id""",
            (f"TST-{uuid.uuid4().hex[:8]}", test_vendor_user["vendor_id"], DEFAULT_TENANT_ID),
        )
        inv_id = cur.fetchone()[0]
        # Insert invoice for a different vendor (should not appear)
        cur.execute(
            """INSERT INTO vendors (name, payment_terms, is_active)
               VALUES ('Other Vendor', 30, true) RETURNING id""",
        )
        other_vendor_id = cur.fetchone()[0]
        cur.execute(
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency, tenant_id)
               VALUES (%s, %s, 200.00, 'GBP', %s)""",
            (f"TST-{uuid.uuid4().hex[:8]}", other_vendor_id, DEFAULT_TENANT_ID),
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
            """INSERT INTO invoices (invoice_number, vendor_id, total_amount, currency, tenant_id)
               VALUES (%s, %s, 500.00, 'EUR', %s) RETURNING id""",
            (f"DET-{uuid.uuid4().hex[:8]}", test_vendor_user["vendor_id"], DEFAULT_TENANT_ID),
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
