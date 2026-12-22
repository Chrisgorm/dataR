#!/usr/bin/env python3
"""
export_processor.py - the "export" step: write the *_latest.tsv files.

Each file is one DuckDB COPY: every row, every year, except charities_latest (one
row per EIN: its latest filing). The leading columns are the layouts the browse
pages read; new columns go at the end.

Every row ends with the same citation columns, so any number can be traced to the
one IRS filing it came from:

    object_id   the IRS e-file object id (the NNN in NNN_public.xml); blank for a
                file not named that way
    xml_name    the file inside the IRS bulk ZIP
    source_zip  the IRS bulk ZIP that file came from
    match_type  'reported' for a row read straight off the filing. For grants, where
                recipient_ein_resolved came from: 'reported', or GrantRecipientEin's
                resolved_by, or 'foreign' / 'synthetic' (no EIN, grant_ein is only a
                grouping key), or 'unmatched'
"""

from pathlib import Path
from typing import Dict

from database_operations import DatabaseOperations
from logging_utils import get_logger

CITATION_COLUMNS = ("object_id", "xml_name", "source_zip", "match_type")

# One row per xml_name: the same filing can be listed in two ZIPs, and the join must
# not repeat rows. The one registered first is cited.
_ZIP_OF = """zip_of AS (
            SELECT x.filename AS xml_name, arg_min(z.filename, x.xml_id) AS source_zip
            FROM XmlFiles x JOIN ZipFiles z ON z.zip_id = x.zip_id GROUP BY x.filename)"""

_ADDRESS = """LEFT JOIN (SELECT owner_id, any_value(address_line1) AS address_line1,
                    any_value(zip_code) AS zip_code, any_value(po_box) AS po_box
             FROM Addresses WHERE address_type = '{kind}' GROUP BY owner_id) a ON a.owner_id = t.{key}"""


def _object_id(xml_name: str) -> str:
    return f"nullif(regexp_extract({xml_name}, '^([0-9]+)_public\\.xml$', 1), '') AS object_id"


FINAL_EXPORTS: Dict[str, str] = {
    "charities_latest.tsv": f"""
        WITH {_ZIP_OF}
        SELECT t.tax_year, t.ein AS filer_ein, t.filer_name, t.receipt_amt, t.govt_amt, t.contrib_amt,
               t.org_type, t.total_exp, t.prog_exp, t.travel_amt, t.conferences_amt,
               t.officer_comp, t.comp_pct, t.comp_ptile, t.travel_pct, t.travel_ptile,
               t.conferences_pct, t.conferences_ptile, t.grants_pct, t.grants_ptile,
               t.foreign_expenses_pct, t.foreign_expenses_ptile, t.grift_ratio,
               t.total_assets, t.form_type, t.denominator, t.foreign_office, t.foreign_expenses,
               t.grants_to_others, t.domestic_misrep_flag, t.xml_name,
               {_object_id('t.xml_name')}, z.source_zip, 'reported' AS match_type
        FROM Charities t LEFT JOIN zip_of z ON z.xml_name = t.xml_name
        QUALIFY row_number() OVER (PARTITION BY t.ein ORDER BY t.tax_year DESC, t.xml_name DESC) = 1
        ORDER BY filer_ein""",
    # source_key starts with the xml_name. Rows loaded before source_key existed are cited
    # only when the filer has a single filing for that year.
    "grants_latest.tsv": f"""
        WITH {_ZIP_OF}, sole AS (
            SELECT ein, tax_year, any_value(xml_name) AS xml_name
            FROM Charities GROUP BY ein, tax_year HAVING count(*) = 1
        ), cited AS (
            SELECT g.*, coalesce(nullif(split_part(g.source_key, '#', 1), ''), s.xml_name) AS cited_xml
            FROM Grants g LEFT JOIN sole s ON s.ein = g.filer_ein AND s.tax_year = g.tax_year
        )
        SELECT t.filer_ein, t.filer_name, t.recipient_ein AS grant_ein, t.grant_amt, t.tax_year,
               t.filer_colocator, t.colocator AS grantee_colocator,
               t.grantee_name, t.recipient_ein_filed, r.recipient_ein_resolved,
               {_object_id('t.cited_xml')}, t.cited_xml AS xml_name, z.source_zip,
               CASE WHEN r.resolved_by = 'filed' THEN 'reported'
                    WHEN r.resolved_by IS NOT NULL THEN r.resolved_by
                    ELSE coalesce(t.recipient_ein_match, 'unmatched') END AS match_type
        FROM cited t
        JOIN GrantRecipientEin r ON r.grant_id = t.grant_id
        LEFT JOIN zip_of z ON z.xml_name = t.cited_xml
        ORDER BY t.filer_ein, t.tax_year, t.source_key""",
    "contractors_latest.tsv": f"""
        WITH {_ZIP_OF}
        SELECT coalesce(nullif(t.filer_ein, ''), c.ein) AS filer_ein, t.name, t.amount, t.ein,
               a.address_line1 AS address, a.zip_code, a.po_box, t.tax_year, t.colocator,
               {_object_id('c.xml_name')}, c.xml_name, z.source_zip, 'reported' AS match_type
        FROM Contractors t {_ADDRESS.format(kind='contractor', key='contractor_id')}
        LEFT JOIN Charities c ON c.charity_id = t.charity_id
        LEFT JOIN zip_of z ON z.xml_name = c.xml_name
        ORDER BY 1, t.tax_year, t.source_key""",
    "political_contributions_latest.tsv": f"""
        WITH {_ZIP_OF}
        SELECT coalesce(nullif(t.filer_ein, ''), c.ein) AS filer_ein, t.recipient, t.amount,
               a.address_line1 AS recipient_address, a.zip_code AS recipient_zip,
               a.po_box AS recipient_po_box, t.tax_year, t.colocator,
               {_object_id('c.xml_name')}, c.xml_name, z.source_zip, 'reported' AS match_type
        FROM PoliticalContributions t {_ADDRESS.format(kind='politicalcontribution', key='political_id')}
        LEFT JOIN Charities c ON c.charity_id = t.charity_id
        LEFT JOIN zip_of z ON z.xml_name = c.xml_name
        ORDER BY 1, t.tax_year, t.source_key""",
    "officers_latest.tsv": f"""
        WITH {_ZIP_OF}
        SELECT t.charity_id, t.first_name, t.last_name, t.compensation, t.tax_year, t.photo_url,
               c.ein AS filer_ein,
               {_object_id('c.xml_name')}, c.xml_name, z.source_zip, 'reported' AS match_type
        FROM Officers t
        LEFT JOIN Charities c ON c.charity_id = t.charity_id
        LEFT JOIN zip_of z ON z.xml_name = c.xml_name
        ORDER BY t.charity_id, t.last_name, t.first_name""",
}


class TSVExporter:
    """Writes every file in FINAL_EXPORTS into final_dir."""

    def __init__(self, db_ops: DatabaseOperations, final_dir: str):
        self.db_ops = db_ops
        self.final_dir = final_dir
        self.logger = get_logger(self.__class__.__name__)

    def export_final_tsvs(self):
        for name, sql in FINAL_EXPORTS.items():
            path = Path(self.final_dir) / name
            self.db_ops.execute_query(
                f"COPY ({sql}) TO '{str(path).replace(chr(39), chr(39) * 2)}' (HEADER, DELIMITER '\t')")
            self.logger.info(f"Exported {name}")
