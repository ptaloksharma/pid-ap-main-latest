"""
db/migrate_coding.py
Adds GL/CC/PC coding columns to invoice_line_items.
Safe to re-run — all operations use IF NOT EXISTS.
Usage: python db/migrate_coding.py
"""

import os, psycopg2
from dotenv import load_dotenv
from pathlib import Path

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

COLUMNS = [
    ("gl_code",          "VARCHAR(20)"),
    ("cc_code",          "VARCHAR(20)"),
    ("pc_code",          "VARCHAR(20)"),
    ("gl_cc_confidence", "INTEGER"),
    ("gl_cc_reasoning",  "TEXT"),
    ("gl_cc_tier",       "VARCHAR(20)"),
]


def main():
    conn = psycopg2.connect(os.getenv("DATABASE_URL") or
        "host={} port={} dbname={} user={} password={}".format(
            os.getenv("DB_HOST", "localhost"), os.getenv("DB_PORT", 5432),
            os.getenv("DB_NAME", "ap_studio"), os.getenv("DB_USER", "postgres"),
            os.getenv("DB_PASSWORD", ""),
        )
    )
    cur = conn.cursor()

    for col_name, col_type in COLUMNS:
        cur.execute(f"""
            ALTER TABLE invoice_line_items
            ADD COLUMN IF NOT EXISTS {col_name} {col_type}
        """)
        print(f"invoice_line_items.{col_name}: added ({col_type})")

    conn.commit()
    cur.close()
    conn.close()
    print("Migration complete.")


if __name__ == "__main__":
    main()
