#!/usr/bin/env python3
"""
signals.py - the "signals" step: flags for a reviewer, each with its evidence.

A signal is not a finding. Most of these describe ordinary organizations too
(chapters, affiliates, shared office buildings, scholarship funds); they exist
so a reviewer can sort by EntityScores and read the evidence. Signals are
rebuilt from scratch on every run.

    code                      weight  meaning
    NEAR_NAME                 1       name nearly identical to a large organization's, different EIN
                                      (counts toward the score only alongside another signal)
    LOOKALIKE_NO_TIES         2       NEAR_NAME, far smaller, different state, no shared officer,
                                      no grant between them
    LOOKALIKE_SHARED_OFFICERS 1       NEAR_NAME and the two share an officer name
    RECENT_RULING             1       NEAR_NAME, and the IRS ruling came 10+ years after the large
                                      organization's and within 5 years of the latest filing year
    SHARED_ADDRESS            1       filer address shared with SHARED_ADDRESS_MIN or more EINs
    GRANT_CYCLE               1.5     grants run in a loop of 2 or 3 organizations
    ROUND_GRANTS              0.25    a filing with 10+ grants, 95%+ of them whole thousands
    REPEATED_GRANT_AMOUNT     0.25    the same amount ($10,000+) to 10+ recipients in one filing
    NAME_CHANGE               0.5     more than one name across this EIN's filings
    ADDRESS_CHANGE            0.25    three or more filer locations across this EIN's filings
    MISSING_GRANT_SCHEDULE    0.5     reports grants paid but no grant rows were found
    REVOKED_STILL_FILING      2       on the IRS revocation list, with a later filing and no reinstatement

Weights are a starting point for sorting, not a calibrated model.
"""

import csv
import os
from datetime import datetime

BIG_ORG_RECEIPTS = 10_000_000
NEAR_NAME_MIN_SIMILARITY = 0.93
LOOKALIKE_SIZE_RATIO = 0.01
SHARED_ADDRESS_MIN = 10

WEIGHTS = {
    "NEAR_NAME": 1.0, "LOOKALIKE_NO_TIES": 2.0, "LOOKALIKE_SHARED_OFFICERS": 1.0, "RECENT_RULING": 1.0,
    "SHARED_ADDRESS": 1.0, "GRANT_CYCLE": 1.5, "ROUND_GRANTS": 0.25, "REPEATED_GRANT_AMOUNT": 0.25,
    "NAME_CHANGE": 0.5, "ADDRESS_CHANGE": 0.25, "MISSING_GRANT_SCHEDULE": 0.5, "REVOKED_STILL_FILING": 2.0,
}


def _insert(conn, code, select_sql, run_id, params=()):
    """select_sql yields subject_ein, related_ein, evidence (VARCHAR), and an id_part."""
    conn.execute(f"""
        INSERT INTO Signals (signal_id, signal_code, subject_ein, related_ein, weight, evidence, run_id)
        SELECT md5('{code}|' || subject_ein || '|' || coalesce(CAST(related_ein AS VARCHAR), '') || '|'
                   || coalesce(CAST(id_part AS VARCHAR), '')),
               '{code}', subject_ein, CAST(related_ein AS VARCHAR), {WEIGHTS[code]}, evidence, ?
        FROM ({select_sql})
        WHERE subject_ein IS NOT NULL
        ON CONFLICT (signal_id) DO NOTHING
    """, [run_id, *params])


def _has_table(conn, name):
    return conn.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [name]).fetchone()[0] > 0


BMF_PROFILE_CTE = """,
        bmf AS (
            SELECT b.ein, any_value(b.name) AS name, max(b.ruling) AS ruling,
                   max(coalesce(b.revenue_amt, b.income_amt)) AS bmf_revenue, any_value(a.state) AS state
            FROM IrsBmf b LEFT JOIN Addresses a ON a.owner_id = b.irsbmf_id AND a.address_type = 'bmf'
            GROUP BY b.ein
        )"""


