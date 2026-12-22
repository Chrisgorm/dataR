#!/usr/bin/env bash

# IRS 990 Data Processor - full pipeline.
# Stops at the first step that fails. Every directory can be overridden from the
# environment, e.g. ZIPS_DIR=~/irs_zips FINAL_DIR=~/final ./doEverything.sh

set -euo pipefail

START_YEAR="${START_YEAR:-2017}"
END_YEAR="${END_YEAR:-2025}"
ZIPS_DIR="${ZIPS_DIR:-/Volumes/Data/irs_zips}"
OUT_DIR="${OUT_DIR:-/Volumes/Data/tsvs}"
ANAL_DIR="${ANAL_DIR:-/Volumes/Data/atsvs}"
FINAL_DIR="${FINAL_DIR:-/Volumes/Data/final}"
TOOLS="$(cd "$(dirname "$0")" && pwd)"
BROWSE="${BROWSE:-$TOOLS/../browse}"
PYTHON="${PYTHON:-python3}"

cd "$TOOLS"

run_step() {
    # step name, then the processor step
    echo "== $1"
    "$PYTHON" irs990processor.py --start-year "$START_YEAR" --end-year "$END_YEAR" \
        --zips-dir "$ZIPS_DIR" --out-dir "$OUT_DIR" --anal-dir "$ANAL_DIR" --final-dir "$FINAL_DIR" \
        --start-step "$2" --stop-step "$2" --verbose
}

echo "Installing dependencies..."
"$PYTHON" -m pip install censusgeocode lxml nameparser tqdm psutil

echo "== Downloading ZIP files"
"$PYTHON" download_irs_990_zips.py "$START_YEAR" "$END_YEAR" --dest "$ZIPS_DIR"

echo "== Recompressing ZIP files"
(cd "$ZIPS_DIR" && "$PYTHON" "$TOOLS/recompress_irs_zips.py")

run_step "Processing ZIP files" zip
run_step "Parsing XML files" xml
run_step "Geocoding addresses" geolocate
run_step "Matching grants to recipients" match
run_step "Calculating ratios" ratios
run_step "Calculating percentiles" percentiles
run_step "Linking records into groups" link
run_step "Flagging lookalikes for review" signals
run_step "Exporting final TSV files" export

if [ -f "$FINAL_DIR/grants_latest.tsv" ]; then
    echo "== Generating reports"
    "$PYTHON" grant_report.py --input-file "$FINAL_DIR/grants_latest.tsv" --report-file "$FINAL_DIR/final_report.md"
fi

echo "== Copying files to $BROWSE"
cp "$FINAL_DIR/charities_latest.tsv" "$BROWSE/charities.tsv"
cp "$FINAL_DIR/grants_latest.tsv" "$BROWSE/grants_final.tsv"
# These two exports only exist when the filings contained such rows.
cp "$FINAL_DIR/contractors_latest.tsv" "$BROWSE/" 2>/dev/null || true
cp "$FINAL_DIR/political_contributions_latest.tsv" "$BROWSE/" 2>/dev/null || true

echo "== Splitting TSVs for the web interface"
(cd "$BROWSE" && rm -rf tsv_chunks && "$TOOLS/split_tsvs.sh")

"$PYTHON" run_summary.py irs990.duckdb
echo "Processing complete. Files are in $FINAL_DIR and $BROWSE"
