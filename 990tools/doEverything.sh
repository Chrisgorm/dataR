#!/usr/bin/env bash
# Kept so old instructions still work. The real script is run_pipeline.sh.
# Honors the variables this script used to take (START_YEAR, ZIPS_DIR, FINAL_DIR, ...).
set -euo pipefail
for name in ZIPS_DIR OUT_DIR ANAL_DIR FINAL_DIR; do
  [ -z "${!name:-}" ] || export "IRS990_$name=${!name}"
done
exec "$(dirname "$0")/run_pipeline.sh" --years "${START_YEAR:-2017}" "${END_YEAR:-2025}" --website "$@"
