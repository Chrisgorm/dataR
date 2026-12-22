"""Report: one self-contained HTML file. No scripts or fonts from the network,
so it opens from disk, attaches to an email, or drops into the site as is."""
from __future__ import annotations

import datetime as _dt
import html
import json
import re
from pathlib import Path
from typing import Any

import duckdb

from ..connectors.base import q
from ..scale import human

CSS = """
.viz-root{color-scheme:light;--surface-1:#E5E7EB;--surface-2:#fff;--line:#D3D7DE;--text-primary:#111;
--text-secondary:#5A5A5A;--series-1:#257de0;--warn:#b35c00;--info:#5A5A5A;--good:#008a17;
font:15px/1.5 "Libre Franklin",ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--text-primary);
background:var(--surface-1);margin:0}
.back{float:right;font:13px "Helvetica Neue",Helvetica,Arial,sans-serif;padding:7px 12px;border:1px solid #878D99;
border-radius:999px;background:#fff;color:#111;text-decoration:none}
.wrap{max-width:1100px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:28px;margin:0 0 4px}h2{font-size:20px;margin:40px 0 12px;padding-top:8px;border-top:1px solid var(--line)}
h3{font-size:16px;margin:24px 0 8px}.sub{color:var(--text-secondary);margin:0 0 24px;word-break:break-all}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.tile{background:var(--surface-2);border-radius:8px;padding:12px 14px}.tile b{display:block;font-size:24px}
.tile span{color:var(--text-secondary);font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}th,td{text-align:left;padding:5px 8px;
border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--text-secondary);font-weight:600}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}.scroll{overflow-x:auto}
.tag{display:inline-block;font-size:12px;padding:0 6px;border-radius:4px;background:var(--surface-2);
color:var(--text-secondary)}.tag.override{color:var(--warn)}.warning{color:var(--warn)}.muted{color:var(--text-secondary)}
pre{background:var(--surface-2);padding:12px;border-radius:6px;overflow-x:auto;font-size:12px;white-space:pre-wrap}
svg text{fill:var(--text-secondary);font-size:11px}svg .bar{fill:var(--series-1)}svg .bar:hover{opacity:.75}
svg .line{stroke:var(--series-1);fill:none;stroke-width:2}svg .dot{fill:var(--series-1)}svg .axis{stroke:var(--line)}
svg .lbl{fill:var(--text-primary)}details summary{cursor:pointer;color:var(--text-secondary)}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:24px}
"""


def e(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if v != v:
            return ""
        if abs(v) >= 1000 or v.is_integer():
            return f"{v:,.0f}"
        return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.3g}"
    return str(v)


def compact(v: Any) -> str:
    """Axis and bar-end labels: 73.6B, not 73,625,802,500. Tooltips and tables keep the exact value."""
    if not isinstance(v, (int, float)) or v != v:
        return fmt(v)
    a = abs(v)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e4, "K")):
        if a >= div:
            x = v / div
            return f"{x:.1f}{suf}" if abs(x) < 100 else f"{x:.0f}{suf}"
    return fmt(v)


def redact(uri: str) -> str:
    return re.sub(r"://([^:/@]+):[^@/]+@", r"://\1:***@", uri or "")


def table_html(cols: list[str], rows: list, numeric: set[int] | None = None, limit: int = 50) -> str:
    numeric = numeric or set()
    if not rows:
        return '<p class="muted">No rows.</p>'
    h = "".join(f'<th class="{"n" if i in numeric else ""}">{e(c)}</th>' for i, c in enumerate(cols))
    body = []
    for r in rows[:limit]:
        body.append("<tr>" + "".join(
            f'<td class="{"n" if i in numeric else ""}">{e(fmt(v))}</td>' for i, v in enumerate(r)) + "</tr>")
    more = f'<p class="muted">Showing {limit} of {len(rows):,}.</p>' if len(rows) > limit else ""
    return f'<div class="scroll"><table><thead><tr>{h}</tr></thead><tbody>{"".join(body)}</tbody></table></div>{more}'


