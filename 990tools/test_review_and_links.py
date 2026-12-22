import json
import os
import re
import sys

import duckdb
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import entity_links
import review_schema
import signals
import step_counts
from parse_utils import validate_ein
from review_schema import VALID_EIN_PREFIXES, add_review_items, ensure_review_schema, review_row


def _schema(conn):
    sql = open(os.path.join(HERE, "schema_duckdb.sql")).read()
    conn.execute(sql.replace("{{US_ZIPS_PATH}}", os.path.join(HERE, "US_zips.txt.gz")))
    ensure_review_schema(conn)


@pytest.fixture(scope="module")
def base_db(tmp_path_factory):
    path = str(tmp_path_factory.mktemp("db") / "base.duckdb")
    conn = duckdb.connect(path)
    _schema(conn)
    conn.close()
    return path


@pytest.fixture
def db(base_db, tmp_path):
    path = tmp_path / "t.duckdb"
    path.write_bytes(open(base_db, "rb").read())
    conn = duckdb.connect(str(path))
    yield conn
    conn.close()


def charity(conn, ein, name, year=2023, receipts=None, colocator=None, loose=None, state=None, grants_to_others=None):
    cid = conn.execute("SELECT uuidv7()").fetchone()[0]
    conn.execute("""INSERT INTO Charities (charity_id, ein, tax_year, filer_name, receipt_amt, xml_name, colocator,
                    loose_colocator, grants_to_others, form_type) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '990')""",
                 [cid, ein, year, name, receipts, f"{ein}_{year}.xml", colocator, loose, grants_to_others])
    if state or colocator:
        conn.execute("""INSERT INTO Addresses (ein, name, state, colocator, loose_colocator, address_type)
                        VALUES (?, ?, ?, ?, ?, 'filer')""", [ein, name, state, colocator, loose])
    return cid


def officer(conn, cid, first, last, n, loose=None):
    conn.execute("""INSERT INTO Officers (charity_id, first_name, last_name, compensation, tax_year, loose_colocator,
                    source_key) VALUES (?, ?, ?, 0, 2023, ?, ?)""", [cid, first, last, loose, f"{cid}#officer#{n}"])


def grant(conn, filer, name, recipient_ein=None, amt=1000.0, loose=None, key=None, year=2023):
    """A grant as parsed: recipient_ein is what the filing said."""
    conn.execute("""INSERT INTO Grants (filer_ein, filer_name, grantee_name, recipient_ein, recipient_ein_filed,
                    grant_amt, tax_year, loose_colocator, source_key) VALUES (?, 'F', ?, ?, ?, ?, ?, ?, ?)""",
                 [filer, name, recipient_ein, recipient_ein or "", amt, year, loose, key])


# --- review (3, 5, 9, 13) -------------------------------------------------

def test_ein_prefix_list_matches_validate_ein():
    for p in (f"{i:02d}" for i in range(100)):
        assert (p in VALID_EIN_PREFIXES) == validate_ein(p + "1234567")[0]


def test_review_queue_collects_every_kind(db):
    cid = charity(db, "530196605", "GOOD ORG")
    grant(db, "530196605", "SOMEONE", recipient_ein="12-345", key="x#grant#0")
    db.execute("""INSERT INTO XmlFiles (zip_id, filename, internal_path, processed, error_message)
                  VALUES (uuidv7(), 'a.xml', 'a.xml', TRUE, 'NO_EIN: filer EIN not readable')""")
    db.execute("""INSERT INTO XmlFiles (zip_id, filename, internal_path, processed, error_message)
                  VALUES (uuidv7(), 'b.xml', 'b.xml', TRUE, 'success')""")
    db.execute("""INSERT INTO AmountReviews VALUES (uuidv7(), 'x', '530196605', 2023, 'grant', NULL,
                  'grant_amt', 'see attached', NULL, 'UNREADABLE', now())""")
    add_review_items(db, [review_row("fec", "fec_committees", "FEC_BLANK_KEY", record_key="f:2",
                                     raw_value={"CMTE_ID": ""}, id_parts=("fec_committees", 2024, 2))])
    got = set(db.execute("SELECT review_group, reason_code FROM ReviewQueue").fetchall())
    assert got == {("ein", "EIN_FORMAT"), ("filing", "NO_EIN"), ("amount", "UNREADABLE"),
                   ("other", "FEC_BLANK_KEY")}
    # the value is shown as filed, not cleaned
    assert db.execute("SELECT raw_value FROM EinChecks").fetchone()[0] == "12-345"


