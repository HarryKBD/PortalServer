#!/bin/bash
set -e

cd "$(dirname "$0")"
PORT="${PORT:-8932}"

# ── Kill anything currently bound to PORT ────────────────────────────────────
pids="$(lsof -ti tcp:"$PORT" 2>/dev/null || true)"
if [ -n "$pids" ]; then
  echo "[run.sh] port $PORT in use by PID(s): $pids — terminating..."
  # shellcheck disable=SC2086
  kill $pids 2>/dev/null || true
  for _ in 1 2 3 4 5; do
    still="$(lsof -ti tcp:"$PORT" 2>/dev/null || true)"
    [ -z "$still" ] && break
    sleep 1
  done
  still="$(lsof -ti tcp:"$PORT" 2>/dev/null || true)"
  if [ -n "$still" ]; then
    echo "[run.sh] still alive after 5s — force killing: $still"
    # shellcheck disable=SC2086
    kill -9 $still 2>/dev/null || true
  fi
fi

# ── Launch ──────────────────────────────────────────────────────────────────
exec /Users/keybd/.local/bin/uv run uvicorn main:app --host 0.0.0.0 --port "$PORT" --reload
