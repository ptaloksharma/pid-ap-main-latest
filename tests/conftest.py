"""
tests/conftest.py
Shared pytest fixtures: DB connection with per-test rollback, and image fixture.
"""

import json
import pytest
import psycopg2
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_DIR.mkdir(exist_ok=True)

SAMPLE_INVOICE_JSON = FIXTURE_DIR / "sample_invoice.json"
SAMPLE_INVOICE_IMG  = FIXTURE_DIR / "sample_invoice.jpg"


@pytest.fixture(scope="session", autouse=True)
def create_image_fixture():
    """Create a minimal JPEG invoice fixture once per test session."""
    if not SAMPLE_INVOICE_IMG.exists():
        img = Image.new("RGB", (800, 1000), color="white")
        img.save(str(SAMPLE_INVOICE_IMG), format="JPEG")


@pytest.fixture
def sample_extraction_data():
    """
    Return the sample invoice dict with a unique invoice_number for this test.
    A UUID suffix is appended so no two test runs ever collide — in the DB or
    across concurrent sessions — without disabling any constraints.
    """
    import uuid
    data = json.loads(SAMPLE_INVOICE_JSON.read_text(encoding="utf-8"))
    data = dict(data)
    data["invoice_number"] = f"TEST-{uuid.uuid4().hex[:10].upper()}"
    return data


@pytest.fixture
def db_conn():
    """
    Yields a psycopg2 connection with autocommit OFF.
    Everything written inside a test is rolled back on teardown —
    the schema and constraints are never bypassed, only the data is
    discarded so tests remain isolated.
    """
    import os
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")

    conn = psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", 5432)),
        dbname=os.getenv("DB_NAME", "ap_studio"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
    )
    conn.autocommit = False

    yield conn

    conn.rollback()
    conn.close()
