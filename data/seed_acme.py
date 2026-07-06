"""
data/seed_acme.py
Builds the ACME Inc AP dataset from scratch.

  Part A  — 7 real vendors + 6 real POs + goods receipts
  Part B  — 10 additional European/international vendors + 20 POs + GRs
  Part C  — 50 generated invoices across all validation scenarios,
             each processed through validate_invoice() + apply_coding_to_invoice()
  Part D  — data/gl_mappings.json already updated separately

Usage  : python data/seed_acme.py
Safety : ON CONFLICT DO NOTHING on every insert — safe to run twice.
         Validation + coding are skipped for invoices that already have a status row.
"""

import json, os, sys, logging
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import psycopg2
from psycopg2.extras import Json
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))

# Suppress INFO chatter from agents during bulk run
logging.basicConfig(level=logging.WARNING)

DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = int(os.getenv("DB_PORT", 5432))
DB_NAME     = os.getenv("DB_NAME", "ap_studio")
DB_USER     = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")


def get_conn():
    url = os.getenv("DATABASE_URL")
    if url:
        return psycopg2.connect(url)
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD,
    )


def r2(v):
    return float(Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# STEP 0 — migrate schema (add is_trusted and notes to vendors)
# ---------------------------------------------------------------------------

def migrate_schema(conn):
    with conn.cursor() as cur:
        cur.execute("""
            ALTER TABLE vendors
              ADD COLUMN IF NOT EXISTS is_trusted BOOLEAN NOT NULL DEFAULT TRUE,
              ADD COLUMN IF NOT EXISTS notes      TEXT
        """)
    conn.commit()
    print("[schema]  vendors.is_trusted and vendors.notes columns ensured")


# ---------------------------------------------------------------------------
# STEP 1 — vendor master data
# ---------------------------------------------------------------------------

VENDORS_PART_A = [
    {
        "name":          "Polychemtex Inc.",
        "address":       "1 Main Street, Townsville, DH9 OTB, UK",
        "currency":      "GBP",
        "tax_id":        "GB999999973",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "accounts@polychemtex.com",
        "phone":         "+44 1234 567890",
    },
    {
        "name":          "Anconia Corp",
        "address":       "18144 Baldwin Way, Sunnyvale, S66 3XH, UK",
        "currency":      "GBP",
        "tax_id":        "GB339072747",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "ap@anconia.com",
        "phone":         "+44 1234 000001",
    },
    {
        "name":          "Profile Construction",
        "address":       "1776 Liberty Way, Sunnyvale, S66 3XH, UK",
        "currency":      "GBP",
        "tax_id":        "GB000000000",
        "payment_terms": 30,
        "is_trusted":    False,
        "notes":         "BLOCKED SUPPLIER — do not pay without senior approval",
        "email":         "billing@profileconstruction.co.uk",
        "phone":         "+44 1234 000002",
    },
    {
        "name":          "Contoso Asia",
        "address":       "123 Xia Street, Beijing 100027, China",
        "currency":      "GBP",
        "tax_id":        "CN213444466",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "finance@contoso-asia.com",
        "phone":         "+86 10 12345678",
    },
    {
        "name":          "Billgore Devices",
        "address":       "Rue du Lac 1268, Biel 2501, Switzerland",
        "currency":      "CHF",
        "tax_id":        "CHE-123.456.789",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "invoices@billgore.ch",
        "phone":         "+41 32 123 4567",
    },
    {
        "name":          "Cloud VPS",
        "address":       "35997 Better St, Kansas City 66102, US",
        "currency":      "GBP",
        "tax_id":        "EU123456789",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "billing@cloudvps.io",
        "phone":         "+1 816 555 0100",
    },
    {
        "name":          "Banoe Spezziao Inc.",
        "address":       "74 Some Street, Capital City, DH2441, UK",
        "currency":      "GBP",
        "tax_id":        "GB630280256",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "ap@banoespezziao.com",
        "phone":         "+44 1234 000007",
    },
]

VENDORS_PART_B = [
    {
        "name":          "Veldhuis Industrie B.V.",
        "address":       "Industrieweg 45, 1021 AB Amsterdam, Netherlands",
        "currency":      "EUR",
        "tax_id":        "NL856234971B01",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "finance@veldhuis-industrie.nl",
        "phone":         "+31 20 555 0101",
    },
    {
        "name":          "Rijnport Logistiek N.V.",
        "address":       "Havenstraat 12, 3011 AR Rotterdam, Netherlands",
        "currency":      "EUR",
        "tax_id":        "NL004495445B01",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "accounts@rijnport.nl",
        "phone":         "+31 10 555 0202",
    },
    {
        "name":          "Bergmann Consulting GmbH",
        "address":       "Alsterufer 27, 20354 Hamburg, Germany",
        "currency":      "EUR",
        "tax_id":        "DE264582063",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "rechnungen@bergmann-consulting.de",
        "phone":         "+49 40 555 0303",
    },
    {
        "name":          "Schreiber Bueroservice GmbH",
        "address":       "Leopoldstrasse 100, 80802 Munich, Germany",
        "currency":      "EUR",
        "tax_id":        "DE158287176",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "buchhaltung@schreiber-buero.de",
        "phone":         "+49 89 555 0404",
    },
    {
        "name":          "Cabinet Dupont et Associes",
        "address":       "14 Rue de Rivoli, 75001 Paris, France",
        "currency":      "EUR",
        "tax_id":        "FR32432532898",
        "payment_terms": 45,
        "is_trusted":    True,
        "notes":         None,
        "email":         "facturation@dupont-associes.fr",
        "phone":         "+33 1 55 00 0505",
    },
    {
        "name":          "Anvers Solutions S.A.",
        "address":       "Meir 50, 2000 Antwerp, Belgium",
        "currency":      "EUR",
        "tax_id":        "BE0202239951",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "facturatie@anvers-solutions.be",
        "phone":         "+32 3 555 0606",
    },
    {
        "name":          "Galway Technical Services Ltd.",
        "address":       "Dock Road, Galway H91 TK33, Ireland",
        "currency":      "EUR",
        "tax_id":        "IE6388047V",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "accounts@galwaytech.ie",
        "phone":         "+353 91 555 0707",
    },
    {
        "name":          "Milano Digital S.r.l.",
        "address":       "Via Montenapoleone 8, 20121 Milan, Italy",
        "currency":      "EUR",
        "tax_id":        "IT12345678901",
        "payment_terms": 45,
        "is_trusted":    True,
        "notes":         None,
        "email":         "fatture@milanodigital.it",
        "phone":         "+39 02 555 0808",
    },
    {
        "name":          "Gulf Trade Partners LLC",
        "address":       "Office 1204, Al Maktoum Tower, Dubai, UAE",
        "currency":      "USD",
        "tax_id":        "AE100123456",
        "payment_terms": 30,
        "is_trusted":    True,
        "notes":         None,
        "email":         "ap@gulftradepartners.ae",
        "phone":         "+971 4 555 0909",
    },
    {
        "name":          "Apex Sourcing Pte Ltd",
        "address":       "10 Anson Road #25-01, Singapore 079903",
        "currency":      "USD",
        "tax_id":        "201812345K",
        "payment_terms": 30,
        "is_trusted":    False,
        "notes":         "New vendor — not yet verified. Require manager approval for all payments.",
        "email":         "invoices@apexsourcing.sg",
        "phone":         "+65 6555 1010",
    },
]


def insert_vendors(conn, tenant_id):
    vendor_ids = {}
    with conn.cursor() as cur:
        for v in VENDORS_PART_A + VENDORS_PART_B:
            cur.execute("SELECT id FROM vendors WHERE name = %s AND tenant_id = %s", (v["name"], tenant_id))
            row = cur.fetchone()
            if row:
                cur.execute(
                    "UPDATE vendors SET is_trusted=%s, notes=%s WHERE id=%s",
                    (v["is_trusted"], v["notes"], row[0]),
                )
                vendor_ids[v["name"]] = row[0]
            else:
                cur.execute(
                    """INSERT INTO vendors
                           (name, tax_id, email, phone, address, payment_terms,
                            is_active, is_trusted, notes, tenant_id)
                       VALUES (%s,%s,%s,%s,%s,%s,TRUE,%s,%s,%s)
                       RETURNING id""",
                    (v["name"], v["tax_id"], v["email"], v["phone"],
                     v["address"], v["payment_terms"],
                     v["is_trusted"], v["notes"], tenant_id),
                )
                vendor_ids[v["name"]] = cur.fetchone()[0]
    conn.commit()
    print(f"[vendors]  {len(vendor_ids)} vendors inserted/updated")
    return vendor_ids


# ---------------------------------------------------------------------------
# STEP 2 — POs
# ---------------------------------------------------------------------------

def build_pos(vendor_ids):
    V = vendor_ids  # shorthand

    pos_part_a = [
        {
            "po_number":    "PO-204869",
            "vendor":       "Polychemtex Inc.",
            "currency":     "GBP",
            "status":       "open",
            "issue_date":   date(2026, 1, 15),
            "expiry_date":  date(2026, 7, 15),
            "total_amount": 1272.63,
            "lines": [
                ("M0061 Catalyst",           10,  59.99),
                ("M0062 Resin",              10,  59.99),
                ("M2001 Deionized Water",     5,   1.99),
                ("M2002 Potassium Hydroxide", 1,  17.99),
                ("M2004 EDTA",               10,   1.49),
                ("M0060 Polymer",             1,  29.99),
            ],
        },
        {
            "po_number":    "PO-000006",
            "vendor":       "Contoso Asia",
            "currency":     "GBP",
            "status":       "open",
            "issue_date":   date(2026, 2, 1),
            "expiry_date":  date(2026, 8, 1),
            "total_amount": 5560.00,
            "lines": [
                ("Speaker Cable",          10, 300.00),
                ("Surround Sound Receiver", 5, 320.00),
                ("Television M120",         3, 160.00),
                ("Soundbar",                4, 120.00),
            ],
        },
        {
            "po_number":    "PO-000035",
            "vendor":       "Banoe Spezziao Inc.",
            "currency":     "GBP",
            "status":       "open",
            "issue_date":   date(2026, 1, 20),
            "expiry_date":  date(2026, 7, 20),
            "total_amount": 1990.00,
            "lines": [
                ("LED Monitor 19in", 10, 199.00),
            ],
        },
        {
            "po_number":    "PO-BILLGORE-001",
            "vendor":       "Billgore Devices",
            "currency":     "CHF",
            "status":       "open",
            "issue_date":   date(2026, 2, 1),
            "expiry_date":  date(2026, 8, 1),
            "total_amount": 1333.80,
            "lines": [
                ("ABC Case", 5, 266.76),
            ],
        },
        {
            "po_number":    "PO-CLOUDVPS-001",
            "vendor":       "Cloud VPS",
            "currency":     "GBP",
            "status":       "open",
            "issue_date":   date(2026, 1, 1),
            "expiry_date":  date(2026, 12, 31),
            "total_amount": 4800.00,
            "lines": [
                ("VPS Hosting Annual Plan", 1, 4800.00),
            ],
        },
        {
            "po_number":    "PO-PROFILE-001",
            "vendor":       "Profile Construction",
            "currency":     "GBP",
            "status":       "open",
            "issue_date":   date(2026, 1, 15),
            "expiry_date":  date(2026, 7, 15),
            "total_amount": 11170.00,
            "lines": [
                ("Material A",        25, 250.00),
                ("Cement 20 lbs",      8, 240.00),
                ("Aluminum Siding",    6, 500.00),
            ],
        },
    ]

    pos_part_b = [
        {
            "po_number":    "PO-2026-001",
            "vendor":       "Veldhuis Industrie B.V.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 1, 10),
            "expiry_date":  date(2026, 7, 10),
            "total_amount": 45000.00,
            "lines": [
                ("IT Infrastructure Setup",        1, 25000.00),
                ("Network Configuration Services", 1, 20000.00),
            ],
        },
        {
            "po_number":    "PO-2026-002",
            "vendor":       "Veldhuis Industrie B.V.",
            "currency":     "EUR",
            "status":       "partially_received",
            "issue_date":   date(2026, 1, 15),
            "expiry_date":  date(2026, 7, 15),
            "total_amount": 28000.00,
            "lines": [
                ("Industrial Pump Components", 20, 800.00),
                ("Valve Assembly Units",       10, 1200.00),
            ],
        },
        {
            "po_number":    "PO-2026-003",
            "vendor":       "Rijnport Logistiek N.V.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 1, 20),
            "expiry_date":  date(2026, 7, 20),
            "total_amount": 32000.00,
            "lines": [
                ("Sea Freight Services Q1",        1, 18000.00),
                ("Customs Clearance and Brokerage",1,  8000.00),
                ("Warehousing - 3 months",         3,  2000.00),
            ],
        },
        {
            "po_number":    "PO-2026-004",
            "vendor":       "Rijnport Logistiek N.V.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 2, 1),
            "expiry_date":  date(2026, 8, 1),
            "total_amount": 18500.00,
            "lines": [
                ("Air Freight Europe to UK", 1, 12000.00),
                ("Fuel Surcharge",           1,  3500.00),
                ("Cargo Insurance",          1,  3000.00),
            ],
        },
        {
            "po_number":    "PO-2026-005",
            "vendor":       "Bergmann Consulting GmbH",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 2, 5),
            "expiry_date":  date(2026, 8, 5),
            "total_amount": 65000.00,
            "lines": [
                ("Strategy Consulting Services",    1, 40000.00),
                ("Market Analysis Report",          1, 15000.00),
                ("Workshop Facilitation - 2 days",  2,  5000.00),
            ],
        },
        {
            "po_number":    "PO-2026-006",
            "vendor":       "Bergmann Consulting GmbH",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 2, 10),
            "expiry_date":  date(2026, 8, 10),
            "total_amount": 12000.00,
            "lines": [
                ("Management Training Programme", 1, 8000.00),
                ("Training Materials and Workbooks", 1, 4000.00),
            ],
        },
        {
            "po_number":    "PO-2026-007",
            "vendor":       "Schreiber Bueroservice GmbH",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 2, 15),
            "expiry_date":  date(2026, 8, 15),
            "total_amount": 8500.00,
            "lines": [
                ("Ergonomic Office Chairs",      10, 450.00),
                ("Height-Adjustable Desks",       5, 800.00),
            ],
        },
        {
            "po_number":    "PO-2026-008",
            "vendor":       "Schreiber Bueroservice GmbH",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 2, 20),
            "expiry_date":  date(2026, 8, 20),
            "total_amount": 5200.00,
            "lines": [
                ("Monthly Cleaning Service",  4, 800.00),
                ("HVAC Filter Replacement",   2, 500.00),
                ("Waste Management Service",  2, 500.00),
            ],
        },
        {
            "po_number":    "PO-2026-009",
            "vendor":       "Cabinet Dupont et Associes",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 3, 1),
            "expiry_date":  date(2026, 9, 1),
            "total_amount": 78000.00,
            "lines": [
                ("Legal Advisory Services",  1, 45000.00),
                ("Due Diligence Report",     1, 23000.00),
                ("Expert Witness Fees",      1, 10000.00),
            ],
        },
        {
            "po_number":    "PO-2026-010",
            "vendor":       "Cabinet Dupont et Associes",
            "currency":     "EUR",
            "status":       "partially_received",
            "issue_date":   date(2026, 3, 5),
            "expiry_date":  date(2026, 9, 5),
            "total_amount": 22000.00,
            "lines": [
                ("Brand Strategy Development",  1, 12000.00),
                ("Marketing Campaign Design",   1,  7000.00),
                ("Creative Asset Production",   1,  3000.00),
            ],
        },
        {
            "po_number":    "PO-2026-011",
            "vendor":       "Anvers Solutions S.A.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 3, 10),
            "expiry_date":  date(2026, 9, 10),
            "total_amount": 41000.00,
            "lines": [
                ("ERP System Customisation",  1, 28000.00),
                ("Data Migration Services",   1, 13000.00),
            ],
        },
        {
            "po_number":    "PO-2026-012",
            "vendor":       "Anvers Solutions S.A.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 3, 15),
            "expiry_date":  date(2026, 9, 15),
            "total_amount": 15600.00,
            "lines": [
                ("Enterprise Software License Annual",  1, 12000.00),
                ("Implementation Support",              4,   900.00),
            ],
        },
        {
            "po_number":    "PO-2026-013",
            "vendor":       "Galway Technical Services Ltd.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 3, 20),
            "expiry_date":  date(2026, 9, 20),
            "total_amount": 53000.00,
            "lines": [
                ("Technical Architecture Review",      1, 30000.00),
                ("Systems Integration Consulting",     1, 18000.00),
                ("Documentation Services",             1,  5000.00),
            ],
        },
        {
            "po_number":    "PO-2026-014",
            "vendor":       "Galway Technical Services Ltd.",
            "currency":     "EUR",
            "status":       "partially_received",
            "issue_date":   date(2026, 3, 25),
            "expiry_date":  date(2026, 9, 25),
            "total_amount": 9800.00,
            "lines": [
                ("Cloud Infrastructure Training",   2, 3000.00),
                ("Security Awareness Workshop",     1, 3800.00),
            ],
        },
        {
            "po_number":    "PO-2026-015",
            "vendor":       "Milano Digital S.r.l.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 4, 1),
            "expiry_date":  date(2026, 10, 1),
            "total_amount": 37500.00,
            "lines": [
                ("Digital Marketing Campaign",         1, 20000.00),
                ("Social Media Management - 6 months", 6,  2500.00),
                ("Analytics and Reporting",            1,  2500.00),
            ],
        },
        {
            "po_number":    "PO-2026-016",
            "vendor":       "Milano Digital S.r.l.",
            "currency":     "EUR",
            "status":       "open",
            "issue_date":   date(2026, 4, 5),
            "expiry_date":  date(2026, 10, 5),
            "total_amount": 11200.00,
            "lines": [
                ("Website Redesign and Development", 1, 8000.00),
                ("SEO Optimisation Services",        1, 3200.00),
            ],
        },
        {
            "po_number":    "PO-2026-017",
            "vendor":       "Gulf Trade Partners LLC",
            "currency":     "USD",
            "status":       "open",
            "issue_date":   date(2026, 4, 1),
            "expiry_date":  date(2026, 10, 1),
            "total_amount": 62000.00,
            "lines": [
                ("Heavy Industrial Components",   40, 1000.00),
                ("Precision Machined Parts",      11, 2000.00),
            ],
        },
        {
            "po_number":    "PO-2026-018",
            "vendor":       "Gulf Trade Partners LLC",
            "currency":     "USD",
            "status":       "partially_received",
            "issue_date":   date(2026, 4, 5),
            "expiry_date":  date(2026, 10, 5),
            "total_amount": 28500.00,
            "lines": [
                ("Middle East to Europe Freight", 1, 18500.00),
                ("Port Handling Fees",            1,  5000.00),
                ("Customs Clearance",             1,  5000.00),
            ],
        },
        {
            "po_number":    "PO-2026-019",
            "vendor":       "Apex Sourcing Pte Ltd",
            "currency":     "USD",
            "status":       "open",
            "issue_date":   date(2026, 4, 10),
            "expiry_date":  date(2026, 10, 10),
            "total_amount": 15000.00,
            "lines": [
                ("Office Equipment Bundle",  1, 10000.00),
                ("IT Peripherals Pack",      10,   500.00),
            ],
        },
        {
            "po_number":    "PO-2026-020",
            "vendor":       "Apex Sourcing Pte Ltd",
            "currency":     "USD",
            "status":       "partially_received",
            "issue_date":   date(2026, 4, 15),
            "expiry_date":  date(2026, 10, 15),
            "total_amount": 6800.00,
            "lines": [
                ("Electronic Components Batch", 200, 34.00),
            ],
        },
    ]

    return pos_part_a + pos_part_b


