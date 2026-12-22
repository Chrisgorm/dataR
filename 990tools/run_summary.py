#!/usr/bin/env python3
"""
run_summary.py - what a run left for a person to look at.

Printed at the end of irs990processor.py and doEverything.sh, and on its own:

    python run_summary.py irs990.duckdb
"""

import sys

import duckdb

from fec_processor import missing_fec_files

RERUN_FEC = "FEC_MISSING_ONLY=1 python irs990processor.py --step fec --final-dir <same as this run>"


def summary_lines(conn):
    lines = []
    tables = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "FecFiles" in tables:
        missing = missing_fec_files(conn)
        if missing:
            lines.append(f"FEC files missing: {len(missing)} (review queue reason FEC_YEAR_MISSING)")
            for cycle, file_type, zip_name, reason, detail in missing:
                lines.append(f"  {cycle} {file_type:<7} {zip_name or '':<12} {reason}" + (f" - {detail}" if detail else ""))
            lines.append(f"  To load just these later: {RERUN_FEC}")
        else:
            loaded = conn.execute("SELECT count(*) FROM FecFiles WHERE status = 'loaded'").fetchone()[0]
            if loaded:
                lines.append(f"FEC files: all {loaded} loaded")
    if "ReviewItems" in tables:
        rows = conn.execute(
            "SELECT reason_code, count(*) FROM ReviewItems GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        if rows:
            lines.append("Review items by reason: " + ", ".join(f"{r} {n:,}" for r, n in rows))
    return lines


def print_run_summary(db_ops):
    with db_ops.acquire_read_conn() as conn:
        lines = summary_lines(conn)
    if lines:
        print("== Run summary", flush=True)
        for line in lines:
            print(line, flush=True)


if __name__ == "__main__":
    con = duckdb.connect(sys.argv[1] if len(sys.argv) > 1 else "irs990.duckdb", read_only=True)
    for line in summary_lines(con):
        print(line)
