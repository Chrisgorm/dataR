"""Export: write every table a reader or the next tool needs.

TSV is the default because it is what the 990tools exports feed to the
website; Parquet keeps the types for the next program. Big runs gzip the TSV
and can partition the Parquet by a column (one folder per value).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb

from ..connectors.base import lit, q

ALWAYS = ["entities", "review_pairs", "unmatched", "trend"]


def _exists(con, name: str) -> bool:
    return bool(con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [name]).fetchall()[0][0])


def write_table(con, table: str, out: Path, formats: list[str], gzip_tsv: bool,
                partition_by: str | None = None) -> list[str]:
    files = []
    if "tsv" in formats:
        p = out / f"{table}.tsv{'.gz' if gzip_tsv else ''}"
        comp = ", COMPRESSION gzip" if gzip_tsv else ""
        con.execute(f"COPY (SELECT * FROM {q(table)}) TO {lit(str(p))} (HEADER, DELIMITER '\t'{comp})")
        files.append(p.name)
    if "csv" in formats:
        p = out / f"{table}.csv"
        con.execute(f"COPY (SELECT * FROM {q(table)}) TO {lit(str(p))} (HEADER)")
        files.append(p.name)
    if "parquet" in formats:
        if partition_by:
            p = out / f"{table}_parquet"
            con.execute(f"COPY (SELECT * FROM {q(table)}) TO {lit(str(p))} "
                        f"(FORMAT parquet, PARTITION_BY ({q(partition_by)}), OVERWRITE_OR_IGNORE)")
            files.append(p.name + "/")
        else:
            p = out / f"{table}.parquet"
            con.execute(f"COPY (SELECT * FROM {q(table)}) TO {lit(str(p))} (FORMAT parquet)")
            files.append(p.name)
    if "json" in formats:
        p = out / f"{table}.jsonl"
        con.execute(f"COPY (SELECT * FROM {q(table)}) TO {lit(str(p))} (FORMAT json)")
        files.append(p.name)
    return files


def run(con: duckdb.DuckDBPyConnection, cfg: dict, mode: str, state: dict) -> dict[str, Any]:
    out = Path(cfg["dir"])
    out.mkdir(parents=True, exist_ok=True)
    formats = [f for f in cfg.get("formats") or [] if f != "html"]
    gz = cfg.get("gzip_tsv")
    gz = (mode == "big") if gz is None else bool(gz)
    data = "enriched" if _exists(con, "enriched") else ("matched" if _exists(con, "matched") else "clean")
    files: dict[str, list[str]] = {}
    part = cfg.get("partition_by") if mode == "big" else None
    if part and part not in {r[0] for r in con.execute(f"DESCRIBE {q(data)}").fetchall()}:
        part = None
    files["data"] = write_table(con, data, out, formats, gz, part)
    agg = (state.get("steps", {}).get("aggregate", {}).get("stats") or {}).get("tables", [])
    for t in [a["table"] for a in agg] + ALWAYS:
        if _exists(con, t) and t not in files:
            files[t] = write_table(con, t, out, [f for f in formats if f in ("tsv", "csv")] or ["tsv"], False)
    if _exists(con, "reject_errors"):
        n = con.execute("SELECT count(*) FROM reject_errors").fetchall()[0][0]
        if n:
            con.execute("CREATE OR REPLACE TEMP TABLE rejected_rows AS SELECT line, column_name, error_type, "
                        "csv_line, error_message FROM reject_errors")
            files["rejected_rows"] = write_table(con, "rejected_rows", out, ["tsv"], False)
    prof = state.get("profile")
    if prof:
        (out / "profile.json").write_text(json.dumps(prof, indent=1, default=str))
        files["profile"] = ["profile.json"]
    return {"dir": str(out), "data_table": data, "files": files,
            "rows": con.execute(f"SELECT count(*) FROM {q(data)}").fetchall()[0][0]}
