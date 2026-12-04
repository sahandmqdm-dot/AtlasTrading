from __future__ import annotations

import importlib.util
import sqlite3
import zipfile
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "android" / "backup.py"
SPEC = importlib.util.spec_from_file_location("atlas_android_backup", MODULE_PATH)
assert SPEC and SPEC.loader
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


def _project(root: Path) -> None:
    (root / "atlas").mkdir(parents=True)
    (root / "scripts" / "android").mkdir(parents=True)
    (root / "runtime" / "logs").mkdir(parents=True)
    (root / "mobile_server.py").write_text("DRY_RUN = True\n", encoding="utf-8")
    (root / "atlas" / "core.py").write_text("VALUE = 7\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=do-not-backup\n", encoding="utf-8")
    (root / ".env.local").write_text("TOKEN=do-not-backup\n", encoding="utf-8")
    (root / "runtime" / "logs" / "app.log").write_text("private log\n", encoding="utf-8")
    db = sqlite3.connect(root / "runtime" / "state.sqlite3")
    db.execute("CREATE TABLE sample (value TEXT)")
    db.execute("INSERT INTO sample VALUES ('committed')")
    db.commit()
    db.close()


def test_backup_contains_manifest_hashes_and_sqlite_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "project"
    output = tmp_path / "backups"
    source.mkdir()
    _project(source)

    archive = backup.build_backup(source, output)
    result = backup.verify_backup(archive)

    assert result["status"] == "verified"
    assert result["file_count"] >= 3
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
        assert ".env" not in names
        assert ".env.local" not in names
        assert "runtime/logs/app.log" not in names
        assert "runtime/state.sqlite3" in names
        extracted = tmp_path / "snapshot.sqlite3"
        extracted.write_bytes(zf.read("runtime/state.sqlite3"))
    db = sqlite3.connect(extracted)
    assert db.execute("SELECT value FROM sample").fetchone()[0] == "committed"
    db.close()


def test_backup_verification_rejects_modified_payload(tmp_path: Path) -> None:
    source = tmp_path / "project"
    source.mkdir()
    _project(source)
    archive = backup.build_backup(source, tmp_path / "backups")

    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(tampered, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "atlas/core.py":
                data += b"# tampered\n"
            dst.writestr(info, data)

    try:
        backup.verify_backup(tampered)
    except ValueError as exc:
        assert "CRC" in str(exc) or "Size mismatch" in str(exc) or "SHA-256" in str(exc)
    else:
        raise AssertionError("tampered archive was accepted")
