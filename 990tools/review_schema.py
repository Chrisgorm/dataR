#!/usr/bin/env python3
"""
review_schema.py - tables and views for review, linking and signals.

Everything here is additive and safe to run on every start: tables use
IF NOT EXISTS, and views and macros are replaced.

    ReviewItems      rows that do not conform, with a reason code (round 2)
    ReviewQueue      view: every review row from every source in one shape
    EinChecks        view: every EIN that fails validate_ein, value as filed
    StepCounts       row counts before and after each pipeline step
    FecFiles         each FEC file the fec step tried: loaded, or missing and why
    RecordLinks      record-to-record links with rule, score and evidence
    EntityGroups     connected groups built from accepted links
    Signals          lookalike and filing flags with their evidence
    EntityScores     view: combined flag weight per EIN, with reasons
    IrsRevocations   the IRS automatic revocation list, when loaded
"""

import hashlib
import json

# Same list as parse_utils.validate_ein. A spec in test_review_schema.py holds them equal.
VALID_EIN_PREFIXES = (
    '01', '02', '03', '04', '05', '06', '11', '13', '14', '16', '20', '21', '22', '23', '24', '25', '26', '27',
    '30', '31', '32', '33', '34', '35', '36', '37', '38', '39', '40', '41', '42', '43', '44', '45', '46', '47', '48', '49',
    '50', '51', '52', '53', '54', '55', '56', '57', '58', '59', '60', '61', '62', '63', '64', '65', '66', '67', '68', '69',
    '71', '72', '73', '74', '75', '76', '77', '78', '79', '80', '81', '82', '83', '84', '85', '86', '87', '88', '90', '91',
    '92', '93', '94', '95', '98',
)

SOURCE_KEY_TABLES = ("Grants", "Officers", "Contractors", "PoliticalContributions")

# recipient_ein is a working key that grant_match overwrites. These keep what was filed
# and which step inferred the rest.
GRANT_EIN_COLUMNS = ("recipient_ein_filed", "recipient_ein_match", "recipient_ein_source")

# Words dropped from an organization name before comparing. FOUNDATION and FUND
# are deliberately not here: "X Foundation" and "X Fund" are often different EINs.
ORG_NAME_NOISE = ("THE", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY",
                  "LLC", "LTD", "LIMITED")
PERSON_NAME_NOISE = ("JR", "SR", "II", "III", "IV", "MR", "MRS", "MS", "DR", "ESQ", "PHD", "MD", "CPA")

TABLES_DDL = """
CREATE TABLE IF NOT EXISTS ReviewItems (
    review_id VARCHAR PRIMARY KEY,
    source_step VARCHAR NOT NULL,
    record_type VARCHAR NOT NULL,
    record_key VARCHAR,
    xml_name VARCHAR,
    ein VARCHAR,
    field_name VARCHAR,
    raw_value VARCHAR,
    reason_code VARCHAR NOT NULL,
    detail VARCHAR,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_review_items_reason ON ReviewItems(reason_code);

CREATE TABLE IF NOT EXISTS FecFiles (
    cycle INTEGER NOT NULL,
    file_type VARCHAR NOT NULL,
    zip_name VARCHAR,
    status VARCHAR NOT NULL,
    reason VARCHAR,
    detail VARCHAR,
    rows_loaded BIGINT,
    run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (cycle, file_type)
);

CREATE TABLE IF NOT EXISTS StepCounts (
    run_id VARCHAR NOT NULL,
    step VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    rows_before BIGINT,
    rows_after BIGINT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS RecordLinks (
    link_id VARCHAR PRIMARY KEY,
    link_type VARCHAR NOT NULL,
    a_kind VARCHAR NOT NULL,
    a_key VARCHAR NOT NULL,
    b_kind VARCHAR NOT NULL,
    b_key VARCHAR NOT NULL,
    rule VARCHAR NOT NULL,
    score DOUBLE,
    status VARCHAR NOT NULL,
    evidence VARCHAR,
    reviewer_decision VARCHAR,
    run_id VARCHAR,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_links_a ON RecordLinks(a_key);
CREATE INDEX IF NOT EXISTS idx_links_b ON RecordLinks(b_key);

CREATE TABLE IF NOT EXISTS EntityGroups (
    group_type VARCHAR NOT NULL,
    group_id VARCHAR NOT NULL,
    member_kind VARCHAR NOT NULL,
    member_key VARCHAR NOT NULL,
    group_size INTEGER,
    run_id VARCHAR
);

CREATE TABLE IF NOT EXISTS Signals (
    signal_id VARCHAR PRIMARY KEY,
    signal_code VARCHAR NOT NULL,
    subject_ein VARCHAR NOT NULL,
    related_ein VARCHAR,
    weight DOUBLE NOT NULL,
    evidence VARCHAR,
    run_id VARCHAR,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_signals_subject ON Signals(subject_ein);

CREATE TABLE IF NOT EXISTS IrsRevocations (
    ein VARCHAR NOT NULL,
    legal_name VARCHAR,
    dba_name VARCHAR,
    city VARCHAR,
    state VARCHAR,
    zip_code VARCHAR,
    country VARCHAR,
    exemption_type VARCHAR,
    revocation_date DATE,
    posting_date DATE,
    reinstatement_date DATE,
    source_file VARCHAR
);
"""


