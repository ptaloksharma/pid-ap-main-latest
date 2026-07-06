"""
db/backfill_orphaned_queue_rows.py

One-time cleanup for ingestion_queue rows orphaned by a bug fixed in
ingestion/watcher.py: upload endpoints (api/main.py, api/vendor.py) each
insert their own ingestion_queue row before sending the SQS message, but
the worker's consumer previously ignored the message's "queue_id" and
always created a second row via its own _enqueue(), which is the one that
actually got updated to its final status. The API's original row was left
behind at 'pending' forever.

This script does not guess: it matches each orphaned 'pending' row to the
real sibling row the worker created for the same upload (same tenant, same
base filename with a UUID prefix, created within a few seconds of the
original) and marks the orphan 'failed_extraction' with a rejection_reason
that cross-references the sibling's id and real outcome. It never rewrites
the orphan's status to mirror the sibling's status (e.g. 'promoted') —
doing so would double-count that outcome in any COUNT(*) GROUP BY status
query, trading one inaccuracy for another. The orphan itself never
completed processing; that is what its final status now records.

Only touches rows idle for more than 2 minutes, so it can never race a
genuinely in-flight upload the worker hasn't reached yet.

Safe to re-run: only matches rows still in 'pending' with an identifiable
sibling; already-cleaned rows are skipped automatically.

Usage:
    python db/backfill_orphaned_queue_rows.py            # apply
    python db/backfill_orphaned_queue_rows.py --dry-run   # preview only
"""

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

from db.connection import get_conn

_FIND_ORPHANS_SQL = """
    SELECT p.id AS pending_id, p.file_name AS pending_name,
           s.id AS sibling_id, s.status AS sibling_status,
           s.promoted_invoice_id AS sibling_invoice_id
    FROM ingestion_queue p
    JOIN ingestion_queue s
      ON s.id != p.id
     AND s.file_name LIKE ('%' || p.file_name)
     AND s.received_at BETWEEN p.received_at AND p.received_at + INTERVAL '5 seconds'
     AND (s.tenant_id = p.tenant_id OR (s.tenant_id IS NULL AND p.tenant_id IS NULL))
    WHERE p.status = 'pending'
      AND p.received_at < NOW() - INTERVAL '2 minutes'
    ORDER BY p.id
"""


def find_orphans(conn) -> list[dict]:
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(_FIND_ORPHANS_SQL)
        return [dict(r) for r in cur.fetchall()]


def run(dry_run: bool = False) -> None:
    conn = get_conn()
    orphans = find_orphans(conn)

    if not orphans:
        print("Nothing to do — no orphaned pending rows found.")
        conn.close()
        return

    print(f"Found {len(orphans)} orphaned pending row(s):\n")
    for o in orphans:
        outcome = o["sibling_status"]
        if o["sibling_invoice_id"]:
            outcome += f" (invoices.id={o['sibling_invoice_id']})"
        print(f"  ingestion_queue.id={o['pending_id']:>4}  '{o['pending_name']}'  "
              f"-> real outcome recorded in id={o['sibling_id']}: {outcome}")

    if dry_run:
        print(f"\n[DRY RUN] Would update {len(orphans)} row(s). No changes made.")
        conn.close()
        return

    with conn.cursor() as cur:
        for o in orphans:
            reason = (
                f"Orphaned duplicate tracking row (pre-fix double-enqueue bug in "
                f"ingestion/watcher.py). Actual processing outcome recorded in "
                f"ingestion_queue.id={o['sibling_id']} (status: {o['sibling_status']})."
            )
            cur.execute(
                """
                UPDATE ingestion_queue
                SET status = 'failed_extraction', rejection_reason = %s, processed_at = NOW()
                WHERE id = %s
                """,
                (reason, o["pending_id"]),
            )
    conn.commit()
    conn.close()
    print(f"\nUpdated {len(orphans)} row(s).")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Resolve ingestion_queue rows orphaned by the pre-fix double-enqueue bug."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which rows would be updated without making any changes.",
    )
    args = parser.parse_args()
    run(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
