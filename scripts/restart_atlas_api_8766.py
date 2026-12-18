"""Controlled Atlas API 8766 restart preserving the current process environment.

The updated code is already on disk. This script reloads it without printing
or persisting API credentials. Port 8767 is checked as a live fallback first.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import psutil

PID = int(sys.argv[1]) if len(sys.argv) > 1 else 0
BASE = "http://127.0.0.1:8766"
FALLBACK = "http://127.0.0.1:8767"
ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "runtime" / "atlas-api-8766-restart-status.json"
LOG = ROOT / "runtime" / "atlas-api-8766-restart.log"


def health(url: str, timeout: float = 2.0) -> dict | None:
    try:
        request = urllib.request.Request(url + "/api/v1/health", headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            body = response.read(256_000)
            payload = json.loads(body.decode("utf-8"))
            return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def write_status(payload: dict) -> None:
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATUS.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, STATUS)


def main() -> int:
    if PID <= 0:
        raise SystemExit("A listener PID is required.")

    fallback_health = health(FALLBACK)
    if fallback_health is None:
        raise SystemExit("Fallback Atlas API on 8767 is not healthy; refusing to touch 8766.")

    old = psutil.Process(PID)
    if old.status() == psutil.STATUS_ZOMBIE:
        raise SystemExit("Atlas API listener process is not healthy.")
    if old.cwd().lower() != str(ROOT).lower():
        raise SystemExit("Listener working directory does not match AtlasTrading-Git.")
    command = old.cmdline()
    if len(command) < 3 or command[-2:] != ["-m", "atlas.api.app"]:
        raise SystemExit("Listener command line is not the expected Atlas API module.")
    original_env = old.environ()
    if original_env.get("ATLAS_API_PORT") != "8766":
        raise SystemExit("Listener is not configured for port 8766.")
    if original_env.get("ATLAS_API_BIND_HOST") != "127.0.0.1":
        raise SystemExit("Listener is not loopback-bound; refusing restart.")
    if len(original_env.get("ATLAS_API_TOKEN", "")) < 32 or len(original_env.get("ATLAS_READONLY_TOKEN", "")) < 32:
        raise SystemExit("Atlas API credentials are absent or weak; refusing restart.")

    new_env = dict(original_env)
    started_at = datetime.now(UTC).isoformat()
    old_pid = old.pid

    old.terminate()
    try:
        old.wait(timeout=12)
    except psutil.TimeoutExpired:
        old.kill()
        old.wait(timeout=5)

    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        listeners = [
            conn for conn in psutil.net_connections(kind="inet")
            if conn.laddr and conn.laddr.port == 8766 and conn.status == psutil.CONN_LISTEN
        ]
        if not listeners:
            break
        time.sleep(0.25)
    else:
        write_status({
            "state": "BLOCKED",
            "reason": "PORT_NOT_RELEASED",
            "old_pid": old_pid,
            "fallback_port": 8767,
            "updated_at": datetime.now(UTC).isoformat(),
        })
        return 2

    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=str(ROOT),
            env=new_env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )

    deadline = time.monotonic() + 30
    health_payload = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        health_payload = health(BASE)
        if health_payload is not None:
            break
        time.sleep(0.5)

    if health_payload is None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        write_status({
            "state": "FAILED",
            "reason": "NEW_PROCESS_HEALTH_CHECK_FAILED",
            "old_pid": old_pid,
            "new_pid": process.pid,
            "fallback_port": 8767,
            "fallback_healthy": True,
            "updated_at": datetime.now(UTC).isoformat(),
        })
        return 3

    write_status({
        "state": "HEALTHY",
        "old_pid": old_pid,
        "new_pid": process.pid,
        "atlas_url": BASE,
        "fallback_port": 8767,
        "fallback_healthy_before_restart": True,
        "health_keys": sorted(health_payload.keys()),
        "started_at": started_at,
        "updated_at": datetime.now(UTC).isoformat(),
        "live_execution": False,
    })
    print(json.dumps({
        "state": "HEALTHY",
        "old_pid": old_pid,
        "new_pid": process.pid,
        "atlas_url": BASE,
        "fallback_port": 8767,
        "live_execution": False,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