def reset_matched_eins(conn):
    """Put recipient_ein back to what was filed wherever grant_match filled it in.

    The matching steps treat recipient_ein as known. Without this, a second run spreads
    the first run's guesses and synthetic ids to other grants as if they were filed.
    NULL, not '': grant_match only fills in NULL."""
    conn.execute("UPDATE Grants SET recipient_ein = nullif(recipient_ein_filed, ''), recipient_ein_match = NULL "
                 "WHERE recipient_ein_match IS NOT NULL")


def _sql_list(words):
    return "|".join(words)


def macros_ddl():
    prefixes = ", ".join(f"'{p}'" for p in VALID_EIN_PREFIXES)
    return f"""
CREATE OR REPLACE MACRO org_name_key(s) AS
    nullif(trim(regexp_replace(
        regexp_replace(
            regexp_replace(replace(replace(strip_accents(upper(coalesce(s, ''))), '''', ''), '&', ' AND '),
                           '[^A-Z0-9 ]', ' ', 'g'),
            '\\b({_sql_list(ORG_NAME_NOISE)})\\b', ' ', 'g'),
        '\\s+', ' ', 'g')), '');

CREATE OR REPLACE MACRO person_name_key(first_name, last_name) AS
    nullif(trim(
        split_part(trim(regexp_replace(strip_accents(upper(coalesce(first_name, ''))), '[^A-Z ]', ' ', 'g')), ' ', 1)
        || ' ' ||
        trim(regexp_replace(
            regexp_replace(
                regexp_replace(replace(strip_accents(upper(coalesce(last_name, ''))), '''', ''), '[^A-Z ]', ' ', 'g'),
                '\\b({_sql_list(PERSON_NAME_NOISE)})\\b', ' ', 'g'),
            '\\s+', ' ', 'g'))), '');

-- NULL when the EIN is acceptable or absent; otherwise the reason it is not.
CREATE OR REPLACE MACRO ein_problem(e) AS
    CASE
        WHEN e IS NULL OR trim(e) = '' THEN NULL
        WHEN length(e) > 9 AND starts_with(e, '70') THEN NULL
        WHEN NOT regexp_full_match(e, '[0-9]{{9}}') THEN 'EIN_FORMAT'
        WHEN e = '000000000' THEN 'EIN_ZERO'
        WHEN left(e, 2) NOT IN ({prefixes}) THEN 'EIN_PREFIX'
        ELSE NULL
    END;
"""


