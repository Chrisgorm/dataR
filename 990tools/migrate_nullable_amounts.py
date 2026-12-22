#!/usr/bin/env python3
"""
migrate_nullable_amounts.py - bring an existing database up to the current schema. Run once.

An amount the filing does not state as a number is stored as NULL, so these
columns can no longer be NOT NULL. DuckDB refuses ALTER COLUMN on a table that
has an index, so each table's indexes are dropped and recreated from their own
SQL. Grants, Officers, Contractors and PoliticalContributions also gain
source_key, the record's stable key, and Grants gains the columns that keep the
recipient EIN as filed and say which step inferred one (GRANT_EIN_COLUMNS).
Grants loaded before this have recipient_ein_filed NULL: grant_match may already
have overwritten what was filed, so it cannot be filled in here.

    python migrate_nullable_amounts.py path/to/irs990.duckdb
"""

import sys

from db_open import open_db

NULLABLE_AMOUNTS = [
    ("Grants", "grant_amt"),
    ("Officers", "compensation"),
    ("Contractors", "amount"),
    ("PoliticalContributions", "amount"),
]

AMOUNT_REVIEWS_DDL = """
CREATE TABLE IF NOT EXISTS AmountReviews (
    amount_review_id UUID PRIMARY KEY,
    xml_name VARCHAR,
    filer_ein VARCHAR(9),
    tax_year INTEGER,
    record_type VARCHAR NOT NULL,
    record_id UUID,
    field_name VARCHAR NOT NULL,
    raw_text VARCHAR,
    parsed_value DOUBLE,
    status VARCHAR NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_amount_reviews_status ON AmountReviews(status);
CREATE INDEX IF NOT EXISTS idx_amount_reviews_filer ON AmountReviews(filer_ein, tax_year);
"""


def not_null_amount_columns(conn):
    rows = conn.execute(
        "SELECT table_name, column_name FROM duckdb_columns() WHERE NOT is_nullable"
    ).fetchall()
    present = {(t.lower(), c.lower()) for t, c in rows}
    return [(t, c) for t, c in NULLABLE_AMOUNTS if (t.lower(), c.lower()) in present]


def ensure_amount_schema(conn):
    """Called on every start against an existing database."""
    conn.execute(AMOUNT_REVIEWS_DDL)
    pending = not_null_amount_columns(conn)
    if pending:
        cols = ", ".join(f"{t}.{c}" for t, c in pending)
        raise RuntimeError(
            f"{cols} still NOT NULL. Unreadable amounts are stored as NULL now, so "
            f"inserts would fail. Run: python migrate_nullable_amounts.py <database>"
        )


def migrate(conn):
    conn.execute(AMOUNT_REVIEWS_DDL)
    for table, column in not_null_amount_columns(conn):
        indexes = conn.execute(
            "SELECT index_name, sql FROM duckdb_indexes() WHERE lower(table_name) = lower(?)", [table]
        ).fetchall()
        conn.execute("BEGIN TRANSACTION")
        try:
            for name, _ in indexes:
                conn.execute(f'DROP INDEX "{name}"')
            conn.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL")
            for _, sql in indexes:
                conn.execute(sql)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        print(f"{table}.{column}: now nullable ({len(indexes)} indexes rebuilt)")
    from review_schema import missing_grant_ein_columns, missing_source_key_tables
    for table in missing_source_key_tables(conn):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN source_key VARCHAR")
        print(f"{table}.source_key: added (empty for rows loaded before this change)")
    for column in missing_grant_ein_columns(conn):
        conn.execute(f"ALTER TABLE Grants ADD COLUMN {column} VARCHAR")
        print(f"Grants.{column}: added (empty for rows loaded before this change)")
    # DuckDB 1.5 cannot replay these ALTERs from the WAL (they rebind the uuidv7()
    # defaults with no database attached), so they must reach the database file now.
    conn.execute("CHECKPOINT")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    migrate(open_db(sys.argv[1], write=True))
