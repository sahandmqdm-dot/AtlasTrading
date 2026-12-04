#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PID_FILE="$ROOT/runtime/mobile_server.pid"
HOST="$(python3 -c 'import mobile_server; print(mobile_server.HOST)' 2>/dev/null || echo 127.0.0.1)"
probe() {
  for h in "$HOST" 127.0.0.1; do
    [[ -n "$h" ]] || continue
    python3 "$ROOT/scripts/android/health_probe.py" "$h" --quiet --timeout 2 && return 0
  done
  return 1
}
PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if ! [[ "$PID" =~ ^[0-9]+$ ]] || ! python3 -m atlas.operations.server_process verify --root "$ROOT" --pid "$PID" >/dev/null 2>&1; then
  FIND_STATUS=0
  CANDIDATE="$(python3 -m atlas.operations.server_process find --root "$ROOT" 2>/dev/null)" || FIND_STATUS=$?
  if [[ "$FIND_STATUS" -eq 2 ]]; then
    echo "Multiple Atlas server processes found; refusing to terminate an ambiguous process." >&2
    exit 1
  fi
  if [[ "$CANDIDATE" =~ ^[0-9]+$ ]] && probe; then
    PID="$CANDIDATE"
    mkdir -p "$ROOT/runtime"
    printf '%s\n' "$PID" > "$PID_FILE"
    echo "Reconciled stale PID file to verified Atlas process $PID."
  else
    rm -f "$PID_FILE"
    echo "No uniquely verified healthy Atlas server was found; no process was terminated."
    exit 0
  fi
fi
if ! python3 -m atlas.operations.server_process verify --root "$ROOT" --pid "$PID" >/dev/null 2>&1; then
  echo "PID $PID is not the Atlas server for this project; refusing to terminate it." >&2
  exit 1
fi
kill -TERM "$PID"
for _ in $(seq 1 10); do
  if ! kill -0 "$PID" 2>/dev/null; then
    rm -f "$PID_FILE"
    echo "Atlas mobile server stopped (PID $PID)."
    exit 0
  fi
  sleep 0.5
done
echo "PID $PID did not exit in 5 seconds; no force-kill was attempted." >&2
exit 1
