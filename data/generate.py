"""
data/generate.py
Generates realistic AP mock data and inserts it into the ap_studio database.
Usage: python data/generate.py
"""

import os
import sys
import json
import random
from datetime import date, timedelta, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from collections import defaultdict

import psycopg2
from psycopg2.extras import Json
from dotenv import load_dotenv
from faker import Faker

# ---------------------------------------------------------------------------
# Configuration — edit these before running
# ---------------------------------------------------------------------------
VENDOR_COUNT  = 20
PO_COUNT      = 200
INVOICE_COUNT = 500

RANDOM_SEED = 42  # set None for different data each run
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

fake = Faker()
if RANDOM_SEED is not None:
    Faker.seed(RANDOM_SEED)
    random.seed(RANDOM_SEED)

DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = int(os.getenv("DB_PORT", 5432))
DB_NAME     = os.getenv("DB_NAME", "ap_studio")
DB_USER     = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")

# ---------------------------------------------------------------------------
# Vendor catalogue — categories with realistic line-item types and prices
# ---------------------------------------------------------------------------
VENDOR_CATEGORIES = {
    "technology": {
        "subtypes": ["Software", "Hardware", "Cloud Services", "IT Consulting"],
        "line_item_templates": [
            ("Enterprise License - Annual",          5000,  50000),
            ("Cloud Compute (monthly)",              2000,  20000),
            ("Hardware - Server Unit",               3000,  25000),
            ("SaaS Subscription (per seat)",          200,   5000),
            ("Implementation Services",              8000,  80000),
            ("Technical Support Contract",           1500,  15000),
            ("Security Software License",            2500,  30000),
            ("Storage - TB per month",                500,   8000),
        ],
        "currencies": ["USD", "USD", "USD", "EUR"],
        "countries":  ["US", "US", "DE", "US"],
    },
    "professional_services": {
        "subtypes": ["Management Consulting", "Legal Services", "Audit & Accounting", "HR Consulting"],
        "line_item_templates": [
            ("Professional Services - Partner Rate",  800,   2500),
            ("Professional Services - Senior",        400,   1200),
            ("Professional Services - Associate",     200,    600),
            ("Legal Retainer",                       5000,  25000),
            ("Audit Services Q1",                   10000,  80000),
            ("Advisory - Strategy Workshop",          3000,  20000),
            ("Due Diligence Report",                  5000,  40000),
            ("Training & Development",                2000,  15000),
        ],
        "currencies": ["USD", "GBP", "EUR", "USD"],
        "countries":  ["US", "GB", "DE", "SG"],
    },
    "facilities": {
        "subtypes": ["Office Supplies", "Facilities Management", "Utilities", "Cleaning Services"],
        "line_item_templates": [
            ("Office Supplies - Bulk Order",           200,   3000),
            ("Facilities Maintenance - Monthly",      1000,   8000),
            ("Electricity - Commercial Rate",          500,   5000),
            ("Internet & Telecoms",                   300,   2000),
            ("Cleaning Services - Monthly",           800,   4000),
            ("HVAC Service Contract",                1500,  12000),
            ("Security Services",                    2000,  10000),
            ("Waste Management",                      300,   2500),
        ],
        "currencies": ["USD", "USD", "GBP", "INR"],
        "countries":  ["US", "US", "GB", "IN"],
    },
    "logistics": {
        "subtypes": ["Freight", "Courier Services", "Customs & Brokerage", "Warehousing"],
        "line_item_templates": [
            ("Air Freight - per kg",                   10,     50),
            ("Sea Freight - per container",          2000,  12000),
            ("Last Mile Delivery",                    500,   5000),
            ("Customs Clearance Fee",                 300,   3000),
            ("Warehousing - per pallet/month",        100,    800),
            ("Express Courier",                       200,   2000),
            ("Fuel Surcharge",                        150,   1500),
            ("Insurance - Cargo",                     500,   5000),
        ],
        "currencies": ["USD", "SGD", "USD", "EUR"],
        "countries":  ["US", "SG", "US", "NL"],
    },
}

