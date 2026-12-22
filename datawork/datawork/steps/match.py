"""Match: decide which rows are the same real-world entity.

Modeled on 990tools' EIN matching (einless -> match -> grant_match): a
cascade from cheapest and surest to most expensive and least sure, and
every match labeled with the rung that made it.

  exact       the text is identical
  normalized  identical after lowercasing, dropping punctuation and legal
              suffixes ("Acme, Inc." == "ACME INC")
  fuzzy       rapidfuzz score >= threshold, compared only within a
              block (Big always blocks; Small blocks once there are more than
              5,000 distinct names, because all-pairs grows with the square)

Scores just under the threshold go to a review queue (review_pairs.tsv)
instead of being merged or dropped: the near misses are where a person,
or later an LLM, is worth asking.

Two modes:
  dedupe     cluster rows within the dataset -> entity_id per row
  reference  look each row up in another dataset (any source URI) -> ref key per row
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterable

import duckdb
import pandas as pd
from rapidfuzz import fuzz, process

from ..connectors.base import lit, q

SUFFIXES = ["inc", "incorporated", "llc", "l l c", "ltd", "limited", "corp", "corporation", "co",
            "company", "plc", "lp", "llp", "pc", "pllc", "the", "assn", "association"]
ALL_PAIRS_LIMIT = 5000
# token_set scores a name 100 against any longer name that contains all its
# words ("Anthropic" vs "Anthropic Fellows Program"), and union-find then
# chains whole families of programs into one entity. token_sort compares the
# whole name, word order ignored, and is the default for that reason.
SCORERS = {
    "token_sort": fuzz.token_sort_ratio,
    "token_set": fuzz.token_set_ratio,
    "ratio": fuzz.ratio,
    "wratio": fuzz.WRatio,
}
_SUFFIX_RX = re.compile(r"\b(" + "|".join(re.escape(s) for s in SUFFIXES) + r")\b")


def normalize(s: Any) -> str:
    if s is None or (isinstance(s, float) and s != s):
        return ""
    s = str(s).lower().replace("&", " and ")
    s = re.sub(r"[^0-9a-z]+", " ", s)
    s = _SUFFIX_RX.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def register(con: duckdb.DuckDBPyConnection) -> None:
    """Expose normalize() to SQL so the exact rungs run inside DuckDB."""
    try:
        con.execute("SELECT _dw_normalize('x')")
    except duckdb.Error:
        con.create_function("_dw_normalize", normalize, ["VARCHAR"], "VARCHAR",
                            null_handling="special", side_effects=False)


class UnionFind:
    def __init__(self):
        self.parent: dict[Any, Any] = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _blocks(items: list[tuple[str, str]], force: bool) -> Iterable[tuple[str, list[str]]]:
    """items: (block_key, norm). Group norms by block key, plus first token when forced."""
    groups: dict[str, list[str]] = defaultdict(list)
    for bk, n in items:
        key = bk
        if force:
            key = f"{bk}\x1f{n.split(' ', 1)[0]}" if n else bk
        groups[key].append(n)
    for k, v in groups.items():
        yield k, sorted(set(v))


def words_agree(a: str, b: str, floor: float = 80) -> bool:
    """Every word one name has and the other lacks must be a misspelling of one the other has.

    A character score alone merges "river fund of iowa" with "river fund of ohio" (91)
    and "hope fund" with "hope trust": one whole word apart, different organizations.
    """
    ta, tb = set(a.split()), set(b.split())
    for x, other in ((ta - tb, tb - ta), (tb - ta, ta - tb)):
        for w in x:
            if not other or max(fuzz.ratio(w, o) for o in other) < floor:
                return False
    return True


MAX_REVIEW = 5000


def _fuzzy_pairs(norms: list[str], lo: float, scorer=fuzz.token_sort_ratio) -> list[tuple[str, str, float]]:
    if len(norms) < 2:
        return []
    m = process.cdist(norms, norms, scorer=scorer, score_cutoff=lo, workers=-1)
    out = []
    rows, cols = m.nonzero()
    for i, j in zip(rows, cols):
        if i < j:
            out.append((norms[i], norms[j], float(m[i, j])))
    return out


def dedupe(con: duckdb.DuckDBPyConnection, cfg: dict, mode: str, src: str = "clean",
           out: str = "matched") -> dict[str, Any]:
    col = cfg["column"]
    block_on = cfg.get("block_on") or []
    method = cfg.get("method", "fuzzy")
    thr = float(cfg.get("threshold", 90))
    band = float(cfg.get("review_band", 8))
    scorer = SCORERS[cfg.get("scorer") or "token_sort"]
    register(con)
    bexpr = " || '\x1f' || ".join(f"coalesce({q(b)}::VARCHAR, '')" for b in block_on) if block_on else "''"
    con.execute(f"""CREATE OR REPLACE TEMP TABLE _dw_names AS
        SELECT {q(col)}::VARCHAR AS name, _dw_normalize({q(col)}::VARCHAR) AS norm, {bexpr} AS block,
               count(*) AS n
        FROM {q(src)} WHERE {q(col)} IS NOT NULL GROUP BY ALL""")
    names = con.execute("SELECT name, norm, block, n FROM _dw_names").df()
    uf = UnionFind()
    how: dict[tuple, tuple[str, float]] = {}
    for _, r in names.iterrows():
        node = (r["block"], r["norm"])
        uf.find(node)
        if method == "exact":
            # exact: the text itself is the identity
            node = (r["block"], "\x00" + r["name"])
            uf.find(node)
    review: list[tuple] = []
    stats: dict[str, Any] = {"distinct_names": len(names), "blocks": 0, "oversize_blocks": [],
                             "fuzzy_pairs": 0, "review_pairs": 0, "guard_rejected": 0}
    guard = cfg.get("word_guard", True)
    if method == "fuzzy":
        items = list(zip(names["block"], names["norm"]))
        distinct = len(set(items))
        force = mode == "big" or distinct > ALL_PAIRS_LIMIT
        stats["blocking"] = ("first token" + (" + " + ", ".join(block_on) if block_on else "")) if force \
            else (", ".join(block_on) or "none: every pair compared")
        max_block = int(cfg.get("max_block", 5000))
        for key, norms in _blocks(items, force):
            stats["blocks"] += 1
            if len(norms) > max_block:
                stats["oversize_blocks"].append((key.replace("\x1f", " / "), len(norms)))
                continue
            block = key.split("\x1f")[0] if force else key
            for a, b, s in _fuzzy_pairs([n for n in norms if n], thr - band, scorer):
                if s >= thr and guard and not words_agree(a, b):
                    stats["guard_rejected"] += 1
                    review.append((block, a, b, s))
                elif s >= thr:
                    uf.union((block, a), (block, b))
                    how[(block, a)] = how[(block, b)] = ("fuzzy", s)
                    stats["fuzzy_pairs"] += 1
                else:
                    review.append((block, a, b, s))
    names["node"] = [(b, ("\x00" + nm) if method == "exact" else n)
                     for b, n, nm in zip(names["block"], names["norm"], names["name"])]
    names["root"] = [uf.find(x) for x in names["node"]]
    # Entity label: the most common spelling in the cluster.
    names = names.sort_values(["root", "n"], ascending=[True, False])
    label = names.groupby("root", sort=False)["name"].first()
    ids = {root: i + 1 for i, root in enumerate(label.index)}
    names["entity_id"] = names["root"].map(ids)
    names["entity_name"] = names["root"].map(label)
    spellings = names.groupby("root")["name"].nunique()
    names["match_method"] = [
        how[node][0] if node in how else ("exact" if spellings[root] == 1 else "normalized")
        for node, root in zip(names["node"], names["root"])
    ]
    names["match_score"] = [how[node][1] if node in how else 100.0 for node in names["node"]]
    m = names[["name", "block", "entity_id", "entity_name", "match_method", "match_score"]]
    con.register("_dw_m", m)
    con.execute(f"""CREATE OR REPLACE TABLE {q(out)} AS
        SELECT s.*, m.entity_id, m.entity_name, m.match_method, m.match_score
        FROM {q(src)} s LEFT JOIN _dw_m m
          ON s.{q(col)}::VARCHAR = m.name AND {bexpr.replace('coalesce(', 'coalesce(s.') if block_on else "''"} = m.block""")
    con.unregister("_dw_m")
    con.execute(f"""CREATE OR REPLACE TABLE entities AS
        SELECT entity_id, any_value(entity_name) AS entity_name, count(*) AS rows,
               count(DISTINCT {q(col)}) AS spellings, list(DISTINCT {q(col)})[1:10] AS examples
        FROM {q(out)} WHERE entity_id IS NOT NULL GROUP BY entity_id ORDER BY rows DESC""")
    rv = pd.DataFrame(review, columns=["block", "name_a", "name_b", "score"]).sort_values("score", ascending=False)
    stats["review_total"] = len(rv)
    rv = rv.head(MAX_REVIEW)
    if not block_on:
        rv = rv.drop(columns=["block"])
    con.register("_dw_rv", rv)
    con.execute("CREATE OR REPLACE TABLE review_pairs AS SELECT * FROM _dw_rv")
    con.unregister("_dw_rv")
    ent = con.execute("SELECT count(*), sum(CASE WHEN spellings > 1 THEN 1 ELSE 0 END) FROM entities").fetchall()[0]
    stats.update(entities=ent[0], merged_entities=int(ent[1] or 0), review_pairs=stats["review_total"],
                 rows=con.execute(f"SELECT count(*) FROM {q(out)}").fetchall()[0][0],
                 by_method=dict(con.execute(
                     f"SELECT coalesce(match_method, 'empty'), count(*) FROM {q(out)} GROUP BY 1").fetchall()))
    return stats


def reference(con: duckdb.DuckDBPyConnection, cfg: dict, mode: str, src: str = "clean",
              ref: str = "reference", out: str = "matched") -> dict[str, Any]:
    col = cfg["column"]
    rcfg = cfg["reference"]
    rcol, rkey = rcfg["column"], rcfg.get("key") or rcfg["column"]
    thr = float(cfg.get("threshold", 90))
    band = float(cfg.get("review_band", 8))
    method = cfg.get("method", "fuzzy")
    scorer = SCORERS[cfg.get("scorer") or "token_sort"]
    register(con)
    con.execute(f"""CREATE OR REPLACE TEMP TABLE _dw_ref AS
        SELECT {q(rcol)}::VARCHAR AS rname, _dw_normalize({q(rcol)}::VARCHAR) AS rnorm,
               any_value({q(rkey)})::VARCHAR AS rkey
        FROM {q(ref)} WHERE {q(rcol)} IS NOT NULL GROUP BY 1, 2""")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE _dw_src AS
        SELECT {q(col)}::VARCHAR AS name, _dw_normalize({q(col)}::VARCHAR) AS norm, count(*) AS n
        FROM {q(src)} WHERE {q(col)} IS NOT NULL GROUP BY 1, 2""")
    # rung 1 and 2 stay in SQL
    con.execute("""CREATE OR REPLACE TEMP TABLE _dw_hits AS
        SELECT s.name, r.rkey, r.rname, 'exact' AS match_method, 100.0 AS match_score
        FROM _dw_src s JOIN (SELECT rname, any_value(rkey) AS rkey FROM _dw_ref GROUP BY 1) r ON s.name = r.rname""")
    if method in ("normalized", "fuzzy"):
        con.execute("""INSERT INTO _dw_hits
            SELECT s.name, any_value(r.rkey), any_value(r.rname), 'normalized', 100.0
            FROM _dw_src s JOIN _dw_ref r ON s.norm = r.rnorm AND s.norm <> ''
            WHERE s.name NOT IN (SELECT name FROM _dw_hits) GROUP BY s.name""")
    review = []
    stats: dict[str, Any] = {"source_names": con.execute("SELECT count(*) FROM _dw_src").fetchall()[0][0],
                             "reference_names": con.execute("SELECT count(*) FROM _dw_ref").fetchall()[0][0]}
    if method == "fuzzy":
        left = con.execute("SELECT name, norm FROM _dw_src WHERE name NOT IN (SELECT name FROM _dw_hits) "
                           "AND norm <> ''").fetchall()
        refs = con.execute("SELECT rnorm, any_value(rkey), any_value(rname) FROM _dw_ref "
                           "WHERE rnorm <> '' GROUP BY 1").fetchall()
        force = mode == "big" or len(refs) > 50_000
        by_tok: dict[str, list] = defaultdict(list)
        for rn, rk, rname in refs:
            by_tok[rn.split(" ", 1)[0] if force else ""].append((rn, rk, rname))
        stats["blocking"] = "first token" if force else "none: every reference name compared"
        cand_cache = {k: [x[0] for x in v] for k, v in by_tok.items()}
        hits = []
        for name, norm in left:
            k = norm.split(" ", 1)[0] if force else ""
            cands = cand_cache.get(k)
            if not cands:
                continue
            best = process.extractOne(norm, cands, scorer=scorer, score_cutoff=thr - band)
            if not best:
                continue
            choice, score, idx = best
            rn, rk, rname = by_tok[k][idx]
            if score >= thr and cfg.get("word_guard", True) and not words_agree(norm, rn):
                review.append((name, rname, rk, float(score)))
            elif score >= thr:
                hits.append((name, rk, rname, "fuzzy", float(score)))
            else:
                review.append((name, rname, rk, float(score)))
        if hits:
            con.executemany("INSERT INTO _dw_hits VALUES (?, ?, ?, ?, ?)", hits)
    con.execute(f"""CREATE OR REPLACE TABLE {q(out)} AS
        SELECT s.*, h.rkey AS ref_key, h.rname AS ref_name,
               coalesce(h.match_method, CASE WHEN s.{q(col)} IS NULL THEN 'empty' ELSE 'unmatched' END)
                 AS match_method, h.match_score
        FROM {q(src)} s LEFT JOIN _dw_hits h ON s.{q(col)}::VARCHAR = h.name""")
    rv = pd.DataFrame(review, columns=["name", "best_reference_name", "reference_key", "score"])
    stats["review_total"] = len(rv)
    rv = rv.sort_values("score", ascending=False).head(MAX_REVIEW)
    con.register("_dw_rv", rv)
    con.execute("CREATE OR REPLACE TABLE review_pairs AS SELECT * FROM _dw_rv")
    con.unregister("_dw_rv")
    con.execute(f"""CREATE OR REPLACE TABLE unmatched AS
        SELECT {q(col)} AS name, count(*) AS rows FROM {q(out)} WHERE match_method = 'unmatched'
        GROUP BY 1 ORDER BY 2 DESC""")
    stats["by_method"] = dict(con.execute(f"SELECT match_method, count(*) FROM {q(out)} GROUP BY 1").fetchall())
    stats["review_pairs"] = stats["review_total"]
    total = sum(v for k, v in stats["by_method"].items() if k != "empty")
    matched = sum(v for k, v in stats["by_method"].items() if k not in ("empty", "unmatched"))
    stats["match_rate"] = matched / total if total else 0.0
    stats["rows"] = con.execute(f"SELECT count(*) FROM {q(out)}").fetchall()[0][0]
    return stats
