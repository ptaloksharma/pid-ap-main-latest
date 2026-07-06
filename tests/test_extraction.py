"""
tests/test_extraction.py

Tests for the extraction agent. The Claude API call is mocked so these
tests run without network access or real credentials.

DB isolation: every test that writes to the database passes its own `db_conn`
directly into run_extraction. The conftest fixture rolls back that connection
at teardown, so no test data ever persists — and the unique constraint on
invoices.invoice_number is never disabled or bypassed.

File isolation: tests that exercise the extraction path use a per-test temp
copy of the fixture (via tmp_path) so the agent's failure-handler can never
accidentally move the shared fixture file.
"""

import json
import shutil
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

FIXTURE_IMG  = Path(__file__).parent / "fixtures" / "sample_invoice.jpg"
FIXTURE_JSON = Path(__file__).parent / "fixtures" / "sample_invoice.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _claude_response(payload: dict) -> MagicMock:
    """Return a mock that looks like anthropic messages.create() response."""
    body = {k: v for k, v in payload.items() if k not in ("confidence", "model_used")}
    mock = MagicMock()
    mock.content = [MagicMock(text=json.dumps(body))]
    # response.usage.input_tokens/output_tokens must be real ints, not
    # further auto-generated MagicMocks — extraction_agent.py reads these
    # directly into InvoiceExtraction, which later gets JSON-serialized
    # into invoices.extracted_data (MagicMock is not JSON-serializable).
    mock.usage = MagicMock(input_tokens=1200, output_tokens=350)
    return mock


