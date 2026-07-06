"""
tests/test_api.py

Tests for the AP Studio FastAPI backend.
All tests use the real database via db_conn (per-test rollback from conftest).

The get_db dependency is overridden with NoCommitConn — a thin wrapper that
suppresses commit() calls so that the test transaction can be rolled back on
teardown.  All DB writes made by the API are still visible within the same
connection, making assertions correct, but nothing is permanently committed.
"""

import uuid
from datetime import date, timedelta

import bcrypt as _bcrypt
import pytest
from fastapi.testclient import TestClient

from api.main import app, get_db


def _hash(pw: str) -> str:
    return _bcrypt.hashpw(pw.encode(), _bcrypt.gensalt()).decode()


# ---------------------------------------------------------------------------
# No-commit connection wrapper
# ---------------------------------------------------------------------------

class NoCommitConn:
    """
    Wraps a psycopg2 connection and suppresses commit() / close() calls.
    Used to keep API writes inside the test transaction for rollback isolation.
    """
    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        pass  # no-op — test fixture owns the transaction

    def rollback(self):
        pass

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def close(self):
        pass  # let the fixture close the real connection


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def api_client(db_conn):
    """TestClient with get_db overridden to use the test transaction."""
    wrapped = NoCommitConn(db_conn)

    def _override():
        yield wrapped

    app.dependency_overrides[get_db] = _override
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


#: Seeded via db/migrate_tenants.py ("Default Tenant") — always present.
#: Fixtures below use it explicitly so tenant-scoped queries (e.g.
#: "WHERE id = %s AND tenant_id = %s") have a real value on both sides of
#: the comparison. SQL NULL never equals NULL, so leaving tenant_id unset
#: on both the user and the invoice would silently never match.
DEFAULT_TENANT_ID = 1


