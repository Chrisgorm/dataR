#!/usr/bin/env bash
# Run the pipeline on the sample filings in test_xmls/ and check what it exports.
#
#   ci/sample_run.sh [workdir]        # default: a new temp dir
#
# Runs every step that needs no network: irsfetch, bmf, fec, medicare, sanctions,
# dot and the Census/API/Grok geocoders download or call out, so they are skipped.
# Then builds a release and checks it with ci/check_release.py.

set -euo pipefail
cd "$(dirname "$0")/.."

WORK="${1:-$(mktemp -d)}"
export IRS990_DATA_DIR="$WORK/data"
# Nothing here may reach a real database, whatever config.env or the shell says.
export IRS990_CONFIG=/dev/null
unset IRS990_ZIPS_DIR IRS990_OUT_DIR IRS990_ANAL_DIR IRS990_FINAL_DIR IRS990_DB_PATH IRS990_MEDICAID_DIR
export PYTHON="${PYTHON:-python3}"
mkdir -p "$IRS990_DATA_DIR/irs_zips"

# IRS bulk ZIPs name each filing <object_id>_public.xml. The samples are renamed to
# that shape, with obviously fake ids, so the object_id column is exercised. The
# FAIL*.xml files keep their names and must come out with a blank object_id.
STAGE="$WORK/stage"
mkdir -p "$STAGE"
i=0
for f in test_xmls/*.xml; do
  name="$(basename "$f")"
  case "$name" in
    FAIL*) cp "$f" "$STAGE/$name" ;;
    *) i=$((i+1)); cp "$f" "$STAGE/$(printf '9999000000000000%02d_public.xml' "$i")" ;;
  esac
done
(cd "$STAGE" && zip -q "$IRS990_DATA_DIR/irs_zips/2024_TEOS_XML_CI.zip" ./*.xml)

STEPS=(zip xml address einless match geolocate_prev geolocate_archive
       grant_match backfill photos ratios percentiles link signals export)
for step in "${STEPS[@]}"; do
  start=$SECONDS
  if ! ./run_pipeline.sh --years 2024 2024 --step "$step" --workers 2 -- --nostats \
        > "$WORK/$step.log" 2>&1; then
    echo "::error::step $step failed"
    tail -50 "$WORK/$step.log"
    exit 1
  fi
  echo "$step: ok ($((SECONDS - start))s)"
done

"$PYTHON" make_release.py --years 2024 2024 --version ci-sample --out-dir "$WORK/releases"
"$PYTHON" ci/check_release.py "$WORK/releases/ci-sample"