def test_review_items_are_not_duplicated_on_rerun(db):
    row = review_row("fec", "fec_committees", "FEC_BLANK_KEY", raw_value={"a": 1}, id_parts=("t", 2024, 7))
    add_review_items(db, [row])
    add_review_items(db, [row])
    assert db.execute("SELECT count(*) FROM ReviewItems").fetchone()[0] == 1


# --- keys (11) --------------------------------------------------------------

def test_source_keys_follow_parse_order():
    from models import Charity, Grant, Officer
    from pending_database_context import PendingDatabaseContext
    ctx = PendingDatabaseContext()
    ctx.addObjectToDatabase(Charity(ein="530196605", tax_year=2023, form_type="990", xml_name="f.xml"))
    g1, g2, o1 = Grant(grantee_name="A"), Grant(grantee_name="B"), Officer(first_name="A", last_name="B")
    for obj in (g1, g2, o1):
        ctx.addObjectToDatabase(obj)
    assert (g1.source_key, g2.source_key, o1.source_key) == ("f.xml#grant#0", "f.xml#grant#1", "f.xml#officer#0")


def test_ensure_review_schema_is_repeatable(db):
    ensure_review_schema(db)
    cols = {r[0] for r in db.execute("SELECT column_name FROM duckdb_columns() WHERE table_name = 'Grants'").fetchall()}
    assert "source_key" in cols


# --- counts (14) --------------------------------------------------------------

def test_a_step_that_loses_core_rows_stops_the_run(db):
    with pytest.raises(step_counts.TableShrankError):
        step_counts.record_step(_Ops(db), "r", "match", {"Grants": 10}, {"Grants": 9})
    step_counts.record_step(_Ops(db), "r", "fec", {"Addresses": 10}, {"Addresses": 4}, log_warning=lambda m: None)
    assert db.execute("SELECT count(*) FROM StepCounts").fetchone()[0] == 2


def test_counting_rows_leaves_the_database_free_for_the_next_step(db):
    charity(db, "131111111", "Org")
    db.execute("CHECKPOINT")
    reader = db.cursor()
    step_counts.count_tables(_Ops(reader))
    db.execute("BEGIN; UPDATE Charities SET filer_name = 'New'; COMMIT")
    db.execute("CHECKPOINT")
    db.execute("CREATE INDEX idx_t ON Charities(filer_name)")


def test_swap_refuses_a_rebuild_that_lost_a_column_or_row(db):
    grant(db, "530196605", "A", key="k#grant#0")
    grant(db, "530196605", "B", key="k#grant#1")
    db.execute("CREATE TABLE Grants_rebuild AS SELECT * EXCLUDE (source_key) FROM Grants")
    with pytest.raises(step_counts.TableShrankError, match="source_key"):
        step_counts.swap_rebuilt_table(_Ops(db), "Grants", "Grants_rebuild")
    db.execute("DROP TABLE Grants_rebuild")
    db.execute("CREATE TABLE Grants_rebuild AS SELECT * FROM Grants LIMIT 1")
    with pytest.raises(step_counts.TableShrankError):
        step_counts.swap_rebuilt_table(_Ops(db), "Grants", "Grants_rebuild")
    assert db.execute("SELECT count(*) FROM Grants").fetchone()[0] == 2


