"""
db/backfill_rationale.py

Generates missing rationale text for invoices in invoice_status using Claude Haiku.
Processes up to 100 invoices with null/empty rationale, ordered by priority:
escalated → flagged → approved.

Usage
-----
    python db/backfill_rationale.py            # process up to 100
    python db/backfill_rationale.py --limit 20 # process at most 20
    python db/backfill_rationale.py --dry-run  # show what would run
"""

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from psycopg2.extras import Json, RealDictCursor

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn

MODEL = "claude-haiku-4-5-20251001"
DEFAULT_LIMIT = 100
SLEEP_BETWEEN = 0.5
PROGRESS_EVERY = 10

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("backfill_rationale")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")


def fetch_pending(conn, limit: int) -> list[dict]:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT
                s.id            AS status_id,
                s.invoice_id,
                s.status,
                s.confidence_score,
                s.validation_result,
                i.invoice_number,
                COALESCE(v.name, 'Unknown vendor') AS vendor_name,
                i.total_amount
            FROM   invoice_status s
            JOIN   invoices i ON i.id = s.invoice_id
            LEFT JOIN vendors v ON v.id = i.vendor_id
            WHERE  (s.rationale IS NULL OR s.rationale = '')
            ORDER  BY
                CASE s.status
                    WHEN 'escalated' THEN 1
                    WHEN 'flagged'   THEN 2
                    WHEN 'approved'  THEN 3
                    ELSE 4
                END,
                s.id
            LIMIT  %s
            """,
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]


def _generate_rationale(row: dict) -> str:
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic package not installed")

    vr = row.get("validation_result") or {}
    checks = vr.get("checks", {}) if isinstance(vr, dict) else {}
    failed = [k for k, v in checks.items() if isinstance(v, dict) and not v.get("passed", True)]
    score = row.get("confidence_score")

    prompt = (
        f"Invoice number: {row['invoice_number']}\n"
        f"Vendor: {row['vendor_name']}\n"
        f"Total amount: {row['total_amount']}\n"
        f"Validation status: {row['status']}\n"
        f"Confidence score: {score if score is not None else 'N/A'}\n"
        f"Failed checks: {', '.join(failed) if failed else 'none'}\n\n"
        "Write a single concise sentence (max 30 words) explaining the AP validation "
        "outcome for this invoice. Be specific about what passed or failed."
    )

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, max_retries=3)
    response = client.messages.create(
        model=MODEL,
        max_tokens=80,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


def _update_rationale(conn, status_id: int, rationale: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE invoice_status SET rationale = %s WHERE id = %s",
            (rationale, status_id),
        )
    conn.commit()


def run(dry_run: bool = False, limit: int = DEFAULT_LIMIT) -> None:
    conn = get_conn()
    pending = fetch_pending(conn, limit)

    total = len(pending)
    if total == 0:
        log.info("Nothing to do — all invoices already have rationale text.")
        conn.close()
        return

    log.info(f"Found {total} invoice(s) missing rationale.")

    if dry_run:
        print(f"\n[DRY RUN] Would generate rationale for {total} invoice(s):\n")
        for row in pending:
            print(f"  id={row['invoice_id']:>6}  {row['invoice_number']}  ({row['status']})")
        conn.close()
        return

    updated = 0
    failed = 0

    for i, row in enumerate(pending, start=1):
        if i == 1 or i % PROGRESS_EVERY == 0 or i == total:
            log.info(f"  Progress: {i}/{total}")
        try:
            rationale = _generate_rationale(row)
            _update_rationale(conn, row["status_id"], rationale)
            updated += 1
            log.debug(f"    invoice {row['invoice_number']}: {rationale}")
        except Exception as exc:
            failed += 1
            log.error(f"  FAILED invoice {row['invoice_number']} (id={row['invoice_id']}): {exc}")

        if i < total:
            time.sleep(SLEEP_BETWEEN)

    conn.close()

    print("\n" + "-" * 50)
    print("  RATIONALE BACKFILL COMPLETE")
    print("-" * 50)
    print(f"  Updated : {updated}")
    print(f"  Failures: {failed}")
    print("-" * 50)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill rationale text for invoices missing it."
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Show which invoices would be processed without making changes.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, metavar="N",
                        help=f"Process at most N invoices (default: {DEFAULT_LIMIT}).")
    args = parser.parse_args()
    run(dry_run=args.dry_run, limit=args.limit)


if __name__ == "__main__":
    main()
