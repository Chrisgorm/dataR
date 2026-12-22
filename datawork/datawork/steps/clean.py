"""Clean: raw -> clean, as one SQL statement the report can show.

The raw table is never changed, so any cleaning choice can be undone by
changing the workflow and re-running from this step. Every cast is a
TRY_CAST, and the values it could not convert are counted, not hidden.
"""
from __future__ import annotations

from typing import Any

import duckdb

from ..connectors.base import lit, q
from .profile import clean_name

TRUE_WORDS = ("true", "yes", "y", "t", "1")
FALSE_WORDS = ("false", "no", "n", "f", "0")
DATE_FORMATS = ["%m/%d/%Y", "%m/%d/%y", "%Y%m%d", "%d-%b-%Y", "%b %d, %Y"]


def _list(values) -> str:
    return "[" + ", ".join(lit(v) for v in values) + "]"


def column_names(raw_cols: list[str], rename: str) -> dict[str, str]:
    out, used = {}, set()
    for c in raw_cols:
        n = clean_name(c) if rename == "snake_case" else c
        base, i = n, 1
        while n in used:
            i += 1
            n = f"{base}_{i}"
        used.add(n)
        out[c] = n
    return out


def build_sql(con: duckdb.DuckDBPyConnection, raw: str, cfg: dict) -> tuple[str, dict[str, str], dict[str, str]]:
    """(select sql, raw->clean names, clean name -> expression before cast) for the clean table."""
    cols = con.execute(f"DESCRIBE {q(raw)}").fetchall()
    names = column_names([c[0] for c in cols], cfg.get("rename", "snake_case"))
    drops = set(cfg.get("drop_columns") or [])
    casts = cfg.get("casts") or {}
    tokens = cfg.get("null_tokens") or []
    exprs, pre = [], {}
    for raw_name, ctype, *_ in cols:
        cn = names[raw_name]
        if cn in drops or raw_name in drops:
            continue
        e = q(raw_name)
        if ctype.upper() == "VARCHAR":
            if cfg.get("trim_strings", True):
                e = f"trim({e})"
            if tokens:
                e = f"CASE WHEN list_contains({_list(tokens)}, trim({q(raw_name)})) THEN NULL ELSE {e} END"
        pre[cn] = e
        target = casts.get(cn) or casts.get(raw_name)
        if target:
            e = cast_expr(e, target, ctype)
        exprs.append(f"{e} AS {q(cn)}")
    where = " AND ".join(f"({f})" for f in cfg.get("filters") or [])
    distinct = "DISTINCT " if cfg.get("drop_duplicate_rows", True) else ""
    sql = f"SELECT {distinct}{', '.join(exprs)} FROM {q(raw)}" + (f" WHERE {where}" if where else "")
    return sql, names, pre


def cast_expr(e: str, target: str, src_type: str = "VARCHAR") -> str:
    t = target.upper()
    if src_type.upper() != "VARCHAR":
        return f"TRY_CAST({e} AS {t})"
    if t in ("DOUBLE", "FLOAT", "REAL", "BIGINT", "INTEGER", "HUGEINT") or t.startswith("DECIMAL"):
        stripped = f"regexp_replace({e}, '[\\s$€£,%]', '', 'g')"
        if t in ("BIGINT", "INTEGER", "HUGEINT"):
            return f"TRY_CAST(TRY_CAST({stripped} AS DOUBLE) AS {t})"
        return f"TRY_CAST({stripped} AS {t})"
    if t == "DATE":
        return f"coalesce(TRY_CAST({e} AS DATE), try_strptime({e}, {_list(DATE_FORMATS)})::DATE)"
    if t.startswith("TIMESTAMP"):
        return f"coalesce(TRY_CAST({e} AS TIMESTAMP), try_strptime({e}, {_list(DATE_FORMATS)}))"
    if t == "BOOLEAN":
        return (f"CASE WHEN list_contains({_list(TRUE_WORDS)}, lower({e})) THEN true "
                f"WHEN list_contains({_list(FALSE_WORDS)}, lower({e})) THEN false END")
    return f"TRY_CAST({e} AS {t})"


def run(con: duckdb.DuckDBPyConnection, cfg: dict, raw: str = "raw", out: str = "clean") -> dict[str, Any]:
    sql, names, pre = build_sql(con, raw, cfg)
    rows_in = con.execute(f"SELECT count(*) FROM {q(raw)}").fetchall()[0][0]
    con.execute(f"CREATE OR REPLACE TABLE {q(out)} AS SELECT row_number() OVER () AS _row_id, * FROM ({sql})")
    rows_out = con.execute(f"SELECT count(*) FROM {q(out)}").fetchall()[0][0]
    stats: dict[str, Any] = {"rows_in": rows_in, "rows_out": rows_out, "sql": sql,
                             "renamed": {k: v for k, v in names.items() if k != v}, "cast_failures": {},
                             "nulled": {}}
    raw_types = {c[0]: c[1] for c in con.execute(f"DESCRIBE {q(raw)}").fetchall()}
    inv = {v: k for k, v in names.items()}
    parts = []
    for cn, e in pre.items():
        r = inv.get(cn, cn)
        if raw_types.get(r, "").upper() == "VARCHAR":
            parts.append((cn, "nulled", f"sum(CASE WHEN {q(r)} IS NOT NULL AND ({e}) IS NULL THEN 1 ELSE 0 END)"))
        target = (cfg.get("casts") or {}).get(cn) or (cfg.get("casts") or {}).get(r)
        if target:
            ce = cast_expr(e, target, raw_types.get(r, "VARCHAR"))
            parts.append((cn, "cast_failures",
                          f"sum(CASE WHEN ({e}) IS NOT NULL AND ({ce}) IS NULL THEN 1 ELSE 0 END)"))
    if parts:
        vals = con.execute(f"SELECT {', '.join(p[2] for p in parts)} FROM {q(raw)}").fetchall()[0]
        for (cn, kind, _), v in zip(parts, vals):
            if v:
                stats[kind][cn] = int(v)
                if kind == "cast_failures":
                    ex = con.execute(
                        f"SELECT DISTINCT ({pre[cn]})::VARCHAR FROM {q(raw)} WHERE ({pre[cn]}) IS NOT NULL "
                        f"AND ({cast_expr(pre[cn], (cfg.get('casts') or {}).get(cn) or cfg['casts'][inv[cn]], raw_types.get(inv.get(cn, cn), 'VARCHAR'))}) "
                        f"IS NULL LIMIT 5").fetchall()
                    stats.setdefault("cast_failure_examples", {})[cn] = [x[0] for x in ex]
    stats["dropped_rows"] = rows_in - rows_out
    return stats
