"""Profile: what is in each column, what is wrong with it, and what to do next.

The profile is the evidence behind every later suggestion: which text
columns are really numbers or dates, which are identifiers, which are names
worth matching, which are categories worth grouping by, which are measures.

Small profiles every row exactly. Big counts rows and nulls exactly in one
pass, estimates distinct counts with HyperLogLog over every row, and takes
everything else from a reservoir sample.
"""
from __future__ import annotations

import re
from typing import Any

import duckdb

from ..connectors.base import lit, q

NUMERIC = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
           "UINTEGER", "UBIGINT", "FLOAT", "DOUBLE", "REAL")
TEMPORAL = ("DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME")
BOOL_WORDS = ("true", "false", "yes", "no", "y", "n", "t", "f")
DEFAULT_NULL_TOKENS = ["", "NA", "N/A", "n/a", "null", "NULL", "None", "-", "--", "?"]

PATTERNS = {
    "email": r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$",
    "url": r"^https?://",
    "us_zip": r"^\d{5}(-\d{4})?$",
    "phone": r"^\+?1?[\s.\-]?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}$",
    "ein": r"^\d{2}-?\d{7}$",
    "uuid": r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
}
NAMEISH = re.compile(r"(^|_)(name|org|organization|organisation|company|employer|vendor|recipient|"
                     r"grantee|payee|donor|entity|label|title|business|agency|institution|charity)(_|$)")
IDISH = re.compile(r"(^|_)(id|uuid|ein|key|code|zip|zipcode|postal|fips|npi|duns|uei|phone|year|yr)(_|$)")
DECIMAL_TEXT = r"^[\s$€£]*[-+]?[\d,]*\.?\d+(?:[eE][-+]?\d+)?\s*%?\s*$"


def is_numeric(t: str) -> bool:
    return t.upper() in NUMERIC or t.upper().startswith("DECIMAL")


def is_temporal(t: str) -> bool:
    return t.upper() in TEMPORAL or t.upper().startswith("TIMESTAMP")


def clean_name(col: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(col).strip())
    s = re.sub(r"[^0-9A-Za-z]+", "_", s).strip("_").lower()
    if not s:
        s = "col"
    return f"c_{s}" if s[0].isdigit() else s


