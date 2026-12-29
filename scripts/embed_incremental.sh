#!/bin/bash
# Bounded incremental embedding using the installed app's bundled runtime.
# Default: only processes the pending queue and the recent 12-month bucket.
# Does NOT run --backfill or --rebuild.
set -euo pipefail
APP_RES="/Applications/Treemoir.app/Contents/Resources"
if [ ! -x "$APP_RES/runtime/python/bin/python3" ]; then
  APP_RES="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)/dist/Treemoir.app/Contents/Resources"
fi
HOME_DIR="${TREEMOIR_HOME:-${WECHAT_INDEX_HOME:-$HOME/Library/Application Support/Treemoir}}"
export WCA_CONFIG="$HOME_DIR/config.toml"
export TREEMOIR_HOME="$HOME_DIR"
export WECHAT_INDEX_HOME="$HOME_DIR"
export PYTHONPATH="$APP_RES/engine/src:$APP_RES/runtime/site-packages"
export PYTHONNOUSERSITE=1
export PYTHONWARNINGS="ignore::SyntaxWarning"
export HF_HUB_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
ARGS=("$@")
if [ ${#ARGS[@]} -eq 0 ]; then
  ARGS=(--months 12 --max-seconds 300 --limit 500 --quiet)
fi
exec /usr/bin/nice -n 10 "$APP_RES/runtime/python/bin/python3" -u -m wca embed "${ARGS[@]}"
