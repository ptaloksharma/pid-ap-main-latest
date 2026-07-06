"""
db/backfill_validation.py

Runs the validation agent over every invoice that does not yet have a
completed validation result (approved / flagged / escalated / rejected /
query_raised).

Invoices that were processed by the *old* validation agent (status =
'validated' or 'validation_failed') are retried because they predate the
current agent's scoring, flags, and rationale fields.

Usage
-----
    python db/backfill_validation.py            # process all pending
    python db/backfill_validation.py --dry-run  # show what would run, no changes

Rules
-----
- Never modifies or weakens database constraints
- Uses validate_invoice() as-is; never rewrites validation logic
- Safe to re-run: invoices already at a terminal status are skipped
- Processes in batches of 50 with a short pause between batches
- Failures are logged and skipped; the run never aborts on a single error
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit
from agents.validation_agent import validate_invoice

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BATCH_SIZE     = 50
BATCH_SLEEP_S  = 0.5   # seconds to sleep between batches
PROGRESS_EVERY = 10    # print a progress line every N invoices

# Statuses produced by the current validation agent.  Invoices already at
# one of these are skipped.
TERMINAL_STATUSES = (
    "approved",
    "flagged",
    "escalated",
    "rejected",
    "query_raised",
)

# These flags always force escalation regardless of score.
CRITICAL_FLAGS = {"DUPLICATE", "VENDOR_MISMATCH", "UNREGISTERED_VENDOR"}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("backfill")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _infer_status(result: dict) -> str:
    """Mirror the status logic in validation_agent._determine_status."""
    score = result.get("score", 0)
    flags = result.get("flags", [])
    if score < 50 or bool(set(flags) & CRITICAL_FLAGS):
        return "escalated"
    if score < 85 or bool(set(flags) - CRITICAL_FLAGS):
        return "flagged"
    return "approved"


def fetch_pending(conn) -> list[dict]:
    """
    Return invoices that do not yet have a terminal validation status.
    Ordered by invoice id so successive runs process in a stable order.
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT i.id, i.invoice_number
            FROM   invoices i
            WHERE  NOT EXISTS (
                SELECT 1
                FROM   invoice_status s
                WHERE  s.invoice_id = i.id
                  AND  s.status     = ANY(%s)
            )
            ORDER BY i.id
            """,
            (list(TERMINAL_STATUSES),),
        )
        return [dict(r) for r in cur.fetchall()]


def fetch_final_summary(conn) -> dict:
    """Query the DB for the post-run breakdown."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # Status counts
        cur.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (invoice_id)
                    invoice_id, status, confidence_score, validation_result
                FROM   invoice_status
                ORDER  BY invoice_id, id DESC
            )
            SELECT
                status,
                COUNT(*)                              AS count,
                ROUND(AVG(confidence_score)::numeric, 1) AS avg_conf
            FROM latest
            WHERE status = ANY(%s)
            GROUP BY status
            ORDER BY status
            """,
            (list(TERMINAL_STATUSES),),
        )
        status_rows = cur.fetchall()

        # Match-type counts (from validation_result JSONB)
        cur.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (invoice_id)
                    invoice_id, validation_result
                FROM   invoice_status
                ORDER  BY invoice_id, id DESC
            )
            SELECT
                validation_result->>'match_type' AS match_type,
                COUNT(*)                          AS count
            FROM latest
            WHERE validation_result IS NOT NULL
            GROUP BY match_type
            ORDER BY match_type
            """,
        )
        match_rows = cur.fetchall()

        # Overall average confidence among validated invoices
        cur.execute(
            """
            WITH latest AS (
                SELECT DISTINCT ON (invoice_id) confidence_score
                FROM   invoice_status
                ORDER  BY invoice_id, id DESC
            )
            SELECT ROUND(AVG(confidence_score)::numeric, 1) FROM latest
            WHERE confidence_score IS NOT NULL
            """,
        )
        avg_row = cur.fetchone()

    return {
        "by_status":     [dict(r) for r in status_rows],
        "by_match_type": [dict(r) for r in match_rows],
        "avg_confidence": float(avg_row[0]) if avg_row and avg_row[0] else None,
    }

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run(dry_run: bool = False, skip_rationale: bool = False) -> None:
    conn = get_conn()

    log.info("Querying pending invoices...")
    pending = fetch_pending(conn)
    total   = len(pending)

    if total == 0:
        log.info("Nothing to do — all invoices already have a terminal validation status.")
        conn.close()
        return

    log.info(f"Found {total} invoice(s) to validate.")

    if skip_rationale:
        import agents.validation_agent as _va
        _va._generate_rationale = lambda _: ""
        log.info("Rationale generation disabled for this run (--skip-rationale).")

    if dry_run:
        print("\n[DRY RUN] Invoices that would be processed:\n")
        for inv in pending:
            print(f"  id={inv['id']:>6}  {inv['invoice_number']}")
        print(f"\nTotal: {total}")
        conn.close()
        return

    # Write a backfill-start audit entry
    write_audit(
        conn,
        agent="backfill",
        action="backfill_start",
        payload={"total_pending": total},
        commit=True,
    )
    conn.close()  # Each validate_invoice call owns its own connection from here on

    # ── Process in batches ────────────────────────────────────────────────

    processed     = 0
    failed        = 0
    failed_ids    = []
    status_tally  = {}
    match_tally   = {}
    score_sum     = 0.0
    score_count   = 0

    for batch_start in range(0, total, BATCH_SIZE):
        batch = pending[batch_start : batch_start + BATCH_SIZE]

        for inv in batch:
            inv_id  = inv["id"]
            inv_num = inv["invoice_number"]
            idx     = batch_start + batch.index(inv) + 1

            if idx == 1 or idx % PROGRESS_EVERY == 0 or idx == total:
                log.info(f"  Processing {inv_num} ({idx} of {total})...")

            try:
                result = validate_invoice(inv_id)  # owned connection — commits internally

                status     = _infer_status(result)
                match_type = result.get("match_type", "unknown")
                score      = result.get("score")

                status_tally[status]     = status_tally.get(status, 0) + 1
                match_tally[match_type]  = match_tally.get(match_type, 0) + 1
                if score is not None:
                    score_sum   += score
                    score_count += 1

                processed += 1

            except Exception as exc:
                failed    += 1
                failed_ids.append(inv_id)
                log.error(f"  FAILED {inv_num} (id={inv_id}): {exc}")

                # Write a backfill-level failure entry so the run is traceable
                try:
                    err_conn = get_conn()
                    write_audit(
                        err_conn,
                        agent="backfill",
                        action="backfill_invoice_error",
                        entity_type="invoice",
                        entity_id=inv_id,
                        payload={"invoice_number": inv_num, "error": str(exc)},
                        status="error",
                        error_message=str(exc),
                        commit=True,
                    )
                    err_conn.close()
                except Exception as audit_exc:
                    log.warning(f"  Could not write audit entry for failure: {audit_exc}")

        # Pause between batches (not after the last one)
        if batch_start + BATCH_SIZE < total:
            time.sleep(BATCH_SLEEP_S)

    # ── Summary ───────────────────────────────────────────────────────────

    print("\n" + "─" * 58)
    print("  BACKFILL COMPLETE")
    print("─" * 58)
    print(f"  Total processed : {processed}")
    print(f"  Failures        : {failed}")
    if failed_ids:
        print(f"  Failed IDs      : {failed_ids}")

    print("\n  By final status:")
    for s, n in sorted(status_tally.items()):
        print(f"    {s:<20} {n:>4}")

    print("\n  By match type:")
    for m, n in sorted(match_tally.items()):
        print(f"    {m:<20} {n:>4}")

    if score_count:
        avg = score_sum / score_count
        print(f"\n  Avg confidence score : {avg:.1f}")

    # Refresh from DB for final ground-truth counts
    summary_conn = get_conn()
    try:
        db_summary = fetch_final_summary(summary_conn)
        print("\n  DB totals by status (all invoices):")
        for row in db_summary["by_status"]:
            print(f"    {row['status']:<20} {row['count']:>4}  (avg conf: {row['avg_conf']})")
        print("\n  DB totals by match type:")
        for row in db_summary["by_match_type"]:
            print(f"    {(row['match_type'] or 'none'):<20} {row['count']:>4}")
        if db_summary["avg_confidence"] is not None:
            print(f"\n  Overall avg confidence (all): {db_summary['avg_confidence']}")

        # Write backfill-complete audit entry
        write_audit(
            summary_conn,
            agent="backfill",
            action="backfill_complete",
            payload={
                "processed":   processed,
                "failed":      failed,
                "by_status":   status_tally,
                "by_match":    match_tally,
                "avg_score":   round(score_sum / score_count, 1) if score_count else None,
            },
            commit=True,
        )
    finally:
        summary_conn.close()

    print("─" * 58)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill validation agent results for all unvalidated invoices."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which invoices would be processed without making any changes.",
    )
    parser.add_argument(
        "--skip-rationale",
        action="store_true",
        help="Skip Claude rationale generation (useful when API is unreachable).",
    )
    args = parser.parse_args()

    run(dry_run=args.dry_run, skip_rationale=args.skip_rationale)


if __name__ == "__main__":
    main()