def insert_pos(conn, pos_list, vendor_ids, admin_id, tenant_id):
    """Insert POs and their line items. Returns {po_number: {id, vendor_id, total_amount, currency, issue_date}}."""
    po_data = {}
    with conn.cursor() as cur:
        for po in pos_list:
            vid = vendor_ids[po["vendor"]]
            cur.execute(
                """INSERT INTO purchase_orders
                       (po_number, vendor_id, issued_by, status, total_amount,
                        currency, issue_date, expiry_date, tenant_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (po_number, tenant_id) DO NOTHING
                   RETURNING id""",
                (po["po_number"], vid, admin_id, po["status"],
                 po["total_amount"], po["currency"],
                 po["issue_date"], po["expiry_date"], tenant_id),
            )
            row = cur.fetchone()
            if row:
                po_id = row[0]
            else:
                cur.execute("SELECT id FROM purchase_orders WHERE po_number=%s", (po["po_number"],))
                po_id = cur.fetchone()[0]

            po_data[po["po_number"]] = {
                "id":           po_id,
                "vendor_id":    vid,
                "vendor_name":  po["vendor"],
                "total_amount": po["total_amount"],
                "currency":     po["currency"],
                "issue_date":   po["issue_date"],
                "line_ids":     [],
            }

            # Line items
            for ln, (desc, qty, unit_price) in enumerate(po["lines"], start=1):
                cur.execute(
                    """INSERT INTO po_line_items
                           (po_id, line_number, description, quantity, unit_price, unit_of_measure)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (po_id, line_number) DO NOTHING
                       RETURNING id""",
                    (po_id, ln, desc, qty, unit_price, "EA"),
                )
                row2 = cur.fetchone()
                if not row2:
                    cur.execute(
                        "SELECT id FROM po_line_items WHERE po_id=%s AND line_number=%s",
                        (po_id, ln),
                    )
                    row2 = cur.fetchone()
                po_data[po["po_number"]]["line_ids"].append(row2[0])

    conn.commit()
    print(f"[pos]      {len(po_data)} POs inserted/confirmed")
    return po_data


