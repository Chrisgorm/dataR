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


# Every exported row ends with the same citation columns, so any number can be traced
# to the one IRS filing it came from:
#   object_id   the IRS e-file object id (the NNN in NNN_public.xml); blank for files
#               not named that way
#   xml_name    the file inside the IRS bulk ZIP
#   source_zip  the IRS bulk ZIP that file came from
#   match_type  'reported' for a row read straight off the filing; for grants, where
#               the recipient's EIN came from (see GRANT_MATCH_TYPE)
CITATION_COLUMNS = ("object_id", "xml_name", "source_zip", "match_type")

# One row per Charities row (one filing). XmlFiles can list a filename under two ZIPs;
# keep one so the join cannot duplicate rows.
FILINGS_CTE = r"""
    filings AS (
        SELECT c.charity_id, c.ein, c.tax_year, c.xml_name,
               NULLIF(regexp_extract(c.xml_name, '^([0-9]+)_public\.xml$', 1), '') AS object_id,
               z.filename AS source_zip
        FROM Charities c
        LEFT JOIN (SELECT filename, ANY_VALUE(zip_id) AS zip_id FROM XmlFiles GROUP BY filename) x
               ON x.filename = c.xml_name
        LEFT JOIN ZipFiles z ON z.zip_id = x.zip_id
    )
"""

# Databases built before Grants.charity_id existed: fall back to the filer's only
# filing for that tax year, and leave the citation blank when there are two.
GRANT_FILING_CTE = """
    sole_filing AS (
        SELECT ein, tax_year, ANY_VALUE(charity_id) AS charity_id
        FROM Charities GROUP BY ein, tax_year HAVING COUNT(*) = 1
    )
"""

# A real EIN is nine digits. grant_match also writes country codes (foreign grants)
# and 130-character synthetic ids into recipient_ein; those are grouping keys.
def _ein(expr: str) -> str:
    return f"CASE WHEN regexp_full_match(TRIM({expr}), '[0-9]{{9}}') THEN TRIM({expr}) END"


GRANT_RESOLVED_EIN = (f"COALESCE({_ein('g.recipient_ein_backfilled')}, {_ein('g.recipient_ein')}, "
                      f"{_ein('g.recipient_ein_filed')})")

# match_type for a grant says where recipient_ein_resolved came from:
#   reported      the EIN printed on the filing
#   <step>        inferred; the step that set it. recipient_ein_backfilled is set by
#                 bmf, phonebook, name_address, address, name, gin, llm; recipient_ein
#                 is rewritten by authoritative (grant_match)
#   foreign       no EIN; grant_match tagged the recipient with a country code
#   synthetic     no EIN; grant_match gave the name a generated grouping id
#   unmatched     no EIN and no tag
#   inferred      inferred, by a step that predates the source columns
#   legacy        the row predates recipient_ein_filed, so what was filed is unknown
GRANT_MATCH_TYPE = f"""
    CASE
        WHEN g.recipient_ein_filed IS NULL THEN 'legacy'
        WHEN {GRANT_RESOLVED_EIN} = {_ein('g.recipient_ein_filed')} THEN 'reported'
        WHEN {_ein('g.recipient_ein_backfilled')} IS NOT NULL
            THEN COALESCE(NULLIF(g.recipient_ein_source, ''), 'inferred')
        WHEN {_ein('g.recipient_ein')} IS NOT NULL
            THEN COALESCE(NULLIF(g.recipient_ein_match, ''), 'inferred')
        WHEN g.recipient_ein_match IN ('foreign', 'synthetic') THEN g.recipient_ein_match
        ELSE 'unmatched'
    END
"""


EXPORT_QUERIES: Dict[str, str] = {
    # One row per EIN: its most recent tax year. Two filings for the same year
    # (an amended return) would otherwise both be "latest", so break the tie on xml_name.
    "charities": f"""
        WITH {FILINGS_CTE}
        SELECT c.tax_year, c.ein AS filer_ein, c.filer_name, c.receipt_amt, c.govt_amt, c.contrib_amt,
               c.org_type, c.total_exp, c.prog_exp, c.travel_amt, c.conferences_amt,
               c.officer_comp, c.comp_pct, c.comp_ptile, c.travel_pct, c.travel_ptile,
               c.conferences_pct, c.conferences_ptile, c.grants_pct, c.grants_ptile,
               c.foreign_expenses_pct, c.foreign_expenses_ptile, c.grift_ratio,
               c.total_assets, c.form_type, c.denominator, c.foreign_office, c.foreign_expenses,
               c.grants_to_others, c.domestic_misrep_flag, c.xml_name,
               f.object_id, f.source_zip, 'reported' AS match_type
        FROM Charities c
        LEFT JOIN filings f ON f.charity_id = c.charity_id
        QUALIFY ROW_NUMBER() OVER (PARTITION BY c.ein ORDER BY c.tax_year DESC, c.xml_name DESC) = 1
        ORDER BY filer_ein
    """,
    "grants": f"""
        WITH {FILINGS_CTE}, {GRANT_FILING_CTE}
        SELECT g.filer_ein, g.filer_name, g.recipient_ein, g.grant_amt, g.tax_year,
               g.filer_colocator, g.colocator AS grantee_colocator,
               g.grantee_name, g.recipient_ein_filed,
               {GRANT_RESOLVED_EIN} AS recipient_ein_resolved,
               f.object_id, f.xml_name, f.source_zip,
               {GRANT_MATCH_TYPE} AS match_type
        FROM Grants g
        LEFT JOIN sole_filing s ON s.ein = g.filer_ein AND s.tax_year = g.tax_year
        LEFT JOIN filings f ON f.charity_id = COALESCE(g.charity_id, s.charity_id)
        ORDER BY g.filer_ein, g.recipient_ein, g.grant_id
    """,
    "contractors": f"""
        WITH {FILINGS_CTE}
        SELECT COALESCE(NULLIF(k.filer_ein, ''), f.ein) AS filer_ein, k.name, k.amount, k.ein,
               COALESCE(a.canonical_address, a.address_line1) AS address,
               a.zip_code, a.po_box, k.tax_year, k.colocator,
               f.object_id, f.xml_name, f.source_zip, 'reported' AS match_type
        FROM Contractors k
        LEFT JOIN filings f ON f.charity_id = k.charity_id
        {_address_join('a', 'k.contractor_id', 'contractor')}
        ORDER BY 1, k.name, k.contractor_id
    """,
    "political_contributions": f"""
        WITH {FILINGS_CTE}
        SELECT COALESCE(NULLIF(p.filer_ein, ''), f.ein) AS filer_ein, p.recipient, p.amount,
               COALESCE(a.canonical_address, a.address_line1) AS recipient_address,
               a.zip_code AS recipient_zip, a.po_box AS recipient_po_box,
               p.tax_year, p.colocator,
               f.object_id, f.xml_name, f.source_zip, 'reported' AS match_type
        FROM PoliticalContributions p
        LEFT JOIN filings f ON f.charity_id = p.charity_id
        {_address_join('a', 'p.political_id', 'politicalcontribution')}
        ORDER BY 1, p.recipient, p.political_id
    """,
    "officers": f"""
        WITH {FILINGS_CTE}
        SELECT o.charity_id, o.first_name, o.last_name, o.compensation, o.tax_year, o.photo_url,
               f.ein AS filer_ein, f.object_id, f.xml_name, f.source_zip, 'reported' AS match_type
        FROM Officers o
        LEFT JOIN filings f ON f.charity_id = o.charity_id
        ORDER BY o.charity_id, o.last_name, o.first_name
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
