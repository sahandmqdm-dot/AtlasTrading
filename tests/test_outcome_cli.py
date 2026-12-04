from atlas.ai.outcome_cli import main


def test_cli_inspect_only_by_default(capsys, monkeypatch):
    monkeypatch.setattr("atlas.ai.outcome_cli.PredictionJournal", lambda: type("J", (), {"path":"test.db", "pending":lambda self,limit: []})())
    assert main([]) == 0
    out = capsys.readouterr().out
    assert '"mode": "inspect_only"' in out
    assert "No network requests made" in out


def test_cli_limit_validation(capsys):
    try:
        main(["--limit", "0"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("expected parser validation failure")
