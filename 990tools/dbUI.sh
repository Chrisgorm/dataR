#!/usr/bin/env bash
. "$(dirname "$0")/env.sh"
duckdb "$IRS990_DB_PATH" -ui 