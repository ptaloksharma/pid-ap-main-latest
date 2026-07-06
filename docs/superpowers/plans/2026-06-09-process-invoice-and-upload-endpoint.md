# Process Invoice Refactor + Upload Endpoint Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extract `InvoiceHandler._handle()` into a public `process_invoice()` function and expose it via a new `POST /api/ingest/upload` endpoint.

**Architecture:** `process_invoice(file_path)` becomes the canonical entry point for the ingestion pipeline — used by both the watchdog watcher (unchanged behaviour) and the new upload endpoint. The endpoint saves the upload to `/tmp/raw/`, calls `process_invoice`, and returns `{queue_id, invoice_id}`. Auth is required (any authenticated user).

**Tech Stack:** FastAPI `UploadFile`, `python-multipart`, existing `ingestion.watcher` helpers, pytest with `unittest.mock`.

---

## File Map

| Action | Path | What changes |
|---|---|---|
| Modify | `ingestion/watcher.py` | Add `process_invoice()`, strip `_handle`, update `InvoiceHandler` |
| Modify | `api/main.py` | Add `UploadFile`/`File` imports, import `process_invoice`+`SUPPORTED_EXT`, add endpoint before catch-all |
| Create | `tests/test_process_invoice.py` | Unit tests for `process_invoice` |
| Create | `tests/test_ingest_upload.py` | API tests for `POST /api/ingest/upload` |

---

## Task 1: Write failing tests for `process_invoice`

**Files:**
- Create: `tests/test_process_invoice.py`

- [ ] **Step 1: Create the test file**

```python
# tests/test_process_invoice.py
from pathlib import Path
from unittest.mock import MagicMock, patch


def test_process_invoice_returns_queue_and_invoice_ids(tmp_path):
    fake_file = tmp_path / "invoice.pdf"
    fake_file.write_bytes(b"%PDF")

    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=42), \
         patch("ingestion.watcher.shutil.move"), \
         patch("ingestion.watcher.PROCESSING_DIR", tmp_path), \
         patch("agents.extraction_agent.run_extraction", return_value=99):
        from ingestion.watcher import process_invoice
        result = process_invoice(fake_file)

    assert result == {"queue_id": 42, "invoice_id": 99}


def test_process_invoice_moves_to_failed_on_error(tmp_path):
    fake_file = tmp_path / "bad.pdf"
    fake_file.write_bytes(b"%PDF")

    failed_dir = tmp_path / "failed"
    failed_dir.mkdir()

    with patch("ingestion.watcher.get_conn", return_value=MagicMock()), \
         patch("ingestion.watcher.write_audit"), \
         patch("ingestion.watcher._enqueue", return_value=7), \
         patch("ingestion.watcher.shutil.move", side_effect=[None, None]), \
         patch("ingestion.watcher.PROCESSING_DIR", tmp_path), \
         patch("ingestion.watcher.FAILED_DIR", failed_dir), \
         patch("ingestion.watcher._mark_queue_failed") as mock_fail, \
         patch("agents.extraction_agent.run_extraction", side_effect=RuntimeError("boom")):
        import pytest
        from ingestion.watcher import process_invoice
        with pytest.raises(RuntimeError, match="boom"):
            process_invoice(fake_file)

    mock_fail.assert_called_once_with(MagicMock(), 7, "boom")
```

- [ ] **Step 2: Run tests to confirm they fail**

```
pytest tests/test_process_invoice.py -v
```

Expected: `ImportError` or `AttributeError` — `process_invoice` does not exist yet.

---

## Task 2: Refactor `watcher.py` — add `process_invoice`, update `InvoiceHandler`

**Files:**
- Modify: `ingestion/watcher.py`

- [ ] **Step 3: Replace `_handle` with module-level `process_invoice`**

Replace the entire `InvoiceHandler` class (lines 107–176) with the following:

```python
def process_invoice(file_path: Path) -> dict:
    """
    Run the full ingestion pipeline for a single file:
    audit → enqueue → move to processing/ → extract.

    Returns {"queue_id": int, "invoice_id": int} on success.
    Re-raises on failure after writing to audit_log and moving the file to failed/.
    """
    queue_id: int | None = None
    processing_path: Path | None = None
    conn = None

    try:
        conn = get_conn()
        log.info(f"Detected: {file_path.name}")

        write_audit(
            conn,
            agent=AGENT,
            action="invoice_received",
            entity_type="ingestion_queue",
            payload={"filename": file_path.name},
        )

        queue_id = _enqueue(conn, file_path.name, str(file_path))
        log.info(f"Queued as ingestion_queue.id={queue_id}: {file_path.name}")

        processing_path = PROCESSING_DIR / file_path.name
        shutil.move(str(file_path), str(processing_path))
        log.info(f"Moved to processing/: {file_path.name}")

        from agents.extraction_agent import run_extraction
        invoice_id = run_extraction(processing_path, queue_id=queue_id)

        return {"queue_id": queue_id, "invoice_id": invoice_id}

    except Exception as exc:
        log.error(f"Ingestion error for {file_path.name}: {exc}", exc_info=True)

        movable = processing_path if (processing_path and processing_path.exists()) \
                  else file_path
        if movable.exists():
            dest = FAILED_DIR / file_path.name
            shutil.move(str(movable), str(dest))
            log.info(f"Moved to failed/: {file_path.name}")

        if conn:
            if queue_id:
                _mark_queue_failed(conn, queue_id, str(exc))
            write_audit(
                conn,
                agent=AGENT,
                action="ingestion_error",
                entity_type="ingestion_queue",
                entity_id=queue_id,
                payload={"filename": file_path.name},
                status="error",
                error_message=str(exc),
            )
        raise

    finally:
        if conn:
            conn.close()


class InvoiceHandler(FileSystemEventHandler):

    def on_created(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if path.suffix.lower() not in SUPPORTED_EXT:
            log.debug(f"Ignored (unsupported type): {path.name}")
            return
        try:
            process_invoice(path)
        except Exception as exc:
            log.error(f"Watcher: unhandled error for {path.name}: {exc}", exc_info=True)
```

- [ ] **Step 4: Run tests to confirm they pass**

```
pytest tests/test_process_invoice.py -v
```

Expected: both tests PASS.

- [ ] **Step 5: Confirm existing watcher behaviour is unchanged**

```
pytest tests/ -v -k "not upload"
```

Expected: all existing tests still PASS.

- [ ] **Step 6: Commit**

```
git add ingestion/watcher.py tests/test_process_invoice.py
git commit -m "refactor: extract process_invoice() from InvoiceHandler._handle"
```

---

## Task 3: Write failing tests for `POST /api/ingest/upload`

**Files:**
- Create: `tests/test_ingest_upload.py`

- [ ] **Step 7: Create the test file**

```python
# tests/test_ingest_upload.py
import io
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from api.main import app, get_current_user

FAKE_USER = {"id": 1, "email": "clerk@test.com", "role": "clerk", "full_name": "Test Clerk"}


@pytest.fixture
def api_client():
    app.dependency_overrides[get_current_user] = lambda: FAKE_USER
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


def test_upload_returns_queue_and_invoice_ids(api_client, tmp_path):
    with patch("api.main.process_invoice", return_value={"queue_id": 1, "invoice_id": 2}) as mock_pi, \
         patch("api.main.Path") as mock_path_cls:
        # Let Path("/tmp/raw") resolve to a tmp_path subdir so mkdir succeeds
        tmp_raw = tmp_path / "raw"
        tmp_raw.mkdir()
        mock_path_cls.return_value = tmp_raw
        # Patch the dest path to a real writable location
        with patch("api.main.Path", wraps=lambda *a, **kw: tmp_raw / "invoice.pdf" if "/tmp" in str(a) else __import__("pathlib").Path(*a, **kw)):
            pass  # inner patch overrides are complex — use simpler approach below

    # Simpler: patch process_invoice only, let real Path work (tmp_raw exists on the OS)
    with patch("api.main.process_invoice", return_value={"queue_id": 3, "invoice_id": 7}) as mock_pi, \
         patch("pathlib.Path.mkdir"), \
         patch("pathlib.Path.write_bytes"):
        resp = api_client.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )

    assert resp.status_code == 200
    assert resp.json() == {"queue_id": 3, "invoice_id": 7}
    mock_pi.assert_called_once()


def test_upload_rejects_unsupported_file_type(api_client):
    resp = api_client.post(
        "/api/ingest/upload",
        files={"file": ("report.docx", io.BytesIO(b"PK"), "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert "Unsupported" in resp.json()["detail"]


def test_upload_requires_auth():
    with TestClient(app, raise_server_exceptions=True) as c:
        resp = c.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )
    assert resp.status_code == 401


def test_upload_returns_500_on_pipeline_error(api_client):
    with patch("api.main.process_invoice", side_effect=RuntimeError("extraction failed")), \
         patch("pathlib.Path.mkdir"), \
         patch("pathlib.Path.write_bytes"):
        resp = api_client.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )
    assert resp.status_code == 500
    assert "extraction failed" in resp.json()["detail"]
```