# ---------------------------------------------------------------------------
# STEP 3 — Goods Receipts
# ---------------------------------------------------------------------------

def insert_grs(conn, po_data, vendor_ids, clerk_id):
    """
    Part A GRs:
      PO-204869:       full, 2026-03-06
      PO-000006:       partial (Soundbar 2/4), 2026-02-28
      PO-BILLGORE-001: full, 2026-02-10
      PO-000035:       no GR
      PO-CLOUDVPS-001: no GR
      PO-PROFILE-001:  no GR

    Part B GRs (16 of 20):
      Full (12):  001,003,005,006,007,009,011,012,013,015,017,019
      Partial (4): 002,010,014,018
      No GR (4):  004,008,016,020
    """

    def _insert_gr(cur, po_number, gr_number, received_date, quantities):
        """quantities: list of (line_index, qty_received) — line_index is 0-based into po line_ids."""
        po = po_data[po_number]

        cur.execute(
            """INSERT INTO goods_receipts (gr_number, po_id, received_by, received_date)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (gr_number) DO NOTHING
               RETURNING id""",
            (gr_number, po["id"], clerk_id, received_date),
        )
        row = cur.fetchone()
        if not row:
            return  # already inserted

        gr_id = row[0]
        po_lines = po["line_ids"]
        for (li_idx, qty_recv) in quantities:
            if li_idx < len(po_lines):
                cur.execute(
                    """INSERT INTO goods_receipt_items
                           (gr_id, po_line_item_id, quantity_received, unit_of_measure)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT DO NOTHING""",
                    (gr_id, po_lines[li_idx], qty_recv, "EA"),
                )

    with conn.cursor() as cur:
        # ---------- Part A ----------
        po_a = po_data["PO-204869"]
        _insert_gr(cur, "PO-204869", "GR-204869", date(2026, 3, 6),
                   [(i, qty) for i, (_, qty, _) in enumerate(
                       [("M0061 Catalyst",10,59.99),("M0062 Resin",10,59.99),
                        ("M2001 Deionized Water",5,1.99),("M2002 Potassium Hydroxide",1,17.99),
                        ("M2004 EDTA",10,1.49),("M0060 Polymer",1,29.99)])])

        # PO-000006: Speaker Cable 10, Receiver 5, TV 3, Soundbar 2 of 4
        _insert_gr(cur, "PO-000006", "GR-000006", date(2026, 2, 28),
                   [(0, 10), (1, 5), (2, 3), (3, 2)])

        # PO-BILLGORE-001: ABC Case 5
        _insert_gr(cur, "PO-BILLGORE-001", "GR-BILLGORE-001", date(2026, 2, 10),
                   [(0, 5)])

        # ---------- Part B full GRs ----------
        full_gr_map = {
            "PO-2026-001": ("GR-2026-001", date(2026, 2, 15)),
            "PO-2026-003": ("GR-2026-003", date(2026, 3, 5)),
            "PO-2026-005": ("GR-2026-005", date(2026, 3, 20)),
            "PO-2026-006": ("GR-2026-006", date(2026, 3, 10)),
            "PO-2026-007": ("GR-2026-007", date(2026, 3, 15)),
            "PO-2026-009": ("GR-2026-009", date(2026, 4, 5)),
            "PO-2026-011": ("GR-2026-011", date(2026, 4, 10)),
            "PO-2026-012": ("GR-2026-012", date(2026, 4, 15)),
            "PO-2026-013": ("GR-2026-013", date(2026, 4, 20)),
            "PO-2026-015": ("GR-2026-015", date(2026, 4, 25)),
            "PO-2026-017": ("GR-2026-017", date(2026, 4, 20)),
            "PO-2026-019": ("GR-2026-019", date(2026, 4, 28)),
        }
        for po_num, (gr_num, recv_date) in full_gr_map.items():
            po = po_data[po_num]
            # Use qty from PO lines directly (full receipt)
            # We need the original quantities — re-derive from line count
            n_lines = len(po["line_ids"])
            # Full receipt: query po_line_items for quantities
            cur.execute(
                "SELECT quantity FROM po_line_items WHERE po_id=%s ORDER BY line_number",
                (po["id"],),
            )
            qtys = [float(r[0]) for r in cur.fetchall()]
            quantities = [(i, qtys[i]) for i in range(n_lines)]
            _insert_gr(cur, po_num, gr_num, recv_date, quantities)

        # ---------- Part B partial GRs (50-70% of ordered qty) ----------
        partial_gr_map = {
            "PO-2026-002": ("GR-2026-002", date(2026, 2, 28), 0.60),
            "PO-2026-010": ("GR-2026-010", date(2026, 4, 5),  0.50),
            "PO-2026-014": ("GR-2026-014", date(2026, 4, 15), 0.65),
            "PO-2026-018": ("GR-2026-018", date(2026, 4, 22), 0.55),
        }
        for po_num, (gr_num, recv_date, pct) in partial_gr_map.items():
            po = po_data[po_num]
            cur.execute(
                "SELECT quantity FROM po_line_items WHERE po_id=%s ORDER BY line_number",
                (po["id"],),
            )
            qtys = [float(r[0]) for r in cur.fetchall()]
            quantities = [(i, r2(qtys[i] * pct)) for i in range(len(qtys))]
            _insert_gr(cur, po_num, gr_num, recv_date, quantities)

    conn.commit()
    print("[grs]      goods receipts inserted/confirmed")


