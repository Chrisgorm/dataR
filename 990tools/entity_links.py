#!/usr/bin/env python3
"""
entity_links.py - the "link" step: record-to-record links and the groups they form.

Nothing here edits a filed value. Every link is a row in RecordLinks with the
rule that made it, a score, the evidence, and a status:

    accepted   the rule's evidence is enough to use the link
    review     plausible, but needs a person (shows in ReviewQueue)
    stale      an earlier run made it and this run did not

A reviewer's decision goes in reviewer_decision ('confirmed' / 'rejected') and
is never overwritten by a re-run.

Rules
    grant_recipient / name_and_location   grantee name matches one EIN's name, same town
    grant_recipient / name_only           grantee name matches one EIN's name, nothing else
    grant_recipient / name_ambiguous      grantee name matches several EINs
    same_person / name_plus_evidence      same officer name at two EINs, plus a shared town,
                                          a grant between them, or another shared officer
    same_person / name_only               same officer name at two EINs, nothing else
    shared_officers / two_or_more         two EINs share at least two officers

A name shared by more than MAX_ORGS_PER_NAME organizations is too common to link
on and is skipped.
"""

import json
from datetime import datetime

from review_schema import stable_id

MAX_ORGS_PER_NAME = 25
MAX_GRANT_CANDIDATES = 10
MIN_NAME_KEY_LEN = 6


def _upsert_links(conn, select_sql, run_id):
    """select_sql yields link_type, a_kind, a_key, b_kind, b_key, rule, score, status, evidence."""
    conn.execute(f"""
        INSERT INTO RecordLinks (link_id, link_type, a_kind, a_key, b_kind, b_key, rule, score, status,
                                 evidence, run_id)
        SELECT md5(link_type || '|' || a_key || '|' || b_key), link_type, a_kind, a_key, b_kind, b_key,
               rule, score, status, evidence, ? FROM ({select_sql})
        ON CONFLICT (link_id) DO UPDATE SET
            rule = excluded.rule, score = excluded.score, status = excluded.status,
            evidence = excluded.evidence, run_id = excluded.run_id, updated_at = now()
    """, [run_id])


def _org_registry(conn):
    has_bmf = conn.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'IrsBmf'").fetchone()[0]
    bmf = """
        UNION ALL
        SELECT b.ein, org_name_key(b.name), a.loose_colocator, 'bmf'
        FROM IrsBmf b LEFT JOIN Addresses a ON a.owner_id = b.irsbmf_id AND a.address_type = 'bmf'
    """ if has_bmf else ""
    conn.execute(f"""
        CREATE OR REPLACE TEMP TABLE _org_names AS
        SELECT DISTINCT ein, name_key, loose_colocator, src FROM (
            SELECT ein, org_name_key(filer_name) AS name_key, loose_colocator, 'charity' AS src FROM Charities
            {bmf}
        )
        WHERE ein_problem(ein) IS NULL AND length(ein) = 9 AND length(name_key) >= {MIN_NAME_KEY_LEN}
    """)


def link_grant_recipients(conn, run_id):
    _org_registry(conn)
    conn.execute(f"""
        CREATE OR REPLACE TEMP TABLE _grant_cands AS
        WITH open_grants AS (
            SELECT coalesce(source_key, CAST(grant_id AS VARCHAR)) AS gkey, grantee_name,
                   org_name_key(grantee_name) AS name_key, loose_colocator, recipient_ein_backfilled
            FROM Grants
            -- grant_match overwrites recipient_ein, so ask what was filed.
            WHERE NOT coalesce(length(coalesce(recipient_ein_filed, recipient_ein)) = 9
                               AND ein_problem(coalesce(recipient_ein_filed, recipient_ein)) IS NULL, false)
        ), cands AS (
            SELECT g.gkey, g.grantee_name, g.name_key, g.recipient_ein_backfilled, o.ein,
                   bool_or(g.loose_colocator IS NOT NULL AND g.loose_colocator = o.loose_colocator) AS same_town,
                   string_agg(DISTINCT o.src, ',') AS srcs
            FROM open_grants g JOIN _org_names o ON o.name_key = g.name_key
            GROUP BY ALL
        )
        SELECT *, count(*) OVER (PARTITION BY gkey) AS n_eins,
               count(*) FILTER (WHERE same_town) OVER (PARTITION BY gkey) AS n_town
        FROM cands
    """)
    _upsert_links(conn, f"""
        SELECT 'grant_recipient' AS link_type, 'grant' AS a_kind, gkey AS a_key, 'ein' AS b_kind, ein AS b_key,
               CASE WHEN n_eins = 1 AND same_town THEN 'name_and_location'
                    WHEN n_eins = 1 THEN 'name_only'
                    WHEN n_town = 1 AND same_town THEN 'name_and_location_among_several'
                    ELSE 'name_ambiguous' END AS rule,
               CASE WHEN n_eins = 1 AND same_town THEN 0.95
                    WHEN n_eins = 1 THEN 0.6
                    WHEN n_town = 1 AND same_town THEN 0.85
                    ELSE round(0.5 / n_eins, 3) END AS score,
               CASE WHEN (n_eins = 1 AND same_town) OR (n_town = 1 AND same_town)
                         THEN CASE WHEN recipient_ein_backfilled IS NOT NULL AND recipient_ein_backfilled <> ein
                                   THEN 'review' ELSE 'accepted' END
                    ELSE 'review' END AS status,
               to_json({{grantee_name: grantee_name, name_key: name_key, candidate_eins: n_eins,
                        same_town: same_town, matched_in: srcs,
                        legacy_backfill: recipient_ein_backfilled}})::VARCHAR AS evidence
        FROM _grant_cands
        WHERE n_eins <= {MAX_GRANT_CANDIDATES}
           OR (n_town = 1 AND same_town)
    """, run_id)