class _Ops:
    def __init__(self, conn):
        self.conn = conn

    def execute_query(self, sql, params=None):
        return self.conn.execute(sql, params or [])


# --- links and groups (10, 12, 15, 16) ---------------------------------------

def test_name_keys(db):
    q = lambda sql: db.execute(sql).fetchone()[0]
    assert q("SELECT org_name_key('The Nature Conservancy, Inc.')") == "NATURE CONSERVANCY"
    assert q("SELECT org_name_key('Ford Foundation')") != q("SELECT org_name_key('Ford Fund')")
    assert q("SELECT person_name_key('John Q.', 'Smith Jr.')") == "JOHN SMITH"


def test_grant_recipient_links(db):
    charity(db, "131111111", "Helping Hands Society", loose="LL:40.5:-74.0")
    charity(db, "132222222", "Common Name Group")
    charity(db, "133333333", "Common Name Group, Inc.")
    grant(db, "530196605", "HELPING HANDS SOCIETY INC", loose="LL:40.5:-74.0", key="g#grant#0")
    grant(db, "530196605", "Common Name Group", key="g#grant#1")
    grant(db, "530196605", "Helping Hands Society", recipient_ein="131111111", key="g#grant#2")
    entity_links.run_linking(db, "run1")
    links = {(a, b): (rule, status) for a, b, rule, status in db.execute(
        "SELECT a_key, b_key, rule, status FROM RecordLinks WHERE link_type = 'grant_recipient'").fetchall()}
    assert links[("g#grant#0", "131111111")] == ("name_and_location", "accepted")
    assert links[("g#grant#1", "132222222")][1] == "review"
    assert ("g#grant#2", "131111111") not in links  # filed EIN needs no link
    resolved = dict(db.execute("SELECT source_key, resolved_by FROM GrantRecipientEin").fetchall())
    assert resolved == {"g#grant#0": "link:name_and_location", "g#grant#1": None, "g#grant#2": "filed"}
    # the filed column is untouched
    assert db.execute("SELECT count(*) FROM Grants WHERE recipient_ein IS NULL").fetchone()[0] == 2


def test_inferred_eins_are_not_called_filed(db):
    rows = {  # recipient_ein, as filed, match rule -> resolved EIN, resolved_by
        "g#grant#0": ("132222222", "131111111", "authoritative", "131111111", "filed"),
        "g#grant#1": ("132222222", "", "authoritative", "132222222", "authoritative"),
        "g#grant#2": ("700000001", "", "synthetic", None, None),
        "g#grant#3": ("132222222", None, None, "132222222", "unknown_legacy"),
        "g#grant#4": ("132222222", "", "geo_fallback", None, None),
    }
    for key, (ein, filed, rule, _, _) in rows.items():
        grant(db, "530196605", "Some Grantee", key=key)
        db.execute("UPDATE Grants SET recipient_ein = ?, recipient_ein_filed = ?, recipient_ein_match = ? "
                   "WHERE source_key = ?", [ein, filed, rule, key])
    got = {k: (e, by) for k, e, by in db.execute(
        "SELECT source_key, recipient_ein_resolved, resolved_by FROM GrantRecipientEin").fetchall()}
    assert got == {k: v[3:] for k, v in rows.items()}
    # a rerun of the matching steps starts from what was filed
    review_schema.reset_matched_eins(db)
    assert db.execute("SELECT recipient_ein FROM Grants ORDER BY source_key").fetchall() == [
        ("131111111",), (None,), (None,), ("132222222",), (None,)]


def test_backfilled_synthetic_ids_are_not_eins(db):
    grant(db, "530196605", "Some Grantee", key="g#grant#0")
    db.execute("UPDATE Grants SET recipient_ein_backfilled = '70' || repeat('3', 128), recipient_ein_source = 'name'")
    assert db.execute("SELECT recipient_ein_resolved, resolved_by FROM GrantRecipientEin").fetchone() == (None, None)