# ---------------------------------------------------------------------------
# STEP 4 — Invoice definitions (50 invoices)
# ---------------------------------------------------------------------------

def build_invoices(po_data, vendor_ids):
    """
    Returns list of invoice dicts ready for insertion.
    Scenarios:
      001-015  clean 3-way match         → approved
      016-020  amount within tolerance   → approved
      021-025  amount beyond tolerance   → flagged
      026-030  no PO reference           → flagged
      031-035  goods not received        → flagged
      036-038  unregistered vendor       → escalated
      039-042  tax calculation error     → flagged
      043-045  date anomaly              → flagged
      046-050  duplicate invoices        → escalated (inserted last)
    """

    def inv(num, po_num, vendor_name, total, currency,
            inv_date, due_date, lines, extracted_extra=None):
        """Build one invoice dict."""
        vid   = vendor_ids.get(vendor_name)
        po    = po_data.get(po_num)
        po_id = po["id"] if po else None

        ext = {
            "extraction_version": "1.0",
            "model_used":         "azure",
            "confidence":         0.96,
            "invoice_number":     f"INV-2026-{num:03d}",
            "vendor_name":        vendor_name or "Unknown Vendor",
            "invoice_date":       str(inv_date),
            "due_date":           str(due_date),
            "po_number":          po_num,
            "currency":           currency,
            "subtotal":           total,
            "tax_amount":         0.0,
            "tax_rate":           0.0,
            "total_amount":       total,
            "line_items":         lines,
        }
        if extracted_extra:
            ext.update(extracted_extra)

        return {
            "invoice_number": f"INV-2026-{num:03d}",
            "vendor_id":      vid,
            "po_id":          po_id,
            "total_amount":   total,
            "currency":       currency,
            "invoice_date":   inv_date,
            "due_date":       due_date,
            "extracted_data": ext,
            "lines":          lines,
        }

    def li(desc, qty, unit_price):
        return {"description": desc, "quantity": qty, "unit_price": r2(unit_price),
                "total_price": r2(qty * unit_price)}

    invoices = []

    # ── 001-015  clean 3-way match ─────────────────────────────────────────
    invoices.append(inv(1, "PO-204869", "Polychemtex Inc.", 1272.63, "GBP",
        date(2026,3,10), date(2026,4,9), [
            li("M0061 Catalyst",10,59.99), li("M0062 Resin",10,59.99),
            li("M2001 Deionized Water",5,1.99), li("M2002 Potassium Hydroxide",1,17.99),
            li("M2004 EDTA",10,1.49), li("M0060 Polymer",1,29.99),
        ]))
    invoices.append(inv(2, "PO-BILLGORE-001", "Billgore Devices", 1333.80, "CHF",
        date(2026,3,12), date(2026,4,11), [li("ABC Case",5,266.76)]))
    invoices.append(inv(3, "PO-2026-001", "Veldhuis Industrie B.V.", 45000.00, "EUR",
        date(2026,3,15), date(2026,4,14), [
            li("IT Infrastructure Setup",1,25000.00),
            li("Network Configuration Services",1,20000.00),
        ]))
    invoices.append(inv(4, "PO-2026-003", "Rijnport Logistiek N.V.", 32000.00, "EUR",
        date(2026,3,18), date(2026,4,17), [
            li("Sea Freight Services Q1",1,18000.00),
            li("Customs Clearance and Brokerage",1,8000.00),
            li("Warehousing - 3 months",3,2000.00),
        ]))
    invoices.append(inv(5, "PO-2026-005", "Bergmann Consulting GmbH", 65000.00, "EUR",
        date(2026,3,20), date(2026,4,19), [
            li("Strategy Consulting Services",1,40000.00),
            li("Market Analysis Report",1,15000.00),
            li("Workshop Facilitation",2,5000.00),
        ]))
    invoices.append(inv(6, "PO-2026-007", "Schreiber Bueroservice GmbH", 8500.00, "EUR",
        date(2026,3,22), date(2026,4,21), [
            li("Ergonomic Office Chairs",10,450.00),
            li("Height-Adjustable Desks",5,800.00),
        ]))
    invoices.append(inv(7, "PO-2026-009", "Cabinet Dupont et Associes", 78000.00, "EUR",
        date(2026,3,25), date(2026,4,24), [
            li("Legal Advisory Services",1,45000.00),
            li("Due Diligence Report",1,23000.00),
            li("Expert Witness Fees",1,10000.00),
        ]))
    invoices.append(inv(8, "PO-2026-011", "Anvers Solutions S.A.", 41000.00, "EUR",
        date(2026,3,28), date(2026,4,27), [
            li("ERP System Customisation",1,28000.00),
            li("Data Migration Services",1,13000.00),
        ]))
    invoices.append(inv(9, "PO-2026-012", "Anvers Solutions S.A.", 15600.00, "EUR",
        date(2026,4,1), date(2026,5,1), [
            li("Enterprise Software License Annual",1,12000.00),
            li("Implementation Support",4,900.00),
        ]))
    invoices.append(inv(10, "PO-2026-013", "Galway Technical Services Ltd.", 53000.00, "EUR",
        date(2026,4,3), date(2026,5,3), [
            li("Technical Architecture Review",1,30000.00),
            li("Systems Integration Consulting",1,18000.00),
            li("Documentation Services",1,5000.00),
        ]))
    invoices.append(inv(11, "PO-2026-015", "Milano Digital S.r.l.", 37500.00, "EUR",
        date(2026,4,5), date(2026,5,5), [
            li("Digital Marketing Campaign",1,20000.00),
            li("Social Media Management - 6 months",6,2500.00),
            li("Analytics and Reporting",1,2500.00),
        ]))
    invoices.append(inv(12, "PO-2026-017", "Gulf Trade Partners LLC", 62000.00, "USD",
        date(2026,4,8), date(2026,5,8), [
            li("Heavy Industrial Components",40,1000.00),
            li("Precision Machined Parts",11,2000.00),
        ]))
    invoices.append(inv(13, "PO-2026-019", "Apex Sourcing Pte Ltd", 15000.00, "USD",
        date(2026,4,10), date(2026,5,10), [
            li("Office Equipment Bundle",1,10000.00),
            li("IT Peripherals Pack",10,500.00),
        ]))
    invoices.append(inv(14, "PO-000006", "Contoso Asia", 5560.00, "GBP",
        date(2026,4,12), date(2026,5,12), [
            li("Speaker Cable",10,300.00), li("Surround Sound Receiver",5,320.00),
            li("Television M120",3,160.00), li("Soundbar",4,120.00),
        ]))
    invoices.append(inv(15, "PO-2026-002", "Veldhuis Industrie B.V.", 28000.00, "EUR",
        date(2026,4,15), date(2026,5,15), [
            li("Industrial Pump Components",20,800.00),
            li("Valve Assembly Units",10,1200.00),
        ]))

    # ── 016-020  amount within tolerance (1.0–1.9%) ────────────────────────
    invoices.append(inv(16, "PO-2026-006", "Bergmann Consulting GmbH", 12180.00, "EUR",
        date(2026,4,8), date(2026,5,8), [
            li("Management Training Programme",1,8126.00),
            li("Training Materials and Workbooks",1,4054.00),
        ]))
    invoices.append(inv(17, "PO-2026-010", "Cabinet Dupont et Associes", 22264.00, "EUR",
        date(2026,4,10), date(2026,5,10), [
            li("Brand Strategy Development",1,12890.00),
            li("Marketing Campaign Design",1,7152.00),
            li("Creative Asset Production",1,2222.00),
        ]))
    invoices.append(inv(18, "PO-2026-014", "Galway Technical Services Ltd.", 9976.40, "EUR",
        date(2026,4,12), date(2026,5,12), [
            li("Cloud Infrastructure Training",2,3076.20),
            li("Security Awareness Workshop",1,3824.00),
        ]))
    invoices.append(inv(19, "PO-2026-018", "Gulf Trade Partners LLC", 28956.00, "USD",
        date(2026,4,14), date(2026,5,14), [
            li("Middle East to Europe Freight",1,18797.00),
            li("Port Handling Fees",1,5080.00),
            li("Customs Clearance",1,5079.00),
        ]))
    invoices.append(inv(20, "PO-204869", "Polychemtex Inc.", 1289.17, "GBP",
        date(2026,4,16), date(2026,5,16), [
            li("M0061 Catalyst",10,59.99), li("M0062 Resin",10,59.99),
            li("M2001 Deionized Water",5,1.99), li("M2002 Potassium Hydroxide",1,17.99),
            li("M2004 EDTA",10,1.99), li("M0060 Polymer",1,29.99),
        ]))

    # ── 021-025  amount beyond tolerance (3–15%) ───────────────────────────
    invoices.append(inv(21, "PO-2026-011", "Anvers Solutions S.A.", 44280.00, "EUR",
        date(2026,4,18), date(2026,5,18), [
            li("ERP System Customisation",1,30000.00),
            li("Data Migration Services",1,14280.00),
        ]))
    invoices.append(inv(22, "PO-2026-009", "Cabinet Dupont et Associes", 82680.00, "EUR",
        date(2026,4,20), date(2026,5,20), [
            li("Legal Advisory Services",1,48000.00),
            li("Due Diligence Report",1,24680.00),
            li("Expert Witness Fees",1,10000.00),
        ]))
    invoices.append(inv(23, "PO-2026-005", "Bergmann Consulting GmbH", 72800.00, "EUR",
        date(2026,4,22), date(2026,5,22), [
            li("Strategy Consulting Services",1,44800.00),
            li("Market Analysis Report",1,18000.00),
            li("Workshop Facilitation",2,5000.00),
        ]))
    invoices.append(inv(24, "PO-2026-001", "Veldhuis Industrie B.V.", 39600.00, "EUR",
        date(2026,4,24), date(2026,5,24), [
            li("IT Infrastructure Setup",1,22000.00),
            li("Network Configuration Services",1,17600.00),
        ]))
    invoices.append(inv(25, "PO-2026-013", "Galway Technical Services Ltd.", 60950.00, "EUR",
        date(2026,4,25), date(2026,5,25), [
            li("Technical Architecture Review",1,34500.00),
            li("Systems Integration Consulting",1,21000.00),
            li("Documentation Services",1,5450.00),
        ]))

    # ── 026-030  no PO reference ───────────────────────────────────────────
    invoices.append(inv(26, None, "Banoe Spezziao Inc.", 4500.00, "GBP",
        date(2026,4,1), date(2026,5,1), [
            li("LED Monitor 19in",10,199.00), li("Delivery and Installation",1,510.00),
        ]))
    invoices.append(inv(27, None, "Cloud VPS", 2400.00, "GBP",
        date(2026,4,5), date(2026,5,5), [
            li("VPS Hosting - 6 months",1,2400.00),
        ]))
    invoices.append(inv(28, None, "Milano Digital S.r.l.", 8200.00, "EUR",
        date(2026,4,8), date(2026,5,8), [
            li("Website Maintenance Retainer",1,5000.00),
            li("Content Creation Services",1,3200.00),
        ]))
    invoices.append(inv(29, None, "Rijnport Logistiek N.V.", 15000.00, "EUR",
        date(2026,4,10), date(2026,5,10), [
            li("Logistics Consultancy Services",1,15000.00),
        ]))
    invoices.append(inv(30, None, "Schreiber Bueroservice GmbH", 3800.00, "EUR",
        date(2026,4,12), date(2026,5,12), [
            li("Office Supplies Bulk Order",1,2200.00),
            li("Stationery and Print Materials",1,1600.00),
        ]))

    # ── 031-035  goods not received ────────────────────────────────────────
    invoices.append(inv(31, "PO-000035", "Banoe Spezziao Inc.", 1990.00, "GBP",
        date(2026,4,5), date(2026,5,5), [
            li("LED Monitor 19in",10,199.00),
        ]))
    invoices.append(inv(32, "PO-CLOUDVPS-001", "Cloud VPS", 4800.00, "GBP",
        date(2026,4,8), date(2026,5,8), [
            li("VPS Hosting Annual Plan",1,4800.00),
        ]))
    invoices.append(inv(33, "PO-2026-004", "Rijnport Logistiek N.V.", 18500.00, "EUR",
        date(2026,4,10), date(2026,5,10), [
            li("Air Freight Europe to UK",1,12000.00),
            li("Fuel Surcharge",1,3500.00),
            li("Cargo Insurance",1,3000.00),
        ]))
    invoices.append(inv(34, "PO-2026-008", "Schreiber Bueroservice GmbH", 5200.00, "EUR",
        date(2026,4,12), date(2026,5,12), [
            li("Monthly Cleaning Service",4,800.00),
            li("HVAC Filter Replacement",2,500.00),
            li("Waste Management Service",2,500.00),
        ]))
    invoices.append(inv(35, "PO-2026-016", "Milano Digital S.r.l.", 11200.00, "EUR",
        date(2026,4,14), date(2026,5,14), [
            li("Website Redesign and Development",1,8000.00),
            li("SEO Optimisation Services",1,3200.00),
        ]))

    # ── 036-038  unregistered vendor (vendor_id=NULL) ──────────────────────
    invoices.append({
        "invoice_number": "INV-2026-036",
        "vendor_id":      None,
        "po_id":          None,
        "total_amount":   12500.00,
        "currency":       "EUR",
        "invoice_date":   date(2026,4,15),
        "due_date":       date(2026,5,15),
        "extracted_data": {
            "extraction_version": "1.0", "model_used": "azure", "confidence": 0.71,
            "invoice_number": "INV-2026-036", "vendor_name": "Offshore Supplies Ltd",
            "invoice_date": "2026-04-15", "due_date": "2026-05-15",
            "po_number": None, "currency": "EUR",
            "subtotal": 12500.00, "tax_amount": 0.0, "tax_rate": 0.0,
            "total_amount": 12500.00,
            "line_items": [{"description":"Industrial Supply Package","quantity":1,"unit_price":12500.00,"total_price":12500.00}],
        },
        "lines": [{"description":"Industrial Supply Package","quantity":1,"unit_price":12500.00,"total_price":12500.00}],
    })
    invoices.append({
        "invoice_number": "INV-2026-037",
        "vendor_id":      None,
        "po_id":          None,
        "total_amount":   8750.00,
        "currency":       "USD",
        "invoice_date":   date(2026,4,18),
        "due_date":       date(2026,5,18),
        "extracted_data": {
            "extraction_version": "1.0", "model_used": "azure", "confidence": 0.68,
            "invoice_number": "INV-2026-037", "vendor_name": "Shenzhen Components Co.",
            "invoice_date": "2026-04-18", "due_date": "2026-05-18",
            "po_number": None, "currency": "USD",
            "subtotal": 8750.00, "tax_amount": 0.0, "tax_rate": 0.0,
            "total_amount": 8750.00,
            "line_items": [{"description":"Electronic Component Assortment","quantity":250,"unit_price":35.00,"total_price":8750.00}],
        },
        "lines": [{"description":"Electronic Component Assortment","quantity":250,"unit_price":35.00,"total_price":8750.00}],
    })
    invoices.append({
        "invoice_number": "INV-2026-038",
        "vendor_id":      None,
        "po_id":          None,
        "total_amount":   23000.00,
        "currency":       "EUR",
        "invoice_date":   date(2026,4,20),
        "due_date":       date(2026,5,20),
        "extracted_data": {
            "extraction_version": "1.0", "model_used": "azure", "confidence": 0.62,
            "invoice_number": "INV-2026-038", "vendor_name": "Unknown Contractor GmbH",
            "invoice_date": "2026-04-20", "due_date": "2026-05-20",
            "po_number": None, "currency": "EUR",
            "subtotal": 23000.00, "tax_amount": 0.0, "tax_rate": 0.0,
            "total_amount": 23000.00,
            "line_items": [{"description":"Professional Consulting Services","quantity":1,"unit_price":23000.00,"total_price":23000.00}],
        },
        "lines": [{"description":"Professional Consulting Services","quantity":1,"unit_price":23000.00,"total_price":23000.00}],
    })

    # ── 039-042  tax calculation error ─────────────────────────────────────
    # Invoice total = PO total (amount check passes), but extracted tax is wrong
    # tax_check: abs(stated_tax - expected_tax) > subtotal * 0.01

    # 039: Anvers PO-2026-012, EUR 15,600. subtotal=12892.56, rate=0.21, correct_tax=2707.44, stated=3000
    invoices.append(inv(39, "PO-2026-012", "Anvers Solutions S.A.", 15600.00, "EUR",
        date(2026,4,15), date(2026,5,15), [
            li("Enterprise Software License Annual",1,12892.56),
            li("Implementation Support",4,676.86),
        ],
        extracted_extra={
            "subtotal": 12892.56, "tax_rate": 0.21, "tax_amount": 3000.00,
            "total_amount": 15600.00,
        }))

    # 040: Schreiber PO-2026-007, EUR 8,500. subtotal=7024.79, rate=0.21, correct=1475.21, stated=1700
    invoices.append(inv(40, "PO-2026-007", "Schreiber Bueroservice GmbH", 8500.00, "EUR",
        date(2026,4,17), date(2026,5,17), [
            li("Ergonomic Office Chairs",10,452.48),
            li("Height-Adjustable Desks",5,600.99),
        ],
        extracted_extra={
            "subtotal": 7024.79, "tax_rate": 0.21, "tax_amount": 1700.00,
            "total_amount": 8500.00,
        }))

    # 041: Cabinet Dupont PO-2026-010, EUR 22,000. subtotal=18181.82, rate=0.21, correct=3818.18, stated=4500
    invoices.append(inv(41, "PO-2026-010", "Cabinet Dupont et Associes", 22000.00, "EUR",
        date(2026,4,19), date(2026,5,19), [
            li("Brand Strategy Development",1,12121.82),
            li("Marketing Campaign Design",1,6060.00),
        ],
        extracted_extra={
            "subtotal": 18181.82, "tax_rate": 0.21, "tax_amount": 4500.00,
            "total_amount": 22000.00,
        }))

    # 042: Bergmann PO-2026-006, EUR 12,000. subtotal=10084.03, rate=0.19, correct=1915.97, stated=2500
    invoices.append(inv(42, "PO-2026-006", "Bergmann Consulting GmbH", 12000.00, "EUR",
        date(2026,4,21), date(2026,5,21), [
            li("Management Training Programme",1,8068.03),
            li("Training Materials and Workbooks",1,2016.00),
        ],
        extracted_extra={
            "subtotal": 10084.03, "tax_rate": 0.19, "tax_amount": 2500.00,
            "total_amount": 12000.00,
        }))

    # ── 043-045  date anomaly (invoice_date before po_issue_date) ──────────
    # Validate result: DATE_ERROR / INVOICE_BEFORE_PO → flagged

    # 043: Polychemtex PO-204869 issued 2026-01-15. Invoice dated 2025-12-20.
    invoices.append(inv(43, "PO-204869", "Polychemtex Inc.", 1272.63, "GBP",
        date(2025,12,20), date(2026,1,19), [
            li("M0061 Catalyst",10,59.99), li("M0062 Resin",10,59.99),
            li("M2001 Deionized Water",5,1.99), li("M2002 Potassium Hydroxide",1,17.99),
            li("M2004 EDTA",10,1.49), li("M0060 Polymer",1,29.99),
        ]))

    # 044: Contoso Asia PO-000006 issued 2026-02-01. Invoice dated 2026-01-15.
    invoices.append(inv(44, "PO-000006", "Contoso Asia", 5560.00, "GBP",
        date(2026,1,15), date(2026,2,14), [
            li("Speaker Cable",10,300.00), li("Surround Sound Receiver",5,320.00),
            li("Television M120",3,160.00), li("Soundbar",4,120.00),
        ]))

    # 045: Bergmann PO-2026-005 issued 2026-02-05. Invoice dated 2026-01-20.
    invoices.append(inv(45, "PO-2026-005", "Bergmann Consulting GmbH", 65000.00, "EUR",
        date(2026,1,20), date(2026,2,19), [
            li("Strategy Consulting Services",1,40000.00),
            li("Market Analysis Report",1,15000.00),
            li("Workshop Facilitation",2,5000.00),
        ]))

    # ── 046-050  duplicates (inserted LAST — same vendor+amount as 001-005) ─
    # Probable duplicate: same vendor_id + same amount + invoice_date within 7 days
    invoices.append(inv(46, "PO-204869", "Polychemtex Inc.", 1272.63, "GBP",
        date(2026,3,14), date(2026,4,13), [
            li("M0061 Catalyst",10,59.99), li("M0062 Resin",10,59.99),
            li("M2001 Deionized Water",5,1.99), li("M2002 Potassium Hydroxide",1,17.99),
            li("M2004 EDTA",10,1.49), li("M0060 Polymer",1,29.99),
        ]))
    invoices.append(inv(47, "PO-BILLGORE-001", "Billgore Devices", 1333.80, "CHF",
        date(2026,3,16), date(2026,4,15), [li("ABC Case",5,266.76)]))
    invoices.append(inv(48, "PO-2026-001", "Veldhuis Industrie B.V.", 45000.00, "EUR",
        date(2026,3,19), date(2026,4,18), [
            li("IT Infrastructure Setup",1,25000.00),
            li("Network Configuration Services",1,20000.00),
        ]))
    invoices.append(inv(49, "PO-2026-003", "Rijnport Logistiek N.V.", 32000.00, "EUR",
        date(2026,3,22), date(2026,4,21), [
            li("Sea Freight Services Q1",1,18000.00),
            li("Customs Clearance and Brokerage",1,8000.00),
            li("Warehousing - 3 months",3,2000.00),
        ]))
    invoices.append(inv(50, "PO-2026-005", "Bergmann Consulting GmbH", 65000.00, "EUR",
        date(2026,3,24), date(2026,4,23), [
            li("Strategy Consulting Services",1,40000.00),
            li("Market Analysis Report",1,15000.00),
            li("Workshop Facilitation",2,5000.00),
        ]))

    return invoices


