"""
db/backfill_coding.py

Runs the coding agent over every invoice that has at least one line item
with a NULL gl_code.  Safe to re-run: invoices where all line items already
have a gl_code are skipped.

Usage
-----
    python db/backfill_coding.py            # process all pending
    python db/backfill_coding.py --dry-run  # show what would run, no changes
"""

import argparse
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn
from agents.coding_agent import apply_coding_to_invoice

MAX_WORKERS    = 1   # 50K input tokens/min limit; sequential keeps us safely under
PROGRESS_EVERY = 10

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("backfill_coding")


def fetch_pending(conn) -> list[dict]:
    """Return invoices that have at least one line item with gl_code IS NULL."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT DISTINCT i.id, i.invoice_number
            FROM   invoices i
            JOIN   invoice_line_items li ON li.invoice_id = i.id
            WHERE  li.gl_code IS NULL
            ORDER  BY i.id
            """
        )
        return [dict(r) for r in cur.fetchall()]


def run(dry_run: bool = False, limit: int = 0) -> None:
    conn = get_conn()
    pending = fetch_pending(conn)
    conn.close()

    if limit:
        pending = pending[:limit]

    total = len(pending)
    if total == 0:
        log.info("Nothing to do — all line items already have GL codes.")
        return

    log.info(f"Found {total} invoice(s) to code.")

    if dry_run:
        print("\n[DRY RUN] Invoices that would be processed:\n")
        for inv in pending:
            print(f"  id={inv['id']:>6}  {inv['invoice_number']}")
        print(f"\nTotal: {total}")
        return

    processed  = 0
    failed     = 0
    failed_ids = []
    done       = 0

    def _code_one(inv: dict) -> dict:
        summary = apply_coding_to_invoice(inv["id"])
        time.sleep(1.5)  # pace to ~40 RPM, safely under the 50 RPM org limit
        return {"inv": inv, "summary": summary}

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(_code_one, inv): inv for inv in pending}
        for future in as_completed(futures):
            inv = futures[future]
            done += 1
            if done == 1 or done % PROGRESS_EVERY == 0 or done == total:
                log.info(f"  Progress: {done}/{total}")
            try:
                result  = future.result()
                summary = result["summary"]
                coded   = sum(1 for r in summary.get("results", []) if r.get("gl_code"))
                log.info(f"    {inv['invoice_number']}: {coded}/{summary.get('line_items', 0)} coded")
                processed += 1
            except Exception as exc:
                failed += 1
                failed_ids.append(inv["id"])
                log.error(f"  FAILED {inv['invoice_number']} (id={inv['id']}): {exc}")

    print("\n" + "─" * 50)
    print("  CODING BACKFILL COMPLETE")
    print("─" * 50)
    print(f"  Processed : {processed}")
    print(f"  Failures  : {failed}")
    if failed_ids:
        print(f"  Failed IDs: {failed_ids}")
    print("─" * 50)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill GL/CC/PC coding for invoices with missing codes."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which invoices would be processed without making any changes.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        metavar="N",
        help="Process at most N invoices (default: all).",
    )
    args = parser.parse_args()
    run(dry_run=args.dry_run, limit=args.limit)


if __name__ == "__main__":
    main()
