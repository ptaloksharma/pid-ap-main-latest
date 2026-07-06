# tests/test_ingest_upload.py
import io
import os
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from api.main import app, get_current_user, get_db

FAKE_USER = {"id": 1, "email": "clerk@test.com", "role": "clerk", "full_name": "Test Clerk", "tenant_id": 1}


def _mock_db():
    mock_cur = MagicMock()
    mock_cur.__enter__ = lambda s: mock_cur
    mock_cur.__exit__ = MagicMock(return_value=False)
    mock_cur.fetchone.return_value = (42,)

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    yield mock_conn


@pytest.fixture
def api_client():
    app.dependency_overrides[get_current_user] = lambda: FAKE_USER
    app.dependency_overrides[get_db] = _mock_db
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()


def test_upload_returns_queued_response(api_client):
    with patch("api.main.upload_to_s3"), \
         patch("api.main.send_sqs_message"), \
         patch("api.main.write_audit"), \
         patch.dict(os.environ, {"AWS_SQS_QUEUE_URL": "https://sqs.test/queue"}), \
         patch("pathlib.Path.write_bytes"):
        resp = api_client.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "queued"
    assert "queue_id" in body
    assert body["s3_key"].startswith("inbox/")


def test_upload_rejects_unsupported_file_type(api_client):
    resp = api_client.post(
        "/api/ingest/upload",
        files={"file": ("report.docx", io.BytesIO(b"PK"), "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert "Unsupported" in resp.json()["detail"]


def test_upload_requires_auth():
    # Override get_db so the DB connection doesn't fail before auth raises 401
    app.dependency_overrides[get_db] = _mock_db
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            resp = c.post(
                "/api/ingest/upload",
                files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
            )
        assert resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_upload_returns_500_when_sqs_not_configured(api_client):
    env_without_sqs = {k: v for k, v in os.environ.items() if k != "AWS_SQS_QUEUE_URL"}
    with patch("api.main.upload_to_s3"), \
         patch("api.main.write_audit"), \
         patch("pathlib.Path.write_bytes"), \
         patch.dict(os.environ, env_without_sqs, clear=True):
        resp = api_client.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )
    assert resp.status_code == 500
    assert "AWS_SQS_QUEUE_URL" in resp.json()["detail"]


def test_upload_returns_500_on_s3_error(api_client):
    with patch("api.main.upload_to_s3", side_effect=RuntimeError("S3 unreachable")), \
         patch.dict(os.environ, {"AWS_SQS_QUEUE_URL": "https://sqs.test/queue"}), \
         patch("pathlib.Path.write_bytes"):
        resp = api_client.post(
            "/api/ingest/upload",
            files={"file": ("invoice.pdf", io.BytesIO(b"%PDF"), "application/pdf")},
        )
    assert resp.status_code == 500
    assert "S3 upload failed" in resp.json()["detail"]
