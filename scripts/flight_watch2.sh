#!/bin/bash
# flight_watch2.sh — cron용 래퍼: 로그를 남기고 flights2.yaml 에 유지 중인 모든 여정을 스캔
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$DIR/watch2.log"
PY="$DIR/../.venv/bin/python"

OUT="$("$PY" "$DIR/flight_watch2.py" --all 2>&1)"
echo "===== $(date '+%F %T') =====" >> "$LOG"
echo "$OUT" >> "$LOG"
