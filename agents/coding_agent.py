"""
agents/coding_agent.py
Predicts GL/CC/PC codes for invoice line items using Claude.

Reads mappings from data/gl_mappings.json and sends them as few-shot examples.
All thresholds are configurable via config/settings.yaml under coding:.
Prediction failures are logged and return confidence=0 — never block the pipeline.
Every coding run writes to audit_log.
"""

import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit
from db.telemetry import new_correlation_id, write_token_usage

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as _f:
    _cfg = yaml.safe_load(_f)

_coding_cfg    = _cfg.get("coding", {})
CODING_ENABLED = _coding_cfg.get("enabled", True)
CODING_MODEL   = _coding_cfg.get("model", "claude-sonnet-4-6")
_thresholds    = _coding_cfg.get("confidence_thresholds", {})
TIER_HIGH      = int(_thresholds.get("high", 85))
TIER_MEDIUM    = int(_thresholds.get("medium", 60))

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

AGENT = "coding_agent"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(AGENT)

# ---------------------------------------------------------------------------
# GL mappings (loaded once at import time)
# ---------------------------------------------------------------------------

try:
    with open(ROOT / "data" / "gl_mappings.json", encoding="utf-8") as _f:
        _GL_MAPPINGS = json.load(_f)
except FileNotFoundError:
    raise RuntimeError(
        f"GL mappings file not found at {ROOT / 'data' / 'gl_mappings.json'}. "
        "Ensure data/gl_mappings.json exists before using the coding agent."
    )

# ---------------------------------------------------------------------------
# Claude call — isolated function so tests can patch it cleanly
# ---------------------------------------------------------------------------

def _call_claude(line_item_description: str) -> dict:
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic package not installed. Run: pip install anthropic")

    examples = json.dumps(_GL_MAPPINGS, indent=2)
    # Static system prompt marked for caching — paid once, reused across all calls.
    system_text = (
        "You are an accounts payable coding assistant. "
        "Classify invoice line items into GL, CC, and PC codes.\n\n"
        f"Available coding categories (with example keywords):\n{examples}\n\n"
        "Return ONLY a JSON object with exactly these fields:\n"
        "{\n"
        '  "gl_code": "string (e.g. \'6200\') or null if uncertain",\n'
        '  "gl_label": "string label or null",\n'
        '  "cc_code": "string (e.g. \'CC01\') or null",\n'
        '  "cc_label": "string label or null",\n'
        '  "pc_code": "string (e.g. \'PC200\') or null",\n'
        '  "pc_label": "string label or null",\n'
        '  "confidence": integer from 0 to 100,\n'
        '  "reasoning": "one sentence explaining the classification"\n'
        "}\n\n"
        "Return only the JSON object. No markdown fences, no explanation."
    )

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, max_retries=6)
    response = client.messages.create(
        model=CODING_MODEL,
        max_tokens=512,
        system=[{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f'Classify: "{line_item_description}"'}],
    )
    raw = response.content[0].text.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
        if raw.startswith("json"):
            raw = raw[4:]
    parsed = json.loads(raw.strip())
    return parsed, response.usage.input_tokens, response.usage.output_tokens


# ---------------------------------------------------------------------------
# Public: predict GL/CC/PC for a single line item description
# ---------------------------------------------------------------------------

def predict_gl_cc_pc(line_item_description: str) -> dict:
    """
    Predict GL/CC/PC codes for one line item description.

    Returns a dict with keys: gl_code, gl_label, cc_code, cc_label,
    pc_code, pc_label, confidence (int 0-100), reasoning (str),
    input_tokens (int), output_tokens (int).

    On any failure: confidence=0, all codes=None, reasoning='Prediction unavailable',
    token counts=0.
    """

    try:
        result, input_tokens, output_tokens = _call_claude(line_item_description)
        return {
            "gl_code":    result.get("gl_code"),
            "gl_label":   result.get("gl_label"),
            "cc_code":    result.get("cc_code"),
            "cc_label":   result.get("cc_label"),
            "pc_code":    result.get("pc_code"),
            "pc_label":   result.get("pc_label"),
            "confidence": int(result.get("confidence", 0)),
            "reasoning":  result.get("reasoning", ""),
            "input_tokens":  input_tokens,
            "output_tokens": output_tokens,
        }
    except Exception as exc:
        log.warning(f"GL/CC/PC prediction failed for '{line_item_description}': {exc}")
        return {
            "gl_code":    None,
            "gl_label":   None,
            "cc_code":    None,
            "cc_label":   None,
            "pc_code":    None,
            "pc_label":   None,
            "confidence": 0,
            "reasoning":  "Prediction unavailable",
            "input_tokens":  0,
            "output_tokens": 0,
        }


