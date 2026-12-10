"""Runs the steps of a workflow in order, like irs990processor.py's step list.

* One DuckDB database holds every table between steps (raw -> clean ->
  matched -> enriched -> by_* ...).
* `start_step` / `stop_step` run a slice, as `--start-step` does in 990tools.
* Big runs keep the database on disk and record each finished step with a
  hash of the settings it used. A re-run skips finished steps whose settings
  have not changed, and redoes everything downstream of the first one that did.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import duckdb

from . import spec as specmod
from .connectors import Context, resolve
from .connectors.base import q
from .scale import total_ram
from . import designs
from .steps import aggregate, clean, export, match, profile, report


class Run:
    def __init__(self, spec: dict, log: Callable[[str], None] = print, decisions: list[dict] | None = None):
        self.spec = spec
        self.log = log
        self.workdir = Path(spec["workdir"])
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.mode = spec["scale"]["mode"] or "small"
        self.state_path = self.workdir / "state.json"
        self.state: dict[str, Any] = {"steps": {}}
        if self.mode == "big" and self.state_path.exists():
            self.state = json.loads(self.state_path.read_text())
        self.decisions = decisions if decisions is not None else list(spec.get("decisions") or [])
        self.con = self._connect()

    # -- database -------------------------------------------------------------
    def _connect(self) -> duckdb.DuckDBPyConnection:
        sc = self.spec["scale"]
        if self.mode == "big":
            con = duckdb.connect(str(self.workdir / "work.duckdb"))
            tmp = self.workdir / "spill"
            tmp.mkdir(exist_ok=True)
            con.execute(f"SET temp_directory = '{tmp}'")
            con.execute("SET preserve_insertion_order = false")
            limit = sc.get("memory_limit")
            if not limit:
                ram = total_ram()
                limit = f"{max(1, int(ram * 0.5 / (1 << 30)))}GB" if ram else None
            if limit:
                con.execute(f"SET memory_limit = '{limit}'")
        else:
            con = duckdb.connect(":memory:")
        if sc.get("threads"):
            con.execute(f"SET threads = {int(sc['threads'])}")
        base = self.spec["source"].get("base_dir")
        if base:
            # sql: sources name files relative to where the workflow was made
            con.execute(f"SET file_search_path = '{base}'")
        return con

    def context(self, asker=None) -> Context:
        sc = self.spec["scale"]
        return Context(workdir=self.workdir, mode=self.mode, sample_rows=sc.get("sample_rows"),
                       chunk_rows=int(sc.get("chunk_rows") or 100_000), asker=asker)

    def connector(self):
        src = self.spec["source"]
        uri = specmod.absolutize(specmod.expand_env(src["uri"]), src.get("base_dir"))
        return resolve(uri, specmod.expand_env(src.get("options") or {}), src.get("type", "auto"))

    def save(self) -> None:
        self.state_path.write_text(json.dumps(self.state, indent=1, default=str))

    def table_exists(self, name: str) -> bool:
        return bool(self.con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?",
                                     [name]).fetchall()[0][0])

    # -- steps ----------------------------------------------------------------
    def step_ingest(self) -> dict:
        conn = self.connector()
        ctx = self.context()
        if self.table_exists("reject_errors"):
            self.con.execute("DELETE FROM reject_errors")
        rows = conn.load(self.con, "raw", ctx)
        stats = {"rows": rows, "kind": conn.kind, "sample_rows": ctx.sample_rows,
                 "columns": len(self.con.execute("DESCRIBE raw").fetchall())}
        try:
            rej = self.con.execute("SELECT count(*) FROM reject_errors").fetchall()[0][0]
            if rej:
                stats["rejected_rows"] = rej
        except duckdb.Error:
            pass
        return stats

    def step_profile(self) -> dict:
        tokens = self.spec["clean"].get("null_tokens")
        prof = profile.profile_table(self.con, "raw", self.mode,
                                     int(self.spec["scale"].get("profile_sample_rows") or 200_000),
                                     tokens if tokens is not None else profile.DEFAULT_NULL_TOKENS)
        self.state["profile"] = prof
        self.state["suggestions"] = profile.suggest(prof)
        return {"rows": prof["rows"], "columns": len(prof["columns"]), "sampled": prof["sampled"],
                "flags": len(self.state["suggestions"]["flags"])}

    def step_clean(self) -> dict:
        return clean.run(self.con, self.spec["clean"])

    def step_match(self) -> dict:
        m = self.spec["match"]
        if self.table_exists("matched"):
            self.con.execute("DROP TABLE matched")
        for t in ("entities", "review_pairs", "unmatched"):
            if self.table_exists(t):
                self.con.execute(f"DROP TABLE {t}")
        if m.get("mode", "none") == "none" or not m.get("column"):
            return {"skipped": "no matching chosen"}
        if m["mode"] == "dedupe":
            return match.dedupe(self.con, m, self.mode)
        if m["mode"] == "reference":
            ref = m.get("reference") or {}
            rconn = resolve(specmod.absolutize(specmod.expand_env(ref["uri"]), self.spec["source"].get("base_dir")),
                            specmod.expand_env(ref.get("options") or {}), ref.get("type", "auto"))
            ctx = self.context()
            ctx.sample_rows = None
            n = rconn.load(self.con, "reference", ctx)
            self.log(f"  reference: {n:,} rows")
            return match.reference(self.con, m, self.mode)
        raise ValueError(f"unknown match mode {m['mode']}")

    def step_aggregate(self) -> dict:
        return aggregate.run(self.con, self.spec["aggregate"])

    def step_export(self) -> dict:
        return export.run(self.con, self.spec["outputs"], self.mode, self.state)

    def step_designs(self) -> dict:
        out = Path(self.spec["outputs"]["dir"])
        out.mkdir(parents=True, exist_ok=True)
        return {"made": designs.render(self.con, self.spec, self.state, out)}

    def step_report(self) -> dict:
        out = Path(self.spec["outputs"]["dir"])
        made = ((self.state["steps"].get("designs") or {}).get("stats") or {}).get("made") or {}
        wants = self.spec["outputs"].get("designs") or []
        stats = {}
        if "report" in wants:
            stats = report.run(self.con, self.spec, self.state, self.decisions)
        out.mkdir(parents=True, exist_ok=True)
        (out / "index.html").write_text(designs.index_page(self.spec, made, bool(stats)))
        stats["index"] = str(out / "index.html")
        return stats

    # -- driver ---------------------------------------------------------------
    def run(self, start: str | None = None, stop: str | None = None, force: bool = False) -> dict:
        steps = [s for s in specmod.STEPS if s in self.spec["steps"]]
        lo = steps.index(start) if start else 0
        hi = steps.index(stop) if stop else len(steps) - 1
        if lo > hi:
            raise ValueError("start step comes after stop step")
        if self.mode == "small" and lo > 0 and not self.table_exists("raw"):
            # An in-memory database starts empty: rebuild what the slice depends on.
            lo = 0
        dirty = force
        for i, name in enumerate(steps):
            if i < lo or i > hi:
                continue
            h = specmod.step_hash(self.spec, name)
            prev = self.state["steps"].get(name) or {}
            if (self.mode == "big" and not dirty and prev.get("status") == "done" and prev.get("hash") == h
                    and name != "report"):
                self.log(f"= {name}: unchanged since last run, skipped")
                continue
            dirty = True
            self.log(f"> {name}")
            t0 = time.time()
            self.state["steps"][name] = {"status": "running", "hash": h}
            self.save()
            try:
                stats = getattr(self, f"step_{name}")()
            except Exception as exc:
                self.state["steps"][name] = {"status": "failed", "hash": h, "error": str(exc),
                                             "seconds": time.time() - t0}
                self.save()
                raise
            self.state["steps"][name] = {"status": "done", "hash": h, "seconds": time.time() - t0, "stats": stats}
            self.save()
            self.log(f"  {_summary(name, stats)}")
        return self.state

    def close(self) -> None:
        self.con.close()


def _summary(name: str, s: dict) -> str:
    if s.get("skipped"):
        return f"skipped: {s['skipped']}"
    if name == "ingest":
        return f"{s['rows']:,} rows, {s['columns']} columns" + (
            f", {s['rejected_rows']:,} unparseable rows set aside" if s.get("rejected_rows") else "")
    if name == "profile":
        return f"{s['columns']} columns profiled{' (sampled)' if s['sampled'] else ''}, {s['flags']} quality flags"
    if name == "clean":
        return f"{s['rows_in']:,} -> {s['rows_out']:,} rows, {sum(s['cast_failures'].values()):,} values failed to convert"
    if name == "match":
        if "entities" in s:
            return f"{s['entities']:,} entities, {s['merged_entities']:,} merged from variants, {s['review_pairs']:,} to review"
        return f"{s['match_rate']:.1%} matched, {s['review_pairs']:,} near misses to review"
    if name == "aggregate":
        return f"{len(s['tables'])} summary tables"
    if name == "export":
        return f"{sum(len(v) for v in s['files'].values())} files in {s['dir']}"
    if name == "designs":
        parts = [f"{k}{' (failed: ' + v['error'] + ')' if 'error' in v else ''}" for k, v in s["made"].items()]
        return ", ".join(parts) or "none chosen"
    if name == "report":
        return f"{s['index']}" + (f" and {s['path']} ({s['human']})" if s.get("path") else "")
    return ""


def describe_tables(con) -> list[tuple[str, int]]:
    return [(t, con.execute(f"SELECT count(*) FROM {q(t)}").fetchall()[0][0])
            for (t,) in con.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
