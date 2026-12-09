#!/usr/bin/env bash
. "$(dirname "$0")/env.sh"
duckdb "$IRS990_DB_PATH" -c "Update XmlFiles set processed=true where processed=false and filename in (select xml_name from Charities)"