"""
api/connectors/outbound.py
Outbound notification connector.

Logs every event to audit_log and sends an email via AWS SES.
If SES is not configured or sending fails, the error is logged but
never re-raised — notifications are best-effort and must not block
the approval pipeline.
"""

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

log = logging.getLogger("outbound_connector")


def send_notification(invoice_id: int, event_type: str, detail: dict, conn=None):
    """
    Emit an outbound notification for the given invoice event.

    conn: optional psycopg2 connection.
          When provided, the caller owns the transaction; the audit write
          commits immediately so it is not lost when the request finishes.
          When None, an owned connection is created and closed.
    """
    from db.connection import get_conn, write_audit

    owned_conn  = conn is None
    active_conn = get_conn() if owned_conn else conn

    try:
        _send_ses_email(invoice_id, event_type, detail)
    except Exception as exc:
        log.warning(f"SES email failed (non-blocking): {exc}")

    try:
        write_audit(
            active_conn,
            agent="outbound_connector",
            action=f"notification_{event_type}",
            entity_type="invoice",
            entity_id=invoice_id,
            payload={"event_type": event_type, "detail": detail},
            commit=True,
        )
    except Exception as exc:
        log.warning(f"Audit write failed (non-blocking): {exc}")
    finally:
        if owned_conn and active_conn:
            active_conn.close()


def _send_ses_email(invoice_id: int, event_type: str, detail: dict) -> None:
    """Send an approval notification email via AWS SES."""
    from_email = os.getenv("APPROVAL_FROM_EMAIL", "")
    to_email   = os.getenv("APPROVAL_TO_EMAIL", "")
    region     = os.getenv("AWS_REGION", "eu-central-1")

    if not from_email or not to_email:
        log.info("SES email skipped — APPROVAL_FROM_EMAIL or APPROVAL_TO_EMAIL not set")
        return

    try:
        import boto3
        ses = boto3.client("ses", region_name=region)

        subject = f"AP Studio: Invoice #{invoice_id} — {event_type.replace('_', ' ').title()}"
        body_lines = [f"Invoice ID: {invoice_id}", f"Event: {event_type}", ""]
        for key, val in detail.items():
            body_lines.append(f"{key}: {val}")
        body = "\n".join(body_lines)

        ses.send_email(
            Source=from_email,
            Destination={"ToAddresses": [to_email]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body":    {"Text": {"Data": body, "Charset": "UTF-8"}},
            },
        )
        log.info(f"SES email sent for invoice_id={invoice_id} event={event_type}")
    except Exception as exc:
        log.warning(f"SES send failed: {exc}")
        raise
