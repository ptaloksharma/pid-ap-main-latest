import os, psycopg2
from dotenv import load_dotenv
from pathlib import Path
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
conn = psycopg2.connect(
    host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "5432")),
    dbname=os.getenv("DB_NAME", "ap_studio"), user=os.getenv("DB_USER", "postgres"),
    password=os.getenv("DB_PASSWORD", ""),
)
cur = conn.cursor()
cur.execute("DELETE FROM invoices WHERE invoice_number LIKE 'TEST-%'")
print("Deleted stale test invoices:", cur.rowcount)
conn.commit()
cur.close(); conn.close()
