"""
ingestion/watcher.py
Polls an SQS queue for new invoice files stored in S3. On each message:
  1. Logs arrival to audit_log
  2. Reuses the ingestion_queue row the upload endpoint already created
     (via the message's "queue_id"), or creates one if none was given
  3. Downloads the file from S3 inbox/ to /tmp/
  4. Moves the S3 object from inbox/ to processing/
  5. Triggers the extraction agent
  6. On any failure: moves S3 object to failed/, logs to audit_log
  7. Deletes the SQS message on success

If the S3 object referenced by a message no longer exists (e.g. LocalStack
lost its data on a restart), the download step fails with a 404/NoSuchKey
ClientError. That case is handled distinctly from other failures: the
queue row is marked failed, an audit entry is written, the stale SQS
message is deleted (it can never succeed on redelivery), and
process_invoice() returns normally instead of raising.

Usage: python ingestion/watcher.py

SQS message body format:
  {"s3_key": "inbox/uuid_filename.pdf", "original_filename": "filename.pdf",
   "queue_id": 42}
"""

import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

import yaml
from botocore.exceptions import ClientError
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit
from ingestion.s3_utils import (
    download_from_s3,
    move_s3_object,
    receive_sqs_messages,
    delete_sqs_message,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as _f:
    _cfg = yaml.safe_load(_f)


def _expand(val):
    if isinstance(val, str) and val.startswith("${") and val.endswith("}"):
        return os.getenv(val[2:-1], "")
    return val


_folders       = _cfg.get("folders", {})
INBOX_PREFIX      = _folders.get("inbox",      "inbox/")
PROCESSING_PREFIX = _folders.get("processing", "processing/")
FAILED_PREFIX     = _folders.get("failed",     "failed/")

_aws_cfg      = _cfg.get("aws", {})
SQS_QUEUE_URL = _expand(_aws_cfg.get("sqs_queue_url", ""))

SUPPORTED_EXT = set(
    _cfg.get("ingestion", {}).get("supported_extensions",
    [".pdf", ".png", ".jpg", ".jpeg", ".tiff"])
)

TMP_DIR = Path(tempfile.gettempdir()) / "ap_studio_ingestion"

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger("ingestion_agent")

AGENT = "ingestion_agent"

# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _enqueue(conn, file_name: str, s3_key: str, tenant_id=None) -> int:
    """Insert a pending row into ingestion_queue and return its id."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ingestion_queue (file_name, file_path, status, tenant_id)
            VALUES (%s, %s, 'pending', %s)
            RETURNING id
            """,
            (file_name, s3_key, tenant_id),
        )
        row_id = cur.fetchone()[0]
    conn.commit()
    return row_id