def test_people_linked_across_orgs_only_with_more_evidence(db):
    a = charity(db, "131111111", "Org A")
    b = charity(db, "132222222", "Org B")
    c = charity(db, "134444444", "Org C")
    d = charity(db, "135555555", "Org D")
    for n, (first, last) in enumerate([("John", "Smith"), ("Mary", "Jones")]):
        officer(db, a, first, last, n)
        officer(db, b, first.upper(), last.upper() + " Jr.", n)
    officer(db, c, "Pat", "Lee", 0)
    officer(db, d, "Pat", "Lee", 0)
    summary = entity_links.run_linking(db, "run1")
    rows = db.execute("SELECT link_type, rule, status, evidence FROM RecordLinks ORDER BY ALL").fetchall()
    people = [r for r in rows if r[0] == "same_person"]
    assert sorted((r[1], r[2]) for r in people) == [
        ("name_only", "review"), ("name_plus_evidence", "accepted"), ("name_plus_evidence", "accepted")]
    orgs = [r for r in rows if r[0] == "shared_officers"]
    assert [(r[1], r[2]) for r in orgs] == [("two_or_more", "accepted")]
    assert json.loads(orgs[0][3])["shared_people"] == 2
    assert summary["groups/person"] == 2 and summary["groups/organization"] == 1
    members = db.execute("SELECT member_key FROM EntityGroups WHERE group_type = 'organization' ORDER BY 1").fetchall()
    assert members == [("131111111",), ("132222222",)]


def test_reviewer_decision_survives_a_rerun_and_rejects_a_group(db):
    a = charity(db, "131111111", "Org A")
    b = charity(db, "132222222", "Org B")
    for n, (first, last) in enumerate([("John", "Smith"), ("Mary", "Jones")]):
        officer(db, a, first, last, n)
        officer(db, b, first, last, n)
    entity_links.run_linking(db, "run1")
    db.execute("UPDATE RecordLinks SET reviewer_decision = 'rejected' WHERE link_type = 'shared_officers'")
    entity_links.run_linking(db, "run2")
    assert db.execute("SELECT reviewer_decision, run_id FROM RecordLinks WHERE link_type = 'shared_officers'"
                      ).fetchone() == ("rejected", "run2")
    assert db.execute("SELECT count(*) FROM EntityGroups WHERE group_type = 'organization'").fetchone()[0] == 0


def test_links_no_longer_produced_are_marked_stale(db):
    charity(db, "131111111", "Helping Hands Society")
    grant(db, "530196605", "Helping Hands Society", key="g#grant#0")
    entity_links.run_linking(db, "run1")
    db.execute("UPDATE Charities SET filer_name = 'Renamed Org'")
    entity_links.run_linking(db, "run2")
    assert db.execute("SELECT status FROM RecordLinks").fetchone()[0] == "stale"


# --- signals (17 to 24) -------------------------------------------------------

def test_lookalike_signals_and_score(db):
    big = charity(db, "530196605", "American Helping Society", receipts=3e9, state="DC")
    small = charity(db, "461234567", "American Helping Society Inc", receipts=10_000, state="FL")
    db.execute("""INSERT INTO IrsBmf (irsbmf_id, ein, name, ruling) VALUES
                  (uuidv7(), '530196605', 'AMERICAN HELPING SOCIETY', '190501'),
                  (uuidv7(), '461234567', 'AMERICAN HELPING SOCIETY INC', '202101')""")
    for i in range(10):
        charity(db, f"3{i}{i:07d}", f"Tenant {i}", colocator="LL:1.0:1.0", state="DE")
    out = signals.run_signals(db, "s1")
    assert out["NEAR_NAME"] == 1 and out["LOOKALIKE_NO_TIES"] == 1 and out["RECENT_RULING"] == 1
    assert out["SHARED_ADDRESS"] == 10
    ev = json.loads(db.execute("SELECT evidence FROM Signals WHERE signal_code = 'LOOKALIKE_NO_TIES'").fetchone()[0])
    assert ev["looks_like_ein"] == "530196605" and ev["shared_officers"] == 0
    score, reasons = db.execute("SELECT score, reasons FROM EntityScores WHERE ein = '461234567'").fetchone()
    assert score == 4.0 and "NEAR_NAME" in reasons


