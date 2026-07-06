"""
agents/validation_agent.py
3-way match validation agent for AP Studio.

For each invoice it:
  1. Loads invoice + PO + vendor + GR data from the DB
  2. Runs all configured validation checks
  3. Computes a 0–100 score and routes to approved / flagged / escalated
  4. Asks Claude for a plain-English rationale (best-effort, non-blocking)
  5. Writes results to invoice_status and audit_log

All thresholds and rule toggles are read from config/settings.yaml.

Usage:
  python agents/validation_agent.py <invoice_id>
  Or imported: from agents.validation_agent import validate_invoice
"""

import os, sys, json, logging
from datetime import date, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

import yaml, psycopg2
from psycopg2.extras import Json, RealDictCursor
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as _f:
    _cfg = yaml.safe_load(_f)


def _expand(v):
    if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
        return os.getenv(v[2:-1], "")
    return v


_vr            = _cfg.get("validation_rules", {})
_weights_cfg   = _cfg.get("scoring_weights", {})
_ext_cfg       = _cfg.get("extraction", {})
CLAUDE_MODEL   = _ext_cfg.get("claude_model", "claude-sonnet-4-5")
CLAUDE_API_KEY = _expand(_ext_cfg.get("claude_api_key", ""))

AGENT = "validation_agent"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(AGENT)

# Flags in this set escalate the invoice regardless of score
CRITICAL_FLAGS = {"DUPLICATE", "VENDOR_MISMATCH", "UNREGISTERED_VENDOR"}

DEFAULT_WEIGHTS = {
    "duplicate":       40,
    "vendor_match":    20,
    "amount_match":    15,
    "goods_receipt":   10,
    "tax":              7,
    "currency":         5,
    "date_logic":       3,
}

# Map internal check key → config scoring_weights key
_WEIGHT_KEY = {
    "vendor_registered": "vendor_registration_check",
    "duplicate":         "duplicate_check",
    "vendor_match":      "vendor_match",
    "amount_match":      "amount_match",
    "goods_receipt":     "goods_receipt_check",
    "tax":               "tax_validation",
    "currency":          "currency_check",
    "date_logic":        "date_logic",
}


def _weight(check_key: str) -> int:
    cfg_key = _WEIGHT_KEY.get(check_key, check_key)
    return int(_weights_cfg.get(cfg_key, DEFAULT_WEIGHTS.get(check_key, 5)))


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _load_invoice(invoice_id: int, conn) -> dict:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT
                i.id, i.invoice_number, i.vendor_id, i.po_id,
                i.total_amount, i.currency, i.invoice_date, i.due_date,
                i.extracted_data,
                inv_v.name          AS vendor_name,
                inv_v.payment_terms AS vendor_payment_terms,
                po.po_number,
                po.total_amount     AS po_total_amount,
                po.currency         AS po_currency,
                po.issue_date       AS po_issue_date,
                po.vendor_id        AS po_vendor_id,
                po_v.name           AS po_vendor_name
            FROM invoices i
            LEFT JOIN vendors      inv_v ON i.vendor_id   = inv_v.id
            LEFT JOIN purchase_orders po ON i.po_id       = po.id
            LEFT JOIN vendors      po_v  ON po.vendor_id  = po_v.id
            WHERE i.id = %s
        """, (invoice_id,))
        row = cur.fetchone()
    if not row:
        raise ValueError(f"Invoice id={invoice_id} not found")
    return dict(row)


def _load_line_items(invoice_id: int, conn) -> list:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT line_number, description, quantity, unit_price,
                   total_price, po_line_item_id
            FROM invoice_line_items
            WHERE invoice_id = %s
            ORDER BY line_number
        """, (invoice_id,))
        return [dict(r) for r in cur.fetchall()]


def _load_gr_quantities(po_id: Optional[int], conn) -> dict:
    """Returns {po_line_item_id: total_received_qty} for the given PO."""
    if not po_id:
        return {}
    with conn.cursor() as cur:
        cur.execute("""
            SELECT gri.po_line_item_id, SUM(gri.quantity_received)
            FROM goods_receipt_items gri
            JOIN goods_receipts gr ON gri.gr_id = gr.id
            WHERE gr.po_id = %s
            GROUP BY gri.po_line_item_id
        """, (po_id,))
        return {row[0]: float(row[1]) for row in cur.fetchall()}


