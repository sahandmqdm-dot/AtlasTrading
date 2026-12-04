from pathlib import Path

from scripts.android.audit_strategy_artifacts import audit_catalog


def test_catalog_fingerprints_real_strategy_sources_and_never_promotes():
    report = audit_catalog(Path(__file__).resolve().parents[1])
    assert report["status"] == "INVENTORY_ONLY"
    assert report["paper_eligible_count"] == 0
    assert report["bot_registration_authorized"] is False
    assert report["execution_enabled"] is False
    assert len(report["catalog"]) == 3
    for item in report["catalog"]:
        assert len(item["artifact_sha256"]) == 64
        assert item["missing_entrypoints"] == []
        assert item["missing_tests"] == []
        assert item["status"] == "IDENTIFIED_NOT_PROMOTABLE"
        assert all(len(test["sha256"]) == 64 for test in item["tests"])


def test_catalog_explicitly_separates_signal_primitives_from_research_detector():
    report = audit_catalog(Path(__file__).resolve().parents[1])
    by_id = {item["strategy_id"]: item for item in report["catalog"]}
    assert by_id["atlas_signal_suite"]["classification"] == "SIGNAL_PRIMITIVES_NOT_STANDALONE_BOT"
    assert by_id["ict_vwap_rsi_experiment"]["classification"] == "RESEARCH_ONLY"
    assert by_id["mobile_predictor"]["classification"] == "RESEARCH_MODEL_NOT_REGISTERED_BOT"