def _mark_queue_failed(conn, queue_id: int, reason: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingestion_queue
            SET status = 'failed_extraction', rejection_reason = %s,
                processed_at = NOW()
            WHERE id = %s
            """,
            (reason, queue_id),
        )
    conn.commit()

# ---------------------------------------------------------------------------
# Core pipeline
# ---------------------------------------------------------------------------

def _apply_vendor_hints(conn, invoice_id: int, hints: dict) -> None:
    """Apply vendor-supplied metadata to an invoice row after extraction."""
    updates, params = [], []

    if hints.get("vendor_user_id"):
        updates.append("vendor_user_id = %s"); params.append(hints["vendor_user_id"])
    if hints.get("vendor_id"):
        updates.append("vendor_id = COALESCE(vendor_id, %s)"); params.append(hints["vendor_id"])
    if hints.get("invoice_number"):
        updates.append("invoice_number = COALESCE(invoice_number, %s)"); params.append(hints["invoice_number"])
    if hints.get("invoice_date"):
        updates.append("invoice_date = COALESCE(invoice_date, %s::date)"); params.append(hints["invoice_date"])
    if hints.get("due_date"):
        updates.append("due_date = COALESCE(due_date, %s::date)"); params.append(hints["due_date"])

    if updates:
        params.append(invoice_id)
        with conn.cursor() as cur:
            cur.execute(f"UPDATE invoices SET {', '.join(updates)} WHERE id = %s", params)

    if hints.get("po_number_hint"):
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM purchase_orders WHERE po_number = %s", (hints["po_number_hint"],))
            po_row = cur.fetchone()
            if po_row:
                cur.execute("UPDATE invoices SET po_id = COALESCE(po_id, %s) WHERE id = %s", (po_row[0], invoice_id))

    if hints.get("notes"):
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE invoice_status SET notes = COALESCE(notes, %s) WHERE invoice_id = %s",
                (hints["notes"], invoice_id),
            )

    conn.commit()


def process_invoice(s3_key: str, receipt_handle: str, vendor_hints: dict | None = None,
                    tenant_id: int | None = None, queue_id: int | None = None) -> dict:
    """
    Run the full ingestion pipeline for a single S3 object:
    audit → enqueue (or reuse) → download from S3 → move to processing/ → extract.

    queue_id: an existing ingestion_queue row id, when the caller (an upload
              endpoint) already inserted one before sending the SQS message.
              When provided, that row is reused and updated in place instead
              of creating a second row — the API endpoints in api/main.py and
              api/vendor.py both pass the SQS message's "queue_id" through for
              exactly this reason. When None (e.g. direct/local invocations),
              a new row is created here as before.

    Returns {"queue_id": int, "invoice_id": int} on success.
    Re-raises on failure after writing to audit_log and moving file to failed/.
    """
    tmp_path: Path | None = None
    conn = None
    file_name = Path(s3_key).name

    try:
        conn = get_conn()
        log.info(f"Processing: {s3_key}")

        write_audit(
            conn,
            agent=AGENT,
            action="invoice_received",
            entity_type="ingestion_queue",
            payload={"s3_key": s3_key, "filename": file_name},
            tenant_id=tenant_id,
            commit=False,
        )

        if queue_id is None:
            queue_id = _enqueue(conn, file_name, s3_key, tenant_id=tenant_id)
            log.info(f"Queued as ingestion_queue.id={queue_id}: {file_name}")
        else:
            log.info(f"Reusing existing ingestion_queue.id={queue_id}: {file_name}")

        # Download from S3 inbox/ to /tmp/
        tmp_path = TMP_DIR / file_name
        try:
            download_from_s3(s3_key, tmp_path)
        except ClientError as s3_exc:
            error_code = s3_exc.response.get("Error", {}).get("Code", "")
            if error_code in ("404", "NoSuchKey", "NotFound"):
                log.warning(
                    f"Source file missing from S3 for {s3_key} "
                    f"(queue_id={queue_id}); acknowledging stale SQS message "
                    f"and skipping — it will never succeed on redelivery."
                )
                _mark_queue_failed(conn, queue_id, "Source file missing from storage bucket")
                write_audit(
                    conn,
                    agent=AGENT,
                    action="ingestion_error",
                    entity_type="ingestion_queue",
                    entity_id=queue_id,
                    payload={"s3_key": s3_key, "filename": file_name},
                    status="error",
                    error_message="Source file missing from storage bucket (404 on HeadObject/GetObject)",
                    tenant_id=tenant_id,
                )
                if SQS_QUEUE_URL and receipt_handle:
                    delete_sqs_message(SQS_QUEUE_URL, receipt_handle)
                return {"queue_id": queue_id, "invoice_id": None, "status": "missing_source_file"}
            raise

        # Move in S3: inbox/ → processing/
        processing_key = PROCESSING_PREFIX + file_name
        move_s3_object(s3_key, processing_key)
        log.info(f"Moved in S3 to {processing_key}")

        from agents.extraction_agent import run_extraction
        invoice_id = run_extraction(tmp_path, queue_id=queue_id, tenant_id=tenant_id)

        # Apply vendor-supplied metadata if this came from the vendor portal
        if vendor_hints and invoice_id:
            try:
                apply_conn = get_conn()
                _apply_vendor_hints(apply_conn, invoice_id, vendor_hints)
                apply_conn.close()
            except Exception as hints_exc:
                log.warning(f"Could not apply vendor hints for invoice {invoice_id}: {hints_exc}")

        # Clean up local temp file
        if tmp_path.exists():
            tmp_path.unlink()

        # Ack SQS message
        if SQS_QUEUE_URL and receipt_handle:
            delete_sqs_message(SQS_QUEUE_URL, receipt_handle)

        return {"queue_id": queue_id, "invoice_id": invoice_id}

    except Exception as exc:
        log.error(f"Ingestion error for {s3_key}: {exc}", exc_info=True)

        # Move to failed/ in S3
        try:
            processing_key = PROCESSING_PREFIX + file_name
            failed_key = FAILED_PREFIX + file_name
            # Try moving from processing/ first, fall back to inbox/
            try:
                move_s3_object(processing_key, failed_key)
            except Exception:
                move_s3_object(s3_key, failed_key)
            log.info(f"Moved to S3 failed/: {file_name}")
        except Exception as move_exc:
            log.warning(f"Could not move to failed/: {move_exc}")

        # Clean up local temp file
        if tmp_path and tmp_path.exists():
            tmp_path.unlink()

        if conn:
            if queue_id:
                _mark_queue_failed(conn, queue_id, str(exc))
            write_audit(
                conn,
                agent=AGENT,
                action="ingestion_error",
                entity_type="ingestion_queue",
                entity_id=queue_id,
                payload={"s3_key": s3_key, "filename": file_name},
                status="error",
                error_message=str(exc),
                tenant_id=tenant_id,
            )
        raise

    finally:
        if conn:
            conn.close()

# ---------------------------------------------------------------------------
# Entry point — SQS polling loop
# ---------------------------------------------------------------------------

def main():
    if not SQS_QUEUE_URL:
        raise RuntimeError("AWS_SQS_QUEUE_URL is not set")

    TMP_DIR.mkdir(parents=True, exist_ok=True)

    log.info("AP Studio ingestion agent started (SQS mode).")
    log.info(f"Polling queue: {SQS_QUEUE_URL}")
    log.info(f"Supported types: {', '.join(sorted(SUPPORTED_EXT))}")

    while True:
        try:
            messages = receive_sqs_messages(SQS_QUEUE_URL, max_messages=1)
            for msg in messages:
                body = json.loads(msg["Body"])
                s3_key = body.get("s3_key", "")
                receipt = msg["ReceiptHandle"]

                if not s3_key:
                    log.warning(f"SQS message missing s3_key: {body}")
                    delete_sqs_message(SQS_QUEUE_URL, receipt)
                    continue

                ext = Path(s3_key).suffix.lower()
                if ext not in SUPPORTED_EXT:
                    log.warning(f"Unsupported file type '{ext}' for {s3_key}, skipping")
                    delete_sqs_message(SQS_QUEUE_URL, receipt)
                    continue

                vendor_hints = body.get("vendor_hints")
                tenant_id    = body.get("tenant_id")
                queue_id     = body.get("queue_id")
                try:
                    process_invoice(s3_key, receipt, vendor_hints=vendor_hints,
                                    tenant_id=tenant_id, queue_id=queue_id)
                except Exception as exc:
                    log.error(f"Failed to process {s3_key}: {exc}", exc_info=True)
                    # Leave message in queue — SQS will redeliver after visibility timeout

        except Exception as exc:
            log.error(f"SQS polling error: {exc}", exc_info=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