# ---------------------------------------------------------------------------
# Check functions — each returns (result_dict, flag_str | None)
# ---------------------------------------------------------------------------

def _check_po_existence(inv: dict) -> tuple:
    """Rule 1: PO existence. Never auto-reject — flag and route to manual auth."""
    if inv["po_id"]:
        return {
            "passed":    True,
            "po_id":     inv["po_id"],
            "po_number": inv["po_number"],
        }, None

    ext_po = (inv.get("extracted_data") or {}).get("po_number")
    return {
        "passed":                 False,
        "po_id":                  None,
        "extracted_po_reference": ext_po,
        "detail":                 "No matching PO — routed to manual authorisation",
    }, "NO_PO_FOUND"


def _check_vendor_registered(inv: dict) -> tuple:
    """Rule: Vendor must exist in the vendor master (vendor_id not null)."""
    if inv.get("vendor_id"):
        return {
            "passed":      True,
            "vendor_id":   inv["vendor_id"],
            "vendor_name": inv.get("vendor_name"),
        }, None

    ext_vendor = ((inv.get("extracted_data") or {}).get("vendor_name") or "").strip()
    return {
        "passed":           False,
        "vendor_id":        None,
        "extracted_vendor": ext_vendor or None,
        "detail":           "Vendor not found in vendor master — requires onboarding or fraud review",
    }, "UNREGISTERED_VENDOR"


def _check_vendor_match(inv: dict, threshold: float) -> tuple:
    """Rule 2: Fuzzy vendor name match between invoice and PO."""
    if not inv["po_id"]:
        return {"passed": True, "skipped": True, "reason": "no_po"}, None

    po_vendor  = (inv.get("po_vendor_name") or "").strip()
    inv_vendor = (inv.get("vendor_name") or "").strip()
    ext_vendor = ((inv.get("extracted_data") or {}).get("vendor_name") or "").strip()

    # Score both the DB vendor name and the extracted name; take the better match
    sim_db  = SequenceMatcher(None, inv_vendor.lower(), po_vendor.lower()).ratio()
    sim_ext = SequenceMatcher(None, ext_vendor.lower(), po_vendor.lower()).ratio()
    similarity  = max(sim_db, sim_ext)
    used_name   = inv_vendor if sim_db >= sim_ext else ext_vendor

    passed = similarity >= threshold
    return {
        "passed":       passed,
        "po_value":     po_vendor,
        "invoice_value": used_name,
        "similarity":   round(similarity, 4),
        "threshold":    threshold,
    }, (None if passed else "VENDOR_MISMATCH")


def _check_amount_match(inv: dict, tolerance_pct: float) -> tuple:
    """Rule 3: Invoice total vs PO total within configurable tolerance."""
    if not inv["po_id"] or inv["po_total_amount"] is None:
        return {"passed": True, "skipped": True, "reason": "no_po"}, None

    inv_amt  = float(inv["total_amount"] or 0)
    po_amt   = float(inv["po_total_amount"])
    delta    = abs(inv_amt - po_amt)
    pct_diff = (delta / po_amt * 100) if po_amt else 0
    passed   = pct_diff <= tolerance_pct

    return {
        "passed":        passed,
        "po_amount":     po_amt,
        "invoice_amount": inv_amt,
        "delta":         round(delta, 2),
        "delta_pct":     round(pct_diff, 2),
        "tolerance_pct": tolerance_pct,
    }, (None if passed else "AMOUNT_MISMATCH")


def _check_goods_receipt(inv: dict, gr_qtys: dict, inv_lines: list) -> tuple:
    """Rule 4: Goods receipt coverage against invoiced quantities."""
    if not inv["po_id"]:
        return {"passed": True, "skipped": True, "reason": "no_po"}, None

    if not gr_qtys:
        return {
            "passed":    False,
            "gr_exists": False,
            "detail":    "No goods receipt found for this PO",
        }, "NO_GOODS_RECEIPT"

    linked = [(l["po_line_item_id"], float(l["quantity"] or 0))
               for l in inv_lines if l.get("po_line_item_id")]

    if not linked:
        return {
            "passed":    True,
            "gr_exists": True,
            "detail":    "GR exists; invoice lines not linked to PO lines — assumed complete",
        }, None

    total_invoiced = sum(qty for _, qty in linked)
    total_received = sum(gr_qtys.get(plid, 0.0) for plid, _ in linked)

    if total_invoiced == 0:
        return {"passed": True, "gr_exists": True, "detail": "Zero invoiced quantity"}, None

    coverage = total_received / total_invoiced

    base = {
        "gr_exists":    True,
        "invoiced_qty": round(total_invoiced, 4),
        "received_qty": round(total_received, 4),
        "coverage_pct": round(coverage * 100, 1),
    }

    if coverage >= 0.99:
        return {**base, "passed": True}, None
    elif coverage > 0:
        return {**base, "passed": False, "detail": "Partial goods receipt"}, "PARTIAL_GOODS_RECEIPT"
    else:
        return {**base, "passed": False, "detail": "No quantities received for invoiced PO lines"}, "NO_GOODS_RECEIPT"


