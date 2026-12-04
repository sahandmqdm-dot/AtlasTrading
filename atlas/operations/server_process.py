"""Identify this project's Android mobile-server process without guessing PIDs.

The helper deliberately requires both an exact project working directory and a
mobile_server.py command argument. It never signals a process.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


def is_atlas_server_process(
    pid: int,
    project_root: str | Path,
    proc_root: str | Path = "/proc",
) -> bool:
    root = Path(project_root).resolve()
    proc = Path(proc_root) / str(int(pid))
    try:
        cwd = (proc / "cwd").resolve(strict=True)
        args = (proc / "cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return False
    if cwd != root:
        return False
    decoded = []
    for arg in args:
        if not arg:
            continue
        try:
            decoded.append(os.fsdecode(arg))
        except (UnicodeError, ValueError):
            continue
    return any(Path(arg).name == "mobile_server.py" for arg in decoded)


def find_atlas_server_pids(
    project_root: str | Path,
    proc_root: str | Path = "/proc",
) -> list[int]:
    base = Path(proc_root)
    found: list[int] = []
    try:
        entries = list(base.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if is_atlas_server_process(pid, project_root, base):
            found.append(pid)
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("find", "verify"))
    parser.add_argument("--root", required=True)
    parser.add_argument("--pid", type=int)
    args = parser.parse_args()
    if args.action == "verify":
        if args.pid is None:
            parser.error("--pid is required for verify")
        valid = is_atlas_server_process(args.pid, args.root)
        if valid:
            print(args.pid)
            return 0
        return 1
    matches = find_atlas_server_pids(args.root)
    if len(matches) == 1:
        print(matches[0])
        return 0
    if len(matches) > 1:
        print("Multiple Atlas server processes found; refusing to choose.", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
