#!/usr/bin/env python3
"""Authenticated local Atlas health probe; never prints credentials."""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key and key.replace("_", "").isalnum():
            os.environ.setdefault(key, value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    request = Request(f"http://{args.host}:{args.port}/api/health", headers={"Accept": "application/json"})
    username = os.environ.get("ATLAS_LAN_USERNAME", "")
    password = os.environ.get("ATLAS_LAN_PASSWORD", "")
    if username and password:
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    try:
        with urlopen(request, timeout=args.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("status") != "online" or payload.get("live_trading_enabled") is not False:
            raise RuntimeError("health payload failed safety assertions")
        if not args.quiet:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError, OSError) as exc:
        if not args.quiet:
            print(f"Health probe failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