@pytest.fixture
def test_manager(db_conn):
    """Insert a fresh ap_manager user with a known password into the test transaction."""
    email  = f"mgr-{uuid.uuid4().hex[:8]}@test.local"
    hashed = _hash("testpass123")
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO users (email, role, full_name, password_hash, is_active, tenant_id)
               VALUES (%s, 'ap_manager', 'Test Manager', %s, true, %s)
               RETURNING id""",
            (email, hashed, DEFAULT_TENANT_ID),
        )
        user_id = cur.fetchone()[0]
    return {"id": user_id, "email": email, "password": "testpass123", "role": "ap_manager"}


@pytest.fixture
def auth_headers(api_client, test_manager):
    """Login as the test manager and return Authorization headers."""
    resp = api_client.post(
        "/auth/login",
        json={"email": test_manager["email"], "password": test_manager["password"]},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def test_invoice(db_conn):
    """Insert a minimal invoice (with initial 'extracted' status) into the test transaction."""
    inv_number = f"TEST-API-{uuid.uuid4().hex[:8].upper()}"
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO vendors (name, payment_terms, is_active) VALUES (%s, 30, true) RETURNING id",
            (f"API Vendor {uuid.uuid4().hex[:6]}",),
        )
        vendor_id = cur.fetchone()[0]

        cur.execute(
            """INSERT INTO invoices
                   (invoice_number, vendor_id, total_amount, currency, invoice_date, due_date, tenant_id)
               VALUES (%s, %s, 5000.00, 'USD', %s, %s, %s)
               RETURNING id""",
            (inv_number, vendor_id, date.today(), date.today() + timedelta(days=30), DEFAULT_TENANT_ID),
        )
        inv_id = cur.fetchone()[0]

        cur.execute(
            "INSERT INTO invoice_status (invoice_id, status) VALUES (%s, 'extracted')",
            (inv_id,),
        )
    return inv_id


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestAuth:
    def test_login_returns_jwt(self, api_client, test_manager):
        """
        POST /auth/login with valid credentials returns a bearer token
        and the user's role.
        """
        resp = api_client.post(
            "/auth/login",
            json={"email": test_manager["email"], "password": test_manager["password"]},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "access_token" in data
        assert data["token_type"] == "bearer"
        assert data["user"]["role"] == "ap_manager"
        assert data["user"]["email"] == test_manager["email"]

    def test_wrong_password_rejected(self, api_client, test_manager):
        resp = api_client.post(
            "/auth/login",
            json={"email": test_manager["email"], "password": "wrongpassword"},
        )
        assert resp.status_code == 401


class TestInvoiceList:
    def test_requires_auth(self, api_client):
        """GET /invoices without a token must return 401."""
        resp = api_client.get("/invoices")
        assert resp.status_code == 401

    def test_returns_paginated_list(self, api_client, auth_headers, test_invoice):
        resp = api_client.get("/invoices", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "items" in data
        assert "total" in data
        assert isinstance(data["items"], list)


class TestApprove:
    def test_approve_updates_status(self, api_client, auth_headers, test_invoice, db_conn):
        """
        POST /invoices/{id}/approve sets the latest invoice_status to 'approved'.
        """
        resp = api_client.post(
            f"/invoices/{test_invoice}/approve",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "approved"

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM invoice_status WHERE invoice_id = %s ORDER BY id DESC LIMIT 1",
                (test_invoice,),
            )
            row = cur.fetchone()
        assert row is not None
        assert row[0] == "approved"

    def test_approve_writes_audit_log(self, api_client, auth_headers, test_invoice, db_conn):
        api_client.post(f"/invoices/{test_invoice}/approve", headers=auth_headers)

        with db_conn.cursor() as cur:
            cur.execute(
                """SELECT action, payload FROM audit_log
                   WHERE entity_id = %s AND action = 'manual_approval'
                   ORDER BY event_time DESC LIMIT 1""",
                (test_invoice,),
            )
            row = cur.fetchone()
        assert row is not None, "audit_log entry for manual_approval not found"
        assert row[0] == "manual_approval"

    def test_approve_requires_manager_role(self, api_client, db_conn, test_invoice):
        """A clerk must be rejected with 403."""
        hashed = _hash("clerkpass")
        email  = f"clerk-{uuid.uuid4().hex[:6]}@test.local"
        with db_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (email, role, full_name, password_hash, is_active) VALUES (%s, 'clerk', 'Clerk', %s, true)",
                (email, hashed),
            )
        resp = api_client.post("/auth/login", json={"email": email, "password": "clerkpass"})
        token = resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        resp = api_client.post(f"/invoices/{test_invoice}/approve", headers=headers)
        assert resp.status_code == 403


class TestReject:
    def test_reject_writes_correct_audit_log(self, api_client, auth_headers, test_invoice, db_conn):
        """
        POST /invoices/{id}/reject with a reason must write an audit_log row
        whose payload contains the rejection reason.
        """
        reason = "Amount does not match PO — please resubmit"
        resp = api_client.post(
            f"/invoices/{test_invoice}/reject",
            json={"reason": reason},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "rejected"

        with db_conn.cursor() as cur:
            cur.execute(
                """SELECT action, payload FROM audit_log
                   WHERE entity_id = %s AND action = 'manual_rejection'
                   ORDER BY event_time DESC LIMIT 1""",
                (test_invoice,),
            )
            row = cur.fetchone()
        assert row is not None, "audit_log entry for manual_rejection not found"
        action, payload = row
        assert action == "manual_rejection"
        assert payload["reason"] == reason

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM invoice_status WHERE invoice_id = %s ORDER BY id DESC LIMIT 1",
                (test_invoice,),
            )
            status_row = cur.fetchone()
        assert status_row[0] == "rejected"


class TestDashboard:
    def test_summary_returns_required_keys(self, api_client, auth_headers):
        """
        GET /dashboard/summary must return all KPI fields.
        """
        resp = api_client.get("/dashboard/summary", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        for key in ("total", "pending", "flagged", "escalated", "approved", "rejected", "by_status"):
            assert key in data, f"Missing key in summary: {key}"

    def test_summary_requires_auth(self, api_client):
        resp = api_client.get("/dashboard/summary")
        assert resp.status_code == 401
