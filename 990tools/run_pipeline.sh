#!/usr/bin/env bash
# Run the IRS 990 pipeline end to end, or any slice of it.
#
#   ./run_pipeline.sh                         # every step, tax years 2017-2025
#   ./run_pipeline.sh --years 2024 2024 --max-files 2000    # small test run
#   ./run_pipeline.sh --from xml --to match   # a range of steps
#   ./run_pipeline.sh --years 2024 2024 --skip fec,medicare,sanctions,dot  # filings only
#   ./run_pipeline.sh --list                  # print the step order
#   ./run_pipeline.sh --website               # also rebuild /browse data
#   ./run_pipeline.sh --release               # then package a release (make_release.py)
#
# Locations come from config.env (see config.env.example), else ~/irs990_data.
# Each step runs as its own process, so a crash or OOM in one step leaves the
# database in the state the previous step committed; rerun with --from <step>.

set -euo pipefail
cd "$(dirname "$0")"
. ./env.sh

PYTHON="${PYTHON:-python3}"
START_YEAR=2017
END_YEAR=2025
FROM=""
TO=""
MAX_FILES=""
SKIP=","
WORKERS=""
WEBSITE=0
RELEASE=0
DRY_RUN=0
EXTRA=()

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --years)     START_YEAR="$2"; END_YEAR="$3"; shift 3 ;;
    --from)      FROM="$2"; shift 2 ;;
    --to)        TO="$2"; shift 2 ;;
    --step)      FROM="$2"; TO="$2"; shift 2 ;;
    --skip)      SKIP=",$2,"; shift 2 ;;
    --max-files) MAX_FILES="$2"; shift 2 ;;
    --workers)   WORKERS="$2"; shift 2 ;;
    --website)   WEBSITE=1; shift ;;
    --release)   RELEASE=1; shift ;;
    --dry-run)   DRY_RUN=1; shift ;;
    --list)      FROM="__list__"; shift ;;
    -h|--help)   usage; exit 0 ;;
    --)          shift; EXTRA+=("$@"); break ;;
    *)           EXTRA+=("$1"); shift ;;
  esac
done

if ! "$PYTHON" -c "import duckdb, lxml, censusgeocode" 2>/dev/null; then
  echo "Missing Python packages. Run: bash install_fuzzy.sh && $PYTHON -m pip install -r requirements.txt" >&2
  exit 1
fi

# The step order lives in irs990processor.PIPELINE_STEPS. geolocate_new is a
# deprecated alias that reruns geolocate_census + geolocate_api, so leave it out.
read -r -a STEPS <<< "$("$PYTHON" -c 'import irs990processor as p; print(" ".join(s for s in p.PIPELINE_STEPS if s != "geolocate_new"))')"

if [ "$FROM" = "__list__" ]; then
  i=1; for s in "${STEPS[@]}"; do printf '%2d  %s\n' "$i" "$s"; i=$((i+1)); done
  exit 0
fi

index_of() {
  local i=0
  for s in "${STEPS[@]}"; do [ "$s" = "$1" ] && { echo "$i"; return; }; i=$((i+1)); done
  echo "Unknown step: $1 (see --list)" >&2; exit 1
}
first=0; last=$(( ${#STEPS[@]} - 1 ))
[ -n "$FROM" ] && first=$(index_of "$FROM")
[ -n "$TO" ] && last=$(index_of "$TO")
for s in ${SKIP//,/ }; do index_of "$s" > /dev/null; done

mkdir -p "$IRS990_ZIPS_DIR" "$IRS990_OUT_DIR" "$IRS990_ANAL_DIR" "$IRS990_FINAL_DIR" "$(dirname "$IRS990_DB_PATH")"
mkdir -p logs
LOG="logs/run_pipeline_$(date +%Y%m%d_%H%M%S).log"

ARGS=(--start-year "$START_YEAR" --end-year "$END_YEAR"
      --zips-dir "$IRS990_ZIPS_DIR" --out-dir "$IRS990_OUT_DIR"
      --anal-dir "$IRS990_ANAL_DIR" --final-dir "$IRS990_FINAL_DIR"
      --db-path "$IRS990_DB_PATH")
[ -n "$MAX_FILES" ] && ARGS+=(--max-files "$MAX_FILES")
[ -n "$WORKERS" ] && ARGS+=(--workers "$WORKERS")

echo "Data:  $IRS990_DATA_DIR"
echo "DB:    $IRS990_DB_PATH"
echo "Years: $START_YEAR-$END_YEAR   Steps: ${STEPS[$first]} .. ${STEPS[$last]}"
echo "Log:   $LOG"

for ((i = first; i <= last; i++)); do
  step="${STEPS[$i]}"
  if [ "$step" = "geolocate_grok" ] && [ -z "${XAI_API_KEY:-${GROK_API_KEY:-${X_API_KEY:-}}}" ]; then
    echo "--- [$((i+1))/${#STEPS[@]}] $step: skipped (no XAI_API_KEY; rows stay grok_pending)" | tee -a "$LOG"
    continue
  fi
  if [[ "$SKIP" == *",$step,"* ]]; then
    echo "--- [$((i+1))/${#STEPS[@]}] $step: skipped (--skip)" | tee -a "$LOG"
    continue
  fi
  echo "--- [$((i+1))/${#STEPS[@]}] $step" | tee -a "$LOG"
  cmd=("$PYTHON" -u irs990processor.py --step "$step" "${ARGS[@]}" ${EXTRA[@]+"${EXTRA[@]}"})
  if [ "$DRY_RUN" = 1 ]; then
    printf ' %q' "${cmd[@]}"; echo
    continue
  fi
  "${cmd[@]}" 2>&1 | tee -a "$LOG"
done

if [ "$WEBSITE" = 1 ]; then
  echo "--- website: /browse data from $IRS990_DB_PATH" | tee -a "$LOG"
  if [ "$DRY_RUN" = 1 ]; then
    echo "    $PYTHON export_browse_band.py --db-path $IRS990_DB_PATH"
  else
    "$PYTHON" -u export_browse_band.py --db-path "$IRS990_DB_PATH" 2>&1 | tee -a "$LOG"
  fi
fi

if [ "$RELEASE" = 1 ]; then
  echo "--- release: tax years $START_YEAR-$END_YEAR" | tee -a "$LOG"
  if [ "$DRY_RUN" = 1 ]; then
    echo "    $PYTHON make_release.py --years $START_YEAR $END_YEAR"
  else
    "$PYTHON" -u make_release.py --years "$START_YEAR" "$END_YEAR" 2>&1 | tee -a "$LOG"
  fi
fi

echo "Done. Final TSVs: $IRS990_FINAL_DIR/*_latest.tsv"