def _extract(file_path: Path, sample: dict, db_conn=None, tenant_id=None) -> int:
    """
    Run run_extraction with Claude mocked out.
    Passes db_conn so the caller's transaction is used (and rolled back on teardown).
    """
    from agents.extraction_agent import run_extraction

    mock_client = MagicMock()
    mock_client.messages.create.return_value = _claude_response(sample)

    with patch("agents.extraction_agent.AZURE_ENABLED", False), \
         patch("agents.extraction_agent.CLAUDE_API_KEY", "test-key"), \
         patch("anthropic.Anthropic", return_value=mock_client):
        return run_extraction(file_path, queue_id=None, conn=db_conn, tenant_id=tenant_id)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestExtractionAgent:

    # -- Pure extraction (no DB) ---------------------------------------------

    def test_returns_structured_output(self, sample_extraction_data):
        """Claude response maps cleanly to all InvoiceExtraction fields."""
        from agents.extraction_agent import _extract_claude

        mock_client = MagicMock()
        mock_client.messages.create.return_value = _claude_response(sample_extraction_data)

        with patch("agents.extraction_agent.CLAUDE_API_KEY", "test-key"), \
             patch("anthropic.Anthropic", return_value=mock_client):
            result = _extract_claude(FIXTURE_IMG)

        assert result.invoice_number == sample_extraction_data["invoice_number"]
        assert result.vendor_name    == sample_extraction_data["vendor_name"]
        assert result.total_amount   == pytest.approx(sample_extraction_data["total_amount"])
        assert result.currency       == sample_extraction_data["currency"]
        assert result.model_used     == "claude"
        assert len(result.line_items) == len(sample_extraction_data["line_items"])

    def test_line_items_mapped_correctly(self, sample_extraction_data):
        """Each line item field survives the JSON → dataclass mapping."""
        from agents.extraction_agent import _extract_claude

        mock_client = MagicMock()
        mock_client.messages.create.return_value = _claude_response(sample_extraction_data)

        with patch("agents.extraction_agent.CLAUDE_API_KEY", "test-key"), \
             patch("anthropic.Anthropic", return_value=mock_client):
            result = _extract_claude(FIXTURE_IMG)

        for got, want in zip(result.line_items, sample_extraction_data["line_items"]):
            assert got.description == want["description"]
            assert got.quantity    == pytest.approx(want["quantity"])
            assert got.unit_price  == pytest.approx(want["unit_price"])
            assert got.total_price == pytest.approx(want["total_price"])

    def test_azure_flag_false_uses_claude(self, sample_extraction_data):
        """When azure_enabled=False, _extract_azure is never called."""
        from agents.extraction_agent import extract

        mock_client = MagicMock()
        mock_client.messages.create.return_value = _claude_response(sample_extraction_data)

        with patch("agents.extraction_agent.AZURE_ENABLED", False), \
             patch("agents.extraction_agent.CLAUDE_API_KEY", "test-key"), \
             patch("agents.extraction_agent._extract_azure") as mock_azure, \
             patch("anthropic.Anthropic", return_value=mock_client):
            result = extract(FIXTURE_IMG)

        mock_azure.assert_not_called()
        assert result.model_used == "claude"

    # -- DB persistence -------------------------------------------------------

    def test_invoice_record_written_to_db(self, db_conn, sample_extraction_data, tmp_path):
        """run_extraction inserts a row into invoices with the correct fields."""
        copy = tmp_path / FIXTURE_IMG.name
        shutil.copy(FIXTURE_IMG, copy)

        invoice_id = _extract(copy, sample_extraction_data, db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT invoice_number, total_amount, currency, extraction_model "
                "FROM invoices WHERE id = %s",
                (invoice_id,),
            )
            row = cur.fetchone()

        assert row is not None, "Invoice row not found after extraction"
        inv_number, total, currency, model = row
        assert inv_number    == sample_extraction_data["invoice_number"]
        assert float(total)  == pytest.approx(sample_extraction_data["total_amount"])
        assert currency.strip() == sample_extraction_data["currency"]
        assert model         == "claude"

    def test_line_items_written_to_db(self, db_conn, sample_extraction_data, tmp_path):
        """run_extraction inserts one invoice_line_items row per extracted line."""
        copy = tmp_path / FIXTURE_IMG.name
        shutil.copy(FIXTURE_IMG, copy)

        invoice_id = _extract(copy, sample_extraction_data, db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT line_number, description, quantity, unit_price, total_price "
                "FROM invoice_line_items WHERE invoice_id = %s ORDER BY line_number",
                (invoice_id,),
            )
            rows = cur.fetchall()

        expected = sample_extraction_data["line_items"]
        assert len(rows) == len(expected), (
            f"Expected {len(expected)} line items, got {len(rows)}"
        )
        for row, want in zip(rows, expected):
            _, desc, qty, unit, total = row
            assert desc         == want["description"]
            assert float(qty)   == pytest.approx(want["quantity"])
            assert float(unit)  == pytest.approx(want["unit_price"])
            assert float(total) == pytest.approx(want["total_price"])

    def test_invoice_status_written_to_db(self, db_conn, sample_extraction_data, tmp_path):
        """invoice_status row is 'extracted' with confidence_score in JSONB."""
        copy = tmp_path / FIXTURE_IMG.name
        shutil.copy(FIXTURE_IMG, copy)

        invoice_id = _extract(copy, sample_extraction_data, db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT status, validation_result FROM invoice_status "
                "WHERE invoice_id = %s ORDER BY created_at DESC LIMIT 1",
                (invoice_id,),
            )
            row = cur.fetchone()

        assert row is not None, "invoice_status row not found"
        status, val_result = row
        assert status == "extracted"
        assert "confidence_score" in val_result
        assert "model_used" in val_result
        assert val_result["model_used"] == "claude"

    def test_audit_log_entry_written(self, db_conn, sample_extraction_data, tmp_path):
        """audit_log contains extraction_complete for the invoice, agent='extraction_agent'."""
        copy = tmp_path / FIXTURE_IMG.name
        shutil.copy(FIXTURE_IMG, copy)

        invoice_id = _extract(copy, sample_extraction_data, db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT agent, action, entity_type, entity_id, status, payload
                FROM audit_log
                WHERE action = 'extraction_complete' AND entity_id = %s
                ORDER BY event_time DESC LIMIT 1
                """,
                (invoice_id,),
            )
            row = cur.fetchone()

        assert row is not None, "audit_log entry for extraction_complete not found"
        agent, action, entity_type, entity_id, log_status, payload = row
        assert agent       == "extraction_agent"
        assert action      == "extraction_complete"
        assert entity_type == "invoice"
        assert entity_id   == invoice_id
        assert log_status  == "ok"
        assert payload["invoice_number"] == sample_extraction_data["invoice_number"]
        assert payload["model_used"]     == "claude"

    def test_unique_constraint_enforced(self, db_conn, sample_extraction_data, tmp_path):
        """
        Inserting the same invoice_number twice for the same tenant raises an
        exception. The DB unique constraint on (invoice_number, tenant_id) is
        never bypassed.

        Uses a real tenant_id (1, "Default Tenant", always present via
        db/migrate_tenants.py) rather than the default None — the duplicate
        check compares `tenant_id = %s`, and SQL NULL never equals NULL, so
        two NULL-tenant rows would silently bypass both the application-level
        check and the UNIQUE(invoice_number, tenant_id) constraint itself
        (Postgres treats NULLs as distinct for uniqueness purposes).
        """
        copy1 = tmp_path / "invoice_copy1.jpg"
        copy2 = tmp_path / "invoice_copy2.jpg"
        shutil.copy(FIXTURE_IMG, copy1)
        shutil.copy(FIXTURE_IMG, copy2)

        _extract(copy1, sample_extraction_data, db_conn, tenant_id=1)

        with pytest.raises(Exception, match="already exists"):
            _extract(copy2, sample_extraction_data, db_conn, tenant_id=1)