VIEWS_DDL = """
CREATE OR REPLACE VIEW CharityNameKeys AS
SELECT charity_id, ein, tax_year, xml_name, filer_name, org_name_key(filer_name) AS name_key
FROM Charities;

CREATE OR REPLACE VIEW OfficerNameKeys AS
SELECT o.officer_id, o.source_key, o.charity_id, c.ein, o.tax_year, o.first_name, o.last_name,
       o.compensation, o.colocator, o.loose_colocator,
       person_name_key(o.first_name, o.last_name) AS name_key
FROM Officers o
LEFT JOIN Charities c ON c.charity_id = o.charity_id;

CREATE OR REPLACE VIEW EinChecks AS
SELECT 'charity' AS record_type, xml_name AS record_key, xml_name, ein, 'ein' AS field_name,
       ein AS raw_value, ein_problem(ein) AS reason_code
FROM Charities WHERE ein_problem(ein) IS NOT NULL
UNION ALL
SELECT 'grant', coalesce(source_key, CAST(grant_id AS VARCHAR)), split_part(source_key, '#', 1), filer_ein,
       'recipient_ein', coalesce(recipient_ein_filed, recipient_ein),
       ein_problem(coalesce(recipient_ein_filed, recipient_ein))
FROM Grants WHERE ein_problem(coalesce(recipient_ein_filed, recipient_ein)) IS NOT NULL
UNION ALL
SELECT 'contractor', coalesce(source_key, CAST(contractor_id AS VARCHAR)), split_part(source_key, '#', 1), filer_ein,
       'ein', ein, ein_problem(ein)
FROM Contractors WHERE ein_problem(ein) IS NOT NULL
UNION ALL
SELECT 'political_contribution', coalesce(source_key, CAST(political_id AS VARCHAR)), split_part(source_key, '#', 1),
       filer_ein, 'recipient_ein', recipient_ein, ein_problem(recipient_ein)
FROM PoliticalContributions WHERE ein_problem(recipient_ein) IS NOT NULL;

-- One accepted link per grant at most (entity_links.py guarantees it); the
-- filed EIN always wins when it is valid. recipient_ein is NOT the filed EIN once
-- grant_match has run. resolved_by 'unknown_legacy' is a row loaded before
-- recipient_ein_filed existed, where a filed and an inferred EIN look the same.
CREATE OR REPLACE VIEW GrantRecipientEin AS
WITH g AS (
    SELECT *,
           CASE WHEN length(recipient_ein_filed) = 9 AND ein_problem(recipient_ein_filed) IS NULL
                THEN recipient_ein_filed END AS ok_filed,
           CASE WHEN length(recipient_ein) = 9 AND ein_problem(recipient_ein) IS NULL
                     AND recipient_ein_filed IS NULL AND recipient_ein_match IS NULL
                THEN recipient_ein END AS ok_legacy,
           CASE WHEN length(recipient_ein) = 9 AND ein_problem(recipient_ein) IS NULL
                     AND recipient_ein_match NOT IN ('foreign', 'synthetic', 'geo_fallback')
                THEN recipient_ein END AS ok_matched,
           CASE WHEN length(recipient_ein_backfilled) = 9 AND ein_problem(recipient_ein_backfilled) IS NULL
                THEN recipient_ein_backfilled END AS ok_backfilled
    FROM Grants
)
SELECT g.grant_id, g.source_key, g.filer_ein, g.tax_year, g.grantee_name, g.grant_amt,
       g.recipient_ein AS recipient_ein_as_stored,
       g.recipient_ein_filed,
       coalesce(g.ok_filed, g.ok_legacy, l.b_key, g.ok_matched, g.ok_backfilled) AS recipient_ein_resolved,
       CASE
           WHEN g.ok_filed IS NOT NULL THEN 'filed'
           WHEN g.ok_legacy IS NOT NULL THEN 'unknown_legacy'
           WHEN l.b_key IS NOT NULL THEN 'link:' || l.rule
           WHEN g.ok_matched IS NOT NULL THEN g.recipient_ein_match
           WHEN g.ok_backfilled IS NOT NULL THEN coalesce(g.recipient_ein_source, 'legacy_backfill')
       END AS resolved_by
FROM g
LEFT JOIN RecordLinks l
  ON l.link_type = 'grant_recipient' AND l.status = 'accepted'
 AND coalesce(l.reviewer_decision, 'confirmed') <> 'rejected'
 AND l.a_key = coalesce(g.source_key, CAST(g.grant_id AS VARCHAR));

CREATE OR REPLACE VIEW ReviewQueue AS
SELECT 'amount' AS review_group, 'xml' AS source_step, record_type,
       CAST(record_id AS VARCHAR) AS record_key, xml_name, filer_ein AS ein, field_name,
       raw_text AS raw_value, status AS reason_code, NULL AS detail
FROM AmountReviews
UNION ALL
SELECT 'filing', 'xml', 'xml_file', CAST(xml_id AS VARCHAR), filename, ein, NULL, NULL,
       CASE
           WHEN error_message LIKE 'NO_EIN%' THEN 'NO_EIN'
           WHEN error_message LIKE 'UNSUPPORTED_FORM%' THEN 'UNSUPPORTED_FORM'
           WHEN error_message LIKE 'ZIP_MISSING%' THEN 'ZIP_MISSING'
           ELSE 'PARSE_ERROR'
       END,
       left(error_message, 500)
FROM XmlFiles
WHERE processed AND error_message IS NOT NULL AND error_message <> 'success'
UNION ALL
SELECT 'ein', 'view', record_type, record_key, xml_name, ein, field_name, raw_value, reason_code, NULL
FROM EinChecks
UNION ALL
SELECT 'link', 'link', a_kind, a_key, NULL, NULL, link_type, b_key, 'LINK_' || upper(rule), evidence
FROM RecordLinks
WHERE status = 'review' AND reviewer_decision IS NULL
UNION ALL
SELECT 'fec', 'fec', 'fec_file', CAST(cycle AS VARCHAR) || ':' || file_type, zip_name, NULL, NULL, NULL,
       'FEC_YEAR_MISSING', reason || CASE WHEN detail IS NULL OR detail = '' THEN '' ELSE ': ' || detail END
FROM FecFiles
WHERE status = 'missing'
UNION ALL
SELECT 'other', source_step, record_type, record_key, xml_name, ein, field_name, raw_value, reason_code, detail
FROM ReviewItems;

-- A name match alone is not evidence of anything: NEAR_NAME only counts when
-- the same EIN has at least one other kind of signal.
CREATE OR REPLACE VIEW EntityScores AS
WITH per_code AS (
    SELECT subject_ein, signal_code, max(weight) AS weight, count(*) AS n
    FROM Signals GROUP BY subject_ein, signal_code
), kinds AS (
    SELECT subject_ein, count(*) FILTER (WHERE signal_code <> 'NEAR_NAME') AS other_kinds
    FROM per_code GROUP BY subject_ein
)
SELECT p.subject_ein AS ein,
       sum(CASE WHEN p.signal_code = 'NEAR_NAME' AND k.other_kinds = 0 THEN 0 ELSE p.weight END) AS score,
       count(*) AS signal_kinds,
       string_agg(p.signal_code || ' x' || p.n, ', ' ORDER BY p.weight DESC, p.signal_code) AS reasons
FROM per_code p JOIN kinds k USING (subject_ein)
GROUP BY p.subject_ein;
"""