- [ ] **Step 8: Run tests to confirm they fail**

```
pytest tests/test_ingest_upload.py -v
```

Expected: `404 Not Found` for all upload tests — the endpoint does not exist yet.

---

## Task 4: Add `POST /api/ingest/upload` to `api/main.py`

**Files:**
- Modify: `api/main.py`

- [ ] **Step 9: Add `UploadFile` and `File` to the fastapi import line**

Find:
```python
from fastapi import Depends, FastAPI, HTTPException, Query
```

Replace with:
```python
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
```

- [ ] **Step 10: Add the ingestion imports after the existing local imports (after the `from api.connectors.outbound` line)**

Find:
```python
from db.connection import get_conn, write_audit
from api.connectors.outbound import send_notification
```

Replace with:
```python
from db.connection import get_conn, write_audit
from api.connectors.outbound import send_notification
from ingestion.watcher import process_invoice, SUPPORTED_EXT
```

- [ ] **Step 11: Add the endpoint — insert it immediately before the SPA catch-all comment block**

Find:
```python
# ---------------------------------------------------------------------------
# SPA catch-all — must be registered last so API routes take precedence
# ---------------------------------------------------------------------------
```

Insert before it:
```python
# ---------------------------------------------------------------------------
# Ingestion upload
# ---------------------------------------------------------------------------

@app.post("/api/ingest/upload")
async def ingest_upload(
    file: UploadFile = File(...),
    _user: dict = Depends(get_current_user),
):
    ext = Path(file.filename).suffix.lower()
    if ext not in SUPPORTED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Accepted: {', '.join(sorted(SUPPORTED_EXT))}",
        )

    import uuid
    tmp_dir = Path("/tmp/raw")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    dest = tmp_dir / f"{uuid.uuid4().hex}_{file.filename}"
    dest.write_bytes(await file.read())

    try:
        return process_invoice(dest)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

```

- [ ] **Step 12: Run the upload tests**

```
pytest tests/test_ingest_upload.py -v
```

Expected: all 4 tests PASS.

- [ ] **Step 13: Run the full test suite to check for regressions**

```
pytest tests/ -v
```

Expected: all tests PASS.

- [ ] **Step 14: Commit**

```
git add api/main.py tests/test_ingest_upload.py
git commit -m "feat: add POST /api/ingest/upload endpoint"
```

---

## Self-Review

**Spec coverage:**
- ✅ `_handle` body extracted to module-level `process_invoice(file_path: Path)` (Task 2)
- ✅ `InvoiceHandler` calls `process_invoice` internally (Task 2, `on_created`)
- ✅ Watcher behaviour unchanged — `on_created` still filters by extension, starts Observer in `main()` (Task 2)
- ✅ `POST /api/ingest/upload` accepts a file upload (Task 4)
- ✅ Saves to `/tmp/raw/` with UUID prefix to avoid collisions (Task 4)
- ✅ Calls `process_invoice()` (Task 4)
- ✅ Returns `{"queue_id": int, "invoice_id": int}` (Task 2 return value, Task 4 passes it through)
- ✅ Auth required (Task 4 — `Depends(get_current_user)`)
- ✅ Tests for `process_invoice` (Task 1 + Task 2)
- ✅ Tests for the endpoint: happy path, unsupported type, no auth, pipeline error (Task 3 + Task 4)

**Placeholder scan:** No TBDs. All code blocks are complete.

**Type consistency:** `process_invoice` returns `dict` with keys `queue_id`/`invoice_id` — same keys used in the endpoint return and in test assertions.
