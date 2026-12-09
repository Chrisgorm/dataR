#!/bin/sh
# Kept so old instructions still work. The real script is run_pipeline.sh.
exec "$(dirname "$0")/run_pipeline.sh" --website "$@"
