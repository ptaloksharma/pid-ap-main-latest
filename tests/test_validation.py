"""
tests/test_validation.py

Tests for the validation agent.
All tests use the real database via db_conn (per-test rollback from conftest).
No constraints are bypassed or weakened.

Duplicate test uses the PROBABLE-duplicate path (same amount + vendor + date window)
because the invoices.invoice_number unique constraint correctly prevents exact-number
duplicates from reaching the invoices table in the first place.
"""

import uuid
from datetime import date, timedelta

import pytest
from psycopg2.extras import Json

# ---------------------------------------------------------------------------
# DB fixture helpers
# ---------------------------------------------------------------------------

def _uid() -> str:
    return uuid.uuid4().hex[:8].upper()


def _vendor(conn, name=None):
    name = name or f"Test Vendor {_uid()}"
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO vendors (name, payment_terms, is_active) VALUES (%s, 30, true) RETURNING id",
            (name,),
        )
        return cur.fetchone()[0], name


def _po(conn, vendor_id, total=10_000.00, currency="USD", issue_date=None):
    issue_date = issue_date or (date.today() - timedelta(days=30))
    po_number  = f"TEST-PO-{_uid()}"
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO purchase_orders
                (po_number, vendor_id, status, total_amount, currency, issue_date)
            VALUES (%s, %s, 'open', %s, %s, %s)
            RETURNING id
            """,
            (po_number, vendor_id, total, currency, issue_date),
        )
        return cur.fetchone()[0], po_number


def _po_line(conn, po_id, qty=10.0, unit_price=1_000.00, line_number=1):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO po_line_items
                (po_id, line_number, description, quantity, unit_price, unit_of_measure)
            VALUES (%s, %s, 'Test Item', %s, %s, 'EA')
            RETURNING id
            """,
            (po_id, line_number, qty, unit_price),
        )
        return cur.fetchone()[0]


def _gr(conn, po_id, po_line_id, qty_received=10.0):
    gr_number = f"TEST-GR-{_uid()}"
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO goods_receipts (gr_number, po_id, received_date)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (gr_number, po_id, date.today() - timedelta(days=10)),
        )
        gr_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO goods_receipt_items
                (gr_id, po_line_item_id, description, quantity_received, unit_of_measure)
            VALUES (%s, %s, 'Test Item', %s, 'EA')
            """,
            (gr_id, po_line_id, qty_received),
        )
        return gr_id


def _invoice(conn, vendor_id, po_id=None, total=10_000.00, currency="USD",
             invoice_date=None, vendor_name="Test Vendor"):
    inv_number   = f"TEST-INV-{_uid()}"
    invoice_date = invoice_date or date.today()
    ext_data     = {
        "invoice_number": inv_number,
        "vendor_name":    vendor_name,
        "po_number":      None,
        "tax_amount":     0.0,
        "tax_rate":       0.0,
        "subtotal":       total,
        "total_amount":   total,
    }
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO invoices
                (invoice_number, vendor_id, po_id, total_amount, currency,
                 invoice_date, due_date, extraction_model, extracted_data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'mock', %s)
            RETURNING id
            """,
            (
                inv_number, vendor_id, po_id, total, currency,
                invoice_date,
                invoice_date + timedelta(days=30),
                Json(ext_data),
            ),
        )
        inv_id = cur.fetchone()[0]

    # Initial status row (set by extraction agent in real flow)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO invoice_status (invoice_id, status) VALUES (%s, 'extracted')",
            (inv_id,),
        )
    return inv_id, inv_number


def _inv_line(conn, invoice_id, po_line_id=None, qty=10.0,
              unit_price=1_000.00, line_number=1):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO invoice_line_items
                (invoice_id, line_number, description, quantity,
                 unit_price, total_price, po_line_item_id)
            VALUES (%s, %s, 'Test Item', %s, %s, %s, %s)
            """,
            (invoice_id, line_number, qty, unit_price, qty * unit_price, po_line_id),
        )


def _latest_status(conn, invoice_id):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT status, confidence_score, validation_result, rationale
            FROM invoice_status
            WHERE invoice_id = %s
            ORDER BY id DESC LIMIT 1
            """,
            (invoice_id,),
        )
        return cur.fetchone()