# ---------------------------------------------------------------------------
# Public: confidence tier
# ---------------------------------------------------------------------------

def get_confidence_tier(confidence: int) -> str:
    """Map a 0-100 confidence score to HIGH / MEDIUM / LOW using config thresholds."""
    if confidence >= TIER_HIGH:
        return "HIGH"
    if confidence >= TIER_MEDIUM:
        return "MEDIUM"
    return "LOW"


# ---------------------------------------------------------------------------
# Public: apply coding to all line items for an invoice
# ---------------------------------------------------------------------------

def apply_coding_to_invoice(invoice_id: int, conn=None) -> dict:
    """
    Predict and persist GL/CC/PC codes for every line item on invoice_id.

    conn: caller-owned connection (test / extraction agent). If None, this
          function creates, commits, and closes its own connection.

    Returns a summary dict with per-line-item results.
    Raises on unexpected errors after attempting a rollback (owned-conn mode only).
    """
    if not CODING_ENABLED:
        log.info(f"Coding disabled in config; skipping invoice {invoice_id}")
        return {"skipped": True}

    owned_conn  = conn is None
    active_conn = get_conn() if owned_conn else conn
    do_commit   = owned_conn

    try:
        with active_conn.cursor() as cur:
            cur.execute(
                "SELECT id, description FROM invoice_line_items "
                "WHERE invoice_id = %s AND gl_code IS NULL ORDER BY line_number",
                (invoice_id,),
            )
            line_items = cur.fetchall()

        results = []
        total_input_tokens  = 0
        total_output_tokens = 0
        for li_id, description in line_items:
            prediction = predict_gl_cc_pc(description or "")
            tier       = get_confidence_tier(prediction["confidence"])
            total_input_tokens  += prediction["input_tokens"]
            total_output_tokens += prediction["output_tokens"]

            with active_conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE invoice_line_items
                    SET gl_code          = %s,
                        cc_code          = %s,
                        pc_code          = %s,
                        gl_cc_confidence = %s,
                        gl_cc_reasoning  = %s,
                        gl_cc_tier       = %s
                    WHERE id = %s
                    """,
                    (
                        prediction["gl_code"],
                        prediction["cc_code"],
                        prediction["pc_code"],
                        prediction["confidence"],
                        prediction["reasoning"],
                        tier,
                        li_id,
                    ),
                )

            results.append({
                "line_item_id": li_id,
                "gl_code":      prediction["gl_code"],
                "confidence":   prediction["confidence"],
                "tier":         tier,
            })
            log.info(
                f"  line_item {li_id}: GL={prediction['gl_code']} "
                f"confidence={prediction['confidence']} tier={tier}"
            )

        summary = {
            "invoice_id": invoice_id,
            "line_items": len(results),
            "results":    results,
        }

        if total_input_tokens or total_output_tokens:
            with active_conn.cursor() as cur:
                cur.execute("SELECT tenant_id FROM invoices WHERE id = %s", (invoice_id,))
                row = cur.fetchone()
            invoice_tenant_id = row[0] if row else None

            write_token_usage(
                active_conn,
                correlation_id=new_correlation_id(),
                agent=AGENT,
                model=CODING_MODEL,
                input_tokens=total_input_tokens,
                output_tokens=total_output_tokens,
                tenant_id=invoice_tenant_id,
                commit=do_commit,
            )

        write_audit(
            active_conn,
            agent=AGENT,
            action="coding_complete",
            entity_type="invoice",
            entity_id=invoice_id,
            payload=summary,
            commit=do_commit,
        )

        return summary

    except Exception as exc:
        log.error(
            f"apply_coding_to_invoice failed for invoice {invoice_id}: {exc}",
            exc_info=True,
        )
        if do_commit and active_conn:
            try:
                active_conn.rollback()
            except Exception:
                pass
        raise

    finally:
        if owned_conn and active_conn:
            active_conn.close()
