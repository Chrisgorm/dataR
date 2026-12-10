"""Aggregate: the summaries a reader actually looks at.

Mirrors 990tools' ratios -> percentiles steps: per-group totals, derived
ratios on every row, and each row's percentile rank inside its group, so a
reader can see not only that a value is large but that it is large *for its
kind*.
"""
from __future__ import annotations

from typing import Any

import duckdb

from ..connectors.base import q

AGG_SQL = {
    "count": "count({c})", "sum": "sum({c})", "mean": "avg({c})", "median": "median({c})",
    "min": "min({c})", "max": "max({c})", "std": "stddev_samp({c})", "distinct": "count(DISTINCT {c})",
}
GRAINS = ("day", "week", "month", "quarter", "year")


def _table_exists(con, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [name]).fetchall()[0][0])


def source_table(con) -> str:
    return "matched" if _table_exists(con, "matched") else "clean"


def run(con: duckdb.DuckDBPyConnection, cfg: dict) -> dict[str, Any]:
    src = source_table(con)
    cols = {r[0]: r[1] for r in con.execute(f"DESCRIBE {q(src)}").fetchall()}
    groups = [g for g in cfg.get("group_by") or [] if g in cols]
    measures = [m for m in cfg.get("measures") or [] if m in cols]
    aggs = [a for a in cfg.get("aggs") or ["count", "sum"] if a in AGG_SQL]
    top_n = int(cfg.get("top_n") or 25)
    tables: list[dict] = []

    # enriched: every row, plus ratios and percentile ranks
    extra = []
    for r in cfg.get("ratios") or []:
        if r.get("numerator") in cols and r.get("denominator") in cols:
            extra.append(f"{q(r['numerator'])}::DOUBLE / nullif({q(r['denominator'])}::DOUBLE, 0) "
                         f"AS {q(r.get('name') or r['numerator'] + '_per_' + r['denominator'])}")
    rank = cfg.get("rank_measure")
    if rank in cols:
        part = f"PARTITION BY {q(groups[0])} " if groups else ""
        extra.append(f"CASE WHEN {q(rank)} IS NULL THEN NULL ELSE round(100 * percent_rank() OVER "
                     f"({part}ORDER BY {q(rank)}), 1) END AS {q(rank + '_pctile')}")
    con.execute(f"CREATE OR REPLACE TABLE enriched AS SELECT *{''.join(', ' + e for e in extra)} FROM {q(src)}")

    total = con.execute("SELECT count(*) FROM enriched").fetchall()[0][0]
    overall = []
    for m in measures:
        r = con.execute(f"SELECT count({q(m)}), sum({q(m)})::DOUBLE, avg({q(m)})::DOUBLE, median({q(m)})::DOUBLE, "
                        f"min({q(m)})::DOUBLE, max({q(m)})::DOUBLE FROM enriched").fetchall()[0]
        overall.append({"measure": m, "count": r[0], "sum": r[1], "mean": r[2], "median": r[3],
                        "min": r[4], "max": r[5]})

    dims = list(groups)
    if "entity_name" in cols:
        dims.append("entity_name")
    elif "ref_name" in cols:
        dims.append("ref_name")
    for g in dims:
        # entity_name labels a cluster; with blocking, two clusters can share a label.
        keys = [g, "entity_id"] if g == "entity_name" else [g]
        sel = [", ".join(q(k) for k in keys), "count(*) AS rows", f"round(100.0 * count(*) / {max(total, 1)}, 2) AS pct_rows"]
        for m in measures:
            for a in aggs:
                if a == "count":
                    continue
                sel.append(f"{AGG_SQL[a].format(c=q(m))}::DOUBLE AS {q(m + '_' + a)}")
            if "sum" in aggs:
                sel.append(f"round(100.0 * sum({q(m)}) / nullif(sum(sum({q(m)})) OVER (), 0), 2) "
                           f"AS {q(m + '_pct_of_total')}")
        order = f"{q(measures[0] + '_sum')} DESC NULLS LAST" if measures and "sum" in aggs else "rows DESC"
        name = "by_entity" if g == "entity_name" else f"by_{g}"
        con.execute(f"CREATE OR REPLACE TABLE {q(name)} AS SELECT {', '.join(sel)} FROM enriched "
                    f"GROUP BY {', '.join(q(k) for k in keys)} ORDER BY {order}")
        n = con.execute(f"SELECT count(*) FROM {q(name)}").fetchall()[0][0]
        tables.append({"table": name, "dimension": g, "groups": n, "measure": measures[0] if measures else None,
                       "order": "sum" if measures and "sum" in aggs else "rows"})
    if len(groups) >= 2:
        g1, g2 = groups[:2]
        name = f"by_{g1}_x_{g2}"
        msel = "".join(f", sum({q(m)})::DOUBLE AS {q(m + '_sum')}" for m in measures[:1])
        con.execute(f"CREATE OR REPLACE TABLE {q(name)} AS SELECT {q(g1)}, {q(g2)}, count(*) AS rows{msel} "
                    f"FROM enriched GROUP BY ALL ORDER BY rows DESC")
        tables.append({"table": name, "dimension": f"{g1} x {g2}", "cross": [g1, g2],
                       "groups": con.execute(f"SELECT count(*) FROM {q(name)}").fetchall()[0][0]})

    tc = cfg.get("time_column")
    if tc in cols:
        grain = cfg.get("time_grain") if cfg.get("time_grain") in GRAINS else "month"
        msel = "".join(f", sum({q(m)})::DOUBLE AS {q(m + '_sum')}" for m in measures[:2])
        con.execute(f"CREATE OR REPLACE TABLE trend AS SELECT date_trunc('{grain}', {q(tc)}::TIMESTAMP)::DATE "
                    f"AS period, count(*) AS rows{msel} FROM enriched WHERE {q(tc)} IS NOT NULL "
                    f"GROUP BY 1 ORDER BY 1")
        tables.append({"table": "trend", "dimension": f"{tc} by {grain}", "time": True,
                       "groups": con.execute("SELECT count(*) FROM trend").fetchall()[0][0]})
    return {"source": src, "rows": total, "overall": overall, "tables": tables, "top_n": top_n,
            "enriched_columns": [e.rsplit(" AS ", 1)[1].strip('"') for e in extra]}
