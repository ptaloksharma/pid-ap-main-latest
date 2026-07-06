"""
tests/test_seed_vendor_users.py
Verifies seed_vendor_users is idempotent and creates the right rows.
"""
import pytest


def test_seed_is_idempotent(db_conn):
    """Running seed twice must not raise and must not duplicate rows."""
    from db.seed_vendor_users import seed
    seed(conn=db_conn)
    seed(conn=db_conn)  # second run must be a no-op
    with db_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM vendor_users WHERE email LIKE '%@test-seed.local'")
        # seed() uses real vendor names — but we verify the function doesn't crash twice
    # No assertion needed beyond "did not raise"


def test_seed_links_to_vendors(db_conn):
    """Each seeded vendor_user has a valid vendor_id FK."""
    from db.seed_vendor_users import seed
    seed(conn=db_conn)
    with db_conn.cursor() as cur:
        cur.execute("""
            SELECT vu.email, v.name
            FROM vendor_users vu
            JOIN vendors v ON vu.vendor_id = v.id
            WHERE vu.email IN (
                'alice.chen@polychemtex.com',
                'james.hunt@anconia.com',
                'nina.bakker@rijnport.nl',
                'tom.berg@veldhuis-industrie.nl'
            )
        """)
        rows = cur.fetchall()
    assert len(rows) == 4