def test_name_match_alone_scores_zero(db):
    charity(db, "530196605", "American Helping Society", receipts=3e9, state="DC")
    charity(db, "461234567", "American Helping Society Inc", receipts=10_000_000, state="DC")
    signals.run_signals(db, "s1")
    assert db.execute("SELECT score FROM EntityScores WHERE ein = '461234567'").fetchone()[0] == 0


def test_grant_cycles_and_missing_schedule(db):
    for ein in ("131111111", "132222222", "133333333"):
        charity(db, ein, f"Org {ein}")
    grant(db, "131111111", "x", recipient_ein="132222222", key="a")
    grant(db, "132222222", "x", recipient_ein="133333333", key="b")
    grant(db, "133333333", "x", recipient_ein="131111111", key="c")
    charity(db, "134444444", "Reports Grants", grants_to_others=50_000)
    out = signals.run_signals(db, "s1")
    assert out["GRANT_CYCLE"] == 3
    assert out["MISSING_GRANT_SCHEDULE"] == 1
    path = json.loads(db.execute("SELECT evidence FROM Signals WHERE signal_code = 'GRANT_CYCLE' LIMIT 1").fetchone()[0])
    assert path["length"] == 3


def test_revocation_list(db, tmp_path):
    charity(db, "131111111", "Revoked Org", year=2022)
    f = tmp_path / "revoked.txt"
    f.write_text("131111111|REVOKED ORG||1 MAIN ST|TOWN|NY|10001|US|03|15-MAY-2019|08-JUN-2019|\n")
    out = signals.run_signals(db, "s1", revocation_path=str(f))
    assert out["REVOKED_STILL_FILING"] == 1


def test_exports(db, tmp_path):
    charity(db, "131111111", "Org")
    written = entity_links.export_review_outputs(db, str(tmp_path))
    assert set(written) == set(entity_links.EXPORTS)
    assert (tmp_path / "review_queue.tsv").read_text().startswith("review_group\t")


def test_old_database_is_migrated_and_survives_a_crash(tmp_path):
    import subprocess
    path = str(tmp_path / "old.duckdb")
    sql = open(os.path.join(HERE, "schema_duckdb.sql")).read()
    for column in ("source_key", "recipient_ein_filed", "recipient_ein_match", "recipient_ein_source"):
        sql = re.sub(rf"^    {column} VARCHAR,.*\n", "", sql, flags=re.M)
    conn = duckdb.connect(path)
    conn.execute(sql.replace("{{US_ZIPS_PATH}}", os.path.join(HERE, "US_zips.txt.gz")))
    with pytest.raises(RuntimeError, match="migrate_nullable_amounts"):
        ensure_review_schema(conn)
    conn.close()
    # exit without closing, as a killed run would
    subprocess.run([sys.executable, "-c",
                    "import os, sys, duckdb; sys.path.insert(0, sys.argv[1]);"
                    "from migrate_nullable_amounts import migrate; migrate(duckdb.connect(sys.argv[2])); os._exit(0)",
                    HERE, path], check=True, capture_output=True)
    conn = duckdb.connect(path)
    ensure_review_schema(conn)
    assert conn.execute("SELECT count(*) FROM ReviewQueue").fetchone()[0] == 0


