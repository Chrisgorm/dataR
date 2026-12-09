#!/usr/bin/env bash
# Shell twin of paths.py: `source env.sh` from any 990tools script. Loads
# config.env when present, then exports the IRS990_* locations with the same
# defaults paths.py uses. Keep the two in step.

_tools_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$_tools_dir/config.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$_tools_dir/config.env"
  set +a
fi

export IRS990_DATA_DIR="${IRS990_DATA_DIR:-$HOME/irs990_data}"
export IRS990_ZIPS_DIR="${IRS990_ZIPS_DIR:-$IRS990_DATA_DIR/irs_zips}"
export IRS990_OUT_DIR="${IRS990_OUT_DIR:-$IRS990_DATA_DIR/tsvs}"
export IRS990_ANAL_DIR="${IRS990_ANAL_DIR:-$IRS990_DATA_DIR/atsvs}"
export IRS990_FINAL_DIR="${IRS990_FINAL_DIR:-$IRS990_DATA_DIR/final}"
export IRS990_DB_PATH="${IRS990_DB_PATH:-$IRS990_FINAL_DIR/irs990.duckdb}"
export IRS990_MEDICAID_DIR="${IRS990_MEDICAID_DIR:-$IRS990_DATA_DIR/medicaid}"
export IRS990_TOOLS_DIR="$_tools_dir"
unset _tools_dir
