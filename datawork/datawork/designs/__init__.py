"""Output designs, modeled on the tools at datarepublican.com.

| design  | site tools it follows                         | needs                                   |
|---------|-----------------------------------------------|-----------------------------------------|
| sankey  | Charity explorer, Show Don't Tell, Charity graph | a from column and a to column (an amount) |
| network | EA explorer, DSA explorer, TrumpBlogs graph   | a from column and a to column           |
| map     | the early-vote and migration maps             | a US state column                       |
| trend   | early vote "against the same point in 2022 and 2024" | a date column spanning 2+ years   |
| table   | Principal officer search, Federal grant search | nothing: every run can have it         |
| report  | (datawork's own run report)                   | nothing                                 |

`detect()` says which designs this data can carry, with the columns each
would use and why; the wizard offers them in that order and `render()`
writes the chosen ones plus an index page linking them.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb

from ..connectors.base import q

ORDER = ["sankey", "network", "map", "trend", "table", "report"]
TITLES = {
    "sankey": ("Money flow", "Sankey of who pays whom, like the Charity explorer"),
    "network": ("Network", "Who connects to whom, like the EA and DSA explorers"),
    "map": ("State map", "Totals by state, like the early-vote maps"),
    "trend": ("Year over year", "This year against the same point in earlier years, like the early-vote trackers"),
    "table": ("Search", "Every row, searchable and sortable, like officer and grant search"),
    "report": ("Run report", "Decisions, data quality, column profiles and summaries"),
}

FROM_RX = re.compile(r"(^|_)(from|source|src|donor|funder|grantor|payer|filer|agency|sponsor|parent|giver|"
                     r"contributor|committee|awarding|employer|org|organization|company|sender)(_|$)")
TO_RX = re.compile(r"(^|_)(to|target|dst|recipient|grantee|payee|vendor|beneficiary|awardee|receiver|"
                   r"candidate|subsidiary|child|member|person|officer)(_|$)")
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}
STATE_LOOKUP = {**{k.lower(): k for k in STATES}, **{v.lower(): k for k, v in STATES.items()}}


def _cols(con, table="enriched") -> dict[str, str]:
    return {r[0]: r[1] for r in con.execute(f"DESCRIBE {q(table)}").fetchall()}


def state_rate(con, col: str, table="enriched") -> float:
    vals = con.execute(f"SELECT lower(trim({q(col)}::VARCHAR)), count(*) FROM {q(table)} "
                       f"WHERE {q(col)} IS NOT NULL GROUP BY 1").fetchall()
    total = sum(n for _, n in vals)
    hit = sum(n for v, n in vals if v in STATE_LOOKUP)
    return hit / total if total else 0.0


def party_columns(sug: dict, cols: dict[str, str]) -> tuple[str | None, str | None, str]:
    """The (from, to) pair for flows and networks, and why."""
    text = [c for c, t in cols.items() if t == "VARCHAR" and not c.startswith("_")]
    entity = "entity_name" if "entity_name" in cols else ("ref_name" if "ref_name" in cols else None)
    names = [n for n in sug.get("names", []) if n in cols]
    srcs = [c for c in text if FROM_RX.search(c)]
    tgts = [c for c in text if TO_RX.search(c) and c not in srcs]
    if srcs and tgts:
        return srcs[0], tgts[0], f"'{srcs[0]}' reads as the payer and '{tgts[0]}' as the payee"
    if len(names) >= 2:
        return names[0], names[1], f"two name columns, '{names[0]}' and '{names[1]}'"
    target = entity or (names[0] if names else None)
    groups = [g for g in sug.get("groups", []) if g in cols]
    if target and groups:
        return groups[0], target, f"no payer column, so flows run from the category '{groups[0]}' to '{target}'"
    return None, None, "needs two columns of parties (a from and a to)"


def detect(con: duckdb.DuckDBPyConnection, spec: dict, state: dict) -> dict[str, dict[str, Any]]:
    """For each design: available, suggested, reason, and the config it would use."""
    sug = state.get("suggestions") or {}
    cols = _cols(con)
    agg = spec.get("aggregate") or {}
    measure = (agg.get("measures") or [None])[0]
    out: dict[str, dict[str, Any]] = {}

    src, tgt, why = party_columns(sug, cols)
    flow_ok = bool(src and tgt)
    real_pair = flow_ok and not why.startswith("no payer")
    out["sankey"] = {"available": flow_ok, "suggested": flow_ok and bool(measure),
                     "reason": why + (f", sized by {measure}" if measure else ", sized by row count"),
                     "config": {"source": src, "target": tgt, "value": measure, "top_n": 12}}
    out["network"] = {"available": flow_ok, "suggested": real_pair,
                      "reason": why if real_pair else (why if not flow_ok else
                                                       "only a category-to-name link, which a network shows poorly"),
                      "config": {"source": src, "target": tgt, "value": measure, "max_nodes": 300}}

    geo = None
    for c, t in cols.items():
        if t == "VARCHAR" and re.search(r"(^|_)(state|st|state_code|province)(_|$)", c) and state_rate(con, c) >= 0.8:
            geo = c
            break
    if not geo:
        for c, t in cols.items():
            if t == "VARCHAR" and not c.startswith("_") and state_rate(con, c) >= 0.9:
                geo = c
                break
    out["map"] = {"available": bool(geo), "suggested": bool(geo),
                  "reason": f"'{geo}' holds US states" if geo else "no column of US states",
                  "config": {"column": geo, "value": measure}}

    tc = agg.get("time_column")
    years = 0
    if tc and tc in cols:
        years = con.execute(f"SELECT count(DISTINCT year({q(tc)}::DATE)) FROM enriched").fetchall()[0][0] or 0
    out["trend"] = {"available": years >= 2, "suggested": years >= 2,
                    "reason": f"'{tc}' covers {years} years" if tc else "no date column chosen",
                    "config": {"column": tc, "value": measure}}

    rows = con.execute("SELECT count(*) FROM enriched").fetchall()[0][0]
    out["table"] = {"available": True, "suggested": True,
                    "reason": f"{rows:,} rows" + (", the first 50,000 embedded" if rows > 50_000 else ""),
                    "config": {"max_rows": 50_000}}
    out["report"] = {"available": True, "suggested": True, "reason": "the record of the run", "config": {}}
    return out


def render(con: duckdb.DuckDBPyConnection, spec: dict, state: dict, out: Path) -> dict[str, Any]:
    from . import network, sankey, statemap, table, trend

    chosen = [d for d in ORDER if d in (spec["outputs"].get("designs") or []) and d != "report"]
    cfgs = spec.get("designs") or {}
    made: dict[str, Any] = {}
    mods = {"sankey": sankey, "network": network, "map": statemap, "trend": trend, "table": table}
    for d in chosen:
        try:
            made[d] = mods[d].render(con, spec, cfgs.get(d) or {}, out)
        except Exception as exc:  # one design failing must not cost the others
            made[d] = {"error": str(exc)}
    return made


def index_page(spec: dict, made: dict[str, Any], has_report: bool) -> str:
    from .common import e, page

    cards = []
    files = {"sankey": "sankey.html", "network": "network.html", "map": "map.html", "trend": "trend.html",
             "table": "table.html", "report": "report.html"}
    for d in ORDER:
        if d == "report" and not has_report:
            continue
        if d != "report" and d not in made:
            continue
        title, tagline = TITLES[d]
        err = (made.get(d) or {}).get("error")
        inner = (f"<b style='display:block;font-size:22px;letter-spacing:-.02em;margin:0 0 4px'>{e(title)}</b>"
                 f"<span class='dw-label'>{e(tagline)}</span>"
                 + (f"<span class='dw-note' style='color:#EF3E28'>Not drawn: {e(err)}</span>" if err else ""))
        cards.append(f"<a class='dw-panel' style='display:block;text-decoration:none;color:inherit' "
                     f"href='{files[d]}'>{inner}</a>" if not err else f"<div class='dw-panel'>{inner}</div>")
    body = ("<div style='display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(280px,1fr))'>"
            + "".join(cards) + "</div>")
    return page(spec["name"], "The outputs of this run. Each page stands alone and opens from disk.", body,
                count=f"{len(cards)} outputs", back=None)