def build_org_profiles(conn):
    """One row per EIN: filers from Charities, plus organizations only in the IRS master list."""
    if _has_table(conn, "IrsBmf"):
        bmf_cte, b = BMF_PROFILE_CTE, dict(ein="b.ein", name="b.name", rev="b.bmf_revenue", state="b.state",
                                           ruling="b.ruling", join="FULL OUTER JOIN bmf b ON b.ein = f.ein")
    else:
        bmf_cte, b = "", dict(ein="NULL", name="NULL", rev="NULL", state="NULL", ruling="NULL", join="")
    conn.execute(f"""
        CREATE OR REPLACE TEMP TABLE _orgs AS
        WITH filers AS (
            SELECT ein, arg_max(filer_name, tax_year) AS name, max(tax_year) AS last_year,
                   arg_max(receipt_amt, tax_year) AS receipts
            FROM Charities GROUP BY ein
        ), states AS (
            SELECT ein, arg_max(state, created_at) AS state FROM Addresses
            WHERE address_type = 'filer' AND state IS NOT NULL AND state <> '' GROUP BY ein
        ){bmf_cte}
        SELECT ein, name, org_name_key(name) AS name_key,
               split_part(org_name_key(name), ' ', 1) AS first_token,
               receipts, state, ruling, last_year
        FROM (
            SELECT coalesce(f.ein, {b['ein']}) AS ein, coalesce(f.name, {b['name']}) AS name,
                   coalesce(f.receipts, {b['rev']}) AS receipts, coalesce(s.state, {b['state']}) AS state,
                   {b['ruling']} AS ruling, f.last_year
            FROM filers f
            {b['join']}
            LEFT JOIN states s ON s.ein = coalesce(f.ein, {b['ein']})
        )
        WHERE ein_problem(ein) IS NULL AND length(ein) = 9 AND length(org_name_key(name)) >= 6
    """)


def signal_lookalikes(conn, run_id):
    conn.execute(f"""
        CREATE OR REPLACE TEMP TABLE _near AS
        SELECT s.ein AS small_ein, b.ein AS big_ein, s.name AS small_name, b.name AS big_name,
               round(jaro_winkler_similarity(s.name_key, b.name_key), 3) AS similarity,
               s.receipts AS small_receipts, b.receipts AS big_receipts,
               s.state AS small_state, b.state AS big_state, s.ruling AS small_ruling, b.ruling AS big_ruling
        FROM _orgs b
        JOIN _orgs s ON s.first_token = b.first_token AND s.ein <> b.ein
        WHERE b.receipts >= {BIG_ORG_RECEIPTS}
          AND coalesce(s.receipts, 0) < b.receipts
          AND jaro_winkler_similarity(s.name_key, b.name_key) >= {NEAR_NAME_MIN_SIMILARITY}
    """)
    if not _has_table(conn, "_people"):
        conn.execute("""
            CREATE OR REPLACE TEMP TABLE _people AS
            SELECT DISTINCT name_key, ein FROM OfficerNameKeys WHERE name_key LIKE '% %' AND ein IS NOT NULL
        """)
    conn.execute("""
        CREATE OR REPLACE TEMP TABLE _near_ties AS
        SELECT n.*,
               (SELECT count(*) FROM _people a JOIN _people b ON a.name_key = b.name_key
                 WHERE a.ein = n.small_ein AND b.ein = n.big_ein) AS shared_officers,
               EXISTS (SELECT 1 FROM GrantRecipientEin g
                        WHERE (g.filer_ein = n.small_ein AND g.recipient_ein_resolved = n.big_ein)
                           OR (g.filer_ein = n.big_ein AND g.recipient_ein_resolved = n.small_ein)) AS grant_tie
        FROM _near n
    """)
    ev = """to_json({name: small_name, looks_like: big_name, looks_like_ein: big_ein, similarity: similarity,
                     receipts: small_receipts, looks_like_receipts: big_receipts, state: small_state,
                     looks_like_state: big_state, shared_officers: shared_officers, grant_between: grant_tie,
                     ruling: small_ruling, looks_like_ruling: big_ruling})::VARCHAR"""
    base = f"SELECT small_ein AS subject_ein, big_ein AS related_ein, {ev} AS evidence, NULL AS id_part FROM _near_ties"
    _insert(conn, "NEAR_NAME", base, run_id)
    _insert(conn, "LOOKALIKE_NO_TIES", base + f"""
        WHERE coalesce(small_receipts, 0) < big_receipts * {LOOKALIKE_SIZE_RATIO}
          AND small_state IS NOT NULL AND big_state IS NOT NULL AND small_state <> big_state
          AND shared_officers = 0 AND NOT grant_tie""", run_id)
    _insert(conn, "LOOKALIKE_SHARED_OFFICERS", base + " WHERE shared_officers > 0", run_id)
    _insert(conn, "RECENT_RULING", base + """
        WHERE TRY_CAST(left(small_ruling, 4) AS INT) >= TRY_CAST(left(big_ruling, 4) AS INT) + 10
          AND TRY_CAST(left(small_ruling, 4) AS INT) >= (SELECT max(tax_year) FROM Charities) - 5""", run_id)