# ---------------------------------------------------------------------------
# STEP 5 — Insert invoices + run pipeline
# ---------------------------------------------------------------------------

def insert_invoice(conn, inv_dict, clerk_id):
    """Insert one invoice + its line items. Returns invoice_id (new or existing)."""
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO invoices
                   (invoice_number, vendor_id, po_id, extracted_data,
                    extraction_model, total_amount, currency,
                    invoice_date, due_date, submitted_by, tenant_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (invoice_number, tenant_id) DO NOTHING
               RETURNING id""",
            (
                inv_dict["invoice_number"],
                inv_dict["vendor_id"],
                inv_dict["po_id"],
                Json(inv_dict["extracted_data"]),
                "azure",
                inv_dict["total_amount"],
                inv_dict["currency"],
                inv_dict["invoice_date"],
                inv_dict["due_date"],
                clerk_id,
                inv_dict.get("tenant_id"),
            ),
        )
        row = cur.fetchone()
        if row:
            invoice_id = row[0]
        else:
            cur.execute(
                "SELECT id FROM invoices WHERE invoice_number=%s",
                (inv_dict["invoice_number"],),
            )
            invoice_id = cur.fetchone()[0]

        # Line items
        for ln, li in enumerate(inv_dict["lines"], start=1):
            cur.execute(
                """INSERT INTO invoice_line_items
                       (invoice_id, line_number, description, quantity,
                        unit_price, total_price)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (invoice_id, line_number) DO NOTHING""",
                (invoice_id, ln,
                 li["description"], li["quantity"],
                 li["unit_price"],  li["total_price"]),
            )

    conn.commit()
    return invoice_id


def run_pipeline(invoice_id):
    """validate_invoice + apply_coding — skip if status already exists."""
    from agents.validation_agent import validate_invoice
    from agents.coding_agent import apply_coding_to_invoice

    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM invoice_status WHERE invoice_id=%s LIMIT 1",
            (invoice_id,),
        )
        already_done = cur.fetchone()
    conn.close()

    if already_done:
        return None  # idempotent skip

    validate_invoice(invoice_id)
    apply_coding_to_invoice(invoice_id)
    return invoice_id


# ---------------------------------------------------------------------------
# STEP 6 — Summary
# ---------------------------------------------------------------------------

def print_summary(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM vendors")
        v = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM purchase_orders")
        p = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM goods_receipts")
        g = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM invoices")
        i = cur.fetchone()[0]
        cur.execute("""
            SELECT s.status, COUNT(*)
            FROM invoices inv
            JOIN LATERAL (
                SELECT status FROM invoice_status
                WHERE invoice_id = inv.id
                ORDER BY id DESC LIMIT 1
            ) s ON true
            GROUP BY s.status
            ORDER BY COUNT(*) DESC
        """)
        status_rows = cur.fetchall()

    print("\n" + "=" * 55)
    print("  ACME Inc AP Dataset — Build Summary")
    print("=" * 55)
    print(f"  Vendors           : {v}")
    print(f"  Purchase Orders   : {p}")
    print(f"  Goods Receipts    : {g}")
    print(f"  Invoices          : {i}")
    print("\n  Invoice status distribution:")
    for status, count in status_rows:
        print(f"    {status:<25} {count:>3}")
    print("=" * 55)
    print("  ACME Inc — buyer on all POs and invoices")
    print("  Real vendor PDFs can be dropped into data/inbox/")
    print("=" * 55 + "\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    if not DB_PASSWORD:
        print("ERROR: DB_PASSWORD not set in .env")
        sys.exit(1)

    conn = get_conn()

    print("\n=== ACME Inc AP Dataset Builder ===\n")

    print("[step 0]  Schema migration...")
    migrate_schema(conn)

    print("[step 1]  Inserting vendors...")
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM tenants WHERE slug = 'default'")
        row = cur.fetchone()
        default_tenant_id = row[0] if row else 1
    vendor_ids = insert_vendors(conn, default_tenant_id)

    print("[step 2]  Inserting POs and line items...")
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE role='admin' LIMIT 1")
        admin_id = cur.fetchone()[0]
        cur.execute("SELECT id FROM users WHERE role='clerk' LIMIT 1")
        clerk_id = cur.fetchone()[0]

    pos_list = build_pos(vendor_ids)
    po_data  = insert_pos(conn, pos_list, vendor_ids, admin_id, default_tenant_id)

    print("[step 3]  Inserting goods receipts...")
    insert_grs(conn, po_data, vendor_ids, clerk_id)

    print("[step 4]  Building invoice definitions...")
    all_invoices = build_invoices(po_data, vendor_ids)

    # Split: non-duplicates first (001-045), then duplicates (046-050)
    non_dupes = [i for i in all_invoices if int(i["invoice_number"].split("-")[-1]) <= 45]
    dupes     = [i for i in all_invoices if int(i["invoice_number"].split("-")[-1]) >= 46]

    total    = len(all_invoices)
    inserted = 0
    skipped  = 0
    failed   = []

    print(f"[step 5]  Inserting and processing {total} invoices...")
    print("          (validate + GL code — this calls Claude API, allow ~5 min)\n")

    for batch_label, batch in [("main batch (001-045)", non_dupes),
                                ("duplicate batch (046-050)", dupes)]:
        print(f"  --- {batch_label} ---")
        for inv_dict in batch:
            inv_num = inv_dict["invoice_number"]
            inv_dict["tenant_id"] = default_tenant_id
            try:
                invoice_id = insert_invoice(conn, inv_dict, clerk_id)
                result = run_pipeline(invoice_id)
                if result:
                    inserted += 1
                    print(f"  {inv_num}  id={invoice_id}  pipeline complete")
                else:
                    skipped += 1
                    print(f"  {inv_num}  already processed — skipped")
            except Exception as e:
                failed.append((inv_num, str(e)))
                print(f"  {inv_num}  ERROR: {e}")

    conn2 = get_conn()
    print_summary(conn2)
    conn2.close()
    conn.close()

    if failed:
        print(f"\nFailed ({len(failed)}):")
        for n, e in failed:
            print(f"  {n}: {e}")
    else:
        print("All invoices processed successfully.")


if __name__ == "__main__":
    main()