def hbar(items: list[tuple[str, float]], width: int = 520, value_label: str = "") -> str:
    """Horizontal bars, one series, labeled at the end; hover shows the exact value."""
    items = [(str(k), float(v)) for k, v in items if v is not None]
    if not items:
        return ""
    row, gap, lab = 22, 4, 180
    hgt = len(items) * (row + gap)
    vmax = max(max(v for _, v in items), 0) or 1
    vmin = min(min(v for _, v in items), 0)
    span = vmax - vmin or 1
    plot = width - lab - 70
    x0 = lab + (-vmin / span) * plot
    out = [f'<svg viewBox="0 0 {width} {hgt}" width="100%" role="img" aria-label="{e(value_label)}">']
    for i, (k, v) in enumerate(items):
        y = i * (row + gap)
        w = abs(v) / span * plot
        x = x0 if v >= 0 else x0 - w
        name = k if len(k) <= 28 else k[:27] + "…"
        out.append(f'<text x="{lab - 6}" y="{y + 15}" text-anchor="end" class="lbl">{e(name)}</text>')
        out.append(f'<rect class="bar" x="{x:.1f}" y="{y + 3}" width="{max(w, 1):.1f}" height="{row - 6}" rx="3">'
                   f'<title>{e(k)}: {e(fmt(v))} {e(value_label)}</title></rect>')
        out.append(f'<text x="{x + max(w, 1) + 4 if v >= 0 else x0 + 4:.1f}" y="{y + 15}">{e(compact(v))}</text>')
    out.append(f'<line class="axis" x1="{x0:.1f}" x2="{x0:.1f}" y1="0" y2="{hgt}"/></svg>')
    return "".join(out)


def histogram(bins: list, width: int = 160, height: int = 34) -> str:
    if not bins:
        return ""
    n = max(b[2] for b in bins) or 1
    w = width / len(bins)
    bars = "".join(
        f'<rect class="bar" x="{i * w + 0.5:.1f}" y="{height - b[2] / n * height:.1f}" width="{max(w - 1, 1):.1f}" '
        f'height="{b[2] / n * height:.1f}"><title>{e(fmt(b[0]))} to {e(fmt(b[1]))}: {b[2]:,}</title></rect>'
        for i, b in enumerate(bins))
    return f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}">{bars}</svg>'