def signal_shared_address(conn, run_id):
    _insert(conn, "SHARED_ADDRESS", f"""
        WITH addr AS (
            SELECT DISTINCT colocator, ein FROM Addresses
            WHERE address_type = 'filer' AND ein IS NOT NULL
              AND colocator IS NOT NULL AND colocator NOT LIKE 'BOGUS:%' AND colocator NOT LIKE 'FA:%'
        ), busy AS (
            SELECT colocator, count(*) AS n FROM addr GROUP BY 1 HAVING count(*) >= {SHARED_ADDRESS_MIN}
        )
        SELECT a.ein AS subject_ein, NULL AS related_ein,
               to_json({{colocator: a.colocator, eins_at_location: b.n}})::VARCHAR AS evidence,
               a.colocator AS id_part
        FROM addr a JOIN busy b USING (colocator)
    """, run_id)


def signal_grant_cycles(conn, run_id):
    conn.execute("""
        CREATE OR REPLACE TEMP TABLE _edges AS
        SELECT DISTINCT filer_ein AS src, recipient_ein_resolved AS dst
        FROM GrantRecipientEin
        WHERE recipient_ein_resolved IS NOT NULL AND length(recipient_ein_resolved) = 9
          AND recipient_ein_resolved <> filer_ein
    """)
    conn.execute("""
        CREATE OR REPLACE TEMP TABLE _cycles AS
        SELECT [e1.src, e1.dst] AS path FROM _edges e1
        JOIN _edges e2 ON e2.src = e1.dst AND e2.dst = e1.src
        WHERE e1.src < e1.dst
        UNION ALL
        SELECT [e1.src, e1.dst, e2.dst] FROM _edges e1
        JOIN _edges e2 ON e2.src = e1.dst
        JOIN _edges e3 ON e3.src = e2.dst AND e3.dst = e1.src
        WHERE e1.src < e1.dst AND e1.src < e2.dst AND e2.dst <> e1.dst
    """)
    _insert(conn, "GRANT_CYCLE", """
        SELECT unnest(path) AS subject_ein, NULL AS related_ein,
               to_json({path: path, length: len(path)})::VARCHAR AS evidence,
               array_to_string(path, '>') AS id_part
        FROM _cycles
    """, run_id)


