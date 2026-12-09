#!/usr/bin/env python3
"""paths.py - The one place 990tools decides where its data lives.

Every location can be overridden with an environment variable; run_pipeline.sh
loads them from 990tools/config.env (copy config.env.example). Without any
settings everything goes under ~/irs990_data:

  IRS990_DATA_DIR   base folder                   ~/irs990_data
  IRS990_ZIPS_DIR   IRS bulk ZIP downloads        $IRS990_DATA_DIR/irs_zips
  IRS990_OUT_DIR    intermediate TSVs             $IRS990_DATA_DIR/tsvs
  IRS990_ANAL_DIR   analysis TSVs                 $IRS990_DATA_DIR/atsvs
  IRS990_FINAL_DIR  database + final exports      $IRS990_DATA_DIR/final
  IRS990_DB_PATH    the DuckDB database           $IRS990_FINAL_DIR/irs990.duckdb
  IRS990_MEDICAID_DIR  legacy Medicaid reference  $IRS990_DATA_DIR/medicaid

The full run needs several hundred GB free under IRS990_DATA_DIR.
"""

import os

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOLS_DIR)


def _env_path(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return os.path.abspath(os.path.expanduser(value or default))


DATA_DIR = _env_path("IRS990_DATA_DIR", "~/irs990_data")
ZIPS_DIR = _env_path("IRS990_ZIPS_DIR", os.path.join(DATA_DIR, "irs_zips"))
OUT_DIR = _env_path("IRS990_OUT_DIR", os.path.join(DATA_DIR, "tsvs"))
ANAL_DIR = _env_path("IRS990_ANAL_DIR", os.path.join(DATA_DIR, "atsvs"))
FINAL_DIR = _env_path("IRS990_FINAL_DIR", os.path.join(DATA_DIR, "final"))
DB_PATH = _env_path("IRS990_DB_PATH", os.path.join(FINAL_DIR, "irs990.duckdb"))
MEDICAID_DIR = _env_path("IRS990_MEDICAID_DIR", os.path.join(DATA_DIR, "medicaid"))


def final_file(name: str) -> str:
    """A file inside FINAL_DIR (side databases, exports)."""
    return os.path.join(FINAL_DIR, name)


if __name__ == "__main__":
    for key in ("DATA_DIR", "ZIPS_DIR", "OUT_DIR", "ANAL_DIR", "FINAL_DIR", "DB_PATH", "MEDICAID_DIR"):
        print(f"{key:13} {globals()[key]}")