def _check_duplicate(inv: dict, window_days: int, conn) -> tuple:
    """
    Rule 5: Duplicate detection.
    Exact: same invoice_number + same vendor (note: DB unique constraint means
           this can only fire if the same number appears for a different vendor).
    Probable: same total_amount + same vendor within window_days.
    """
    with conn.cursor() as cur:
        # Exact: same invoice_number, different invoice id, same vendor
        cur.execute("""
            SELECT id FROM invoices
            WHERE invoice_number = %s
              AND vendor_id = %s
              AND id != %s
            LIMIT 1
        """, (inv["invoice_number"], inv["vendor_id"], inv["id"]))
        exact = cur.fetchone()
        if exact:
            return {
                "passed":               False,
                "type":                 "exact",
                "duplicate_invoice_id": exact[0],
                "matched_on":           "invoice_number + vendor_id",
            }, "DUPLICATE"

        # Probable: same amount + same vendor within window
        inv_date = inv.get("invoice_date")
        if inv_date and inv.get("vendor_id") and inv.get("total_amount"):
            window_start = inv_date - timedelta(days=window_days)
            cur.execute("""
                SELECT id, invoice_number, total_amount, invoice_date
                FROM invoices
                WHERE vendor_id = %s
                  AND ABS(total_amount - %s) < 0.01
                  AND invoice_date BETWEEN %s AND %s
                  AND id != %s
                LIMIT 1
            """, (
                inv["vendor_id"],
                float(inv["total_amount"]),
                window_start, inv_date,
                inv["id"],
            ))
            probable = cur.fetchone()
            if probable:
                sim = SequenceMatcher(
                    None,
                    inv["invoice_number"].lower(),
                    probable[1].lower(),
                ).ratio()
                return {
                    "passed":                     False,
                    "type":                       "probable",
                    "duplicate_invoice_id":       probable[0],
                    "duplicate_invoice_number":   probable[1],
                    "invoice_number_similarity":  round(sim, 4),
                    "matched_on":                 "vendor + amount + date within window",
                    "window_days":                window_days,
                }, "DUPLICATE"

    return {"passed": True, "duplicate_found": False}, None


def _check_tax(inv: dict, tolerance_pct: float) -> tuple:
    """Rule 6: Recalculate expected tax from extracted subtotal × tax_rate."""
    ext        = inv.get("extracted_data") or {}
    stated_tax = float(ext.get("tax_amount") or 0)
    tax_rate   = float(ext.get("tax_rate") or 0)
    subtotal   = float(ext.get("subtotal") or inv.get("total_amount") or 0)

    if tax_rate == 0 and stated_tax == 0:
        return {"passed": True, "note": "Zero tax — check skipped"}, None

    expected_tax = round(subtotal * tax_rate, 2)
    delta        = abs(stated_tax - expected_tax)
    tolerance    = subtotal * (tolerance_pct / 100)
    passed       = delta <= tolerance

    return {
        "passed":       passed,
        "stated_tax":   stated_tax,
        "expected_tax": expected_tax,
        "tax_rate":     tax_rate,
        "subtotal":     subtotal,
        "delta":        round(delta, 2),
        "tolerance":    round(tolerance, 2),
    }, (None if passed else "TAX_ERROR")