PO_STATUS_WEIGHTS = [("open", 0.70), ("closed", 0.20), ("cancelled", 0.10)]
GR_COVERAGE       = [("complete", 0.80), ("partial", 0.10), ("none", 0.10)]

INVOICE_SCENARIOS = [
    ("clean_match",        0.35),
    ("amount_mismatch",    0.20),
    ("no_po_reference",    0.15),
    ("goods_not_received", 0.15),
    ("duplicate_invoice",  0.08),
    ("tax_error",          0.04),
    ("date_anomaly",       0.03),
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def weighted_choice(choices):
    labels, weights = zip(*choices)
    return random.choices(labels, weights=weights, k=1)[0]


def round2(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def random_date(start_days_ago, end_days_ago=0):
    start = date.today() - timedelta(days=start_days_ago)
    end   = date.today() - timedelta(days=end_days_ago)
    return start + timedelta(days=random.randint(0, (end - start).days))


def make_invoice_number(vendor_subtype, seq):
    prefix_map = {
        "Software": "SW",     "Hardware": "HW",    "Cloud Services": "CS",
        "IT Consulting": "IT", "Management Consulting": "MC", "Legal Services": "LS",
        "Audit & Accounting": "AA", "HR Consulting": "HR",
        "Office Supplies": "OS", "Facilities Management": "FM",
        "Utilities": "UT",    "Cleaning Services": "CL",
        "Freight": "FR",      "Courier Services": "CR",
        "Customs & Brokerage": "CB", "Warehousing": "WH",
    }
    prefix = prefix_map.get(vendor_subtype, "INV")
    year   = random.randint(2024, 2025)
    return f"{prefix}-{year}-{seq:05d}"


def build_extracted_json(invoice_number, vendor_name, invoice_date, due_date,
                          total_amount, currency, line_items, po_number=None,
                          scenario=None):
    extracted_total = total_amount
    if scenario == "tax_error":
        tax_rate       = random.choice([0.05, 0.08, 0.10, 0.12, 0.18])
        wrong_tax      = round2(sum(li["total_price"] for li in line_items) * tax_rate)
        extracted_total = round2(total_amount + wrong_tax)

    return {
        "extraction_version": "1.0",
        "model_used": "azure",
        "confidence": round(random.uniform(0.82, 0.99), 3),
        "invoice_number": invoice_number,
        "vendor_name": vendor_name,
        "invoice_date": str(invoice_date),
        "due_date": str(due_date) if due_date else None,
        "po_number": po_number,
        "currency": currency,
        "subtotal": round2(sum(li["total_price"] for li in line_items)),
        "tax_amount": round2(extracted_total - sum(li["total_price"] for li in line_items))
                      if scenario == "tax_error" else 0.0,
        "total_amount": extracted_total,
        "line_items": [
            {
                "line_number": li["line_number"],
                "description": li["description"],
                "quantity": li["quantity"],
                "unit_price": li["unit_price"],
                "total_price": li["total_price"],
            }
            for li in line_items
        ],
        "remittance_address": fake.address().replace("\n", ", "),
        "payment_terms": f"Net {random.choice([15, 30, 45, 60])}",
    }


def make_line_items(vendor, po=None, n=None):
    """Build 2-4 line items, anchored to PO lines when available."""
    if n is None:
        n = random.randint(2, 4)
    templates  = random.sample(vendor["templates"], min(n, len(vendor["templates"])))
    line_items = []
    for ln, (desc, lo, hi) in enumerate(templates, start=1):
        if po and ln <= len(po["line_items"]):
            po_li      = po["line_items"][ln - 1]
            qty        = po_li["quantity"]
            unit_price = po_li["unit_price"]
            po_li_id   = po_li["db_id"]
        else:
            qty        = round(random.uniform(1, 20), 2)
            unit_price = round2(random.uniform(lo, hi))
            po_li_id   = None
        line_items.append({
            "line_number":     ln,
            "description":     desc,
            "quantity":        qty,
            "unit_price":      unit_price,
            "total_price":     round2(qty * unit_price),
            "po_line_item_id": po_li_id,
        })
    return line_items


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_conn():
    return psycopg2.connect(
        host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
        user=DB_USER, password=DB_PASSWORD,
    )


def truncate_all(cur):
    cur.execute("""
        TRUNCATE TABLE audit_log, invoice_status, invoice_line_items, invoices,
                       goods_receipt_items, goods_receipts, po_line_items,
                       purchase_orders, vendors, ingestion_queue
        RESTART IDENTITY CASCADE
    """)


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------

def generate_vendors(cur, count):
    categories = list(VENDOR_CATEGORIES.keys())
    vendors = []
    for i in range(count):
        cat_name = categories[i % len(categories)]
        cat      = VENDOR_CATEGORIES[cat_name]
        subtype  = random.choice(cat["subtypes"])
        idx      = random.randint(0, len(cat["currencies"]) - 1)
        currency = cat["currencies"][idx]
        name     = fake.company() + f" {subtype}"

        cur.execute(
            """
            INSERT INTO vendors (name, tax_id, email, phone, address,
                                 payment_terms, is_active)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (
                name,
                fake.bothify("##-#######"),
                fake.company_email(),
                fake.phone_number()[:20],
                fake.address().replace("\n", ", "),
                random.choice([15, 30, 45, 60]),
                True,
            ),
        )
        vendor_id = cur.fetchone()[0]
        vendors.append({
            "id":        vendor_id,
            "name":      name,
            "category":  cat_name,
            "subtype":   subtype,
            "currency":  currency,
            "templates": cat["line_item_templates"],
        })
    return vendors


def generate_pos(cur, vendors, count, admin_user_id):
    pos = []
    for i in range(count):
        vendor     = random.choice(vendors)
        status     = weighted_choice(PO_STATUS_WEIGHTS)
        issue_date = random_date(540, 10)
        expiry_date = issue_date + timedelta(days=random.choice([90, 180, 365]))
        po_number  = f"PO-{issue_date.year}-{i+1:05d}"

        n_lines    = random.randint(2, 5)
        templates  = random.sample(vendor["templates"], min(n_lines, len(vendor["templates"])))
        line_items = []
        for ln, (desc, lo, hi) in enumerate(templates, start=1):
            qty        = round(random.uniform(1, 20), 2)
            unit_price = round2(random.uniform(lo, hi))
            line_items.append({
                "line_number": ln,
                "description": desc,
                "quantity":    qty,
                "unit_price":  unit_price,
                "total_price": round2(qty * unit_price),
                "uom":         random.choice(["EA", "HR", "MO", "KG", "LOT"]),
            })

        total = round2(sum(li["total_price"] for li in line_items))

        cur.execute(
            """
            INSERT INTO purchase_orders
                (po_number, vendor_id, issued_by, status, total_amount,
                 currency, issue_date, expiry_date)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
            """,
            (po_number, vendor["id"], admin_user_id, status,
             total, vendor["currency"], issue_date, expiry_date),
        )
        po_id = cur.fetchone()[0]

        for li in line_items:
            cur.execute(
                """
                INSERT INTO po_line_items
                    (po_id, line_number, description, quantity,
                     unit_price, unit_of_measure)
                VALUES (%s,%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (po_id, li["line_number"], li["description"],
                 li["quantity"], li["unit_price"], li["uom"]),
            )
            li["db_id"] = cur.fetchone()[0]

        pos.append({
            "id":         po_id,
            "po_number":  po_number,
            "vendor":     vendor,
            "status":     status,
            "total":      total,
            "currency":   vendor["currency"],
            "issue_date": issue_date,
            "line_items": line_items,
            "gr_coverage": None,
        })
    return pos


def generate_goods_receipts(cur, pos, clerk_user_id):
    eligible = [p for p in pos if p["status"] in ("open", "closed")]
    for po in eligible:
        coverage = weighted_choice(GR_COVERAGE)
        po["gr_coverage"] = coverage
        if coverage == "none":
            continue

        gr_number     = f"GR-{po['po_number'][3:]}"
        received_date = po["issue_date"] + timedelta(days=random.randint(7, 60))

        cur.execute(
            """
            INSERT INTO goods_receipts (gr_number, po_id, received_by, received_date)
            VALUES (%s,%s,%s,%s)
            RETURNING id
            """,
            (gr_number, po["id"], clerk_user_id, received_date),
        )
        gr_id = cur.fetchone()[0]

        for li in po["line_items"]:
            qty_received = (li["quantity"] if coverage == "complete"
                            else round(li["quantity"] * random.uniform(0.3, 0.8), 2))
            cur.execute(
                """
                INSERT INTO goods_receipt_items
                    (gr_id, po_line_item_id, description, quantity_received, unit_of_measure)
                VALUES (%s,%s,%s,%s,%s)
                """,
                (gr_id, li["db_id"], li["description"], qty_received, li["uom"]),
            )
        po["gr_id"] = gr_id


def pick_po_for_scenario(pos, scenario):
    if scenario == "no_po_reference":
        return None
    if scenario == "goods_not_received":
        candidates = [p for p in pos if p.get("gr_coverage") == "none"
                      or "gr_id" not in p]
        return random.choice(candidates) if candidates else random.choice(pos)
    candidates = [p for p in pos if p["status"] != "cancelled"]
    return random.choice(candidates) if candidates else random.choice(pos)


def generate_invoices(cur, vendors, pos, count, clerk_user_id):
    # Build scenario list with exact counts
    scenario_counts = {}
    remaining = count
    for label, fraction in INVOICE_SCENARIOS[:-1]:
        n = round(count * fraction)
        scenario_counts[label] = n
        remaining -= n
    scenario_counts[INVOICE_SCENARIOS[-1][0]] = remaining

    scenario_list = []
    for label, n in scenario_counts.items():
        scenario_list.extend([label] * n)
    random.shuffle(scenario_list)

    used_numbers  = set()   # guard against accidental collisions in non-duplicate scenarios
    # Duplicate pool: invoice numbers that are already committed to the invoices
    # table — the duplicate scenario re-uses one of these to represent a vendor
    # re-submitting an invoice the validation agent must catch and reject before
    # it reaches invoices.
    duplicate_pool = []
    stats  = defaultdict(int)
    errors = []

    for seq, scenario in enumerate(scenario_list, start=1):
        cur.execute("SAVEPOINT inv")
        try:
            po     = pick_po_for_scenario(pos, scenario)
            vendor = po["vendor"] if po else random.choice(vendors)

            # ------------------------------------------------------------------
            # DUPLICATE INVOICE — document is rejected at the ingestion_queue
            # boundary; it never enters the invoices table. This is the correct
            # representation: the unique constraint on invoices.invoice_number
            # stays intact and the validation agent's job is to catch duplicates
            # before promotion.
            # ------------------------------------------------------------------
            if scenario == "duplicate_invoice":
                if not duplicate_pool:
                    # Nothing committed yet to duplicate against — fall back to
                    # clean_match so we always build up the pool first.
                    scenario = "clean_match"
                else:
                    dup_number     = random.choice(duplicate_pool)
                    currency       = po["currency"] if po else vendor["currency"]
                    line_items     = make_line_items(vendor, po)
                    subtotal       = round2(sum(li["total_price"] for li in line_items))
                    inv_date       = random_date(540, 1)
                    extracted      = build_extracted_json(
                        dup_number, vendor["name"], inv_date,
                        inv_date + timedelta(days=30),
                        subtotal, currency, line_items,
                        po["po_number"] if po else None,
                    )
                    cur.execute(
                        """
                        INSERT INTO ingestion_queue
                            (file_name, extracted_data, extraction_model,
                             status, rejection_reason, processed_at)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            f"{dup_number.replace('/', '-')}.pdf",
                            Json(extracted),
                            random.choice(["azure", "azure", "claude"]),
                            "rejected_duplicate",
                            f"invoice_number '{dup_number}' already exists in invoices",
                            datetime.utcnow(),
                        ),
                    )
                    cur.execute(
                        """
                        INSERT INTO audit_log
                            (agent, action, entity_type, actor_id, payload, status)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            "validation_agent",
                            "duplicate_rejected",
                            "ingestion_queue",
                            clerk_user_id,
                            Json({"scenario": "duplicate_invoice",
                                  "duplicate_invoice_number": dup_number}),
                            "warning",
                        ),
                    )
                    cur.execute("RELEASE SAVEPOINT inv")
                    stats["duplicate_invoice"] += 1
                    continue

            # ------------------------------------------------------------------
            # ALL OTHER SCENARIOS — invoice is promoted into the invoices table
            # ------------------------------------------------------------------
            inv_number = make_invoice_number(vendor["subtype"], seq)
            while inv_number in used_numbers:
                inv_number = make_invoice_number(vendor["subtype"],
                                                 seq + random.randint(1000, 9999))
            used_numbers.add(inv_number)

            # Dates
            base_date    = (po["issue_date"] + timedelta(days=random.randint(1, 30))
                            if po else random_date(540, 1))
            invoice_date = (base_date - timedelta(days=random.randint(1, 90))
                            if scenario == "date_anomaly" else base_date)
            due_date     = invoice_date + timedelta(days=30)

            # Line items
            line_items = make_line_items(vendor, po)
            subtotal   = round2(sum(li["total_price"] for li in line_items))

            if scenario == "amount_mismatch":
                total = round2(subtotal + round2(subtotal * random.uniform(0.05, 0.25)))
            elif scenario == "tax_error":
                tax_rate = random.choice([0.05, 0.08, 0.10, 0.12, 0.18])
                total    = round2(subtotal * (1 + tax_rate))
            else:
                total = subtotal

            currency       = po["currency"] if po else vendor["currency"]
            extraction_mdl = random.choice(["azure", "azure", "claude"])

            extracted = build_extracted_json(
                inv_number, vendor["name"], invoice_date, due_date,
                total, currency, line_items,
                po["po_number"] if po else None,
                scenario,
            )

            cur.execute(
                """
                INSERT INTO invoices
                    (invoice_number, vendor_id, po_id, extracted_data,
                     extraction_model, total_amount, currency,
                     invoice_date, due_date, submitted_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                RETURNING id
                """,
                (
                    inv_number, vendor["id"], po["id"] if po else None,
                    Json(extracted), extraction_mdl, total, currency,
                    invoice_date, due_date, clerk_user_id,
                ),
            )
            invoice_id = cur.fetchone()[0]

            # Add to duplicate pool once safely committed
            if len(duplicate_pool) < 30:
                duplicate_pool.append(inv_number)

            for li in line_items:
                cur.execute(
                    """
                    INSERT INTO invoice_line_items
                        (invoice_id, line_number, description, quantity,
                         unit_price, total_price, po_line_item_id)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (invoice_id, li["line_number"], li["description"],
                     li["quantity"], li["unit_price"], li["total_price"],
                     li["po_line_item_id"]),
                )

            status_map = {
                "clean_match":        "validated",
                "amount_mismatch":    "validation_failed",
                "no_po_reference":    "validation_failed",
                "goods_not_received": "validation_failed",
                "tax_error":          "validation_failed",
                "date_anomaly":       "validation_failed",
            }

            validation_result = {
                "scenario": scenario,
                "checks": {
                    "po_found":       po is not None,
                    "amount_match":   scenario not in ("amount_mismatch", "tax_error"),
                    "vendor_match":   scenario != "no_po_reference",
                    "goods_received": scenario != "goods_not_received",
                    "no_duplicate":   True,
                    "date_valid":     scenario != "date_anomaly",
                },
                "discrepancy_amount": (
                    round2(total - (po["total"] if po else total))
                    if scenario == "amount_mismatch" else None
                ),
            }

            cur.execute(
                """
                INSERT INTO invoice_status
                    (invoice_id, status, changed_by, validation_result)
                VALUES (%s,%s,%s,%s)
                """,
                (invoice_id, status_map[scenario], clerk_user_id, Json(validation_result)),
            )

            cur.execute(
                """
                INSERT INTO audit_log
                    (agent, action, entity_type, entity_id, actor_id, payload, status)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    "mock_data_generator", "invoice_created", "invoice",
                    invoice_id, clerk_user_id,
                    Json({"scenario": scenario, "invoice_number": inv_number}),
                    "ok",
                ),
            )

            cur.execute("RELEASE SAVEPOINT inv")
            stats[scenario] += 1

        except Exception as e:
            cur.execute("ROLLBACK TO SAVEPOINT inv")
            errors.append(f"seq={seq} scenario={scenario}: {e}")

    return stats, errors


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("=== AP Studio Mock Data Generator ===\n")

    conn = get_conn()
    cur  = conn.cursor()

    print("Clearing existing data...")
    truncate_all(cur)
    conn.commit()

    cur.execute("SELECT id FROM users WHERE role='clerk' LIMIT 1")
    row = cur.fetchone()
    if not row:
        print("ERROR: No users found. Run db/seed_users.py first.")
        sys.exit(1)
    clerk_user_id = row[0]
    cur.execute("SELECT id FROM users WHERE role='admin' LIMIT 1")
    admin_user_id = cur.fetchone()[0]

    print(f"Generating {VENDOR_COUNT} vendors...")
    vendors = generate_vendors(cur, VENDOR_COUNT)
    conn.commit()

    print(f"Generating {PO_COUNT} purchase orders with line items...")
    pos = generate_pos(cur, vendors, PO_COUNT, admin_user_id)
    conn.commit()

    print("Generating goods receipts...")
    generate_goods_receipts(cur, pos, clerk_user_id)
    conn.commit()

    print(f"Generating {INVOICE_COUNT} invoices across scenarios...")
    stats, errors = generate_invoices(cur, vendors, pos, INVOICE_COUNT, clerk_user_id)
    conn.commit()

    cur.close()
    conn.close()

    # ---------------------------------------------------------------------------
    # Summary
    # ---------------------------------------------------------------------------
    print("\n" + "=" * 57)
    print("  GENERATION SUMMARY")
    print("=" * 57)

    conn2 = get_conn()
    c2    = conn2.cursor()

    tables = [
        "vendors", "purchase_orders", "po_line_items",
        "goods_receipts", "goods_receipt_items",
        "invoices", "invoice_line_items", "invoice_status",
        "ingestion_queue", "audit_log",
    ]
    print("\nRecords per table:")
    for t in tables:
        c2.execute(f"SELECT COUNT(*) FROM {t}")
        print(f"  {t:<32} {c2.fetchone()[0]:>6}")

    c2.execute("SELECT status, COUNT(*) FROM purchase_orders GROUP BY status ORDER BY status")
    print("\nPurchase order status breakdown:")
    for status, n in c2.fetchall():
        print(f"  {status:<22} {n:>5}")

    c2.execute("SELECT COUNT(*) FROM purchase_orders WHERE status != 'cancelled'")
    eligible_pos = c2.fetchone()[0]
    c2.execute("SELECT COUNT(DISTINCT po_id) FROM goods_receipts")
    pos_with_gr = c2.fetchone()[0]
    print(f"\nGoods receipt coverage: {pos_with_gr}/{eligible_pos} eligible POs")

    print("\nInvoice scenario distribution:")
    total_inv = sum(stats.values())
    for scenario, n in sorted(stats.items(), key=lambda x: -x[1]):
        pct = 100 * n / total_inv if total_inv else 0
        print(f"  {scenario:<30} {n:>5}  ({pct:4.1f}%)")
    print(f"  {'TOTAL':<30} {total_inv:>5}")

    print("\nNote: duplicate_invoice scenario writes to ingestion_queue (not invoices).")
    print("      invoices.invoice_number unique constraint is fully preserved.")

    c2.execute("SELECT status, COUNT(*) FROM invoice_status GROUP BY status ORDER BY status")
    print("\nInvoice status breakdown:")
    for status, n in c2.fetchall():
        print(f"  {status:<27} {n:>5}")

    c2.execute("SELECT status, COUNT(*) FROM ingestion_queue GROUP BY status")
    print("\nIngestion queue (rejected documents):")
    for status, n in c2.fetchall():
        print(f"  {status:<27} {n:>5}")

    c2.close()
    conn2.close()

    if errors:
        print(f"\nErrors ({len(errors)}):")
        for e in errors[:10]:
            print(f"  - {e}")
        if len(errors) > 10:
            print(f"  ... and {len(errors) - 10} more")
    else:
        print("\nNo errors encountered.")

    print("\n=== Mock data generation complete. ===")


if __name__ == "__main__":
    main()
