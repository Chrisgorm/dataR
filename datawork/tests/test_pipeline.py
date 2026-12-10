from __future__ import annotations

import io
import json
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from datawork import scale
from datawork.connectors import Context, Probe, resolve
from datawork.connectors.api import APIConnector
from datawork.connectors.base import ChunkWriter
from datawork.connectors.huggingface import HuggingFaceConnector
from datawork.decisions import Asker
from datawork.engine import Run
from datawork import spec as specmod
from datawork.steps import match
from datawork.wizard import guided


def run_guided(uri, tmp_path, answers=None, **base):
    asker = Asker(interactive=False, answers=answers or {})
    base.setdefault("workdir", str(tmp_path / "work"))
    spec, run = guided(uri, asker, base)
    return spec, run


# -- connectors ---------------------------------------------------------------------------------------

def test_resolve_picks_connector():
    assert resolve("data/x.csv").kind == "file"
    assert resolve("https://h/x.parquet").kind == "file"
    assert resolve("https://api.h/v1/things").kind == "api"
    assert resolve("sqlite:///a.db").kind == "sql"
    assert resolve("postgresql://u:p@h/db").kind == "sql"
    assert resolve("hf://datasets/a/b").kind == "huggingface"
    assert resolve("nb.ipynb#df").kind == "notebook"
    assert resolve("py:mod:fn").kind == "python"
    assert resolve("sql:SELECT 1").kind == "duckdb-sql"


def test_chunk_writer_widens_schema():
    con = duckdb.connect()
    w = ChunkWriter(con, "t")
    w.write(pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}))
    w.write(pd.DataFrame({"a": [1.5], "b": ["z"], "c": [True]}))   # int -> double, new column
    w.write(pd.DataFrame({"a": ["n/a"], "b": ["q"]}))               # number -> text
    types = dict((r[0], r[1]) for r in con.execute("DESCRIBE t").fetchall())
    assert types["a"] == "VARCHAR" and types["c"] == "BOOLEAN"
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 4


def test_scale_suggestion():
    assert scale.suggest(Probe("x", rows=1000, bytes=10_000), ram=8 << 30)[0] == "small"
    assert scale.suggest(Probe("x", rows=5_000_000, bytes=10 << 20), ram=8 << 30)[0] == "big"
    assert scale.suggest(Probe("x", rows=None, bytes=None))[0] == "big"
    assert scale.suggest(Probe("x", rows=100, bytes=1 << 30), ram=8 << 30)[0] == "big"


def test_sqlite_lists_tables_then_loads(grants_sqlite, tmp_path):
    conn = resolve(f"sqlite:///{grants_sqlite}")
    pr = conn.probe(Context(workdir=tmp_path))
    assert pr.choices["table"] == ["grants", "other"]
    spec, run = run_guided(f"sqlite:///{grants_sqlite}", tmp_path)
    assert spec["source"]["options"]["table"] == "grants"
    assert run.state["steps"]["ingest"]["stats"]["rows"] == 301


def test_api_pagination_and_cache(api_server, tmp_path):
    url, handler = api_server
    conn = APIConnector(url)
    pr = conn.probe(Context(workdir=tmp_path))
    assert pr.rows == 151 and conn.options["records_path"] == "data.items"
    con = duckdb.connect()
    ctx = Context(workdir=tmp_path, chunk_rows=60)
    assert conn.load(con, "raw", ctx) == 151
    cols = [r[0] for r in con.execute("DESCRIBE raw").fetchall()]
    assert "recipient_name" in cols and "tags" in cols  # nested object flattened, list kept as JSON
    before = handler.calls
    APIConnector(url, {"records_path": "data.items"}).load(con, "raw2", ctx)
    assert handler.calls == before  # every page came from the cache


def test_notebook_variable(notebook, tmp_path):
    conn = resolve(str(notebook))
    pr = conn.probe(Context(workdir=tmp_path))
    assert pr.choices["variable"][0] == "df" and pr.rows == 401


