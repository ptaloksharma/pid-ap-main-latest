"""
agents/extraction_agent.py
Extracts structured invoice data from a PDF or image file.

Model priority (controlled by config/settings.yaml):
  1. Azure Document Intelligence  — when extraction.azure_enabled = true
  2. Claude vision fallback       — always available when ANTHROPIC_API_KEY is set

Every run writes to audit_log. Never raises silently.

Usage:
  python agents/extraction_agent.py <file_path>
  Or imported and called via run_extraction(path, queue_id=...)
"""

import os
import sys
import json
import base64
import logging
from dataclasses import dataclass, field, asdict
from datetime import date
from pathlib import Path
from typing import Optional

import yaml
import psycopg2
from psycopg2.extras import Json
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

sys.path.insert(0, str(ROOT))

from db.connection import get_conn, write_audit
from db.telemetry import new_correlation_id, write_token_usage, write_exception

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as _f:
    _cfg = yaml.safe_load(_f)


def _expand(val):
    if isinstance(val, str) and val.startswith("${") and val.endswith("}"):
        return os.getenv(val[2:-1], "")
    return val


_ext_cfg       = _cfg.get("extraction", {})
# AZURE_ENABLED env var overrides settings.yaml — set to "false" locally to skip Azure
_azure_env     = os.getenv("AZURE_ENABLED")
AZURE_ENABLED  = (_azure_env.lower() in ("true", "1", "yes")) if _azure_env is not None \
                 else bool(_ext_cfg.get("azure_enabled", False))
AZURE_ENDPOINT = _expand(_ext_cfg.get("azure", {}).get("endpoint", ""))
AZURE_KEY      = _expand(_ext_cfg.get("azure", {}).get("key", ""))
CLAUDE_MODEL   = _ext_cfg.get("claude_model", "claude-sonnet-4-5")
CLAUDE_API_KEY = _expand(_ext_cfg.get("claude_api_key", ""))

_folders      = _cfg.get("folders", {})
FAILED_PREFIX = _folders.get("failed", "failed/")

SUPPORTED_EXT = set(
    _cfg.get("ingestion", {}).get("supported_extensions",
    [".pdf", ".png", ".jpg", ".jpeg", ".tiff"])
)

AGENT = "extraction_agent"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(AGENT)

# ---------------------------------------------------------------------------
# Structured output types
# ---------------------------------------------------------------------------

@dataclass
class LineItem:
    line_number:  int
    description:  str
    quantity:     float
    unit_price:   float
    tax_amount:   float
    total_price:  float


@dataclass
class InvoiceExtraction:
    invoice_number: str
    vendor_name:    str
    vendor_address: str
    po_reference:   Optional[str]
    invoice_date:   Optional[str]   # ISO-8601 date string
    due_date:       Optional[str]
    currency:       str
    subtotal:       float
    tax_amount:     float
    tax_rate:       float
    total_amount:   float
    payment_terms:  Optional[str]
    line_items:     list = field(default_factory=list)
    confidence:     float = 0.0
    model_used:     str = ""
    input_tokens:   int = 0
    output_tokens:  int = 0


# ---------------------------------------------------------------------------
# Claude vision extraction
# ---------------------------------------------------------------------------

_EXTRACTION_PROMPT = """
You are an AP automation assistant. Extract all invoice data from this document and
return ONLY valid JSON with exactly these fields (use null for any field not found):

{
  "invoice_number": "string",
  "vendor_name": "string",
  "vendor_address": "string",
  "po_reference": "string or null",
  "invoice_date": "YYYY-MM-DD or null",
  "due_date": "YYYY-MM-DD or null",
  "currency": "3-letter ISO code, e.g. USD",
  "subtotal": number,
  "tax_amount": number,
  "tax_rate": number,
  "total_amount": number,
  "payment_terms": "string or null",
  "line_items": [
    {
      "line_number": integer,
      "description": "string",
      "quantity": number,
      "unit_price": number,
      "tax_amount": number,
      "total_price": number
    }
  ]
}

Return only the JSON object. No markdown fences, no explanation.
""".strip()