def test_final_exports_write_every_row_with_the_browse_headers(db, tmp_path):
    from export_processor import CITATION_COLUMNS, FINAL_EXPORTS, TSVExporter
    charity(db, "131111111", "Org", year=2022)
    charity(db, "131111111", "Org", year=2023)
    for i in range(3):
        grant(db, "131111111", "Same Name", recipient_ein="132222222", amt=500.0, key=f"g#grant#{i}")
    exporter = TSVExporter.__new__(TSVExporter)
    exporter.db_ops, exporter.final_dir = _Ops(db), str(tmp_path)
    import logging
    exporter.logger = logging.getLogger("t")
    exporter.export_final_tsvs()
    for name in FINAL_EXPORTS:
        header = (tmp_path / name).read_text().splitlines()[0].split("\t")
        assert set(CITATION_COLUMNS) <= set(header), name
    grants = (tmp_path / "grants_latest.tsv").read_text().splitlines()
    assert grants[0].split("\t")[:4] == ["filer_ein", "filer_name", "grant_ein", "grant_amt"]
    assert len(grants) == 4  # identical rows are all kept
    charities = (tmp_path / "charities_latest.tsv").read_text().splitlines()
    assert len(charities) == 2 and charities[1].startswith("2023\t131111111")


def test_fec_rows_with_a_blank_key_go_to_review(db, tmp_path):
    from contextlib import contextmanager
    from fec_processor import FECProcessor

    class Ops:
        @contextmanager
        def acquire_write_conn(self):
            yield db

        def bulk_insert(self, objs, conn=None, commit_batches=True):
            for o in objs:
                if type(o).__name__ == "FecCommittee":
                    conn.execute("INSERT INTO fec_committees (id, fec_cmte_id, name, report_year) VALUES (?, ?, ?, ?)",
                                 [o.id, o.fec_cmte_id, o.name, o.report_year])

    fixed = tmp_path / "cm.fixed.txt"
    fixed.write_text("CMTE_ID|CMTE_NM|TRES_NM\nC001|FIRST PAC|A\n|NO ID PAC|B\nC002|SECOND PAC|C\n")
    proc = FECProcessor.__new__(FECProcessor)
    proc.db_ops = Ops()
    proc._prepare_fec_conn = lambda conn: None
    assert proc._promote_committees(2024, fixed) == 2
    proc._promote_committees(2024, fixed)  # a re-run adds no duplicate review row
    rows = db.execute("SELECT reason_code, record_key, raw_value FROM ReviewItems").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "FEC_BLANK_KEY" and rows[0][1] == "cm.fixed.txt:3"
    assert json.loads(rows[0][2])["CMTE_NM"] == "NO ID PAC"


def test_ratios_use_total_expenses_and_percentiles_rank_within_group(db):
    from percentile_calculator import PercentileCalculator
    for i, (comp, exp) in enumerate([(10.0, 100.0), (30.0, 100.0), (20.0, 100.0), (5.0, 0.0)]):
        db.execute("""INSERT INTO Charities (ein, tax_year, filer_name, xml_name, org_type, officer_comp, total_exp,
                      receipt_amt, total_assets, denominator, comp_pct)
                      VALUES (?, 2023, 'x', ?, '501(c)(3)', ?, ?, 400.0, 1000.0, 1400.0, 0.025)""",
                   [f"13111111{i}", f"{i}.xml", comp, exp])
    calc = PercentileCalculator.__new__(PercentileCalculator)
    calc.db_ops = _CommitOps(db)
    assert calc.compute_ratios() == 4
    assert calc.compute_ratios() == 0
    calc.compute_percentiles()
    rows = db.execute("SELECT officer_comp, denominator, comp_pct, grift_ratio, comp_ptile FROM Charities "
                      "ORDER BY officer_comp").fetchall()
    assert rows == [(5.0, 0.0, 0.0, 0.0, None), (10.0, 100.0, 10.0, 10.0, 0.0),
                    (20.0, 100.0, 20.0, 20.0, 100 / 3), (30.0, 100.0, 30.0, 30.0, 200 / 3)]


class _CommitOps(_Ops):
    def commit(self):
        pass


