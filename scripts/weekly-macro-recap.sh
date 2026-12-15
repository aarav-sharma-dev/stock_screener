#!/usr/bin/env bash
# Friday-night cron entrypoint for the next-week US macro & market calendar recap.
#
# Intended crontab (America/Chicago):
#   CRON_TZ=America/Chicago
#   0 19 * * 5 /home/asharma/bin/weekly-macro-recap.sh
#
# Env (optional):
#   SCREENER_ROOT          repo path (default: auto-detect)
#   SCREENER_SLACK_WEBHOOK Slack incoming webhook (loaded from .env if present)

set -euo pipefail

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*"; }

detect_root() {
  if [[ -n "${SCREENER_ROOT:-}" && -d "$SCREENER_ROOT" ]]; then
    echo "$SCREENER_ROOT"
    return
  fi
  for cand in \
    "$HOME/dev/stock_screener" \
    "$HOME/dev/stock-screener" \
    "$HOME/Projects/stock-screener" \
    "$HOME/stock-screener"
  do
    if [[ -d "$cand" && -f "$cand/scripts/weekly_macro_recap.py" ]]; then
      echo "$cand"
      return
    fi
  done
  local here
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [[ -f "$here/weekly_macro_recap.py" ]]; then
    echo "$(cd "$here/.." && pwd)"
    return
  fi
  echo ""
}

ROOT="$(detect_root)"
if [[ -z "$ROOT" ]]; then
  log "ERROR: stock-screener repo not found. Set SCREENER_ROOT."
  exit 1
fi

cd "$ROOT"

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

load_dotenv() {
  local f="$1" line key val
  [[ -f "$f" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    [[ "$line" == export\ * ]] && line="${line#export }"
    [[ "$line" == *=* ]] || continue
    key="${line%%=*}"
    val="${line#*=}"
    if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then
      val="${BASH_REMATCH[1]}"
    fi
    export "${key}=${val}"
  done < "$f"
}

load_dotenv "$ROOT/.env"

mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/weekly-macro-recap.log"

{
  log "==== weekly macro recap start ===="
  "$PY" "$ROOT/scripts/weekly_macro_recap.py" "$@"
  log "==== weekly macro recap end ===="
} >> "$LOG" 2>&1