def link_people_and_orgs(conn, run_id):
    conn.execute("""
        CREATE OR REPLACE TEMP TABLE _people AS
        SELECT name_key, ein, min(coalesce(source_key, CAST(officer_id AS VARCHAR))) AS officer_key,
               list_distinct(list(loose_colocator) FILTER (WHERE loose_colocator IS NOT NULL)) AS towns
        FROM OfficerNameKeys
        WHERE name_key LIKE '% %' AND ein IS NOT NULL
        GROUP BY name_key, ein
    """)
    conn.execute(f"""
        CREATE OR REPLACE TEMP TABLE _person_pairs AS
        WITH freq AS (SELECT name_key, count(*) AS n_orgs FROM _people GROUP BY 1)
        SELECT a.name_key, a.ein AS ein_a, b.ein AS ein_b, a.officer_key AS key_a, b.officer_key AS key_b,
               len(list_intersect(a.towns, b.towns)) > 0 AS same_town, f.n_orgs
        FROM _people a
        JOIN _people b ON a.name_key = b.name_key AND a.ein < b.ein
        JOIN freq f ON f.name_key = a.name_key
        WHERE f.n_orgs <= {MAX_ORGS_PER_NAME}
    """)
    conn.execute("""
        CREATE OR REPLACE TEMP TABLE _org_pairs AS
        WITH grant_edges AS (
            SELECT DISTINCT least(filer_ein, recipient_ein_resolved) AS e1,
                            greatest(filer_ein, recipient_ein_resolved) AS e2
            FROM GrantRecipientEin WHERE recipient_ein_resolved IS NOT NULL
        )
        SELECT p.ein_a, p.ein_b, count(*) AS shared_people, bool_or(p.same_town) AS same_town,
               (ge.e1 IS NOT NULL) AS grant_tie, list(p.name_key ORDER BY p.name_key) AS names
        FROM _person_pairs p
        LEFT JOIN grant_edges ge ON ge.e1 = p.ein_a AND ge.e2 = p.ein_b
        GROUP BY p.ein_a, p.ein_b, ge.e1
    """)
    _upsert_links(conn, """
        SELECT 'same_person' AS link_type, 'officer' AS a_kind, p.key_a AS a_key, 'officer' AS b_kind, p.key_b AS b_key,
               CASE WHEN p.same_town OR o.grant_tie OR o.shared_people >= 2 THEN 'name_plus_evidence'
                    ELSE 'name_only' END AS rule,
               least(0.99, 0.4 + 0.2 * p.same_town::INT + 0.2 * o.grant_tie::INT
                     + 0.1 * least(o.shared_people - 1, 2)) AS score,
               CASE WHEN p.same_town OR o.grant_tie OR o.shared_people >= 2 THEN 'accepted' ELSE 'review' END AS status,
               to_json({name_key: p.name_key, ein_a: p.ein_a, ein_b: p.ein_b, same_town: p.same_town,
                        grant_between_orgs: o.grant_tie, officers_shared_by_orgs: o.shared_people,
                        orgs_with_this_name: p.n_orgs})::VARCHAR AS evidence
        FROM _person_pairs p JOIN _org_pairs o ON o.ein_a = p.ein_a AND o.ein_b = p.ein_b
    """, run_id)
    _upsert_links(conn, """
        SELECT 'shared_officers' AS link_type, 'ein' AS a_kind, ein_a AS a_key, 'ein' AS b_kind, ein_b AS b_key,
               CASE WHEN shared_people >= 2 THEN 'two_or_more' ELSE 'one_plus_grant' END AS rule,
               least(0.99, 0.3 + 0.15 * shared_people + 0.2 * grant_tie::INT) AS score,
               CASE WHEN shared_people >= 2 THEN 'accepted' ELSE 'review' END AS status,
               to_json({shared_people: shared_people, names: names, same_town: same_town,
                        grant_between_orgs: grant_tie})::VARCHAR AS evidence
        FROM _org_pairs
        WHERE shared_people >= 2 OR grant_tie
    """, run_id)