def line(points: list[tuple[str, float]], width: int = 900, height: int = 220, label: str = "") -> str:
    pts = [(str(k), float(v)) for k, v in points if v is not None]
    if len(pts) < 2:
        return ""
    pad_l, pad_b, pad_t = 60, 24, 10
    vmax = max(v for _, v in pts) or 1
    vmin = min(0, min(v for _, v in pts))
    pw, ph = width - pad_l - 10, height - pad_b - pad_t
    def xy(i, v):
        return pad_l + i / (len(pts) - 1) * pw, pad_t + (1 - (v - vmin) / ((vmax - vmin) or 1)) * ph
    path = " ".join(f"{'M' if i == 0 else 'L'}{xy(i, v)[0]:.1f},{xy(i, v)[1]:.1f}" for i, (_, v) in enumerate(pts))
    dots = "".join(
        f'<circle class="dot" cx="{xy(i, v)[0]:.1f}" cy="{xy(i, v)[1]:.1f}" r="{4 if len(pts) < 60 else 2}">'
        f'<title>{e(k)}: {e(fmt(v))} {e(label)}</title></circle>' for i, (k, v) in enumerate(pts))
    anchor = {0: "start", len(pts) - 1: "end"}
    ticks = "".join(
        f'<text x="{xy(i, 0)[0]:.1f}" y="{height - 6}" text-anchor="{anchor.get(i, "middle")}">{e(pts[i][0])}</text>'
        for i in sorted({0, len(pts) // 2, len(pts) - 1}))
    yt = "".join(f'<text x="{pad_l - 6}" y="{xy(0, v)[1] + 4:.1f}" text-anchor="end">{e(compact(v))}</text>'
                 f'<line class="axis" x1="{pad_l}" x2="{width - 10}" y1="{xy(0, v)[1]:.1f}" y2="{xy(0, v)[1]:.1f}"/>'
                 for v in (vmin, (vmin + vmax) / 2, vmax))
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{e(label)}">{yt}'
            f'<path class="line" d="{path}"/>{dots}{ticks}</svg>')


def build(con: duckdb.DuckDBPyConnection, spec: dict, state: dict, decisions: list[dict]) -> str:
    prof = state.get("profile") or {}
    sugg = state.get("suggestions") or {}
    steps = state.get("steps", {})
    st = lambda k: (steps.get(k) or {}).get("stats") or {}  # noqa: E731
    ingest, clean, match, agg, export = st("ingest"), st("clean"), st("match"), st("aggregate"), st("export")
    mode = spec["scale"]["mode"]
    parts = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' "
             f"content='width=device-width,initial-scale=1'><title>{e(spec['name'])}: datawork report</title>"
             f"<style>{CSS}</style></head><body class='viz-root'><div class='wrap'>"]
    parts.append(f"<a class='back' href='index.html'>All outputs</a><h1>{e(spec['name'])}</h1><p class='sub'>{e(redact(spec['source']['uri']))} · "
                 f"{e(ingest.get('kind', ''))} · <b>{e((mode or '').upper())}</b> mode · "
                 f"{_dt.datetime.now():%Y-%m-%d %H:%M}</p>")

    # tiles
    tiles = [("rows loaded", fmt(ingest.get("rows"))), ("rows after cleaning", fmt(clean.get("rows_out"))),
             ("columns", fmt(len(prof.get("columns", [])))),
             ("quality flags", fmt(len(sugg.get("flags", []))))]
    if match.get("entities") is not None:
        tiles.append(("distinct entities", fmt(match["entities"])))
    if match.get("match_rate") is not None:
        tiles.append(("matched to reference", f"{match['match_rate']:.1%}"))
    if ingest.get("sample_rows"):
        tiles.append(("smoke run: capped at", fmt(ingest["sample_rows"])))
    parts.append("<div class='tiles'>" + "".join(f"<div class='tile'><b>{e(v)}</b><span>{e(k)}</span></div>"
                                                 for k, v in tiles) + "</div>")

    # decisions
    parts.append("<h2>Decisions</h2><p class='muted'>Every fork this run took, what was suggested and why. "
                 "<span class='tag override'>changed</span> marks an answer that differs from the suggestion.</p>")
    drows = []
    for d in decisions:
        changed = _short(d["choice"]) != _short(d["suggested"])
        drows.append(f"<tr><td>{e(d['step'])}</td><td>{e(d['question'])}</td><td><b>{e(_short(d['choice']))}</b>"
                     f"{' <span class=\"tag override\">changed</span>' if changed else ''}</td>"
                     f"<td class='muted'>{e(d.get('reason'))}</td><td><span class='tag'>{e(d['answered_by'])}</span></td></tr>")
    parts.append("<div class='scroll'><table><thead><tr><th>step</th><th>question</th><th>answer</th><th>why</th>"
                 f"<th>by</th></tr></thead><tbody>{''.join(drows)}</tbody></table></div>")

    # pipeline
    prow = [(k, "this file" if k == "report" else v.get("status"), fmt((v.get("stats") or {}).get("rows") or (v.get("stats") or {}).get("rows_out")),
             f"{v.get('seconds', 0):.1f}s") for k, v in steps.items()]
    parts.append("<h2>Pipeline</h2>" + table_html(["step", "status", "rows", "time"], prow, {2, 3}))

    # quality
    flags = sugg.get("flags", [])
    parts.append("<h2>Data quality</h2>")
    if prof.get("sampled"):
        parts.append(f"<p class='muted'>Big mode: counts and nulls cover all {fmt(prof['rows'])} rows; distinct "
                     f"counts are HyperLogLog estimates; the rest comes from a {fmt(prof['sample_rows'])}-row sample.</p>")
    if flags:
        parts.append("<ul>" + "".join(f"<li class='{e(sev)}'><b>{e(col)}</b>: {e(msg)}</li>" for sev, col, msg in flags)
                     + "</ul>")
    else:
        parts.append("<p>No issues found.</p>")
    rej = ingest.get("rejected_rows")
    if rej:
        parts.append(f"<p class='warning'>{fmt(rej)} source rows could not be parsed and were set aside "
                     f"(rejected_rows.tsv).</p>")

    # columns
    roles = {}
    for r, key in (("key", "keys"), ("name", "names"), ("group", "groups"), ("measure", "measures"), ("time", "times")):
        for c in sugg.get(key, []):
            roles.setdefault(c, []).append(r)
    for c in sugg.get("drop_columns", []):
        roles.setdefault(c, []).append("dropped")
    crow = []
    for c in prof.get("columns", []):
        cn = c["clean_name"]
        cast = (sugg.get("casts") or {}).get(cn)
        typ = c["type"] + (f" → {cast}" if cast else "")
        if c["kind"] == "numeric":
            shape = histogram(c.get("histogram") or [])
            summ = f"{fmt(c.get('min'))} … {fmt(c.get('median'))} … {fmt(c.get('max'))}"
        else:
            shape = ""
            summ = ", ".join(f"{v[:24]} ({fmt(n)})" for v, n in (c.get("top") or [])[:3])
        crow.append(f"<tr><td><b>{e(cn)}</b>{'<br><span class=muted>' + e(c['name']) + '</span>' if cn != c['name'] else ''}"
                    f"</td><td>{e(typ)}</td><td>{' '.join(f'<span class=tag>{e(r)}</span>' for r in roles.get(cn, []))}</td>"
                    f"<td class='n'>{c['null_rate']:.1%}</td><td class='n'>{'~' if not c.get('distinct_exact') else ''}"
                    f"{fmt(c['distinct'])}</td><td>{shape}</td><td class='muted'>{e(summ)}</td></tr>")
    parts.append("<h2>Columns</h2><div class='scroll'><table><thead><tr><th>column</th><th>type</th><th>role</th>"
                 "<th class='n'>empty</th><th class='n'>distinct</th><th>shape</th><th>range or top values</th></tr>"
                 f"</thead><tbody>{''.join(crow)}</tbody></table></div>")

    # aggregates
    if agg.get("overall"):
        parts.append("<h2>Totals</h2>" + table_html(
            ["measure", "count", "sum", "mean", "median", "min", "max"],
            [(o["measure"], o["count"], o["sum"], o["mean"], o["median"], o["min"], o["max"]) for o in agg["overall"]],
            {1, 2, 3, 4, 5, 6}))
    top_n = agg.get("top_n", 25)
    charts = []
    for t in agg.get("tables", []):
        if t.get("time"):
            cols = [r[0] for r in con.execute(f"DESCRIBE {q(t['table'])}").fetchall()]
            rows = con.execute(f"SELECT * FROM {q(t['table'])}").fetchall()
            val = cols[2] if len(cols) > 2 else "rows"
            vi = cols.index(val)
            parts.append(f"<h2>Over time: {e(val)} per {e(t['dimension'].split(' by ')[-1])}</h2>"
                         + line([(str(r[0]), r[vi]) for r in rows], label=val))
            parts.append(f"<details><summary>Table</summary>{table_html(cols, rows, set(range(1, len(cols))), 400)}</details>")
            continue
        if t.get("cross"):
            continue
        cols = [r[0] for r in con.execute(f"DESCRIBE {q(t['table'])}").fetchall()]
        rows = con.execute(f"SELECT * FROM {q(t['table'])} LIMIT {int(top_n)}").fetchall()
        val = f"{t['measure']}_sum" if t.get("order") == "sum" else "rows"
        vi = cols.index(val) if val in cols else 1
        title = f"{cols[vi]} by {t['dimension']}"
        sub = f"top {min(top_n, t['groups'])} of {fmt(t['groups'])} groups" if t["groups"] > top_n else \
            f"{fmt(t['groups'])} groups"
        charts.append(f"<div><h3>{e(title)}</h3><p class='muted'>{e(sub)}</p>"
                      f"{hbar([(r[0], r[vi]) for r in rows], value_label=cols[vi])}"
                      f"<details><summary>Table</summary>{table_html(cols, rows, set(range(1, len(cols))))}</details></div>")
    if charts:
        parts.append("<h2>Breakdowns</h2><div class='grid2'>" + "".join(charts) + "</div>")

    # matching
    if match:
        parts.append("<h2>Matching</h2>")
        bm = match.get("by_method", {})
        parts.append("<p>" + " · ".join(f"<b>{e(k)}</b> {fmt(v)} rows" for k, v in bm.items()) + "</p>")
        if match.get("blocking"):
            parts.append(f"<p class='muted'>Blocking: {e(match['blocking'])}.</p>")
        if match.get("guard_rejected"):
            parts.append(f"<p class='muted'>{fmt(match['guard_rejected'])} pairs scored above the threshold but differ "
                         "by a whole word, so they were queued for review instead of merged.</p>")
        if match.get("oversize_blocks"):
            parts.append(f"<p class='warning'>{len(match['oversize_blocks'])} blocks were over max_block and skipped "
                         f"for fuzzy matching (largest: {e(match['oversize_blocks'][0])}).</p>")
        if _exists(con, "entities"):
            rows = con.execute("SELECT entity_name, rows, spellings, array_to_string(examples, ' | ') FROM entities "
                               "WHERE spellings > 1 ORDER BY rows DESC LIMIT 25").fetchall()
            parts.append("<h3>Entities merged from several spellings</h3>"
                         + table_html(["entity", "rows", "spellings", "examples"], rows, {1, 2}))
        if _exists(con, "unmatched"):
            rows = con.execute("SELECT * FROM unmatched LIMIT 25").fetchall()
            parts.append("<h3>Most frequent unmatched names</h3>" + table_html(["name", "rows"], rows, {1}))
        if _exists(con, "review_pairs"):
            cols = [r[0] for r in con.execute("DESCRIBE review_pairs").fetchall()]
            rows = con.execute("SELECT * FROM review_pairs LIMIT 25").fetchall()
            parts.append(f"<h3>Near misses to review ({fmt(match.get('review_pairs'))}"
                         f"{', top 5,000 exported' if (match.get('review_pairs') or 0) > 5000 else ''})</h3>"
                         "<p class='muted'>Scored just under the threshold, or above it but a whole word apart: "
                         "neither merged nor discarded. "
                         "Review them in review_pairs.tsv and raise or lower the threshold.</p>"
                         + table_html(cols, rows, {len(cols) - 1}))

    # cleaning
    if clean:
        parts.append("<h2>Cleaning</h2>")
        if clean.get("cast_failures"):
            rows = [(k, v, ", ".join(map(str, (clean.get("cast_failure_examples") or {}).get(k, []))))
                    for k, v in clean["cast_failures"].items()]
            parts.append("<h3>Values that did not convert (now empty)</h3>"
                         + table_html(["column", "values", "examples"], rows, {1}))
        if clean.get("nulled"):
            parts.append("<p>" + ", ".join(f"{e(k)}: {fmt(v)}" for k, v in clean["nulled"].items())
                         + " placeholder values set to empty.</p>")
        parts.append(f"<p>{fmt(clean.get('dropped_rows'))} rows removed (duplicates and filters).</p>")
        parts.append(f"<details><summary>SQL</summary><pre>{e(clean.get('sql'))}</pre></details>")

    # outputs
    if export.get("files"):
        links = []
        for k, fs in export["files"].items():
            links += [f"<a href='{e(f)}'>{e(f)}</a>" for f in fs]
        parts.append(f"<h2>Outputs</h2><p class='muted'>{e(export.get('dir'))}</p><p>" + " · ".join(links) + "</p>")
    parts.append(f"<details><summary>Workflow</summary><pre>{e(json.dumps(_safe_spec(spec), indent=1, default=str))}"
                 "</pre></details></div></body></html>")
    return "".join(parts)


def _short(v: Any) -> str:
    if v is None:
        return "(none)"
    if isinstance(v, (list, tuple)):
        return ", ".join(map(str, v)) or "(none)"
    if isinstance(v, dict):
        return ", ".join(f"{k}={x}" for k, x in v.items()) or "(none)"
    return str(v)


def _safe_spec(spec: dict) -> dict:
    s = json.loads(json.dumps(spec, default=str))
    s["source"]["uri"] = redact(s["source"]["uri"])
    hdrs = (s["source"].get("options") or {}).get("headers")
    if hdrs:
        s["source"]["options"]["headers"] = {k: "***" for k in hdrs}
    return s


def _exists(con, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [name]).fetchall()[0][0])


def run(con, spec: dict, state: dict, decisions: list[dict]) -> dict:
    out = Path(spec["outputs"]["dir"])
    out.mkdir(parents=True, exist_ok=True)
    p = out / "report.html"
    p.write_text(build(con, spec, state, decisions))
    (out / "decisions.json").write_text(json.dumps(decisions, indent=1, default=str))
    return {"path": str(p), "bytes": p.stat().st_size, "human": human(p.stat().st_size)}
