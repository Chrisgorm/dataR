#!/usr/bin/env bash
# Shell twin of paths.py: `source env.sh` from any 990tools script. Reads
# config.env, then exports the IRS990_* locations with the defaults paths.py uses.
# A variable already in the environment wins over config.env, so a one-off run
# pointed at another folder cannot end up in the real database.

_tools_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_config="${IRS990_CONFIG:-$_tools_dir/config.env}"
if [ -f "$_config" ]; then
  _from_caller="$(export -p)"
  set -a
  # shellcheck disable=SC1090
  . "$_config"
  set +a
  eval "$_from_caller"
fi

export IRS990_DATA_DIR="${IRS990_DATA_DIR:-$HOME/irs990_data}"
export IRS990_ZIPS_DIR="${IRS990_ZIPS_DIR:-$IRS990_DATA_DIR/irs_zips}"
export IRS990_OUT_DIR="${IRS990_OUT_DIR:-$IRS990_DATA_DIR/tsvs}"
export IRS990_ANAL_DIR="${IRS990_ANAL_DIR:-$IRS990_DATA_DIR/atsvs}"
export IRS990_FINAL_DIR="${IRS990_FINAL_DIR:-$IRS990_DATA_DIR/final}"
export IRS990_DB_PATH="${IRS990_DB_PATH:-$IRS990_FINAL_DIR/irs990.duckdb}"
export IRS990_MEDICAID_DIR="${IRS990_MEDICAID_DIR:-$IRS990_DATA_DIR/medicaid}"
export IRS990_TOOLS_DIR="$_tools_dir"
unset _tools_dir _config _from_caller