def mark_stale(conn, run_id, link_types=("grant_recipient", "same_person", "shared_officers")):
    conn.execute(f"""
        UPDATE RecordLinks SET status = 'stale', updated_at = now()
        WHERE run_id <> ? AND status <> 'stale'
          AND link_type IN ({', '.join('?' * len(link_types))})
    """, [run_id, *link_types])


def _components(edges):
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups = {}
    for x in parent:
        groups.setdefault(find(x), []).append(x)
    return groups


def build_groups(conn, run_id):
    """Connected components over accepted (or reviewer-confirmed) links, minus rejected ones."""
    usable = """(status = 'accepted' OR reviewer_decision = 'confirmed')
                AND coalesce(reviewer_decision, '') <> 'rejected'"""
    counts = {}
    for group_type, link_type, member_kind in (("person", "same_person", "officer"),
                                               ("organization", "shared_officers", "ein")):
        edges = conn.execute(
            f"SELECT a_key, b_key FROM RecordLinks WHERE link_type = ? AND {usable}", [link_type]
        ).fetchall()
        conn.execute("DELETE FROM EntityGroups WHERE group_type = ?", [group_type])
        rows = []
        for root, members in _components(edges).items():
            gid = stable_id(group_type, root)
            rows.extend((group_type, gid, member_kind, m, len(members), run_id) for m in sorted(members))
        if rows:
            conn.executemany("INSERT INTO EntityGroups VALUES (?, ?, ?, ?, ?, ?)", rows)
        counts[group_type] = len({r[1] for r in rows})
    return counts


def run_linking(conn, run_id=None):
    run_id = run_id or datetime.now().strftime("link-%Y%m%dT%H%M%S")
    link_grant_recipients(conn, run_id)
    link_people_and_orgs(conn, run_id)
    mark_stale(conn, run_id)
    groups = build_groups(conn, run_id)
    summary = dict(conn.execute("""
        SELECT link_type || '/' || status, count(*) FROM RecordLinks WHERE run_id = ? GROUP BY 1 ORDER BY 1
    """, [run_id]).fetchall())
    summary.update({f"groups/{k}": v for k, v in groups.items()})
    return summary


EXPORTS = {
    "record_links.tsv": "SELECT * FROM RecordLinks WHERE status <> 'stale' ORDER BY link_type, a_key",
    "entity_groups.tsv": "SELECT * FROM EntityGroups ORDER BY group_type, group_id, member_key",
    "signals.tsv": "SELECT * FROM Signals ORDER BY subject_ein, signal_code",
    "entity_scores.tsv": "SELECT * FROM EntityScores ORDER BY score DESC, ein",
    "review_queue.tsv": "SELECT * FROM ReviewQueue ORDER BY review_group, reason_code",
    "grant_recipients.tsv": "SELECT * FROM GrantRecipientEin ORDER BY filer_ein, tax_year, source_key",
}


def export_review_outputs(conn, out_dir):
    import os
    os.makedirs(out_dir, exist_ok=True)
    written = {}
    for name, sql in EXPORTS.items():
        path = os.path.join(out_dir, name)
        conn.execute(f"COPY ({sql}) TO '{path.replace(chr(39), chr(39) * 2)}' (HEADER, DELIMITER '\t')")
        written[name] = conn.execute(f"SELECT count(*) FROM ({sql})").fetchone()[0]
    return written


if __name__ == "__main__":
    import sys
    from db_open import open_db
    from review_schema import ensure_review_schema
    con = open_db(sys.argv[1], write=True)
    ensure_review_schema(con)
    print(json.dumps(run_linking(con), indent=2))
