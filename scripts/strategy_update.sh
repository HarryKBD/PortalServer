#!/bin/bash
# strategy_update.sh — cron용 래퍼: strategy.db 를 갱신하고 로그를 남김
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$DIR/strategy_update.log"
PY="$DIR/../.venv/bin/python"

echo "===== $(date '+%F %T') =====" >> "$LOG"
"$PY" "$DIR/strategy_update.py" "$@" >> "$LOG" 2>&1
