#!/bin/bash
# flight_watch.sh — cron용 래퍼: 로그 남기고, ALERT 발생 시 화면에 표시
# flights.yaml 의 enabled 검색을 모두 스캔.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$DIR/watch.log"
PY="$DIR/../.venv/bin/python"

OUT="$("$PY" "$DIR/flight_watch.py" 2>&1)"
echo "===== $(date '+%F %T') =====" >> "$LOG"
echo "$OUT" >> "$LOG"

# ALERT 또는 🚨 가 있으면 화면에도 출력 (cron 메일)
if echo "$OUT" | grep -qE "(^ALERT:|🚨)"; then
    echo "$OUT" | grep -E "(^ALERT:|🚨)"
else
    # 마지막 요약 한 줄
    echo "$OUT" | grep -E "^(\[|⚠|✗|완료:)" | tail -10
fi