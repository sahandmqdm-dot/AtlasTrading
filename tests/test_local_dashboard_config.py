import tomllib
from pathlib import Path


def test_streamlit_defaults_bind_to_loopback_and_disable_usage_stats():
    config = tomllib.loads(Path(".streamlit/config.toml").read_text(encoding="utf-8-sig"))
    assert config["server"]["address"] == "127.0.0.1"
    assert config["server"]["headless"] is True
    assert config["server"]["enableXsrfProtection"] is True
    assert config["server"]["enableCORS"] is True
    assert config["server"]["corsAllowedOrigins"] == [
        "http://localhost:8501",
        "http://127.0.0.1:8501",
    ]
    assert config["server"]["allowedHosts"] == ["localhost", "127.0.0.1"]
    assert config["browser"]["gatherUsageStats"] is False
