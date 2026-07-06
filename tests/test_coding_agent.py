"""
tests/test_coding_agent.py
Unit tests for the GL/CC/PC coding agent.

Uses the shared db_conn fixture (per-test rollback) from conftest.py.
_call_claude is patched in every test so no live API calls are made.
"""

import pytest
from unittest.mock import patch

# ---------------------------------------------------------------------------
# Shared mock Claude response
# ---------------------------------------------------------------------------

_MOCK_RESPONSE = {
    "gl_code":    "6200",
    "gl_label":   "Cloud Infrastructure",
    "cc_code":    "CC01",
    "cc_label":   "Technology",
    "pc_code":    "PC200",
    "pc_label":   "Technology Projects",
    "confidence": 92,
    "reasoning":  "Keywords 'AWS' and 'compute' match cloud infrastructure.",
}


# ---------------------------------------------------------------------------
# 1. predict_gl_cc_pc — structured output and failure path
# ---------------------------------------------------------------------------

class TestPredictGlCcPc:
    def test_returns_structured_output_on_success(self):
        from agents.coding_agent import predict_gl_cc_pc

        with patch("agents.coding_agent._call_claude", return_value=(_MOCK_RESPONSE, 120, 340)):
            result = predict_gl_cc_pc("AWS EC2 compute instances")

        assert result["gl_code"]    == "6200"
        assert result["cc_code"]    == "CC01"
        assert result["pc_code"]    == "PC200"
        assert result["confidence"] == 92
        assert isinstance(result["reasoning"], str) and result["reasoning"]
        assert result["input_tokens"]  == 120
        assert result["output_tokens"] == 340

    def test_returns_null_codes_on_claude_failure(self):
        from agents.coding_agent import predict_gl_cc_pc

        with patch("agents.coding_agent._call_claude", side_effect=Exception("API down")):
            result = predict_gl_cc_pc("Some line item description")

        assert result["gl_code"]    is None
        assert result["cc_code"]    is None
        assert result["pc_code"]    is None
        assert result["confidence"] == 0
        assert result["reasoning"]  == "Prediction unavailable"
        assert result["input_tokens"]  == 0
        assert result["output_tokens"] == 0


# ---------------------------------------------------------------------------
# 2. get_confidence_tier — boundary values for HIGH / MEDIUM / LOW
# ---------------------------------------------------------------------------

class TestGetConfidenceTier:
    def test_high_at_and_above_threshold(self):
        from agents.coding_agent import get_confidence_tier, TIER_HIGH
        assert get_confidence_tier(TIER_HIGH)     == "HIGH"
        assert get_confidence_tier(TIER_HIGH + 5) == "HIGH"
        assert get_confidence_tier(100)           == "HIGH"

    def test_medium_between_thresholds(self):
        from agents.coding_agent import get_confidence_tier, TIER_MEDIUM, TIER_HIGH
        assert get_confidence_tier(TIER_MEDIUM)      == "MEDIUM"
        assert get_confidence_tier(TIER_HIGH - 1)    == "MEDIUM"

    def test_low_below_medium_threshold(self):
        from agents.coding_agent import get_confidence_tier, TIER_MEDIUM
        assert get_confidence_tier(TIER_MEDIUM - 1) == "LOW"
        assert get_confidence_tier(0)               == "LOW"


# ---------------------------------------------------------------------------
# 3. apply_coding_to_invoice — audit_log written and line items updated
# ---------------------------------------------------------------------------

class TestApplyCodingToInvoice:

    def _seed_invoice(self, cur, inv_num, vendor_suffix=""):
        cur.execute(
            "INSERT INTO vendors (name, email) VALUES (%s, %s) RETURNING id",
            (f"CodingTestVendor{vendor_suffix}", f"v{vendor_suffix}@test.com"),
        )
        vendor_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO invoices
                (invoice_number, vendor_id, file_path, extracted_data,
                 extraction_model, total_amount, currency)
            VALUES (%s, %s, 'test.pdf', '{}', 'claude', 100.00, 'USD')
            RETURNING id
            """,
            (inv_num, vendor_id),
        )
        invoice_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO invoice_line_items
                (invoice_id, line_number, description, quantity, unit_price, total_price)
            VALUES (%s, 1, 'AWS EC2 compute hours', 10, 10.00, 100.00)
            """,
            (invoice_id,),
        )
        return invoice_id

    def test_audit_log_written_after_coding(self, db_conn):
        from agents.coding_agent import apply_coding_to_invoice

        with db_conn.cursor() as cur:
            invoice_id = self._seed_invoice(cur, "INV-CODING-AUDIT-001", "A")

        with patch("agents.coding_agent._call_claude", return_value=(_MOCK_RESPONSE, 120, 340)):
            apply_coding_to_invoice(invoice_id, conn=db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT action, agent FROM audit_log
                WHERE entity_id = %s AND entity_type = 'invoice'
                ORDER BY id DESC LIMIT 1
                """,
                (invoice_id,),
            )
            row = cur.fetchone()

        assert row is not None, "Expected an audit_log entry for the coding run"
        assert row[0] == "coding_complete"
        assert row[1] == "coding_agent"

    def test_token_usage_logged_after_coding(self, db_conn):
        from agents.coding_agent import apply_coding_to_invoice

        with db_conn.cursor() as cur:
            invoice_id = self._seed_invoice(cur, "INV-CODING-TOKENS-003", "C")

        with patch("agents.coding_agent._call_claude", return_value=(_MOCK_RESPONSE, 120, 340)):
            apply_coding_to_invoice(invoice_id, conn=db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT agent, model, input_tokens, output_tokens
                FROM token_usage_log
                WHERE agent = 'coding_agent'
                ORDER BY id DESC LIMIT 1
                """
            )
            row = cur.fetchone()

        assert row is not None, "Expected a token_usage_log entry for the coding run"
        agent, model, input_tokens, output_tokens = row
        assert agent          == "coding_agent"
        assert input_tokens   == 120
        assert output_tokens  == 340

    def test_line_items_updated_with_gl_codes(self, db_conn):
        from agents.coding_agent import apply_coding_to_invoice

        with db_conn.cursor() as cur:
            invoice_id = self._seed_invoice(cur, "INV-CODING-COLS-002", "B")

        with patch("agents.coding_agent._call_claude", return_value=(_MOCK_RESPONSE, 120, 340)):
            apply_coding_to_invoice(invoice_id, conn=db_conn)

        with db_conn.cursor() as cur:
            cur.execute(
                """
                SELECT gl_code, cc_code, pc_code, gl_cc_confidence, gl_cc_tier
                FROM invoice_line_items
                WHERE invoice_id = %s
                """,
                (invoice_id,),
            )
            row = cur.fetchone()

        assert row is not None, "Line item row not found"
        gl_code, cc_code, pc_code, confidence, tier = row
        assert gl_code   == "6200"
        assert cc_code   == "CC01"
        assert pc_code   == "PC200"
        assert confidence == 92
        assert tier      == "HIGH"
