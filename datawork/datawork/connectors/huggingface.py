"""Hugging Face Hub datasets: hf://datasets/owner/name

Two routes, tried in order:
1. the `datasets` library when it is installed. Big mode streams, so nothing
   is downloaded up front.
2. the Hub's Parquet export (every public dataset has one under
   refs/convert/parquet). The files are downloaded into the run's cache and
   read by DuckDB, so this route needs nothing beyond `requests`.

Options: config (subset), split (default train), revision, token (or HF_TOKEN).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

import duckdb
import pandas as pd
import requests

from .base import Connector, Context, Probe, lit, q

HUB = "https://huggingface.co"
VIEWER = "https://datasets-server.huggingface.co"


class HuggingFaceConnector(Connector):
    kind = "huggingface"
    about = "Hugging Face datasets: hf://datasets/owner/name (options: config, split)"
    examples = ["hf://datasets/scikit-learn/iris", "hf://datasets/stanfordnlp/imdb  (-O split=test)"]

    def __init__(self, uri, options=None, session: requests.Session | None = None):
        super().__init__(uri, options)
        self.session = session or requests.Session()
        token = self.options.get("token") or os.environ.get("HF_TOKEN")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    @classmethod
    def accepts(cls, uri: str) -> bool:
        return uri.startswith("hf://")

    @property
    def repo(self) -> str:
        path = self.uri[len("hf://"):].split("?")[0]
        if path.startswith("datasets/"):
            path = path[len("datasets/"):]
        return "/".join(path.split("/")[:2])

    def _get(self, url: str) -> dict | list:
        r = self.session.get(url, timeout=60)
        r.raise_for_status()
        return r.json()

    def configs(self) -> list[str]:
        try:
            data = self._get(f"{HUB}/api/datasets/{self.repo}/parquet")
            return sorted(data) if isinstance(data, dict) else []
        except requests.RequestException:
            return []

    def _config(self) -> str:
        if self.options.get("config"):
            return self.options["config"]
        cfgs = self.configs()
        return "default" if not cfgs or "default" in cfgs else cfgs[0]

    def parquet_urls(self) -> list[str]:
        split = self.options.get("split", "train")
        return list(self._get(f"{HUB}/api/datasets/{self.repo}/parquet/{self._config()}/{split}"))

    def _files(self, ctx: Context) -> list[Path]:
        out = []
        dest = ctx.cache / "hf" / self.repo.replace("/", "__")
        dest.mkdir(parents=True, exist_ok=True)
        for i, url in enumerate(self.parquet_urls()):
            p = dest / f"{self._config()}_{self.options.get('split', 'train')}_{i:04d}.parquet"
            if not p.exists():
                with self.session.get(url, stream=True, timeout=120) as r:
                    r.raise_for_status()
                    tmp = p.with_suffix(".part")
                    with open(tmp, "wb") as fh:
                        for block in r.iter_content(1 << 20):
                            fh.write(block)
                    tmp.rename(p)
            out.append(p)
            if ctx.sample_rows and i == 0:
                break  # a smoke run needs one shard at most
        return out

    def probe(self, ctx: Context) -> Probe:
        pr = Probe(kind="huggingface")
        cfgs = self.configs()
        if len(cfgs) > 1 and not self.options.get("config"):
            pr.choices["config"] = cfgs
        try:
            size = self._get(f"{VIEWER}/size?dataset={self.repo}")
            split = self.options.get("split", "train")
            for s in size.get("size", {}).get("splits", []):
                if s.get("split") == split and s.get("config", self._config()) == self._config():
                    pr.rows, pr.rows_exact = s.get("num_rows"), True
                    pr.bytes = s.get("num_bytes_parquet_files") or s.get("num_bytes_memory")
        except (requests.RequestException, ValueError, AttributeError):
            pr.notes.append("size service unavailable; size unknown until download")
        try:
            first = self.session.get(
                f"{VIEWER}/first-rows?dataset={self.repo}&config={self._config()}"
                f"&split={self.options.get('split', 'train')}", timeout=60)
            first.raise_for_status()
            rows = [r["row"] for r in first.json().get("rows", [])]
            pr.preview = pd.DataFrame(rows)
            pr.columns = [(c, str(t)) for c, t in pr.preview.dtypes.items()]
        except (requests.RequestException, ValueError, KeyError):
            pr.notes.append("preview unavailable")
        return pr

    def load(self, con: duckdb.DuckDBPyConnection, table: str, ctx: Context) -> int:
        if _has_datasets() and not self.options.get("no_datasets_lib"):
            return super().load(con, table, ctx)
        files = self._files(ctx)
        limit = f" LIMIT {int(ctx.sample_rows)}" if ctx.sample_rows else ""
        flist = "[" + ", ".join(lit(str(p)) for p in files) + "]"
        con.execute(f"CREATE OR REPLACE TABLE {q(table)} AS SELECT * FROM read_parquet({flist}, "
                    f"union_by_name=true){limit}")
        return con.execute(f"SELECT count(*) FROM {q(table)}").fetchall()[0][0]

    def frames(self, ctx: Context) -> Iterator[pd.DataFrame]:
        from datasets import load_dataset
        ds = load_dataset(self.repo, self.options.get("config"), split=self.options.get("split", "train"),
                          streaming=ctx.mode == "big", revision=self.options.get("revision"))
        if ctx.mode != "big":
            yield ds.to_pandas()
            return
        buf = []
        for row in ds:
            buf.append(row)
            if len(buf) >= ctx.chunk_rows:
                yield pd.DataFrame(buf)
                buf = []
        if buf:
            yield pd.DataFrame(buf)


def _has_datasets() -> bool:
    try:
        import datasets  # noqa: F401
        return True
    except ImportError:
        return False
