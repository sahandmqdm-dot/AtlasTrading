from pathlib import Path

from atlas.operations.server_process import (
    find_atlas_server_pids,
    is_atlas_server_process,
)


def _fake_process(proc_root: Path, pid: int, cwd: Path, argv: list[str]) -> None:
    process = proc_root / str(pid)
    process.mkdir(parents=True)
    (process / "cwd").symlink_to(cwd, target_is_directory=True)
    (process / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")


def test_server_identity_requires_project_cwd_and_entrypoint(tmp_path):
    root = tmp_path / "AtlasTradingAI"
    root.mkdir()
    proc = tmp_path / "proc"
    _fake_process(proc, 101, root, ["/usr/bin/python", "mobile_server.py"])
    assert is_atlas_server_process(101, root, proc)


def test_server_identity_rejects_same_script_from_other_project(tmp_path):
    root = tmp_path / "AtlasTradingAI"
    other = tmp_path / "OtherProject"
    root.mkdir()
    other.mkdir()
    proc = tmp_path / "proc"
    _fake_process(proc, 102, other, ["/usr/bin/python", "mobile_server.py"])
    assert not is_atlas_server_process(102, root, proc)


def test_server_identity_rejects_unrelated_process_in_project(tmp_path):
    root = tmp_path / "AtlasTradingAI"
    root.mkdir()
    proc = tmp_path / "proc"
    _fake_process(proc, 103, root, ["/usr/bin/python", "worker.py"])
    assert not is_atlas_server_process(103, root, proc)


def test_server_discovery_returns_all_matches_in_stable_order(tmp_path):
    root = tmp_path / "AtlasTradingAI"
    root.mkdir()
    proc = tmp_path / "proc"
    _fake_process(proc, 205, root, ["/usr/bin/python", "mobile_server.py"])
    _fake_process(proc, 104, root, ["/usr/bin/python", "/app/mobile_server.py"])
    _fake_process(proc, 206, root, ["/usr/bin/python", "other.py"])
    assert find_atlas_server_pids(root, proc) == [104, 205]
