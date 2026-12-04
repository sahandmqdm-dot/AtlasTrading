#!/usr/bin/env python3
"""Create and verify integrity-checked Atlas Trading AI source/state backups.

Uses SQLite's online backup API so WAL databases are captured consistently.
No secrets, process IDs, logs, caches, or virtual environments are archived.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterable

FORMAT_VERSION = 1
MANIFEST_NAME = "BACKUP_MANIFEST.json"
EXCLUDED_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "node_modules", ".cache",
}
EXCLUDED_FILES = {".env", ".DS_Store", "mobile_server.pid"}
EXCLUDED_RUNTIME_DIRS = {"logs", "pids"}
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_archive_name(name: str) -> bool:
    path = PurePosixPath(name)
    return not path.is_absolute() and all(part not in {"", ".", ".."} for part in path.parts)


def iter_project_files(root: Path) -> Iterable[Path]:
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        relative_dir = current_path.relative_to(root)
        dirs[:] = sorted(
            name for name in dirs
            if name not in EXCLUDED_DIRS
            and not (relative_dir == Path("runtime") and name in EXCLUDED_RUNTIME_DIRS)
        )
        for filename in sorted(files):
            if (filename in EXCLUDED_FILES or (filename.startswith(".env.") and filename != ".env.example")
                    or filename.endswith(("-wal", "-shm", ".pyc"))):
                continue
            path = current_path / filename
            rel = path.relative_to(root)
            if rel.parts and rel.parts[0] == "runtime":
                if len(rel.parts) > 1 and rel.parts[1] in EXCLUDED_RUNTIME_DIRS:
                    continue
                if filename.endswith((".pid", ".log")):
                    continue
            if rel.name in {"AtlasTradingAI.zip"}:
                continue
            yield path


def sqlite_snapshot(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True, timeout=20)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst, pages=256, sleep=0.05)
        result = dst.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {source}: {result}")
    finally:
        dst.close()
        src.close()


def build_backup(source: Path, output_dir: Path) -> Path:
    root = source.resolve()
    if not (root / "mobile_server.py").is_file() or not (root / "atlas").is_dir():
        raise ValueError(f"Not an Atlas Trading AI project root: {root}")
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = output_dir / f"AtlasTradingAI-android-{stamp}.zip"
    if archive.exists():
        raise FileExistsError(archive)

    with tempfile.TemporaryDirectory(prefix="atlas-backup-") as temp_name:
        stage = Path(temp_name) / "payload"
        stage.mkdir()
        copied: list[Path] = []
        for path in iter_project_files(root):
            rel = path.relative_to(root)
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix.lower() in SQLITE_SUFFIXES and path.parent.name == "runtime":
                sqlite_snapshot(path, target)
            else:
                target.write_bytes(path.read_bytes())
            copied.append(target)

        entries = []
        for path in sorted(copied, key=lambda item: item.relative_to(stage).as_posix()):
            rel_name = path.relative_to(stage).as_posix()
            entries.append({
                "path": rel_name,
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            })
        manifest = {
            "format": "atlas-trading-ai-backup",
            "format_version": FORMAT_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source": str(root),
            "file_count": len(entries),
            "files": entries,
            "excluded": [
                ".env and credentials", ".git metadata", "virtual environments",
                "Python/test caches", "node_modules", "runtime logs and PID files",
                "SQLite WAL/SHM sidecars (captured via SQLite online backup API)",
            ],
        }
        manifest_path = stage / MANIFEST_NAME
        manifest_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

        fd, temp_archive_name = tempfile.mkstemp(
            prefix=f".{archive.stem}-", suffix=".tmp", dir=output_dir
        )
        os.close(fd)
        temp_archive = Path(temp_archive_name)
        try:
            with zipfile.ZipFile(temp_archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for path in sorted(stage.rglob("*")):
                    if path.is_file():
                        zf.write(path, path.relative_to(stage).as_posix())
            verify_backup(temp_archive)
            os.replace(temp_archive, archive)
        finally:
            temp_archive.unlink(missing_ok=True)

    digest = sha256_file(archive)
    sidecar = archive.with_suffix(archive.suffix + ".sha256")
    sidecar.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    return archive


def verify_backup(archive: Path) -> dict:
    archive = archive.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        bad_member = zf.testzip()
        if bad_member:
            raise ValueError(f"ZIP CRC failure: {bad_member}")
        names = zf.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Archive contains duplicate member names")
        if any(not safe_archive_name(name) for name in names):
            raise ValueError("Archive contains an unsafe path")
        if MANIFEST_NAME not in names:
            raise ValueError("Backup manifest is missing")
        manifest = json.loads(zf.read(MANIFEST_NAME))
        if manifest.get("format") != "atlas-trading-ai-backup":
            raise ValueError("Unrecognized backup format")
        if manifest.get("format_version") != FORMAT_VERSION:
            raise ValueError("Unsupported backup format version")
        expected = {entry["path"]: entry for entry in manifest.get("files", [])}
        actual = set(names) - {MANIFEST_NAME}
        if actual != set(expected):
            raise ValueError("Manifest/archive file list mismatch")
        for name, entry in expected.items():
            data = zf.read(name)
            if len(data) != entry["size"]:
                raise ValueError(f"Size mismatch: {name}")
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError(f"SHA-256 mismatch: {name}")
    sidecar = archive.with_suffix(archive.suffix + ".sha256")
    if sidecar.exists():
        declared = sidecar.read_text(encoding="ascii").split()[0]
        if sha256_file(archive) != declared:
            raise ValueError("Archive SHA-256 sidecar mismatch")
    return {
        "status": "verified",
        "archive": str(archive),
        "file_count": manifest["file_count"],
        "archive_bytes": archive.stat().st_size,
        "created_at": manifest["created_at"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="create a verified timestamped backup")
    create.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[2])
    create.add_argument("--output-dir", type=Path, default=Path.home() / "AtlasBackups")
    verify = sub.add_parser("verify", help="verify a backup archive")
    verify.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = build_backup(args.source, args.output_dir)
            print(json.dumps(verify_backup(result), indent=2))
            print(f"SHA256: {sha256_file(result)}")
        else:
            print(json.dumps(verify_backup(args.archive), indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        print(f"BACKUP_ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
