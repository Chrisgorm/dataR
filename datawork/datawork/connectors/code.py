"""Sources that are code: Jupyter notebooks, Python functions, and DuckDB SQL.

notebook.ipynb[#variable]  runs the notebook's code cells and takes a DataFrame from it
py:package.module:function calls the function (options.kwargs) and loads what it returns:
                           a DataFrame, a list of dicts, or an iterator of either (chunked)
sql:SELECT ...             a DuckDB query, for files DuckDB can already read or joins of them

Both notebook and py sources run code on this machine; the wizard asks before
it does.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

import duckdb
import pandas as pd

from .base import ChunkWriter, Connector, Context, Probe, q, records_frame


def _as_frames(obj: Any, chunk_rows: int) -> Iterator[pd.DataFrame]:
    if isinstance(obj, pd.DataFrame):
        yield obj
    elif isinstance(obj, list):
        for i in range(0, len(obj), chunk_rows):
            yield records_frame(obj[i:i + chunk_rows])
    elif hasattr(obj, "to_pandas"):  # polars, pyarrow, datasets
        yield obj.to_pandas()
    elif hasattr(obj, "__iter__"):
        buf: list = []
        for item in obj:
            if isinstance(item, pd.DataFrame):
                yield item
            elif isinstance(item, dict):
                buf.append(item)
                if len(buf) >= chunk_rows:
                    yield records_frame(buf)
                    buf = []
            else:
                raise TypeError(f"cannot load items of type {type(item).__name__}")
        if buf:
            yield records_frame(buf)
    else:
        raise TypeError(f"cannot load a {type(obj).__name__}")


_MAGIC = re.compile(r"^\s*[%!]")


class NotebookConnector(Connector):
    kind = "notebook"
    about = "Jupyter notebooks: path.ipynb#variable runs the code cells and loads that DataFrame"
    examples = ["analysis/explore.ipynb#df"]
    _cache: dict[str, dict] = {}

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return uri.split("#")[0].endswith(".ipynb")

    @property
    def path(self) -> Path:
        return Path(self.uri.split("#")[0]).expanduser()

    def variable(self) -> str | None:
        return self.options.get("variable") or (self.uri.split("#", 1)[1] if "#" in self.uri else None)

    def run(self) -> dict:
        key = str(self.path.resolve())
        if key in self._cache:
            return self._cache[key]
        nb = json.loads(self.path.read_text())
        ns: dict[str, Any] = {"__name__": "__datawork_notebook__"}
        here = os.getcwd()
        os.chdir(self.path.parent)
        try:
            for cell in nb.get("cells", []):
                if cell.get("cell_type") != "code":
                    continue
                src = cell["source"] if isinstance(cell["source"], str) else "".join(cell["source"])
                src = "\n".join(l for l in src.splitlines() if not _MAGIC.match(l))
                with contextlib.redirect_stdout(io.StringIO()):
                    exec(compile(src, str(self.path), "exec"), ns)  # noqa: S102 - the person asked for it
        finally:
            os.chdir(here)
        self._cache[key] = ns
        return ns

    def dataframes(self) -> dict[str, pd.DataFrame]:
        return {k: v for k, v in self.run().items()
                if isinstance(v, pd.DataFrame) and not k.startswith("_")}

    def probe(self, ctx: Context) -> Probe:
        pr = Probe(kind="notebook")
        frames = self.dataframes()
        if not frames:
            raise ValueError(f"{self.path} defines no pandas DataFrame")
        var = self.variable()
        if not var:
            ranked = sorted(frames, key=lambda k: -len(frames[k]))
            if len(ranked) > 1:
                pr.choices["variable"] = ranked
            var = ranked[0]
            self.options["variable"] = var
        df = frames[var]
        pr.rows, pr.rows_exact = len(df), True
        pr.bytes = int(df.memory_usage(deep=True).sum())
        pr.preview = df.head(200)
        pr.columns = [(c, str(t)) for c, t in df.dtypes.items()]
        pr.notes.append(f"DataFrames in notebook: {', '.join(f'{k} ({len(v)} rows)' for k, v in frames.items())}")
        return pr

    def frames(self, ctx: Context) -> Iterator[pd.DataFrame]:
        frames = self.dataframes()
        var = self.variable() or max(frames, key=lambda k: len(frames[k]))
        yield frames[var]


class PythonConnector(Connector):
    kind = "python"
    about = "A Python function: py:module:function returning a DataFrame, records, or an iterator of chunks"
    examples = ["py:mypkg.sources:load_grants"]

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return uri.startswith("py:")

    def call(self) -> Any:
        mod, _, fn = self.uri[3:].partition(":")
        return getattr(importlib.import_module(mod), fn)(**(self.options.get("kwargs") or {}))

    def probe(self, ctx: Context) -> Probe:
        pr = Probe(kind="python")
        first = next(_as_frames(self.call(), 200), pd.DataFrame())
        pr.preview = first.head(200)
        pr.columns = [(c, str(t)) for c, t in first.dtypes.items()]
        pr.notes.append("size unknown until loaded")
        return pr

    def frames(self, ctx: Context) -> Iterator[pd.DataFrame]:
        yield from _as_frames(self.call(), ctx.chunk_rows)


class DuckSQLConnector(Connector):
    kind = "duckdb-sql"
    about = "A DuckDB query: sql:SELECT ... FROM 'a.parquet' JOIN 'b.csv' USING (id)"
    examples = ["sql:SELECT * FROM 'grants/*.parquet' WHERE amount > 0"]

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return uri.startswith("sql:")

    @property
    def sql(self) -> str:
        return self.uri[4:]

    def probe(self, ctx: Context) -> Probe:
        con = duckdb.connect()
        if self.options.get("base_dir"):
            con.execute(f"SET file_search_path = '{self.options['base_dir']}'")
        rel = con.sql(self.sql)
        pr = Probe(kind="duckdb-sql")
        pr.columns = list(zip(rel.columns, map(str, rel.types)))
        pr.preview = con.sql(f"SELECT * FROM ({self.sql}) LIMIT 200").df()
        pr.rows, pr.rows_exact = con.execute(f"SELECT count(*) FROM ({self.sql})").fetchall()[0][0], True
        return pr

    def load(self, con, table: str, ctx: Context) -> int:
        limit = f" LIMIT {int(ctx.sample_rows)}" if ctx.sample_rows else ""
        con.execute(f"CREATE OR REPLACE TABLE {q(table)} AS SELECT * FROM ({self.sql}){limit}")
        return con.execute(f"SELECT count(*) FROM {q(table)}").fetchall()[0][0]