def _audit_entry(conn, invoice_id, action):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT agent, action, entity_type, entity_id, status, payload
            FROM audit_log
            WHERE action = %s AND entity_id = %s
            ORDER BY event_time DESC LIMIT 1
            """,
            (action, invoice_id),
        )
        return cur.fetchone()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestValidationAgent:

    def test_clean_three_way_match(self, db_conn):
        """
        Invoice, PO, GR all match → status=approved, score>=85, no flags.
        Verifies the happy path: 3-way match produces a clean approval.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn, "Acme Cloud Services")
        po_id, _         = _po(db_conn, vendor_id, total=10_000.00)
        po_line_id       = _po_line(db_conn, po_id, qty=10, unit_price=1_000.00)
        _gr(db_conn, po_id, po_line_id, qty_received=10.0)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id,
                                    total=10_000.00, vendor_name=vname)
        _inv_line(db_conn, inv_id, po_line_id, qty=10.0, unit_price=1_000.00)

        with patch("agents.validation_agent._generate_rationale", return_value="Test rationale."):
            result = validate_invoice(inv_id, conn=db_conn)

        assert result["score"] >= 85, f"Expected score >=85, got {result['score']}"
        assert result["flags"] == [], f"Expected no flags, got {result['flags']}"
        assert result["match_type"] == "three_way"

        status_row = _latest_status(db_conn, inv_id)
        assert status_row is not None
        status, score, val_result, rationale = status_row
        assert status == "approved"
        assert float(score) >= 85
        assert val_result["match_type"] == "three_way"
        assert rationale == "Test rationale."

    def test_duplicate_invoice_escalated(self, db_conn):
        """
        Two invoices with same vendor, same amount, same date → DUPLICATE flag,
        status=escalated. Tests the probable-duplicate path (same amount + vendor +
        date window), which is the correct path given the unique constraint on
        invoices.invoice_number prevents exact-number duplicates from entering the table.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id, total=5_000.00)
        inv_date         = date.today()

        # First invoice (already in DB — the one being duplicated)
        inv_id_a, _ = _invoice(db_conn, vendor_id, po_id,
                                total=5_000.00, invoice_date=inv_date,
                                vendor_name=vname)

        # Second invoice — same vendor, same amount, same date, different number
        inv_id_b, _ = _invoice(db_conn, vendor_id, po_id,
                                total=5_000.00, invoice_date=inv_date,
                                vendor_name=vname)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id_b, conn=db_conn)

        assert "DUPLICATE" in result["flags"], (
            f"Expected DUPLICATE flag, got {result['flags']}"
        )
        status_row = _latest_status(db_conn, inv_id_b)
        assert status_row[0] == "escalated"

        # Critical-flag audit entry must exist
        crit_row = _audit_entry(db_conn, inv_id_b, "critical_flag_duplicate")
        assert crit_row is not None, "Expected audit entry for critical_flag_duplicate"
        assert crit_row[4] == "warning"

    def test_amount_mismatch_beyond_tolerance(self, db_conn):
        """
        Invoice total is 10% above PO total → AMOUNT_MISMATCH flag, status=flagged.
        Validates that the amount check uses the configurable tolerance correctly.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id, total=10_000.00)

        # 10% over PO — well above the 2% tolerance
        inv_id, _ = _invoice(db_conn, vendor_id, po_id,
                              total=11_000.00, vendor_name=vname)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        assert "AMOUNT_MISMATCH" in result["flags"], (
            f"Expected AMOUNT_MISMATCH, got {result['flags']}"
        )
        amount_check = result["checks"]["amount_match"]
        assert amount_check["passed"] is False
        assert amount_check["delta"] == pytest.approx(1_000.00)
        assert amount_check["delta_pct"] == pytest.approx(10.0)

        status_row = _latest_status(db_conn, inv_id)
        # score deducted by 15 for amount_match → 85; with a non-critical flag → flagged
        assert status_row[0] in ("flagged", "escalated")

    def test_amount_within_tolerance_passes(self, db_conn):
        """Amount 1.5% above PO (under 2% tolerance) should not raise a flag."""
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id, total=10_000.00)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id,
                                    total=10_150.00, vendor_name=vname)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        assert "AMOUNT_MISMATCH" not in result["flags"]
        assert result["checks"]["amount_match"]["passed"] is True

    def test_no_po_reference_not_auto_rejected(self, db_conn):
        """
        Invoice with no PO reference must be flagged (NO_PO_FOUND) but never
        auto-rejected. Non-PO invoices are legitimate in enterprise AP.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, _ = _vendor(db_conn)

        # po_id=None — no purchase order reference
        inv_id, _ = _invoice(db_conn, vendor_id, po_id=None, total=2_500.00)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        assert "NO_PO_FOUND" in result["flags"]
        assert result["match_type"] == "no_po"

        # MUST NOT be auto-rejected — only flagged or escalated for human review
        status_row = _latest_status(db_conn, inv_id)
        assert status_row[0] != "rejected", (
            "Non-PO invoice must never be auto-rejected — must go to human review"
        )

    def test_vendor_mismatch_escalates(self, db_conn):
        """
        Invoice vendor name is dissimilar to PO vendor name → VENDOR_MISMATCH
        (critical flag) → status=escalated regardless of score.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, _  = _vendor(db_conn, "Acme Industries")
        po_vendor_id, _ = _vendor(db_conn, "Completely Different Corp")

        # PO belongs to a different vendor than the invoice
        po_id, _ = _po(db_conn, po_vendor_id, total=10_000.00)
        inv_id, _ = _invoice(db_conn, vendor_id, po_id,
                              total=10_000.00, vendor_name="Acme Industries")

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        assert "VENDOR_MISMATCH" in result["flags"]
        status_row = _latest_status(db_conn, inv_id)
        assert status_row[0] == "escalated", (
            "VENDOR_MISMATCH (critical flag) must always escalate"
        )

    def test_validation_complete_audit_log(self, db_conn):
        """
        audit_log contains a validation_complete entry with the correct fields
        for every validation run.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id, vendor_name=vname)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            validate_invoice(inv_id, conn=db_conn)

        row = _audit_entry(db_conn, inv_id, "validation_complete")
        assert row is not None, "audit_log entry for validation_complete not found"

        agent, action, entity_type, entity_id, log_status, payload = row
        assert agent       == "validation_agent"
        assert action      == "validation_complete"
        assert entity_type == "invoice"
        assert entity_id   == inv_id
        assert log_status  == "ok"
        assert "score"  in payload
        assert "status" in payload
        assert "flags"  in payload

    def test_score_stored_in_invoice_status(self, db_conn):
        """confidence_score column in invoice_status holds the computed 0–100 score."""
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id)
        po_line_id       = _po_line(db_conn, po_id)
        _gr(db_conn, po_id, po_line_id, qty_received=10.0)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id, vendor_name=vname)
        _inv_line(db_conn, inv_id, po_line_id)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        status_row = _latest_status(db_conn, inv_id)
        assert status_row[1] is not None, "confidence_score should not be NULL"
        assert float(status_row[1]) == result["score"]

    def test_match_detail_written_to_db(self, db_conn):
        """validation_result JSONB contains the full match_detail with checks + flags."""
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id, vendor_name=vname)

        with patch("agents.validation_agent._generate_rationale", return_value=""):
            result = validate_invoice(inv_id, conn=db_conn)

        status_row = _latest_status(db_conn, inv_id)
        val_result = status_row[2]
        assert "match_type" in val_result
        assert "checks"     in val_result
        assert "flags"      in val_result
        assert "score"      in val_result

    def test_rationale_failure_does_not_block(self, db_conn):
        """
        If the Claude rationale call raises an exception, validation still
        completes and writes its result — the pipeline is never blocked.
        """
        from agents.validation_agent import validate_invoice
        from unittest.mock import patch

        vendor_id, vname = _vendor(db_conn)
        po_id, _         = _po(db_conn, vendor_id)
        inv_id, _        = _invoice(db_conn, vendor_id, po_id, vendor_name=vname)

        def _always_fail(_):
            raise RuntimeError("Simulated Claude API outage")

        with patch("agents.validation_agent._generate_rationale", side_effect=_always_fail):
            # Should NOT raise
            result = validate_invoice(inv_id, conn=db_conn)

        assert "score" in result
        status_row = _latest_status(db_conn, inv_id)
        assert status_row is not None, "Validation result must still be written"
