"""`datawork init`: the guided run. Asks each fork in order, then runs.

The questions come in the order their answers are needed, and each one is
asked only once the evidence for its suggestion exists: Big or Small after
the probe, cleaning after the profile, matching after cleaning has settled
the column names.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from . import designs, scale, spec as specmod
from .connectors import Context, resolve
from .decisions import Asker, csv_list
from .engine import Run

CODE_KINDS = ("notebook", "python")
GEO = re.compile(r"(^|_)(state|st|country|province|region|county|city)(_|$)")


def _lowcard(prof, cols):
    return [c["clean_name"] for c in prof["columns"] if c["clean_name"] in cols and 2 <= c["distinct"] <= 300]


def _ints(raw: str) -> int | None:
    if raw.strip().lower() in ("none", "full", "all", "0", "-"):
        return None
    return int(raw.replace(",", "").replace("_", ""))


def _num(raw: str) -> float:
    return float(raw)


def guided(uri: str, asker: Asker, base: dict | None = None, out: str | None = None) -> tuple[dict, Run]:
    base = dict(base or {})
    base.setdefault("source", {})
    base["source"].setdefault("uri", uri)
    spec = specmod.normalize(base)
    src = spec["source"]
    src["base_dir"] = src.get("base_dir") or os.getcwd()
    say = asker.say

    # 1. connect -------------------------------------------------------------------------------
    conn = resolve(specmod.absolutize(specmod.expand_env(src["uri"]), src["base_dir"]),
                   specmod.expand_env(src.get("options") or {}), src.get("type", "auto"))
    say(f"Source: {src['uri']}  [{conn.kind}]")
    if conn.kind in CODE_KINDS:
        ok = asker.confirm("connect", "run_code",
                           f"Loading this {conn.kind} runs its code on this machine. Run it?", True,
                           "you named it as the source")
        if not ok:
            raise SystemExit("stopped: the source is code and running it was declined")
    ctx = Context(workdir=Path(spec["workdir"]), mode="small", sample_rows=None, asker=asker)
    probe = conn.probe(ctx)
    for opt, values in probe.choices.items():
        if not values:
            continue
        pick = asker.choose("connect", f"source_{opt}", f"Which {opt} should be loaded?", values, values[0],
                            f"{len(values)} available")
        src.setdefault("options", {})[opt] = pick
        conn.options[opt] = pick
        probe = conn.probe(ctx)
    # Options the probe discovered (an API's records path, a notebook's DataFrame) are kept.
    for k, v in conn.options.items():
        if k not in ("headers",) and src.get("options", {}).get(k) is None and not _secretish(v):
            src.setdefault("options", {})[k] = v
    say(f"  {', '.join(probe.notes) or 'probed'}; rows: {_n(probe.rows)}; size: {scale.human(probe.bytes)}; "
        f"columns: {len(probe.columns)}")

    # 2. Big or Small: settled from the probe, not asked. `--set scale.mode=big` overrides it.
    mode, why = scale.suggest(probe)
    spec["scale"]["mode"] = asker.decide("scale", "mode", "Big or Small (how every later step runs)",
                                         ["small", "big"], mode, why)
    say(f"  {spec['scale']['mode'].upper()}: {why}")
    big = spec["scale"]["mode"] == "big"
    smoke = 100_000 if big else None
    spec["scale"]["sample_rows"] = asker.ask_text(
        "scale", "sample_rows",
        "Cap the rows read for a smoke run first? (a number, or 'full')", smoke,
        "a capped first pass finds cleaning and matching problems in minutes, not hours" if big
        else "small enough to read everything", _ints)
    if big:
        spec["scale"]["memory_limit"] = asker.ask_text(
            "scale", "memory_limit", "Memory DuckDB may use before it spills to disk?",
            f"{max(1, int((scale.total_ram() or 8 << 30) * 0.5 / (1 << 30)))}GB", "half of this machine's RAM")

    run = Run(spec, log=say, decisions=None)
    run.decisions = []  # filled from the asker at the end
    run.run("ingest", "profile")
    prof, sug = run.state["profile"], run.state["suggestions"]
    say("")
    say(f"Profile: {prof['rows']:,} rows x {len(prof['columns'])} columns"
        + (f" (sampled {prof['sample_rows']:,})" if prof["sampled"] else ""))
    for sev, col, msg in sug["flags"][:15]:
        say(f"  [{sev}] {col}: {msg}")
    if len(sug["flags"]) > 15:
        say(f"  ... {len(sug['flags']) - 15} more in the report")

    # 3. clean --------------------------------------------------------------------------------
    c = spec["clean"]
    if sug["casts"]:
        for col, t in sug["casts"].items():
            say(f"  cast {col} -> {t}: {sug['why_cast'][col]}")
        keep = asker.choose("clean", "casts", "Convert these text columns to the types shown?",
                            ["all", "none", "pick"], "all", f"{len(sug['casts'])} columns read as numbers, dates or yes/no")
        if keep == "all":
            c["casts"] = dict(sug["casts"])
        elif keep == "pick":
            cols = asker.ask_text("clean", "casts_pick", "Which ones? (comma separated)", list(sug["casts"]),
                                  "", csv_list)
            c["casts"] = {k: v for k, v in sug["casts"].items() if k in cols}
    if sug["drop_columns"]:
        why = "; ".join(f"{k}: {v}" for k, v in sug["why_drop"].items())
        c["drop_columns"] = asker.ask_text("clean", "drop_columns", "Drop these columns? (edit the list or '-')",
                                           sug["drop_columns"], why, csv_list)
    if sug["null_tokens"]:
        found = ", ".join(repr(t) for t in sug["null_tokens"])
        if not asker.confirm("clean", "null_tokens", f"Treat placeholder values ({found}) as empty?", True,
                             "they stand for missing data and would skew counts and matches"):
            c["null_tokens"] = []
    c["trim_strings"] = asker.confirm("clean", "trim", "Trim leading and trailing spaces from text?", True,
                                      "found in the data" if sug["trim"] else "harmless; none found")
    if sug["dedupe_rows"]:
        c["drop_duplicate_rows"] = asker.confirm(
            "clean", "dedupe_rows", f"Remove {prof['duplicate_rows']:,} exact duplicate rows?", True,
            "identical in every column, so most likely loaded twice")
    else:
        c["drop_duplicate_rows"] = True
    run.run("clean", "clean")
    cols_after = [r[0] for r in run.con.execute("DESCRIBE clean").fetchall() if r[0] != "_row_id"]
    text_after = [r[0] for r in run.con.execute("DESCRIBE clean").fetchall() if r[1] == "VARCHAR"]

    # 4. match --------------------------------------------------------------------------------
    m = spec["match"]
    names = [n for n in sug["names"] if n in cols_after]
    mode_s = "dedupe" if names else "none"
    m["mode"] = asker.choose("match", "mode", "Match rows to the same real-world entity?",
                             ["none", "dedupe", "reference"], mode_s,
                             f"'{names[0]}' looks like a name with spelling variants" if names
                             else "no column looks like an entity name",
                             describe={"dedupe": "cluster spellings of the same name within this data",
                                       "reference": "look each name up in another dataset (a master list)"})
    if m["mode"] != "none":
        m["column"] = asker.choose("match", "column", "Which column holds the name to match?",
                                   names + [t for t in text_after if t not in names] or cols_after,
                                   names[0] if names else (text_after or cols_after)[0],
                                   "name-like header, many distinct values" if names else "")
        m["method"] = asker.choose("match", "method", "How far should matching go?",
                                   ["exact", "normalized", "fuzzy"], "fuzzy",
                                   "each rung only handles what the one before left over",
                                   describe={"exact": "identical text only",
                                             "normalized": "ignore case, punctuation and Inc/LLC/Corp",
                                             "fuzzy": "also near spellings, scored 0-100"})
        if m["method"] == "fuzzy":
            m["scorer"] = asker.choose(
                "match", "scorer", "Does a shorter name inside a longer one count as the same entity?",
                ["token_sort", "token_set"], "token_sort",
                "no by default: 'Anthropic' is not 'Anthropic Fellows Program'",
                describe={"token_sort": "no: compare whole names, word order ignored",
                          "token_set": "yes: 'Acme' matches 'Acme Holdings Group' (merges parents and programs)"})
            m["threshold"] = asker.ask_text("match", "threshold", "Fuzzy score needed to call two names the same?",
                                            90, "90 merges typos and word order; below 85 starts merging "
                                                "different organizations with shared words", _num)
            m["word_guard"] = asker.confirm(
                "match", "word_guard", "Keep names that differ by a whole word apart (Fund vs Trust, Ohio vs Iowa)?",
                True, "a high character score still merges different organizations one word apart; "
                      "typos within a word still match")
            # Block on geography only: blocking on a category would split one organization per category.
            blocks = [g for g in cols_after if GEO.search(g) and g in sug["groups"] + _lowcard(prof, cols_after)]
            m["block_on"] = asker.ask_text(
                "match", "block_on", "Only compare names that share these columns (blocking)?",
                blocks[:1] if big else [],
                "Big: all-pairs comparison is quadratic, so compare only within a state; "
                "the same name in two states then counts as two entities" if big and blocks
                else "Big: names are compared only with names sharing their first word" if big
                else "Small: every pair can be compared", csv_list)
        if m["mode"] == "reference":
            ref_uri = asker.ask_text("match", "reference_uri", "Reference dataset to match against (any source)?",
                                     None, "a master list, like the IRS BMF is for 990tools")
            if not ref_uri:
                m["mode"] = "none"
            else:
                rconn = resolve(specmod.absolutize(specmod.expand_env(ref_uri), src["base_dir"]))
                rprobe = rconn.probe(ctx)
                rcols = [cname for cname, _ in rprobe.columns]
                rname = asker.choose("match", "reference_column", "Which reference column holds the name?", rcols,
                                     _guess_name(rcols), "")
                rkey = asker.choose("match", "reference_key", "Which reference column is its ID?", rcols,
                                    _guess_key(rcols, rname), "carried onto each matched row as ref_key")
                m["reference"] = {"uri": ref_uri, "column": rname, "key": rkey, "options": rconn.options}

    # 5. aggregate ----------------------------------------------------------------------------
    a = spec["aggregate"]
    groups = [g for g in sug["groups"] if g in cols_after]
    measures = [x for x in sug["measures"] if x in cols_after]
    times = [t for t in sug["times"] if t in cols_after]
    a["group_by"] = asker.ask_text("aggregate", "group_by", "Break totals down by which columns?", groups[:2],
                                   "categories with 2-50 values" if groups else "no category columns found",
                                   csv_list)
    a["measures"] = asker.ask_text("aggregate", "measures", "Which numeric columns are measures to total?",
                                   measures[:3], "numeric, not an ID or code" if measures else "none found",
                                   csv_list)
    if a["measures"]:
        a["rank_measure"] = asker.ask_text(
            "aggregate", "rank_measure", "Rank each row by which measure (percentile within its group)?",
            a["measures"][0], "990tools ranks every charity within its type the same way",
            lambda s: None if s in ("-", "none") else s)
    if times:
        a["time_column"] = asker.choose("aggregate", "time_column", "Which date column for the trend?",
                                        times + ["none"], times[0], "")
        if a["time_column"] == "none":
            a["time_column"] = None
        else:
            span = _span_days(run.con, a["time_column"])
            grain = "year" if span > 3 * 365 else "month" if span > 90 else "day"
            a["time_grain"] = asker.choose("aggregate", "time_grain", "Trend by?",
                                           ["day", "week", "month", "quarter", "year"], grain,
                                           f"the dates span about {span} days" if span else "")

    # 6. data files --------------------------------------------------------------------------
    o = spec["outputs"]
    o["formats"] = asker.ask_text("export", "formats", "Data file formats?", ["tsv", "parquet"],
                                  "TSV feeds the site like 990tools' exports; Parquet keeps types", csv_list)
    if big and a["group_by"]:
        o["partition_by"] = asker.ask_text("export", "partition_by", "Partition the Parquet output by?",
                                           a["group_by"][0], "one folder per value; readers can skip the rest",
                                           lambda s: None if s in ("-", "none") else s)
    run.spec = spec
    run.run("match", "aggregate")

    # 7. output designs, after the site's tools -------------------------------------------------
    found = designs.detect(run.con, spec, run.state)
    say("")
    say("Output designs this data can carry:")
    for d in designs.ORDER:
        info = found[d]
        mark = "*" if info["suggested"] else (" " if info["available"] else "-")
        say(f"  {mark} {d:8} {designs.TITLES[d][0]}: {info['reason']}")
    offered = [d for d in designs.ORDER if found[d]["available"]]
    picked = asker.ask_text("designs", "designs", "Which output designs? (comma separated)",
                            [d for d in designs.ORDER if found[d]["suggested"]],
                            "starred ones fit this data; the site tool each follows is in its description",
                            csv_list)
    o["designs"] = [d for d in picked if d in offered]
    spec["designs"] = {}
    cols_now = [r[0] for r in run.con.execute("DESCRIBE enriched").fetchall() if not r[0].startswith("_")]
    for d in o["designs"]:
        cfg = dict(found[d]["config"])
        if d in ("sankey", "network"):
            cfg["source"] = asker.choose(d, "source", f"{designs.TITLES[d][0]}: which column is the 'from' side?",
                                         cols_now, cfg["source"], found[d]["reason"])
            cfg["target"] = asker.choose(d, "target", f"{designs.TITLES[d][0]}: which column is the 'to' side?",
                                         [c for c in cols_now if c != cfg["source"]], cfg["target"], "")
            cfg["value"] = asker.ask_text(d, "value", f"{designs.TITLES[d][0]}: size by which measure? ('-' = rows)",
                                          cfg.get("value"), "a money column draws a money flow",
                                          lambda s: None if s in ("-", "none", "rows") else s)
        elif d == "map":
            cfg["value"] = asker.ask_text(d, "value", "State map: shade by which measure? ('-' = rows)",
                                          cfg.get("value"), f"states from '{cfg['column']}'",
                                          lambda s: None if s in ("-", "none", "rows") else s)
        elif d == "trend":
            cfg["value"] = asker.ask_text(d, "value", "Year over year: running total of which measure? ('-' = rows)",
                                          cfg.get("value"), f"dates from '{cfg['column']}'",
                                          lambda s: None if s in ("-", "none", "rows") else s)
        spec["designs"][d] = cfg

    # 8. save and run --------------------------------------------------------------------------
    spec["decisions"] = [d.to_dict() for d in asker.log]
    run.decisions = spec["decisions"]
    path = Path(out) if out else Path(spec["workdir"]) / "workflow.yaml"
    specmod.dump(spec, path)
    say("")
    say(f"Workflow saved: {path}  (re-run with: datawork run {path})")
    run.spec = spec
    run.run("export", "report")
    return spec, run


def _n(v):
    return "unknown" if v is None else f"{v:,}"


def _secretish(v: Any) -> bool:
    return isinstance(v, str) and any(s in v.lower() for s in ("token", "bearer", "password", "secret"))


def _distinct(prof, col):
    for c in prof["columns"]:
        if c["clean_name"] == col:
            return c["distinct"]
    return 0


def _guess_name(cols):
    from .steps.profile import IDISH, NAMEISH, clean_name
    for c in cols:
        if "name" in clean_name(c).split("_"):
            return c
    for c in cols:
        if IDISH.search(clean_name(c)):
            continue
        if NAMEISH.search(clean_name(c)):
            return c
    return cols[0]


def _guess_key(cols, name):
    from .steps.profile import IDISH, clean_name
    for c in cols:
        if c != name and IDISH.search(clean_name(c)):
            return c
    return name


def _span_days(con, col) -> int:
    from .connectors.base import q
    try:
        v = con.execute(f"SELECT datediff('day', min({q(col)})::DATE, max({q(col)})::DATE) FROM clean").fetchall()[0][0]
        return int(v or 0)
    except Exception:  # a column the cast left as text
        return 0