def _check_date_logic(inv: dict) -> tuple:
    """
    Rule 7: Date logic.
    - Invoice date must be >= PO issue date
    - Invoice date must not be future-dated
    - Due date must be within payment_terms + 30-day grace period
    """
    today         = date.today()
    inv_date      = inv.get("invoice_date")
    due_date      = inv.get("due_date")
    po_date       = inv.get("po_issue_date")
    payment_terms = int(inv.get("vendor_payment_terms") or 30)
    grace_days    = 30

    sub_flags = []
    detail    = {}

    if inv_date and po_date and inv_date < po_date:
        sub_flags.append("INVOICE_BEFORE_PO")
        detail["invoice_before_po"] = {
            "invoice_date": str(inv_date), "po_date": str(po_date)
        }

    if inv_date and inv_date > today:
        sub_flags.append("FUTURE_DATED")
        detail["future_dated"] = {
            "invoice_date": str(inv_date), "today": str(today)
        }

    if inv_date and due_date:
        max_due = inv_date + timedelta(days=payment_terms + grace_days)
        if due_date > max_due:
            sub_flags.append("EXCESSIVE_PAYMENT_TERMS")
            detail["excessive_terms"] = {
                "due_date": str(due_date),
                "max_expected_due": str(max_due),
                "payment_terms_days": payment_terms,
            }

    passed = not sub_flags
    return {
        "passed":       passed,
        "invoice_date": str(inv_date) if inv_date else None,
        "po_date":      str(po_date)  if po_date  else None,
        "due_date":     str(due_date) if due_date  else None,
        "sub_flags":    sub_flags,
        **detail,
    }, ("DATE_ERROR" if sub_flags else None)


def _check_currency(inv: dict) -> tuple:
    """Rule 8: Invoice currency must match PO currency."""
    if not inv["po_id"] or not inv.get("po_currency"):
        return {"passed": True, "skipped": True, "reason": "no_po"}, None

    inv_cur = (inv.get("currency") or "").strip().upper()
    po_cur  = (inv.get("po_currency") or "").strip().upper()
    passed  = inv_cur == po_cur

    return {
        "passed":           passed,
        "invoice_currency": inv_cur,
        "po_currency":      po_cur,
    }, (None if passed else "CURRENCY_MISMATCH")


# ---------------------------------------------------------------------------
# Scoring and routing
# ---------------------------------------------------------------------------

def _compute_score(checks: dict, weights: dict) -> int:
    score = 100
    for check_key, result in checks.items():
        if not result.get("passed", True) and not result.get("skipped", False):
            score -= _weight(check_key)
    return max(0, score)


def _determine_match_type(inv: dict, gr_qtys: dict) -> str:
    if not inv["po_id"]:
        return "no_po"
    return "three_way" if gr_qtys else "two_way"


def _determine_status(score: int, flags: list) -> str:
    has_critical    = bool(set(flags) & CRITICAL_FLAGS)
    has_noncritical = bool(set(flags) - CRITICAL_FLAGS)

    if score < 50 or has_critical:
        return "escalated"
    if score < 85 or has_noncritical:
        return "flagged"
    return "approved"


# ---------------------------------------------------------------------------
# AI Rationale — best-effort, never blocks the pipeline
# ---------------------------------------------------------------------------

def _generate_rationale(match_detail: dict) -> str:
    if not CLAUDE_API_KEY:
        return ""
    try:
        import anthropic
        client   = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
        prompt   = (
            "You are an AP automation assistant. Write a 2-3 sentence plain English "
            "explanation of the following invoice validation result for an AP manager. "
            "Be specific: name what passed, what failed, and why the invoice was routed "
            "as it was. Do not use bullet points.\n\n"
            + json.dumps(match_detail, indent=2, default=str)
        )
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text.strip()
    except Exception as exc:
        log.warning(f"Rationale generation failed (non-blocking): {exc}")
        return f"[Rationale unavailable: {exc}]"


# ---------------------------------------------------------------------------
# DB persistence
# ---------------------------------------------------------------------------

