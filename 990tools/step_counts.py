#!/usr/bin/env python3
"""
step_counts.py - rows in and out of every pipeline step.

Each step's before/after counts go to StepCounts. A step that leaves a core
table with fewer rows than it found stops the run: nothing in the pipeline is
meant to delete a filed record. Tables that are reloaded from an outside source
(Addresses from FEC/DOT/sanctions, IrsBmf) are recorded but only warned on.

ALLOW_SHRINK=Table1,Table2 lets a deliberate cleanup through for one run.
"""

import os
from typing import Dict, List

CORE_TABLES = ("Charities", "Grants", "Officers", "Contractors", "PoliticalContributions",
               "XmlFiles", "AmountReviews", "ReviewItems", "RecordLinks")
RELOADED_TABLES = ("Addresses", "IrsBmf")


class TableShrankError(RuntimeError):
    pass


def count_tables(db_ops, tables=CORE_TABLES + RELOADED_TABLES) -> Dict[str, int]:
    present = {r[0].lower() for r in db_ops.execute_query("SELECT table_name FROM duckdb_tables()").fetchall()}
    return {t: db_ops.execute_query(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in tables if t.lower() in present}


def shrunk_tables(before: Dict[str, int], after: Dict[str, int]) -> List[str]:
    return [t for t, n in before.items() if after.get(t, 0) < n]


def record_step(db_ops, run_id: str, step: str, before: Dict[str, int], after: Dict[str, int],
                log_warning=print) -> None:
    for table in sorted(set(before) | set(after)):
        db_ops.execute_query(
            "INSERT INTO StepCounts (run_id, step, table_name, rows_before, rows_after) VALUES (?, ?, ?, ?, ?)",
            (run_id, step, table, before.get(table), after.get(table)),
        )
    allowed = {t.strip().lower() for t in os.environ.get("ALLOW_SHRINK", "").split(",") if t.strip()}
    blocking = []
    for table in shrunk_tables(before, after):
        msg = f"{table}: {before[table]:,} rows before {step}, {after.get(table, 0):,} after"
        if table in CORE_TABLES and table.lower() not in allowed:
            blocking.append(msg)
        else:
            log_warning(f"Row count dropped (allowed): {msg}")
    if blocking:
        raise TableShrankError(
            "Step removed rows from a core table; stopping. " + "; ".join(blocking)
            + ". Set ALLOW_SHRINK=<table> only if the removal is deliberate."
        )


def swap_rebuilt_table(db_ops, table: str, rebuilt: str) -> int:
    """Replace `table` with `rebuilt` only if no row and no column was lost."""
    old_n = db_ops.execute_query(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    new_n = db_ops.execute_query(f"SELECT COUNT(*) FROM {rebuilt}").fetchone()[0]
    cols = lambda t: {r[0].lower() for r in db_ops.execute_query(
        "SELECT column_name FROM duckdb_columns() WHERE lower(table_name) = lower(?)", (t,)).fetchall()}
    missing = cols(table) - cols(rebuilt)
    if new_n != old_n or missing:
        raise TableShrankError(
            f"Not replacing {table} with {rebuilt}: {old_n:,} rows -> {new_n:,} rows"
            + (f", columns missing: {sorted(missing)}" if missing else "")
            + f". {table} is untouched; {rebuilt} is left for inspection."
        )
    db_ops.execute_query(f"DROP TABLE {table}")
    db_ops.execute_query(f"ALTER TABLE {rebuilt} RENAME TO {table}")
    return new_n
