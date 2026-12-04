#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
RUNTIME="$ROOT/runtime"
PID_FILE="$RUNTIME/mobile_server.pid"
LOG="$RUNTIME/logs/mobile_server.log"
mkdir -p "$RUNTIME/logs"
HOST="$(python3 -c 'import mobile_server; print(mobile_server.HOST)' 2>/dev/null || echo 127.0.0.1)"
probe() {
  for h in "$HOST" 127.0.0.1; do
    [[ -n "$h" ]] || continue
    python3 "$ROOT/scripts/android/health_probe.py" "$h" --quiet --timeout 2 && return 0
  done
  return 1
}
if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ "$PID" =~ ^[0-9]+$ ]] && python3 -m atlas.operations.server_process verify --root "$ROOT" --pid "$PID" >/dev/null 2>&1; then
    if probe; then echo "Atlas mobile server already healthy (PID $PID)."; exit 0; fi
    echo "Verified Atlas PID $PID exists but health check failed; inspect $LOG. No process was replaced." >&2
    exit 1
  fi
  rm -f "$PID_FILE"
fi

FIND_STATUS=0
EXISTING_PID="$(python3 -m atlas.operations.server_process find --root "$ROOT" 2>/dev/null)" || FIND_STATUS=$?
if [[ "$FIND_STATUS" -eq 2 ]]; then
  echo "Multiple Atlas server processes found; refusing to start another." >&2
  exit 1
fi
if [[ "$EXISTING_PID" =~ ^[0-9]+$ ]]; then
  if probe; then
    echo "$EXISTING_PID" > "$PID_FILE"
    echo "Atlas mobile server already healthy; repaired PID file (PID $EXISTING_PID)."
    exit 0
  fi
  echo "Verified Atlas PID $EXISTING_PID exists but health check failed; refusing a duplicate." >&2
  exit 1
fi
if probe; then
  echo "A healthy Atlas server responds, but its process identity could not be verified; refusing a duplicate." >&2
  exit 1
fi
nohup python3 "$ROOT/mobile_server.py" >> "$LOG" 2>&1 &
PID=$!
echo "$PID" > "$PID_FILE"
for _ in $(seq 1 20); do
  if probe; then
    echo "Atlas mobile server started (PID $PID, host $HOST, port 8765)."
    echo "Log: $LOG"
    exit 0
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    echo "Server process exited; inspect $LOG." >&2
    exit 1
  fi
  sleep 0.5
done
echo "Server start timed out; PID $PID is still running. Check $LOG." >&2
exit 1