def signal_filing_oddities(conn, run_id):
    _insert(conn, "ROUND_GRANTS", """
        SELECT filer_ein AS subject_ein, NULL AS related_ein,
               to_json({tax_year: tax_year, grants: n, whole_thousands: r})::VARCHAR AS evidence,
               CAST(tax_year AS VARCHAR) AS id_part
        FROM (SELECT filer_ein, tax_year, count(*) AS n,
                     count(*) FILTER (WHERE grant_amt > 0 AND grant_amt % 1000 = 0) AS r
              FROM Grants WHERE grant_amt IS NOT NULL GROUP BY 1, 2)
        WHERE n >= 10 AND r >= 0.95 * n
    """, run_id)
    _insert(conn, "REPEATED_GRANT_AMOUNT", """
        SELECT filer_ein AS subject_ein, NULL AS related_ein,
               to_json({tax_year: tax_year, amount: grant_amt, recipients: n})::VARCHAR AS evidence,
               tax_year || ':' || grant_amt AS id_part
        FROM (SELECT filer_ein, tax_year, grant_amt, count(DISTINCT grantee_name) AS n
              FROM Grants WHERE grant_amt >= 10000 GROUP BY 1, 2, 3)
        WHERE n >= 10
    """, run_id)
    _insert(conn, "NAME_CHANGE", """
        SELECT ein AS subject_ein, NULL AS related_ein,
               to_json({names: list(DISTINCT filer_name ORDER BY filer_name),
                        years: list(DISTINCT tax_year ORDER BY tax_year)})::VARCHAR AS evidence,
               NULL AS id_part
        FROM CharityNameKeys WHERE name_key IS NOT NULL
        GROUP BY ein HAVING count(DISTINCT name_key) > 1
    """, run_id)
    _insert(conn, "ADDRESS_CHANGE", """
        SELECT ein AS subject_ein, NULL AS related_ein,
               to_json({locations: list(DISTINCT colocator ORDER BY colocator)})::VARCHAR AS evidence,
               NULL AS id_part
        FROM Charities WHERE colocator IS NOT NULL AND colocator NOT LIKE 'BOGUS:%'
        GROUP BY ein HAVING count(DISTINCT colocator) >= 3
    """, run_id)
    _insert(conn, "MISSING_GRANT_SCHEDULE", """
        SELECT c.ein AS subject_ein, NULL AS related_ein,
               to_json({tax_year: c.tax_year, form: c.form_type, grants_reported: c.grants_to_others,
                        xml_name: c.xml_name})::VARCHAR AS evidence,
               c.xml_name AS id_part
        FROM Charities c
        WHERE c.grants_to_others > 0
          AND NOT EXISTS (SELECT 1 FROM Grants g WHERE g.filer_ein = c.ein AND g.tax_year = c.tax_year)
    """, run_id)
    if _has_table(conn, "IrsRevocations") and conn.execute("SELECT count(*) FROM IrsRevocations").fetchone()[0]:
        _insert(conn, "REVOKED_STILL_FILING", """
            SELECT r.ein AS subject_ein, NULL AS related_ein,
                   to_json({revoked: r.revocation_date, reinstated: r.reinstatement_date,
                            later_filing_years: list(DISTINCT c.tax_year ORDER BY c.tax_year)})::VARCHAR AS evidence,
                   NULL AS id_part
            FROM IrsRevocations r JOIN Charities c ON c.ein = r.ein
            WHERE r.revocation_date IS NOT NULL AND c.tax_year > year(r.revocation_date)
              AND (r.reinstatement_date IS NULL OR r.reinstatement_date > make_date(c.tax_year, 12, 31))
            GROUP BY r.ein, r.revocation_date, r.reinstatement_date
        """, run_id)


REVOCATION_COLUMNS = ("ein", "legal_name", "dba_name", "address", "city", "state", "zip_code", "country",
                      "exemption_type", "revocation_date", "posting_date", "reinstatement_date")


def _parse_date(text):
    text = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def load_revocations(conn, path):
    """Load the IRS automatic revocation list (pipe-delimited, no header). Replaces the previous load."""
    rows = []
    with open(path, newline="", encoding="latin-1") as fh:
        for rec in csv.reader(fh, delimiter="|"):
            if len(rec) < len(REVOCATION_COLUMNS):
                continue
            r = dict(zip(REVOCATION_COLUMNS, (v.strip() for v in rec)))
            rows.append((r["ein"], r["legal_name"], r["dba_name"], r["city"], r["state"], r["zip_code"],
                         r["country"], r["exemption_type"], _parse_date(r["revocation_date"]),
                         _parse_date(r["posting_date"]), _parse_date(r["reinstatement_date"]),
                         os.path.basename(path)))
    conn.execute("DELETE FROM IrsRevocations")
    conn.executemany("INSERT INTO IrsRevocations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def run_signals(conn, run_id=None, revocation_path=None):
    run_id = run_id or datetime.now().strftime("signals-%Y%m%dT%H%M%S")
    revocation_path = revocation_path or os.environ.get("IRS_REVOCATION_PATH")
    if revocation_path and os.path.exists(revocation_path):
        load_revocations(conn, revocation_path)
    conn.execute("DELETE FROM Signals")
    build_org_profiles(conn)
    signal_lookalikes(conn, run_id)
    signal_shared_address(conn, run_id)
    signal_grant_cycles(conn, run_id)
    signal_filing_oddities(conn, run_id)
    return dict(conn.execute("SELECT signal_code, count(*) FROM Signals GROUP BY 1 ORDER BY 1").fetchall())


if __name__ == "__main__":
    import json
    import sys
    from db_open import open_db
    from review_schema import ensure_review_schema
    con = open_db(sys.argv[1], write=True)
    ensure_review_schema(con)
    print(json.dumps(run_signals(con), indent=2))
