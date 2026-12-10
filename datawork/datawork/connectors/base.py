from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

import duckdb
import pandas as pd


@dataclass
class Probe:
    """What can be learned about a source without loading it."""
    kind: str
    rows: int | None = None          # exact or estimated row count, None if unknown
    rows_exact: bool = False
    bytes: int | None = None
    columns: list[tuple[str, str]] = field(default_factory=list)  # (name, type)
    preview: pd.DataFrame | None = None
    notes: list[str] = field(default_factory=list)
    choices: dict[str, list[str]] = field(default_factory=dict)  # e.g. {"table": [...]} still to decide


@dataclass
class Context:
    """What a connector needs from the run."""
    workdir: Path
    mode: str = "small"               # small | big
    sample_rows: int | None = None
    chunk_rows: int = 100_000
    asker: Any = None                 # decisions.Asker, for forks only the source can raise

    @property
    def cache(self) -> Path:
        p = self.workdir / "cache"
        p.mkdir(parents=True, exist_ok=True)
        return p


class Connector:
    kind = "base"
    #: human description, shown by `datawork sources`
    about = ""
    examples: list[str] = []

    def __init__(self, uri: str, options: dict | None = None):
        self.uri = uri
        self.options = dict(options or {})

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return False

    def probe(self, ctx: Context) -> Probe:
        raise NotImplementedError

    def load(self, con: duckdb.DuckDBPyConnection, table: str, ctx: Context) -> int:
        """Land the source in `table`. Returns rows loaded."""
        return ChunkWriter(con, table).write_all(self.frames(ctx), ctx.sample_rows)

    def frames(self, ctx: Context) -> Iterator[pd.DataFrame]:
        raise NotImplementedError


def q(ident: str) -> str:
    return '"' + str(ident).replace('"', '""') + '"'


def lit(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _jsonable(v: Any) -> Any:
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str)
    return v


def tidy_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Make an arbitrary frame safe for DuckDB: string column names, nested values as JSON text."""
    df = df.copy()
    df.columns = [str(c) if str(c).strip() else f"col_{i}" for i, c in enumerate(df.columns)]
    seen: dict[str, int] = {}
    cols = []
    for c in df.columns:
        n = seen.get(c, 0)
        cols.append(c if n == 0 else f"{c}_{n}")
        seen[c] = n + 1
    df.columns = cols
    for c in df.columns:
        if df[c].dtype == object:
            sample = df[c].dropna().head(50)
            if any(isinstance(v, (list, dict)) for v in sample):
                df[c] = df[c].map(_jsonable)
            elif any(not isinstance(v, (str, int, float, bool)) for v in sample):
                df[c] = df[c].map(lambda v: None if v is None else str(v))
    return df


def records_frame(records: list[dict]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    return tidy_frame(pd.json_normalize(records, sep="_", max_level=2))


class ChunkWriter:
    """Appends frames to one DuckDB table, widening the schema as chunks disagree.

    Chunked sources (paged APIs, SQL cursors, streamed datasets) do not promise
    the same columns or types in every chunk: page 40 can bring a new field,
    or text where pages 1-39 had integers. A column that changes type becomes
    VARCHAR rather than failing the load; the clean step casts it back.
    """

    def __init__(self, con: duckdb.DuckDBPyConnection, table: str):
        self.con = con
        self.table = table
        self.created = False
        self.rows = 0

    def _cols(self) -> dict[str, str]:
        return {r[0]: r[1] for r in self.con.execute(f"DESCRIBE {q(self.table)}").fetchall()}

    def write(self, df: pd.DataFrame) -> int:
        if df is None or len(df) == 0:
            return 0
        df = tidy_frame(df)
        self.con.register("_dw_chunk", df)
        try:
            if not self.created:
                self.con.execute(f"CREATE OR REPLACE TABLE {q(self.table)} AS SELECT * FROM _dw_chunk")
                self.created = True
            else:
                have = self._cols()
                chunk = {r[0]: r[1] for r in self.con.execute("DESCRIBE _dw_chunk").fetchall()}
                for c, t in chunk.items():
                    if c not in have:
                        self.con.execute(f"ALTER TABLE {q(self.table)} ADD COLUMN {q(c)} {t}")
                    elif have[c] != t and have[c] != "VARCHAR" and not _widens(have[c], t):
                        self.con.execute(
                            f"ALTER TABLE {q(self.table)} ALTER {q(c)} TYPE {_promote(have[c], t)}")
                have = self._cols()
                sel = ", ".join(
                    f"CAST({q(c)} AS {have[c]}) AS {q(c)}" if c in have else q(c) for c in chunk
                )
                self.con.execute(f"INSERT INTO {q(self.table)} BY NAME SELECT {sel} FROM _dw_chunk")
        finally:
            self.con.unregister("_dw_chunk")
        self.rows += len(df)
        return len(df)

    def write_all(self, frames: Iterable[pd.DataFrame], limit: int | None = None) -> int:
        for df in frames:
            if limit is not None:
                left = limit - self.rows
                if left <= 0:
                    break
                df = df.head(left)
            self.write(df)
            if limit is not None and self.rows >= limit:
                break
        if not self.created:
            raise ValueError("the source returned no rows")
        return self.rows


_NUMERIC_ORDER = ["BOOLEAN", "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "FLOAT", "DOUBLE"]


def _widens(have: str, new: str) -> bool:
    """True when `new` values fit in `have` without changing the column."""
    if new in ("NULL", '"NULL"'):
        return True
    if have in _NUMERIC_ORDER and new in _NUMERIC_ORDER:
        return _NUMERIC_ORDER.index(new) <= _NUMERIC_ORDER.index(have)
    return False


def _promote(have: str, new: str) -> str:
    """The narrowest type that holds both; VARCHAR when nothing numeric does."""
    if have in _NUMERIC_ORDER and new in _NUMERIC_ORDER:
        return max(have, new, key=_NUMERIC_ORDER.index)
    if have == '"NULL"' or have == "NULL":
        return new
    return "VARCHAR"


def dir_size(paths: Iterable[Path]) -> int:
    return sum(p.stat().st_size for p in paths if p.exists())


_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*)://")


def scheme(uri: str) -> str | None:
    m = _SCHEME.match(uri)
    return m.group(1).lower() if m else None