def test_python_source(tmp_path, monkeypatch):
    mod = tmp_path / "mysrc.py"
    mod.write_text("def rows(n=3):\n    return iter([{'k': i, 'v': i * 2} for i in range(n)])\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    conn = resolve("py:mysrc:rows", {"kwargs": {"n": 250}})
    con = duckdb.connect()
    assert conn.load(con, "t", Context(workdir=tmp_path, chunk_rows=100)) == 250


class FakeResp:
    def __init__(self, payload=None, content=b""):
        self.payload, self.content, self.status_code, self.headers = payload, content, 200, {}

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass

    def iter_content(self, n):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeHub:
    """Stands in for huggingface.co: the parquet listing, the size service, first rows and the file."""
    def __init__(self, parquet: bytes):
        self.parquet = parquet
        self.headers = {}

    def get(self, url, **kw):
        if url.endswith("/parquet"):
            return FakeResp({"default": {"train": ["https://hub/f0.parquet"]}})
        if url.endswith("/parquet/default/train"):
            return FakeResp(["https://hub/f0.parquet"])
        if "/size?" in url:
            return FakeResp({"size": {"splits": [{"config": "default", "split": "train", "num_rows": 3,
                                                  "num_bytes_parquet_files": len(self.parquet)}]}})
        if "/first-rows?" in url:
            return FakeResp({"rows": [{"row": {"text": "hi", "label": 1}}]})
        if url.endswith(".parquet"):
            return FakeResp(content=self.parquet)
        raise AssertionError(url)


def test_huggingface_parquet_route(tmp_path):
    p = tmp_path / "src.parquet"
    duckdb.connect().execute(f"COPY (SELECT * FROM (VALUES ('a', 0), ('b', 1), ('c', 1)) t(text, label)) "
                             f"TO '{p}' (FORMAT parquet)")
    conn = HuggingFaceConnector("hf://datasets/someone/tiny", {"no_datasets_lib": True},
                                session=FakeHub(p.read_bytes()))
    pr = conn.probe(Context(workdir=tmp_path))
    assert pr.rows == 3 and pr.preview is not None
    con = duckdb.connect()
    assert conn.load(con, "raw", Context(workdir=tmp_path)) == 3


# -- steps --------------------------------------------------------------------------------------------

def test_normalize():
    assert match.normalize("Acme Foundation, Inc.") == match.normalize("ACME FOUNDATION")
    assert match.normalize("Bright Futures Incorporated") == "bright futures"
    assert match.normalize(None) == ""


def test_small_run_end_to_end(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path)
    s = run.state
    sug = s["suggestions"]
    assert spec["scale"]["mode"] == "small"
    # "$12,000" and "N/A" read as a number column; the zip code stays text
    assert sug["casts"].get("amount") == "BIGINT"
    assert "zip" not in sug["casts"]  # leading zeros: a code, not a number
    assert "award_date" in sug["times"]
    assert "empty" in sug["drop_columns"]
    assert "recipient_name" in sug["names"] and "program" in sug["groups"]
    clean = s["steps"]["clean"]["stats"]
    assert clean["rows_out"] == 400 and clean["cast_failures"] == {}
    m = s["steps"]["match"]["stats"]
    ents = dict(run.con.execute("SELECT entity_name, spellings FROM entities").fetchall())
    assert m["entities"] == len(ents) == 8  # every variant folded into its organization
    assert ents["Acme Foundation"] == 4
    assert {t["table"] for t in s["steps"]["aggregate"]["stats"]["tables"]} >= {"by_program", "trend"}
    out = Path(spec["outputs"]["dir"])
    for f in ("enriched.tsv", "enriched.parquet", "report.html", "decisions.json", "by_program.tsv"):
        assert (out / f).exists(), f
    html = (out / "report.html").read_text()
    assert "Big or Small" in html and "Acme Foundation" in html
    saved = specmod.load(Path(spec["workdir"]) / "workflow.yaml")
    assert saved["decisions"] and saved["match"]["column"] == "recipient_name"


def test_replay_matches_guided(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path)
    first = run.con.execute("SELECT count(*), sum(amount) FROM enriched").fetchone()
    run.close()
    again = Run(specmod.load(Path(spec["workdir"]) / "workflow.yaml"), log=lambda *_: None)
    again.run()
    assert again.con.execute("SELECT count(*), sum(amount) FROM enriched").fetchone() == first


def test_big_mode_resumes_and_blocks(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path, answers={"scale.mode": "big", "sample_rows": None,
                                                               "block_on": ["state"]})
    assert spec["scale"]["mode"] == "big"
    assert (Path(spec["workdir"]) / "work.duckdb").exists()
    m = run.state["steps"]["match"]["stats"]
    assert "state" in m["blocking"]
    # with state as a block, one organization can be one entity per state
    assert m["entities"] >= 8
    run.close()
    logs = []
    again = Run(specmod.load(Path(spec["workdir"]) / "workflow.yaml"), log=logs.append)
    again.run()
    assert any("ingest: unchanged" in l for l in logs) and any("clean: unchanged" in l for l in logs)
    again.close()
    # changing a matching setting redoes match and everything after it, nothing before
    s2 = specmod.load(Path(spec["workdir"]) / "workflow.yaml")
    s2["match"]["threshold"] = 95
    logs = []
    third = Run(s2, log=logs.append)
    third.run()
    assert any("clean: unchanged" in l for l in logs) and "> match" in logs and "> aggregate" in logs


def test_smoke_run_caps_rows(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path, answers={"sample_rows": 50})
    assert run.state["steps"]["ingest"]["stats"]["rows"] == 50


def test_reference_match(grants_csv, tmp_path):
    ref = tmp_path / "master.csv"
    ref.write_text("org_id,org_name\n1,ACME FOUNDATION INC\n2,Bright Futures\n3,Coastal Health Alliance\n"
                   "4,Harbor Food Bank\n")
    spec, r = run_guided(str(grants_csv), tmp_path, answers={
        "match.mode": "reference", "reference_uri": str(ref), "match.column": "recipient_name"})
    assert spec["match"]["reference"]["column"] == "org_name" and spec["match"]["reference"]["key"] == "org_id"
    st = r.state["steps"]["match"]["stats"]
    assert 0.4 < st["match_rate"] < 0.7  # 4 of the 8 organizations are on the list
    unmatched = {n for (n,) in r.con.execute("SELECT name FROM unmatched").fetchall()}
    assert "Evergreen Trust" in unmatched and "Acme Foundaton" not in unmatched


def test_interactive_prompts(grants_csv, tmp_path):
    # Big or Small is settled from the probe, never asked; Enter takes every suggestion.
    out = io.StringIO()
    asker = Asker(interactive=True, stream_in=io.StringIO("\n" * 80), stream_out=out)
    spec, run = guided(str(grants_csv), asker, {"workdir": str(tmp_path / "w")})
    assert spec["scale"]["mode"] == "small"
    first = spec["decisions"][0]
    assert first["key"] == "mode" and first["answered_by"] == "auto"
    assert "? Big or Small" not in out.getvalue()
    assert all(d["answered_by"] == "person" for d in spec["decisions"][1:] if d["key"] != "mode")


def test_scale_override_still_works(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path, answers={"scale.mode": "big", "sample_rows": None})
    assert spec["scale"]["mode"] == "big" and spec["decisions"][0]["answered_by"] == "person"


def test_designs_detected_and_drawn(grants_csv, tmp_path):
    spec, run = run_guided(str(grants_csv), tmp_path)
    picked = spec["outputs"]["designs"]
    # a category -> name flow, US states, and six years of dates; a category-to-name network is offered, not suggested
    assert {"sankey", "map", "trend", "table", "report"} <= set(picked) and "network" not in picked
    assert spec["designs"]["sankey"]["source"] == "program" and spec["designs"]["sankey"]["target"] == "entity_name"
    assert spec["designs"]["map"]["column"] == "state"
    out = Path(spec["outputs"]["dir"])
    for f in ("index.html", "sankey.html", "sankey.json", "map.html", "trend.html", "table.html", "report.html"):
        assert (out / f).exists(), f
    doc = json.loads((out / "sankey.json").read_text())
    assert doc["version"] == 1 and doc["edges"][0]["kind"] == "grant" and doc["edges"][0]["amount"] > 0
    assert "Open in Show Don" in (out / "sankey.html").read_text()  # small enough for the builder's #d= link
    index = (out / "index.html").read_text()
    assert "Money flow" in index and "State map" in index and "Not drawn" not in index


def test_network_from_edge_list(tmp_path):
    p = tmp_path / "edges.csv"
    lines = ["donor,recipient,amount"]
    for i in range(30):
        lines.append(f"Fund {i % 4},Org {i % 9},{1000 * (i + 1)}")
    lines.append("Org 1,Org 2,500")  # a recipient that gives onward: a second Sankey column
    p.write_text("\n".join(lines) + "\n")
    spec, run = run_guided(str(p), tmp_path)
    assert "network" in spec["outputs"]["designs"] and "sankey" in spec["outputs"]["designs"]
    assert spec["designs"]["network"]["source"] == "donor"
    out = Path(spec["outputs"]["dir"])
    html = (out / "network.html").read_text()
    assert "cytoscape" in html.lower() and (out / "edges.csv").read_text().startswith("source,target,relation,label")
    made = run.state["steps"]["designs"]["stats"]["made"]
    assert made["network"]["nodes"] == 13 and "error" not in made["sankey"]


def test_replay_from_another_directory(grants_csv, tmp_path, monkeypatch):
    monkeypatch.chdir(grants_csv.parent)
    spec, run = run_guided("grants.csv", tmp_path, answers={"designs": ["table"]})
    run.close()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    again = Run(specmod.load(Path(spec["workdir"]) / "workflow.yaml"), log=lambda *_: None)
    again.run()
    assert again.state["steps"]["ingest"]["stats"]["rows"] == 401