def _media_type(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".pdf":  "application/pdf",
        ".png":  "image/png",
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".tiff": "image/tiff",
        ".gif":  "image/gif",
        ".webp": "image/webp",
    }.get(ext, "application/octet-stream")


def _build_claude_content(file_path: Path) -> list:
    with open(file_path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("utf-8")
    media = _media_type(file_path)

    if media == "application/pdf":
        doc_block = {
            "type": "document",
            "source": {"type": "base64", "media_type": media, "data": data},
        }
    else:
        doc_block = {
            "type": "image",
            "source": {"type": "base64", "media_type": media, "data": data},
        }

    return [doc_block, {"type": "text", "text": _EXTRACTION_PROMPT}]


def _extract_claude(file_path: Path) -> InvoiceExtraction:
    try:
        import anthropic
    except ImportError:
        raise RuntimeError(
            "anthropic package not installed. Run: pip install anthropic"
        )

    if not CLAUDE_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY is not set in .env")

    client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4096,
        messages=[
            {"role": "user", "content": _build_claude_content(file_path)}
        ],
    )

    raw_json = response.content[0].text.strip()
    if raw_json.startswith("```"):
        raw_json = raw_json.split("```")[1]
        if raw_json.startswith("json"):
            raw_json = raw_json[4:]
    raw_json = raw_json.strip()
    data = json.loads(raw_json)

    line_items = [
        LineItem(
            line_number=int(li.get("line_number", i + 1)),
            description=li.get("description", ""),
            quantity=float(li.get("quantity") or 0),
            unit_price=float(li.get("unit_price") or 0),
            tax_amount=float(li.get("tax_amount") or 0),
            total_price=float(li.get("total_price") or 0),
        )
        for i, li in enumerate(data.get("line_items", []))
    ]

    return InvoiceExtraction(
        invoice_number=data.get("invoice_number") or "",
        vendor_name=data.get("vendor_name") or "",
        vendor_address=data.get("vendor_address") or "",
        po_reference=data.get("po_reference"),
        invoice_date=data.get("invoice_date"),
        due_date=data.get("due_date"),
        currency=data.get("currency") or "USD",
        subtotal=float(data.get("subtotal") or 0),
        tax_amount=float(data.get("tax_amount") or 0),
        tax_rate=float(data.get("tax_rate") or 0),
        total_amount=float(data.get("total_amount") or 0),
        payment_terms=data.get("payment_terms"),
        line_items=line_items,
        confidence=0.0,  # Claude does not expose a numeric confidence score
        model_used="claude",
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )


# ---------------------------------------------------------------------------
# Azure Document Intelligence extraction
# ---------------------------------------------------------------------------

