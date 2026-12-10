"""Databases: SQLite and DuckDB files natively, anything else through SQLAlchemy.

`sqlite:///path.db`, `duckdb:///path.duckdb`, `postgresql://user:${PGPASSWORD}@host/db`,
`mysql+pymysql://...`, `mssql+pyodbc://...`, `snowflake://...`, and every other
dialect SQLAlchemy has a driver for. Rows come back through a server-side
cursor in `chunk_rows` pieces, so a table larger than memory still loads.
"""
from __future__ import annotations

import sqlite3
from typing import Iterator

import duckdb
import pandas as pd

from .base import ChunkWriter, Connector, Context, Probe, lit, q, scheme

NATIVE = ("sqlite", "duckdb")
NOT_SQL = ("http", "https", "hf", "file", "s3", "gs", "py", "sql")


class SQLConnector(Connector):
    kind = "sql"
    about = ("Databases: sqlite:///file.db, duckdb:///file.duckdb, and any SQLAlchemy URL "
             "(postgresql://, mysql+pymysql://, mssql+pyodbc://, snowflake://, ...). "
             "Options: table or query")
    examples = ["sqlite:///data/app.db", "postgresql://me:${PGPASSWORD}@db:5432/prod",
                "duckdb:///990tools/irs990.duckdb"]

    @classmethod
    def accepts(cls, uri: str) -> bool:
        s = scheme(uri)
        return bool(s) and s not in NOT_SQL

    @property
    def dialect(self) -> str:
        return scheme(self.uri).split("+")[0]

    def _path(self) -> str:
        return self.uri.split(":///", 1)[1] if ":///" in self.uri else self.uri.split("://", 1)[1]

    # -- discovery --------------------------------------------------------------
    def tables(self) -> list[str]:
        if self.dialect == "sqlite":
            with sqlite3.connect(self._path()) as c:
                return [r[0] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if self.dialect == "duckdb":
            with duckdb.connect(self._path(), read_only=True) as c:
                return [r[0] for r in c.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('information_schema','pg_catalog') ORDER BY 1").fetchall()]
        from sqlalchemy import create_engine, inspect
        eng = create_engine(self.uri)
        ins = inspect(eng)
        schema = self.options.get("schema")
        return ins.get_table_names(schema=schema) + ins.get_view_names(schema=schema)

    def query(self) -> str:
        if self.options.get("query"):
            return self.options["query"]
        table = self.options.get("table")
        if not table:
            raise ValueError("a database source needs options.table or options.query")
        schema = self.options.get("schema")
        return f"SELECT * FROM {q(schema) + '.' if schema else ''}{q(table)}"

    def _count(self, sql: str) -> int:
        return int(self._run(f"SELECT count(*) AS n FROM ({sql}) AS _dw").iloc[0, 0])

    def _run(self, sql: str) -> pd.DataFrame:
        if self.dialect == "sqlite":
            with sqlite3.connect(self._path()) as c:
                return pd.read_sql_query(sql, c)
        if self.dialect == "duckdb":
            with duckdb.connect(self._path(), read_only=True) as c:
                return c.execute(sql).df()
        from sqlalchemy import create_engine, text
        with create_engine(self.uri).connect() as c:
            return pd.read_sql_query(text(sql), c)

    def probe(self, ctx: Context) -> Probe:
        pr = Probe(kind=f"sql/{self.dialect}")
        if not self.options.get("table") and not self.options.get("query"):
            pr.choices["table"] = self.tables()
            pr.notes.append(f"{len(pr.choices['table'])} tables; pick one or give a query")
            return pr
        sql = self.query()
        pr.preview = self._run(f"SELECT * FROM ({sql}) AS _dw LIMIT 200")
        pr.columns = [(c, str(t)) for c, t in pr.preview.dtypes.items()]
        try:
            pr.rows = self._count(sql)
            pr.rows_exact = True
        except Exception as exc:  # some warehouses cost money per count; carry on unknown
            pr.notes.append(f"row count unavailable: {exc}")
        if pr.rows and len(pr.preview):
            per_row = len(pr.preview.to_csv(index=False).encode()) / len(pr.preview)
            pr.bytes = int(per_row * pr.rows)
            pr.notes.append("size estimated from the first 200 rows")
        return pr

    # -- loading ----------------------------------------------------------------
    def load(self, con: duckdb.DuckDBPyConnection, table: str, ctx: Context) -> int:
        sql = self.query()
        if ctx.sample_rows:
            sql = f"SELECT * FROM ({sql}) AS _dw LIMIT {int(ctx.sample_rows)}"
        if self.dialect == "duckdb":
            main = con.execute("SELECT current_database()").fetchall()[0][0]
            con.execute(f"ATTACH {lit(self._path())} AS _dw_src (READ_ONLY)")
            try:
                # Run the query inside the source so its unqualified names resolve there.
                con.execute("USE _dw_src")
                con.execute(f"CREATE OR REPLACE TABLE {q(main)}.main.{q(table)} AS {sql}")
            finally:
                con.execute(f"USE {q(main)}")
                con.execute("DETACH _dw_src")
            return con.execute(f"SELECT count(*) FROM {q(table)}").fetchall()[0][0]
        return ChunkWriter(con, table).write_all(self.frames(ctx, sql), ctx.sample_rows)

    def frames(self, ctx: Context, sql: str | None = None) -> Iterator[pd.DataFrame]:
        sql = sql or self.query()
        if self.dialect == "sqlite":
            with sqlite3.connect(self._path()) as c:
                yield from pd.read_sql_query(sql, c, chunksize=ctx.chunk_rows)
            return
        from sqlalchemy import create_engine, text
        eng = create_engine(self.uri)
        with eng.connect().execution_options(stream_results=True) as c:
            yield from pd.read_sql_query(text(sql), c, chunksize=ctx.chunk_rows)
