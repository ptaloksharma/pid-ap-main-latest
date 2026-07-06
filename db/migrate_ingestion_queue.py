"""
db/migrate_ingestion_queue.py
One-time migration: restores the unique constraint on invoices.invoice_number
and creates the ingestion_queue staging table.
"""
import os, sys, psycopg2
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def main():
    conn = psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "ap_studio"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
    )
    cur = conn.cursor()

    cur.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'invoices_invoice_number_key'
            ) THEN
                ALTER TABLE invoices
                ADD CONSTRAINT invoices_invoice_number_key UNIQUE (invoice_number);
            END IF;
        END$$
    """)
    print("unique constraint on invoices.invoice_number: restored")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS ingestion_queue (
            id                  BIGSERIAL PRIMARY KEY,
            file_name           VARCHAR(500),
            file_path           TEXT,
            received_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            extracted_data      JSONB,
            extraction_model    VARCHAR(50),
            status              VARCHAR(50) NOT NULL DEFAULT 'pending'
                                    CHECK (status IN (
                                        'pending', 'extracting', 'extracted',
                                        'promoted',
                                        'rejected_duplicate',
                                        'rejected_no_po',
                                        'rejected_validation',
                                        'failed_extraction'
                                    )),
            promoted_invoice_id INTEGER REFERENCES invoices(id),
            rejection_reason    TEXT,
            processed_at        TIMESTAMPTZ
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_ingestion_queue_status   ON ingestion_queue(status)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_ingestion_queue_received ON ingestion_queue(received_at DESC)")
    print("ingestion_queue table: created")

    conn.commit()
    cur.close()
    conn.close()
    print("Migration complete.")


if __name__ == "__main__":
    main()