def _extract_azure(file_path: Path) -> InvoiceExtraction:
    try:
        from azure.ai.documentintelligence import DocumentIntelligenceClient
        from azure.ai.documentintelligence.models import AnalyzeDocumentRequest
        from azure.core.credentials import AzureKeyCredential
    except ImportError:
        raise RuntimeError(
            "azure-ai-documentintelligence package not installed. "
            "Run: pip install azure-ai-documentintelligence"
        )

    if not AZURE_ENDPOINT or not AZURE_KEY:
        raise RuntimeError(
            "AZURE_DOC_INTELLIGENCE_ENDPOINT and AZURE_DOC_INTELLIGENCE_KEY "
            "must be set in .env when azure_enabled is true"
        )

    az_client = DocumentIntelligenceClient(
        endpoint=AZURE_ENDPOINT,
        credential=AzureKeyCredential(AZURE_KEY),
    )

    with open(file_path, "rb") as f:
        poller = az_client.begin_analyze_document("prebuilt-invoice", f)
    result = poller.result()

    doc = result.documents[0] if result.documents else None
    fields = doc.fields if doc else {}

    def get_field_value(f):
        """Universal typed accessor — tries each SDK property in priority order."""
        if f is None:
            return None
        if hasattr(f, "value_string") and f.value_string:
            return f.value_string
        if hasattr(f, "value_date") and f.value_date is not None:
            return str(f.value_date)
        if hasattr(f, "value_number") and f.value_number is not None:
            return f.value_number
        if hasattr(f, "value_currency") and f.value_currency:
            return f.value_currency.amount
        return f.content

    def fstr(name):
        val = get_field_value(fields.get(name))
        return str(val) if val is not None else None

    def fdate(name):
        f = fields.get(name)
        if not f:
            return None
        if hasattr(f, "value_date") and f.value_date is not None:
            return f.value_date.strftime("%Y-%m-%d")
        val = get_field_value(f)
        return str(val) if val else None

    def fcurrency_amount(name):
        f = fields.get(name)
        if f and hasattr(f, "value_currency") and f.value_currency:
            return float(f.value_currency.amount or 0)
        return 0.0

    def fcurrency_code(name):
        f = fields.get(name)
        if f and hasattr(f, "value_currency") and f.value_currency:
            return f.value_currency.currency_code or "USD"
        return "USD"

    def faddr(name):
        f = fields.get(name)
        if not f:
            return ""
        if hasattr(f, "value_address") and f.value_address:
            addr = f.value_address
            parts = [p for p in (
                addr.street_address, addr.city, addr.state,
                addr.postal_code, addr.country_region,
            ) if p]
            return ", ".join(parts)
        return f.content or ""

    line_items = []
    items_field = fields.get("Items")
    if items_field and hasattr(items_field, "value_array") and items_field.value_array:
        for i, item in enumerate(items_field.value_array):
            item_fields = (
                getattr(item, "value_object", None)
                or getattr(item, "value_map", None)
                or {}
            )

            def istr(n, _f=item_fields):
                val = get_field_value(_f.get(n))
                return str(val) if val is not None else None

            def inum(n, _f=item_fields):
                val = get_field_value(_f.get(n))
                return float(val or 0)

            line_items.append(LineItem(
                line_number=i + 1,
                description=istr("Description") or "",
                quantity=float(get_field_value(item_fields.get("Quantity")) or 1),
                unit_price=inum("UnitPrice"),
                tax_amount=inum("Tax"),
                total_price=inum("Amount"),
            ))

    conf = doc.confidence if doc else 0.0

    return InvoiceExtraction(
        invoice_number=fstr("InvoiceId") or "",
        vendor_name=fstr("VendorName") or "",
        vendor_address=faddr("VendorAddress"),
        po_reference=fstr("PurchaseOrder"),
        invoice_date=fdate("InvoiceDate") or "",
        due_date=fdate("DueDate") or "",
        currency=fcurrency_code("InvoiceTotal"),
        subtotal=fcurrency_amount("SubTotal"),
        tax_amount=fcurrency_amount("TotalTax"),
        tax_rate=0.0,
        total_amount=fcurrency_amount("InvoiceTotal"),
        payment_terms=fstr("PaymentTerm"),
        line_items=line_items,
        confidence=float(conf or 0.0),
        model_used="azure",
    )


# ---------------------------------------------------------------------------
# Model dispatcher
# ---------------------------------------------------------------------------

def extract(file_path: Path) -> InvoiceExtraction:
    """Run extraction using the configured primary model, with Claude as fallback."""
    if AZURE_ENABLED:
        log.info(f"Extracting with Azure Document Intelligence: {file_path.name}")
        try:
            return _extract_azure(file_path)
        except Exception as exc:
            log.warning(f"Azure extraction failed ({exc}); falling back to Claude")

    log.info(f"Extracting with Claude ({CLAUDE_MODEL}): {file_path.name}")
    return _extract_claude(file_path)


# ---------------------------------------------------------------------------
# Database writes
# ---------------------------------------------------------------------------