def profile_table(con: duckdb.DuckDBPyConnection, table: str, mode: str = "small",
                  sample_rows: int = 200_000, null_tokens: list[str] | None = None) -> dict[str, Any]:
    null_tokens = DEFAULT_NULL_TOKENS if null_tokens is None else null_tokens
    cols = con.execute(f"DESCRIBE {q(table)}").fetchall()
    rows = con.execute(f"SELECT count(*) FROM {q(table)}").fetchall()[0][0]
    big = mode == "big"
    base = table
    sampled = False
    if big and rows > sample_rows:
        con.execute(f"CREATE OR REPLACE TEMP TABLE _dw_sample AS SELECT * FROM {q(table)} "
                    f"USING SAMPLE reservoir({int(sample_rows)} ROWS) REPEATABLE (42)")
        base, sampled = "_dw_sample", True

    # One pass over every row for the counts that must be exact (or HLL-estimated).
    parts = []
    for name, ctype, *_ in cols:
        parts.append(f"count({q(name)})")
        parts.append(f"approx_count_distinct({q(name)})" if big else f"count(DISTINCT {q(name)})")
    counts = con.execute(f"SELECT {', '.join(parts)} FROM {q(table)}").fetchall()[0] if cols else ()

    out_cols = []
    tokens = "[" + ", ".join(lit(t) for t in null_tokens) + "]"
    bools = "[" + ", ".join(lit(b) for b in BOOL_WORDS) + "]"
    for i, (name, ctype, *_) in enumerate(cols):
        non_null, distinct = counts[2 * i], counts[2 * i + 1]
        c = {
            "name": name, "clean_name": clean_name(name), "type": ctype,
            "rows": rows, "non_null": non_null, "nulls": rows - non_null,
            "null_rate": (rows - non_null) / rows if rows else 0.0,
            "distinct": distinct, "distinct_exact": not big,
            "unique_rate": distinct / non_null if non_null else 0.0,
        }
        col = q(name)
        if is_numeric(ctype):
            qfn = "approx_quantile" if big else "quantile_cont"
            r = con.execute(
                f"SELECT min({col})::DOUBLE, max({col})::DOUBLE, avg({col})::DOUBLE, stddev_samp({col})::DOUBLE, "
                f"{qfn}({col}, [0.01, 0.25, 0.5, 0.75, 0.99]), sum(CASE WHEN {col} = 0 THEN 1 ELSE 0 END), "
                f"sum(CASE WHEN {col} < 0 THEN 1 ELSE 0 END) FROM {base}").fetchall()[0]
            qs = [float(x) if x is not None else None for x in (r[4] or [None] * 5)]
            c.update(kind="numeric", min=r[0], max=r[1], mean=r[2], std=r[3],
                     p01=qs[0], p25=qs[1], median=qs[2], p75=qs[3], p99=qs[4],
                     zeros=r[5], negatives=r[6])
            if qs[1] is not None and qs[3] is not None:
                iqr = qs[3] - qs[1]
                lo, hi = qs[1] - 3 * iqr, qs[3] + 3 * iqr
                c["outliers"] = con.execute(
                    f"SELECT count(*) FROM {base} WHERE {col} < {lo} OR {col} > {hi}").fetchall()[0][0]
            c["histogram"] = _histogram(con, base, col, r[0], r[1])
        elif is_temporal(ctype):
            r = con.execute(f"SELECT min({col})::VARCHAR, max({col})::VARCHAR FROM {base}").fetchall()[0]
            c.update(kind="temporal", min=r[0], max=r[1])
            c["by_year"] = con.execute(
                f"SELECT year({col}) AS y, count(*) FROM {base} WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY 1"
            ).fetchall()
        elif ctype.upper() == "BOOLEAN":
            c.update(kind="boolean")
        else:
            c.update(kind="text" if ctype.upper() == "VARCHAR" else "other")
        if c["kind"] in ("text", "other"):
            txt = f"{col}::VARCHAR"
            r = con.execute(
                f"""SELECT
                    min(length({txt})), max(length({txt})), avg(length({txt}))::DOUBLE,
                    sum(CASE WHEN {txt} <> trim({txt}) THEN 1 ELSE 0 END),
                    sum(CASE WHEN list_contains({tokens}, trim({txt})) THEN 1 ELSE 0 END),
                    sum(CASE WHEN NOT list_contains({tokens}, trim({txt})) THEN 1 ELSE 0 END),
                    sum(CASE WHEN regexp_matches({txt}, {lit(DECIMAL_TEXT)})
                             AND NOT list_contains({tokens}, trim({txt})) THEN 1 ELSE 0 END),
                    sum(CASE WHEN regexp_matches(trim({txt}), '^0\\d+$') THEN 1 ELSE 0 END),
                    sum(CASE WHEN regexp_matches(regexp_replace({txt}, '[\\s$€£,]', '', 'g'), '^[-+]?\\d+$')
                             THEN 1 ELSE 0 END),
                    sum(CASE WHEN TRY_CAST(trim({txt}) AS DATE) IS NOT NULL
                             OR try_strptime(trim({txt}), ['%m/%d/%Y', '%m/%d/%y', '%Y%m%d', '%d-%b-%Y', '%b %d, %Y'])
                                IS NOT NULL THEN 1 ELSE 0 END),
                    sum(CASE WHEN TRY_CAST(trim({txt}) AS TIMESTAMP) IS NOT NULL
                             AND TRY_CAST(trim({txt}) AS DATE)::TIMESTAMP <> TRY_CAST(trim({txt}) AS TIMESTAMP)
                             THEN 1 ELSE 0 END),
                    sum(CASE WHEN list_contains({bools}, lower(trim({txt}))) THEN 1 ELSE 0 END),
                    sum(CASE WHEN {txt} <> upper({txt}) AND {txt} <> lower({txt}) THEN 1 ELSE 0 END),
                    sum(CASE WHEN {txt} = upper({txt}) AND {txt} <> lower({txt}) THEN 1 ELSE 0 END)
                FROM {base} WHERE {col} IS NOT NULL""").fetchall()[0]
            filled = r[5] or 0
            c.update(min_len=r[0], max_len=r[1], avg_len=r[2], untrimmed=r[3] or 0,
                     null_tokens=r[4] or 0, filled=filled,
                     numeric_rate=(r[6] or 0) / filled if filled else 0.0,
                     leading_zero=r[7] or 0,
                     integer_rate=(r[8] or 0) / filled if filled else 0.0,
                     date_rate=(r[9] or 0) / filled if filled else 0.0,
                     timestamp_rate=(r[10] or 0) / filled if filled else 0.0,
                     bool_rate=(r[11] or 0) / filled if filled else 0.0,
                     mixed_case=r[12] or 0, upper_case=r[13] or 0)
            c["tokens_seen"] = [t for (t,) in con.execute(
                f"SELECT DISTINCT trim({txt}) FROM {base} WHERE list_contains({tokens}, trim({txt})) LIMIT 20"
            ).fetchall()]
            pats = {}
            for pname, rx in PATTERNS.items():
                n = con.execute(f"SELECT count(*) FROM {base} WHERE regexp_matches(trim({txt}), {lit(rx)})"
                                ).fetchall()[0][0]
                if filled and n / filled >= 0.8:
                    pats[pname] = n / filled
            c["patterns"] = pats
        c["top"] = [(str(v), n) for v, n in con.execute(
            f"SELECT {col}::VARCHAR AS v, count(*) AS n FROM {base} WHERE {col} IS NOT NULL "
            f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 10").fetchall()]
        out_cols.append(c)

    # Columns that repeat another column value for value (a copied id, two names for one field).
    same = []
    by_shape: dict[tuple, list[str]] = {}
    for c in out_cols:
        if c["non_null"]:
            by_shape.setdefault((c["type"], c["non_null"], c["distinct"]), []).append(c["name"])
    for group in by_shape.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if any(b == x for _, x in same):
                    continue
                diff = con.execute(f"SELECT count(*) FROM {q(table)} WHERE {q(a)} IS DISTINCT FROM {q(b)}"
                                   ).fetchall()[0][0]
                if diff == 0:
                    same.append((a, b))
    dup = None
    try:
        dup = rows - con.execute(f"SELECT count(*) FROM (SELECT DISTINCT * FROM {q(table)})").fetchall()[0][0]
    except duckdb.Error:
        pass
    return {"table": table, "rows": rows, "columns": out_cols, "duplicate_rows": dup, "same_columns": same,
            "sampled": sampled, "sample_rows": sample_rows if sampled else rows, "mode": mode}


def _histogram(con, base, col, lo, hi, bins: int = 20) -> list[tuple[float, float, int]]:
    if lo is None or hi is None:
        return []
    if lo == hi:
        n = con.execute(f"SELECT count({col}) FROM {base}").fetchall()[0][0]
        return [(lo, hi, n)]
    w = (hi - lo) / bins
    rows = con.execute(
        f"SELECT least(floor(({col} - {lo}) / {w})::INT, {bins - 1}) AS b, count(*) FROM {base} "
        f"WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall()
    have = dict(rows)
    return [(lo + i * w, lo + (i + 1) * w, have.get(i, 0)) for i in range(bins)]


# -- suggestions --------------------------------------------------------------------------------------

def suggest(profile: dict) -> dict[str, Any]:
    """Turn the profile into proposed answers for every later fork, each with its evidence."""
    rows = profile["rows"] or 1
    casts, why_cast, drops, why_drop, flags = {}, {}, [], {}, []
    tokens: set[str] = set()
    keys, names, groups, measures, times = [], [], [], [], []
    for a, b in profile.get("same_columns") or []:
        b_clean = clean_name(b)
        if b_clean not in drops:
            drops.append(b_clean)
            why_drop[b_clean] = f"identical to {clean_name(a)} in every row"
    for c in profile["columns"]:
        cn, kind = c["clean_name"], c["kind"]
        if cn in drops:
            pass
        elif c["null_rate"] >= 0.95 and rows > 1:
            drops.append(cn)
            why_drop[cn] = f"{c['null_rate']:.0%} empty"
        elif c["distinct"] <= 1 and rows > 1:
            drops.append(cn)
            why_drop[cn] = "one value in every row"
        elif c["null_rate"] >= 0.5:
            flags.append(("warning", cn, f"{c['null_rate']:.0%} of rows are empty"))
        if kind == "text":
            tokens.update(t for t in c.get("tokens_seen", []))
            if c.get("untrimmed"):
                flags.append(("info", cn, f"{c['untrimmed']:,} values have leading or trailing spaces"))
            if c.get("null_tokens"):
                flags.append(("warning", cn, f"{c['null_tokens']:,} values are placeholders for empty "
                                             f"({', '.join(repr(t) for t in c['tokens_seen'][:5])})"))
            code_like = c.get("leading_zero", 0) > 0 or IDISH.search(cn) or c.get("patterns", {}).keys() & {
                "us_zip", "ein", "phone"}
            if c["numeric_rate"] >= 0.98 and c["filled"] and not code_like:
                casts[cn] = "BIGINT" if c["integer_rate"] >= 0.999 else "DOUBLE"
                why_cast[cn] = f"{c['numeric_rate']:.1%} of values read as numbers"
            elif c["numeric_rate"] >= 0.98 and code_like:
                flags.append(("info", cn, "looks numeric but is a code (leading zeros or an ID name): kept as text"))
            elif c["date_rate"] >= 0.98 and c["filled"] and c["numeric_rate"] < 0.5:
                casts[cn] = "TIMESTAMP" if c["timestamp_rate"] >= 0.5 else "DATE"
                why_cast[cn] = f"{c['date_rate']:.1%} of values read as dates"
            elif c["bool_rate"] >= 0.999 and c["distinct"] <= 2 and c["filled"]:
                casts[cn] = "BOOLEAN"
                why_cast[cn] = "only yes/no style values"
            elif 0.5 <= c["numeric_rate"] < 0.98:
                flags.append(("warning", cn, f"{c['numeric_rate']:.0%} numeric: mixed numbers and text"))
        if kind == "numeric" and c.get("outliers"):
            flags.append(("info", cn, f"{c['outliers']:,} values far outside the middle half (3x IQR)"))
        if kind == "numeric" and c.get("negatives") and c.get("negatives") < 0.01 * rows:
            flags.append(("warning", cn, f"{c['negatives']:,} negative values in a mostly positive column"))

        # roles, judged on what the column will be after cleaning
        typ = casts.get(cn) or c["type"]
        numeric_after = is_numeric(typ)
        temporal_after = is_temporal(typ) or typ in ("DATE", "TIMESTAMP")
        if cn in drops:
            continue
        # A unique number is a key only by name: in a small table every amount can be unique too.
        if (c["non_null"] == rows and c["unique_rate"] >= 0.999 and rows > 1
                and (c.get("avg_len") or 0) <= 64 and (not numeric_after or IDISH.search(cn))):
            keys.append(cn)
        if temporal_after:
            times.append(cn)
        elif numeric_after and not IDISH.search(cn) and cn not in keys and c["distinct"] > 10:
            measures.append(cn)
        elif kind == "text" and not numeric_after:
            # Repeats are expected: a grantee named in 40 rows is exactly what matching is for.
            if NAMEISH.search(cn) and (c.get("avg_len") or 0) >= 3 and c["distinct"] >= 5:
                names.append(cn)
            if (2 <= c["distinct"] <= 50 and rows / max(1, c["distinct"]) >= 5 and cn not in keys
                    and c["null_rate"] < 0.5 and not IDISH.search(cn)):
                groups.append(cn)
        elif kind == "boolean" or typ == "BOOLEAN":
            groups.append(cn)
    if profile.get("duplicate_rows"):
        flags.append(("warning", "(rows)", f"{profile['duplicate_rows']:,} rows are exact duplicates"))
    groups.sort(key=lambda g: _distinct(profile, g))
    return {
        "casts": casts, "why_cast": why_cast, "drop_columns": drops, "why_drop": why_drop,
        "null_tokens": sorted(tokens), "trim": any(c.get("untrimmed") for c in profile["columns"]),
        "dedupe_rows": bool(profile.get("duplicate_rows")),
        "keys": keys, "names": names, "groups": groups, "measures": measures, "times": times,
        "flags": flags,
    }


def _distinct(profile, cn):
    for c in profile["columns"]:
        if c["clean_name"] == cn:
            return c["distinct"]
    return 0
