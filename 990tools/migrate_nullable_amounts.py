#!/usr/bin/env python3
"""
migrate_nullable_amounts.py - bring an existing database up to the amount schema.

An amount the filing does not state as a number is stored as NULL, so these
columns can no longer be NOT NULL. DuckDB refuses ALTER on a table that has an
index, so each table's indexes are dropped and recreated from their own SQL.

    python migrate_nullable_amounts.py path/to/irs990.duckdb
"""

import sys
import duckdb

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


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    migrate(duckdb.connect(sys.argv[1]))