def _lookup_vendor_id(cur, vendor_name: str, tenant_id: Optional[int]) -> Optional[int]:
    cur.execute(
        "SELECT id FROM vendors WHERE lower(name) = lower(%s) AND tenant_id = %s LIMIT 1",
        (vendor_name, tenant_id),
    )
    row = cur.fetchone()
    return row[0] if row else None


def _lookup_po_id(cur, po_reference: Optional[str], tenant_id: Optional[int]) -> Optional[int]:
    if not po_reference:
        return None
    cur.execute(
        "SELECT id FROM purchase_orders WHERE po_number = %s AND tenant_id = %s LIMIT 1",
        (po_reference, tenant_id),
    )
    row = cur.fetchone()
    return row[0] if row else None


def _write_to_db(conn, result: InvoiceExtraction, file_path: Path,
                 tenant_id: Optional[int] = None) -> int:
    """Insert invoice, line items, and initial invoice_status. Returns invoice id."""
    with conn.cursor() as cur:

        # Check for duplicate invoice_number within the same tenant
        cur.execute(
            "SELECT id FROM invoices WHERE invoice_number = %s AND tenant_id = %s",
            (result.invoice_number, tenant_id),
        )
        existing = cur.fetchone()
        if existing:
            raise ValueError(
                f"invoice_number '{result.invoice_number}' already exists "
                f"for this tenant (invoices.id={existing[0]})"
            )

        vendor_id = _lookup_vendor_id(cur, result.vendor_name, tenant_id)
        po_id     = _lookup_po_id(cur, result.po_reference, tenant_id)

        cur.execute(
            """
            INSERT INTO invoices
                (invoice_number, vendor_id, po_id, file_path, extracted_data,
                 extraction_model, total_amount, currency,
                 invoice_date, due_date, tenant_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (
                result.invoice_number,
                vendor_id,
                po_id,
                str(file_path),
                Json(asdict(result)),
                result.model_used,
                result.total_amount,
                result.currency,
                result.invoice_date or None,
                result.due_date or None,
                tenant_id,
            ),
        )
        invoice_id = cur.fetchone()[0]

        for li in result.line_items:
            cur.execute(
                """
                INSERT INTO invoice_line_items
                    (invoice_id, line_number, description, quantity,
                     unit_price, total_price)
                VALUES (%s,%s,%s,%s,%s,%s)
                """,
                (
                    invoice_id, li.line_number, li.description,
                    li.quantity, li.unit_price, li.total_price,
                ),
            )

        # Initial status: 'extracted' — ready for validation agent.
        # Confidence score is stored in validation_result JSONB because
        # invoice_status has no dedicated numeric column for it.
        cur.execute(
            """
            INSERT INTO invoice_status
                (invoice_id, status, validation_result)
            VALUES (%s, 'extracted', %s)
            ON CONFLICT (invoice_id) DO UPDATE
                SET status            = 'extracted',
                    validation_result = EXCLUDED.validation_result,
                    created_at        = NOW()
            """,
            (
                invoice_id,
                Json({"confidence_score": result.confidence or None,
                      "model_used": result.model_used}),
            ),
        )

    return invoice_id


def _update_queue_promoted(conn, queue_id: int, invoice_id: int,
                            extraction_model: str, extracted_data: dict):
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingestion_queue
            SET status = 'promoted',
                promoted_invoice_id = %s,
                extraction_model = %s,
                extracted_data = %s,
                processed_at = NOW()
            WHERE id = %s
            """,
            (invoice_id, extraction_model, Json(extracted_data), queue_id),
        )
    conn.commit()


