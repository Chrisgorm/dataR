"""Flat files, local or over HTTP: CSV/TSV, Parquet, JSON/JSONL, Excel.

CSV, Parquet and JSON are read by DuckDB's own scanners, which stream from
disk and never need the whole file in memory, so the same code serves both
Small and Big. A remote file is downloaded once into the run's cache and
reused, so a resumed run does not fetch it again.
"""
from __future__ import annotations

import glob
import hashlib
import os
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import pandas as pd
import requests

from .base import Connector, Context, Probe, lit, q, scheme

FORMATS = {
    ".csv": "csv", ".tsv": "csv", ".txt": "csv", ".psv": "csv",
    ".parquet": "parquet", ".pq": "parquet",
    ".json": "json", ".jsonl": "json", ".ndjson": "json",
    ".xlsx": "excel", ".xls": "excel",
}
COMPRESSIONS = (".gz", ".zst", ".bz2")


def file_format(path: str) -> str | None:
    p = urlparse(path).path.lower() if "://" in path else path.lower()
    for c in COMPRESSIONS:
        if p.endswith(c):
            p = p[: -len(c)]
    return FORMATS.get(os.path.splitext(p)[1])


class FileConnector(Connector):
    kind = "file"
    about = "CSV/TSV, Parquet, JSON/JSONL and Excel files: a path, a glob, or an http(s) URL to a file"
    examples = ["data/grants.csv", "exports/*.parquet", "https://example.org/data.csv.gz"]

    @classmethod
    def accepts(cls, uri: str) -> bool:
        s = scheme(uri)
        if s in (None, "file"):
            return file_format(uri) is not None or bool(glob.glob(uri))
        if s in ("http", "https"):
            return file_format(uri) is not None
        return False

    # -- locating -------------------------------------------------------------
    def paths(self, ctx: Context) -> list[str]:
        uri = self.uri[len("file://"):] if self.uri.startswith("file://") else self.uri
        if scheme(uri) in ("http", "https"):
            return [str(self._download(uri, ctx))]
        found = sorted(glob.glob(os.path.expanduser(uri)))
        if not found:
            raise FileNotFoundError(f"no file matches {uri}")
        return found

    def _download(self, url: str, ctx: Context) -> Path:
        name = Path(urlparse(url).path).name or "download"
        dest = ctx.cache / f"{hashlib.sha1(url.encode()).hexdigest()[:10]}_{name}"
        if dest.exists() and dest.stat().st_size > 0:
            return dest
        tmp = dest.with_suffix(dest.suffix + ".part")
        with requests.get(url, stream=True, timeout=60,
                          headers=self.options.get("headers") or {}) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                for block in r.iter_content(1 << 20):
                    fh.write(block)
        tmp.rename(dest)
        return dest

    def fmt(self) -> str:
        return self.options.get("format") or file_format(self.uri) or "csv"

    # -- reading --------------------------------------------------------------
    def scan_sql(self, paths: list[str]) -> str:
        fmt = self.fmt()
        plist = "[" + ", ".join(lit(p) for p in paths) + "]"
        o = self.options
        if fmt == "csv":
            # DuckDB cannot keep a rejects table while unioning files by name.
            args = ["union_by_name=true"] if len(paths) > 1 else []
            if o.get("delim"):
                args.append(f"delim={lit(o['delim'])}")
            elif any(p.lower().removesuffix(".gz").endswith(".tsv") for p in paths):
                args.append("delim='\\t'")
            if o.get("header") is not None:
                args.append(f"header={'true' if o['header'] else 'false'}")
            if o.get("all_varchar"):
                args.append("all_varchar=true")
            if o.get("tolerant", True) and len(paths) == 1:
                # Bad rows are set aside in reject_errors instead of failing the load.
                args += ["ignore_errors=true", "store_rejects=true"]
            if o.get("sample_size"):
                args.append(f"sample_size={int(o['sample_size'])}")
            return f"read_csv({plist}{''.join(', ' + a for a in args)})"
        if fmt == "parquet":
            return f"read_parquet({plist}, union_by_name=true)"
        if fmt == "json":
            return f"read_json_auto({plist}, union_by_name=true)"
        raise ValueError(f"no DuckDB scanner for {fmt}")

    def probe(self, ctx: Context) -> Probe:
        paths = self.paths(ctx)
        size = sum(os.path.getsize(p) for p in paths)
        fmt = self.fmt()
        pr = Probe(kind=f"file/{fmt}", bytes=size)
        if len(paths) > 1:
            pr.notes.append(f"{len(paths)} files matched")
        if fmt == "excel":
            df = pd.read_excel(paths[0], sheet_name=self.options.get("sheet", 0), nrows=200)
            pr.preview = df
            pr.columns = [(c, str(t)) for c, t in df.dtypes.items()]
            return pr
        con = duckdb.connect()
        rel = con.sql(f"SELECT * FROM {self.scan_sql(paths)} LIMIT 200")
        pr.columns = list(zip(rel.columns, map(str, rel.types)))
        pr.preview = rel.df()
        if fmt == "parquet":
            pr.rows = con.execute(
                f"SELECT sum(num_rows)::BIGINT FROM parquet_file_metadata([{', '.join(lit(p) for p in paths)}])"
            ).fetchall()[0][0]
            pr.rows_exact = True
        elif size < 64 << 20:
            pr.rows = con.execute(f"SELECT count(*) FROM {self.scan_sql(paths)}").fetchall()[0][0]
            pr.rows_exact = True
        else:
            # Estimate from the bytes per row of the first 200 rows of uncompressed text.
            if not any(p.endswith(COMPRESSIONS) for p in paths):
                per_row = max(1, len(pr.preview.to_csv(index=False).encode()) / max(1, len(pr.preview)))
                pr.rows = int(size / per_row)
                pr.notes.append("row count estimated from file size")
        return pr

    def load(self, con: duckdb.DuckDBPyConnection, table: str, ctx: Context) -> int:
        paths = self.paths(ctx)
        if self.fmt() == "excel":
            df = pd.read_excel(paths[0], sheet_name=self.options.get("sheet", 0))
            return _load_df(con, table, df, ctx)
        limit = f" LIMIT {int(ctx.sample_rows)}" if ctx.sample_rows else ""
        con.execute(f"CREATE OR REPLACE TABLE {q(table)} AS SELECT * FROM {self.scan_sql(paths)}{limit}")
        return con.execute(f"SELECT count(*) FROM {q(table)}").fetchall()[0][0]


def _load_df(con, table, df, ctx):
    from .base import ChunkWriter
    return ChunkWriter(con, table).write_all([df], ctx.sample_rows)
