from atlas.operations.storage_health import storage_health


def test_storage_health_reports_db_and_wal_sizes(tmp_path, monkeypatch):
    root = tmp_path
    db = root / 'runtime/state/research_90d_clean.sqlite3'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'db')
    (db.parent / (db.name + '-wal')).write_bytes(b'wal')
    class V:
        f_blocks = 1000
        f_frsize = 1024 * 1024
        f_bfree = 500
        f_bavail = 400
    monkeypatch.setattr('atlas.operations.storage_health.os.statvfs', lambda _: V())
    result = storage_health(root, warning_free_bytes=300*1024**2, critical_free_bytes=200*1024**2)
    assert result['status'] == 'HEALTHY'
    assert result['mount_free_bytes'] == 400*1024**2
    assert result['database_bytes'] == 2
    assert result['wal_bytes'] == 3
    assert result['research_writes_allowed'] is True


def test_storage_health_fails_closed_when_free_space_is_critical(tmp_path, monkeypatch):
    class V:
        f_blocks = 1000
        f_frsize = 1024 * 1024
        f_bfree = 999
        f_bavail = 50
    monkeypatch.setattr('atlas.operations.storage_health.os.statvfs', lambda _: V())
    result = storage_health(tmp_path)
    assert result['status'] == 'CRITICAL'
    assert result['research_writes_allowed'] is False
    assert result['recommended_action'] == 'PAUSE_RESEARCH_WRITERS'