def _update_queue_failed(conn, queue_id: int, reason: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ingestion_queue
            SET status = 'failed_extraction',
                rejection_reason = %s,
                processed_at = NOW()
            WHERE id = %s
            """,
            (reason, queue_id),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run_extraction(
    file_path: Path,
    queue_id: Optional[int] = None,
    conn=None,
    tenant_id: Optional[int] = None,
):
    """
    Extract invoice data from file_path and persist to the database.
    Called by the watcher after a file has been moved to processing/.

    conn:  If provided, the caller owns the transaction — this function will
           not commit or close it. Pass a test db_conn here for full isolation.
           If None, a new connection is created, committed, and closed internally.
    """
    file_path      = Path(file_path)
    owned_conn     = conn is None   # True when we created the connection ourselves
    active_conn    = None
    correlation_id = new_correlation_id()

    try:
        active_conn = get_conn() if owned_conn else conn
        do_commit   = owned_conn   # only commit/update-queue when we own the conn

        log.info(f"Starting extraction: {file_path.name} (correlation_id={correlation_id})")

        result = extract(file_path)
        log.info(
            f"Extracted invoice_number='{result.invoice_number}' "
            f"via {result.model_used} (confidence={result.confidence:.2f})"
        )

        if result.model_used == "claude" and (result.input_tokens or result.output_tokens):
            write_token_usage(
                active_conn,
                correlation_id=correlation_id,
                agent=AGENT,
                model=CLAUDE_MODEL,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                tenant_id=tenant_id,
                commit=do_commit,
            )

        invoice_id = _write_to_db(active_conn, result, file_path, tenant_id=tenant_id)
        if do_commit:
            active_conn.commit()
        log.info(f"Persisted as invoices.id={invoice_id}")

        if queue_id is not None and do_commit:
            _update_queue_promoted(active_conn, queue_id, invoice_id,
                                   result.model_used, asdict(result))

        # Chain: validation → coding — both best-effort, never block the pipeline
        if do_commit:
            try:
                from agents.validation_agent import validate_invoice
                validate_invoice(invoice_id)
                log.info(f"Validation complete for invoice {invoice_id}")
            except Exception as val_exc:
                log.warning(f"Validation failed for invoice {invoice_id} (non-blocking): {val_exc}")

            try:
                from agents.coding_agent import apply_coding_to_invoice
                apply_coding_to_invoice(invoice_id)
                log.info(f"GL coding complete for invoice {invoice_id}")
            except Exception as coding_exc:
                log.warning(f"Coding failed for invoice {invoice_id} (non-blocking): {coding_exc}")

        write_audit(
            active_conn,
            agent=AGENT,
            action="extraction_complete",
            entity_type="invoice",
            entity_id=invoice_id,
            payload={
                "model_used":     result.model_used,
                "invoice_number": result.invoice_number,
                "confidence":     result.confidence,
                "queue_id":       queue_id,
                "file":           file_path.name,
            },
            tenant_id=tenant_id,
            commit=do_commit,
        )

        return invoice_id

    except Exception as exc:
        log.error(f"Extraction failed for {file_path.name}: {exc}", exc_info=True)

        # Only move the file when running outside of test context (owned_conn).
        # Tests pass their own conn and manage temp copies of fixtures themselves.
        if owned_conn and file_path.exists():
            try:
                from ingestion.s3_utils import upload_to_s3
                s3_key = FAILED_PREFIX + file_path.name
                upload_to_s3(file_path, s3_key)
                log.info(f"Uploaded to S3 failed/: {file_path.name}")
            except Exception as s3_exc:
                log.warning(f"Could not upload to S3 failed/: {s3_exc}")
            finally:
                if file_path.exists():
                    file_path.unlink()

        if active_conn:
            if owned_conn and queue_id is not None:
                _update_queue_failed(active_conn, queue_id, str(exc))
            write_audit(
                active_conn,
                agent=AGENT,
                action="extraction_failed",
                entity_type="ingestion_queue",
                entity_id=queue_id,
                payload={"file": file_path.name},
                status="error",
                error_message=str(exc),
                tenant_id=tenant_id,
                commit=do_commit,
            )
            write_exception(
                active_conn,
                correlation_id=correlation_id,
                agent_module="agents.extraction_agent",
                error=exc,
                tenant_id=tenant_id,
                commit=do_commit,
            )

        raise

    finally:
        if owned_conn and active_conn:
            active_conn.close()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python agents/extraction_agent.py <file_path>")
        sys.exit(1)
    run_extraction(Path(sys.argv[1]))
