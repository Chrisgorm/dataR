#!/usr/bin/env python3
"""
percentile_calculator.py - the "ratios" and "percentiles" steps.

Every ratio uses the same formula as base_parser.py at parse time:

    <amount> / total_exp * 100, rounded to 2 places; 0.0 when total_exp is 0 or missing
    denominator = total_exp

and each _ptile is the share of filers in the same (org_type, tax_year) whose
_pct is lower, times 100. Filers with no expenses (denominator 0 or missing)
are not ranked, and a group needs at least two filers.

Both steps are single SQL statements, so they are cheap to re-run and need no
resume state.
"""

import logging
from typing import Optional

from database_operations import DatabaseOperations
from base_processor import BaseProcessor

logger = logging.getLogger(__name__)

METRICS = {
    "comp": "officer_comp",
    "travel": "travel_amt",
    "conferences": "conferences_amt",
    "grants": "grants_to_others",
    "foreign_expenses": "foreign_expenses",
}


def _pct_sql(amount_sql: str) -> str:
    return (f"CASE WHEN coalesce(total_exp, 0) <> 0 "
            f"THEN round(({amount_sql}) / total_exp * 100, 2) ELSE 0.0 END")


RATIO_EXPRS = {f"{m}_pct": _pct_sql(f"coalesce({col}, 0)") for m, col in METRICS.items()}
RATIO_EXPRS["grift_ratio"] = _pct_sql(
    "coalesce(officer_comp, 0) + coalesce(travel_amt, 0) + coalesce(conferences_amt, 0)")


class PercentileCalculator(BaseProcessor):

    def __init__(self, db_ops: DatabaseOperations):
        super().__init__(db_ops)
        self.exit_processing = False

    def compute_ratios(self, max_files: Optional[int] = None) -> int:
        """Bring denominator and every _pct onto the parse-time formula. Touches only rows that differ."""
        differs = " OR ".join(f"{col} IS DISTINCT FROM {expr}" for col, expr in RATIO_EXPRS.items())
        sets = ", ".join(f"{col} = {expr}" for col, expr in RATIO_EXPRS.items())
        n = self.db_ops.execute_query(
            f"SELECT count(*) FROM Charities WHERE denominator IS DISTINCT FROM total_exp OR {differs}"
        ).fetchone()[0]
        if n:
            self.db_ops.execute_query(
                f"UPDATE Charities SET denominator = total_exp, {sets} "
                f"WHERE denominator IS DISTINCT FROM total_exp OR {differs}")
        self.db_ops.commit()
        print(f"Step 'ratios' complete: {n} charities updated")
        return n

    def compute_percentiles(self, max_groups: Optional[int] = None) -> int:
        ranks = ",\n".join(
            f"""CASE WHEN {m}_pct IS NULL OR count({m}_pct) OVER g < 2 THEN NULL
                     ELSE (rank() OVER (PARTITION BY org_type, tax_year ORDER BY {m}_pct) - 1) * 100.0
                          / count({m}_pct) OVER g END AS {m}_ptile"""
            for m in METRICS)
        self.db_ops.execute_query("DROP TABLE IF EXISTS _ptiles")
        self.db_ops.execute_query(f"""
            CREATE OR REPLACE TABLE _ptiles AS
            SELECT charity_id, {ranks}
            FROM Charities
            WHERE denominator > 0
            WINDOW g AS (PARTITION BY org_type, tax_year)
        """)
        cols = [f"{m}_ptile" for m in METRICS]
        # Unranked filers (no expenses) get NULL, so a filer that stops qualifying loses a stale rank.
        differs = " OR ".join(f"c.{c} IS DISTINCT FROM p.{c}" for c in cols)
        n = self.db_ops.execute_query(f"""
            SELECT count(*) FROM Charities c LEFT JOIN _ptiles p USING (charity_id) WHERE {differs}
        """).fetchone()[0]
        if n:
            self.db_ops.execute_query(f"""
                UPDATE Charities c SET {', '.join(f'{col} = p.{col}' for col in cols)}
                FROM (SELECT c2.charity_id, {', '.join(f'p2.{col}' for col in cols)}
                      FROM Charities c2 LEFT JOIN _ptiles p2 USING (charity_id)) p
                WHERE c.charity_id = p.charity_id AND ({differs})
            """)
        self.db_ops.execute_query("DROP TABLE IF EXISTS _ptiles")
        self.db_ops.commit()
        print(f"Step 'percentiles' complete: {n} charities updated")
        return n

    def calculate_ratios(self) -> int:
        return self.compute_ratios()

    def calculate_percentiles(self) -> int:
        return self.compute_percentiles()

    def run(self, max_files: Optional[int] = None, max_groups: Optional[int] = None) -> dict:
        return {
            'ratios_updated': self.compute_ratios(),
            'percentiles_updated': self.compute_percentiles(),
        }


if __name__ == "__main__":
    db = DatabaseOperations()
    print(PercentileCalculator(db).run())
