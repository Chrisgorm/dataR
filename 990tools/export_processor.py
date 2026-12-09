#!/usr/bin/env python3
"""
export_processor.py - the `export` step: write the *_latest.tsv files.

Each file is one DuckDB COPY, so the work happens inside the database and nothing
is held in Python memory. File names and header columns are the ones README.md
documents; the queries map them onto the current schema_duckdb.sql column names.
"""

from pathlib import Path
from typing import Dict

from database_operations import DatabaseOperations
from logging_utils import get_logger


# Addresses are their own table now; owner_id is the id of the row they belong to.
def _address_join(alias: str, owner_col: str, address_type: str) -> str:
    return (f"LEFT JOIN Addresses {alias} ON {alias}.owner_id = {owner_col} "
            f"AND {alias}.address_type = '{address_type}'")


EXPORT_QUERIES: Dict[str, str] = {
    # One row per EIN: its most recent tax year. Two filings for the same year
    # (an amended return) would otherwise both be "latest", so break the tie on xml_name.
    "charities": """
        SELECT tax_year, ein AS filer_ein, filer_name, receipt_amt, govt_amt, contrib_amt,
               org_type, total_exp, prog_exp, travel_amt, conferences_amt,
               officer_comp, comp_pct, comp_ptile, travel_pct, travel_ptile,
               conferences_pct, conferences_ptile, grants_pct, grants_ptile,
               foreign_expenses_pct, foreign_expenses_ptile, grift_ratio,
               total_assets, form_type, denominator, foreign_office, foreign_expenses,
               grants_to_others, domestic_misrep_flag, xml_name
        FROM Charities
        QUALIFY ROW_NUMBER() OVER (PARTITION BY ein ORDER BY tax_year DESC, xml_name DESC) = 1
        ORDER BY filer_ein
    """,
    "grants": """
        SELECT filer_ein, filer_name, recipient_ein, grant_amt, tax_year,
               filer_colocator, colocator AS grantee_colocator
        FROM Grants
        ORDER BY filer_ein, recipient_ein, grant_id
    """,
    "contractors": f"""
        SELECT COALESCE(NULLIF(k.filer_ein, ''), c.ein) AS filer_ein, k.name, k.amount, k.ein,
               COALESCE(a.canonical_address, a.address_line1) AS address,
               a.zip_code, a.po_box, k.tax_year, k.colocator
        FROM Contractors k
        LEFT JOIN Charities c ON c.charity_id = k.charity_id
        {_address_join('a', 'k.contractor_id', 'contractor')}
        ORDER BY 1, k.name, k.contractor_id
    """,
    "political_contributions": f"""
        SELECT COALESCE(NULLIF(p.filer_ein, ''), c.ein) AS filer_ein, p.recipient, p.amount,
               COALESCE(a.canonical_address, a.address_line1) AS recipient_address,
               a.zip_code AS recipient_zip, a.po_box AS recipient_po_box,
               p.tax_year, p.colocator
        FROM PoliticalContributions p
        LEFT JOIN Charities c ON c.charity_id = p.charity_id
        {_address_join('a', 'p.political_id', 'politicalcontribution')}
        ORDER BY 1, p.recipient, p.political_id
    """,
    "officers": """
        SELECT charity_id, first_name, last_name, compensation, tax_year, photo_url
        FROM Officers
        ORDER BY charity_id, last_name, first_name
    """,
}


class TSVExporter:
    """Writes one <type>_latest.tsv per entry in EXPORT_QUERIES into final_dir."""

    def __init__(self, db_ops: DatabaseOperations, final_dir: str):
        self.db_ops = db_ops
        self.final_dir = final_dir
        self.logger = get_logger(self.__class__.__name__)

    def export_final_tsvs(self) -> Dict[str, int]:
        counts = {}
        for export_type in EXPORT_QUERIES:
            counts[export_type] = self.export_one(export_type)
        return counts

    def export_one(self, export_type: str) -> int:
        query = EXPORT_QUERIES[export_type]
        output_path = Path(self.final_dir) / f"{export_type}_latest.tsv"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        target = str(output_path).replace("'", "''")
        self.db_ops.execute_query(f"COPY ({query}) TO '{target}' (HEADER, DELIMITER '\t')")
        count = self.db_ops.execute_query(f"SELECT COUNT(*) FROM ({query})").fetchone()[0]
        print(f"Exported {count:,} {export_type} rows to {output_path}")
        return count
