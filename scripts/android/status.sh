#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PID_FILE="$ROOT/runtime/mobile_server.pid"
HOST="$(python3 -c 'import mobile_server; print(mobile_server.HOST)' 2>/dev/null || echo 127.0.0.1)"
probe() {
  for h in "$HOST" 127.0.0.1; do
    [[ -n "$h" ]] || continue
    python3 "$ROOT/scripts/android/health_probe.py" "$h" --quiet --timeout 3 && return 0
  done
  return 1
}
PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if ! [[ "$PID" =~ ^[0-9]+$ ]] || ! python3 -m atlas.operations.server_process verify --root "$ROOT" --pid "$PID" >/dev/null 2>&1; then
  FIND_STATUS=0
  CANDIDATE="$(python3 -m atlas.operations.server_process find --root "$ROOT" 2>/dev/null)" || FIND_STATUS=$?
  if [[ "$FIND_STATUS" -eq 2 ]]; then
    echo "Multiple Atlas server processes found; PID identity is ambiguous." >&2
    PID=""
  elif [[ "$CANDIDATE" =~ ^[0-9]+$ ]] && probe; then
    PID="$CANDIDATE"
    mkdir -p "$ROOT/runtime"
    printf '%s\n' "$PID" > "$PID_FILE"
    echo "Reconciled stale PID file to verified Atlas process $PID."
  else
    PID=""
    echo "No uniquely verified, healthy Atlas server process found."
  fi
fi
if [[ "$PID" =~ ^[0-9]+$ ]]; then
  echo "Process: $PID"
  ps -p "$PID" -o pid,etime,args
else
  echo "Managed PID: unavailable/unverified"
fi
if probe; then
  echo "\nHealth: OK at $HOST:8765"
  exit 0
fi
echo "Health: unavailable (port 8765)" >&2
exit 1