def missing_source_key_tables(conn):
    tables = {r[0].lower() for r in conn.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    have = {r[0].lower() for r in conn.execute(
        "SELECT table_name FROM duckdb_columns() WHERE column_name = 'source_key'").fetchall()}
    return [t for t in SOURCE_KEY_TABLES if t.lower() in tables and t.lower() not in have]


def missing_grant_ein_columns(conn):
    have = {r[0].lower() for r in conn.execute(
        "SELECT column_name FROM duckdb_columns() WHERE lower(table_name) = 'grants'").fetchall()}
    return [c for c in GRANT_EIN_COLUMNS if have and c not in have]


def ensure_review_schema(conn):
    """Called on every start, after the base schema exists.

    No ALTER here: DuckDB 1.5 cannot replay an ALTER TABLE from the WAL on a table
    with a function default such as uuidv7(), so an ALTER followed by a crash
    before CHECKPOINT leaves a database that will not open. The one-time ALTER is
    in migrate_nullable_amounts.py, which checkpoints.
    """
    missing = missing_source_key_tables(conn)
    if missing:
        raise RuntimeError(
            f"{', '.join(missing)} have no source_key column. "
            f"Run once: python migrate_nullable_amounts.py <database>"
        )
    missing = missing_grant_ein_columns(conn)
    if missing:
        raise RuntimeError(
            f"Grants has no {', '.join(missing)} column. "
            f"Run once: python migrate_nullable_amounts.py <database>"
        )
    conn.execute(TABLES_DDL)
    conn.execute(macros_ddl())
    conn.execute(VIEWS_DDL)


def stable_id(*parts) -> str:
    return hashlib.md5("|".join("" if p is None else str(p) for p in parts).encode("utf-8")).hexdigest()


REVIEW_COLUMNS = ("review_id", "source_step", "record_type", "record_key", "xml_name", "ein",
                  "field_name", "raw_value", "reason_code", "detail")


def review_row(source_step, record_type, reason_code, *, record_key=None, xml_name=None, ein=None,
               field_name=None, raw_value=None, detail=None, id_parts=None):
    """A ReviewItems row. id_parts makes the id stable, so a re-run does not duplicate it."""
    if isinstance(raw_value, (dict, list)):
        raw_value = json.dumps(raw_value, sort_keys=True)
    rid = stable_id(source_step, record_type, reason_code, *(id_parts or (record_key, xml_name, field_name, raw_value)))
    return (rid, source_step, record_type, record_key, xml_name, ein, field_name, raw_value, reason_code, detail)


def add_review_items(conn, rows):
    if not rows:
        return 0
    conn.executemany(
        f"INSERT INTO ReviewItems ({', '.join(REVIEW_COLUMNS)}) VALUES ({', '.join('?' * len(REVIEW_COLUMNS))}) "
        "ON CONFLICT (review_id) DO NOTHING",
        list(rows),
    )
    return len(rows)
