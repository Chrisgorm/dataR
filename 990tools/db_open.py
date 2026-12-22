#!/usr/bin/env python3
"""
db_open.py - the one way a tool opens the pipeline's DuckDB file.

    from db_open import open_db
    con = open_db("irs990.duckdb")               # read-only
    con = open_db("irs990.duckdb", write=True)   # only for a tool that writes

DuckDB lets one process write a file and no other process open it at all, even
read-only, while that writer is running. Without this, a report started during
a pipeline run fails with a raw "Could not set lock on file" error.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

import duckdb

DEFAULT_MEMORY_LIMIT = "6GB"
DEFAULT_THREADS = 4


class DatabaseBusyError(duckdb.IOException):
    """Another process has the file open. Subclasses IOException, so callers
    that already retry on IOException keep working."""


def base_settings(threads: Optional[int] = None) -> dict:
    """Memory and thread limits every connection uses, pipeline included.
    DUCKDB_MEMORY_LIMIT and DUCKDB_THREADS override them."""
    return {
        "memory_limit": os.environ.get("DUCKDB_MEMORY_LIMIT", DEFAULT_MEMORY_LIMIT),
        "threads": str(threads or os.environ.get("DUCKDB_THREADS") or DEFAULT_THREADS),
    }


def open_db(path, *, write: bool = False, settings: Optional[dict] = None) -> duckdb.DuckDBPyConnection:
    path = str(path)
    config = base_settings()
    config.update({k: str(v) for k, v in (settings or {}).items()})
    if not write and path != ":memory:" and not Path(path).exists():
        raise FileNotFoundError(f"No database at {path}. Run the pipeline first, or pass the right path.")
    try:
        return duckdb.connect(path, read_only=not write, config=config)
    except duckdb.IOException as exc:
        msg = str(exc)
        if "Could not set lock" not in msg and "Conflicting lock" not in msg:
            raise
        holder = re.search(r"\(PID (\d+)\)", msg)
        who = f"process {holder.group(1)}" if holder else "another process"
        raise DatabaseBusyError(
            f"{path} is in use by {who}, most likely the pipeline. "
            "Try again when it finishes. DuckDB lets no other process open the file "
            "while one is writing to it, not even to read."
        ) from exc