def test_a_missing_fec_file_is_listed_and_can_be_retried_alone(db, tmp_path, monkeypatch):
    from contextlib import contextmanager
    import fec_processor
    from fec_processor import FECProcessor
    from run_summary import summary_lines

    class Ops:
        @contextmanager
        def acquire_write_conn(self):
            yield db

        def bulk_insert(self, objs, conn=None, commit_batches=True):
            for o in objs:
                conn.execute("INSERT INTO fec_committees (id, fec_cmte_id, name, report_year) VALUES (?, ?, ?, ?)",
                             [o.id, o.fec_cmte_id, o.name, o.report_year])

    def offline(url, path):
        raise RuntimeError("HTTP 503")

    monkeypatch.setattr(fec_processor, "ensure_download", offline)
    proc = FECProcessor(Ops(), tmp_path, cycles=[2024])
    proc._prepare_fec_conn = lambda conn: None
    stats = proc.run()
    assert stats["missing_files"] == 5 and stats["rows_promoted"] == 0
    queue = db.execute("SELECT record_key, detail FROM ReviewQueue WHERE reason_code = 'FEC_YEAR_MISSING' "
                       "ORDER BY 1").fetchall()
    assert [k for k, _ in queue] == ["2024:cm", "2024:indiv", "2024:oppexp", "2024:oth", "2024:pas2"]
    assert queue[0][1].startswith("DOWNLOAD_FAILED: https://www.fec.gov/files/bulk-downloads/2024/cm24.zip")
    lines = summary_lines(db)
    assert lines[0] == "FEC files missing: 5 (review queue reason FEC_YEAR_MISSING)"
    assert any("FEC_MISSING_ONLY=1" in line for line in lines)

    # The retry touches only what is missing, and a file that loads leaves the queue.
    (tmp_path / "cm.txt").write_text("C001|FIRST PAC|A\n")
    tried = []

    def ensure(cfg, stats):
        tried.append(cfg.zip_name)
        if cfg.header_base != "cm":
            raise fec_processor.FecFileMissing("DOWNLOAD_FAILED", "still down")
        return tmp_path / "cm.txt"

    retry = FECProcessor(Ops(), tmp_path, cycles=[2022, 2024], missing_only=True)
    retry._prepare_fec_conn = lambda conn: None
    retry._ensure_file = ensure
    retry._fec_header = lambda base: "CMTE_ID|CMTE_NM|TRES_NM"
    retry._fix_dangling_lines = lambda txt, n, header: _with_header(txt, header)
    assert retry.run()["rows_promoted"] == 1
    assert sorted(tried) == ["cm24.zip", "indiv24.zip", "oppexp24.zip", "oth24.zip", "pas224.zip"]
    assert db.execute("SELECT status, rows_loaded FROM FecFiles WHERE file_type = 'cm'").fetchone() == ("loaded", 1)
    assert db.execute("SELECT count(*) FROM ReviewQueue WHERE reason_code = 'FEC_YEAR_MISSING'").fetchone()[0] == 4


def _with_header(txt, header):
    fixed = txt.with_suffix(".fixed.txt")
    fixed.write_text(header + "\n" + txt.read_text())
    return fixed


def test_a_fec_file_without_a_header_is_missing_not_misread(db, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from fec_processor import FECProcessor

    class Ops:
        @contextmanager
        def acquire_write_conn(self):
            yield db

    (tmp_path / "cm.txt").write_text("C001|FIRST PAC|A\n")
    proc = FECProcessor(Ops(), tmp_path, cycles=[2024])
    proc._file_configs = lambda: proc.__class__._file_configs(proc)[:1]
    proc._ensure_file = lambda cfg, stats: tmp_path / "cm.txt"
    proc._fec_header = lambda base: ""
    assert proc.run()["missing_files"] == 1
    assert db.execute("SELECT reason FROM FecFiles").fetchone()[0] == "HEADER_UNAVAILABLE"
    assert db.execute("SELECT count(*) FROM fec_committees").fetchone()[0] == 0