def _write_result(conn, invoice_id: int, match_detail: dict,
                  status: str, rationale: str, score: int, commit: bool):
    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO invoice_status
                (invoice_id, status, confidence_score, validation_result, rationale)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (invoice_id) DO UPDATE
                SET status            = EXCLUDED.status,
                    confidence_score  = EXCLUDED.confidence_score,
                    validation_result = EXCLUDED.validation_result,
                    rationale         = EXCLUDED.rationale,
                    created_at        = NOW()
        """, (
            invoice_id, status, score,
            Json(match_detail),
            rationale or None,
        ))
    if commit:
        conn.commit()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def validate_invoice(invoice_id: int, conn=None) -> dict:
    """
    Run all configured validation checks against invoice_id.
    Returns the match_detail dict.

    conn: optional — when provided the caller owns the transaction (no commit/close).
          Pass db_conn from tests for full rollback isolation.
    """
    owned_conn  = conn is None
    active_conn = get_conn() if owned_conn else conn
    do_commit   = owned_conn

    try:
        log.info(f"Validating invoice_id={invoice_id}")

        inv      = _load_invoice(invoice_id, active_conn)
        inv_lines = _load_line_items(invoice_id, active_conn)
        gr_qtys  = _load_gr_quantities(inv.get("po_id"), active_conn)

        vr           = _vr
        threshold    = float(vr.get("vendor_match_threshold",  0.90))
        amt_tol      = float(vr.get("amount_tolerance_pct",    2.0))
        dup_window   = int(vr.get("duplicate_window_days",     7))
        tax_tol      = float(vr.get("tax_tolerance_pct",       1.0))

        checks: dict = {}
        flags:  list = []

        def _run(key, enabled_key, fn, *args):
            if not vr.get(enabled_key, True):
                checks[key] = {"passed": True, "skipped": True, "reason": "disabled"}
                return
            result, flag = fn(*args)
            checks[key] = result
            if flag:
                flags.append(flag)

        _run("vendor_registered", "vendor_registration_check", _check_vendor_registered, inv)
        _run("po_existence",  "po_existence_check",  _check_po_existence,   inv)
        _run("vendor_match",  "vendor_match",         _check_vendor_match,   inv, threshold)
        _run("amount_match",  "amount_match",          _check_amount_match,   inv, amt_tol)
        _run("goods_receipt", "goods_receipt_check",  _check_goods_receipt,  inv, gr_qtys, inv_lines)
        _run("duplicate",     "duplicate_check",       _check_duplicate,      inv, dup_window, active_conn)
        _run("tax",           "tax_validation",        _check_tax,            inv, tax_tol)
        _run("date_logic",    "date_logic",             _check_date_logic,     inv)
        _run("currency",      "currency_check",        _check_currency,       inv)

        score      = _compute_score(checks, _weights_cfg)
        match_type = _determine_match_type(inv, gr_qtys)
        status     = _determine_status(score, flags)

        match_detail = {
            "match_type": match_type,
            "checks":     checks,
            "flags":      flags,
            "score":      score,
        }

        log.info(
            f"invoice_id={invoice_id} match_type={match_type} "
            f"score={score} status={status} flags={flags}"
        )

        try:
            rationale = _generate_rationale({**match_detail, "status": status})
        except Exception as exc:
            log.warning(f"Rationale generation failed (non-blocking): {exc}")
            rationale = ""

        _write_result(active_conn, invoice_id, match_detail,
                      status, rationale, score, do_commit)

        write_audit(
            active_conn,
            agent=AGENT,
            action="validation_complete",
            entity_type="invoice",
            entity_id=invoice_id,
            payload={
                "invoice_id": invoice_id,
                "score":      score,
                "status":     status,
                "flags":      flags,
                "match_type": match_type,
            },
            commit=do_commit,
        )

        # One audit entry per critical flag raised
        for flag in flags:
            if flag in CRITICAL_FLAGS:
                write_audit(
                    active_conn,
                    agent=AGENT,
                    action=f"critical_flag_{flag.lower()}",
                    entity_type="invoice",
                    entity_id=invoice_id,
                    payload={"flag": flag, "invoice_id": invoice_id},
                    status="warning",
                    commit=do_commit,
                )

        return match_detail

    except Exception as exc:
        log.error(f"Validation error for invoice_id={invoice_id}: {exc}", exc_info=True)
        if active_conn:
            write_audit(
                active_conn,
                agent=AGENT,
                action="validation_error",
                entity_type="invoice",
                entity_id=invoice_id,
                payload={"error": str(exc)},
                status="error",
                error_message=str(exc),
                commit=do_commit,
            )
        raise

    finally:
        if owned_conn and active_conn:
            active_conn.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python agents/validation_agent.py <invoice_id>")
        sys.exit(1)
    result = validate_invoice(int(sys.argv[1]))
    print(json.dumps(result, indent=2, default=str))
