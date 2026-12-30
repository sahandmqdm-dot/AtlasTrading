import json
from pathlib import Path

class ConfigurationError(ValueError): pass

def load_config(path):
    cfg=json.loads(Path(path).read_text(encoding="utf-8"))
    if cfg.get("schema_version") != 1: raise ConfigurationError("unsupported_schema_version")
    if cfg.get("trading_enabled") is not False: raise ConfigurationError("trading_must_remain_disabled")
    if cfg.get("private_account_api") is not False: raise ConfigurationError("private_account_api_must_remain_disabled")
    if cfg.get("dry_run") is not True or cfg.get("paper_only") is not True:
        raise ConfigurationError("safe_mode_invariant_failed")
    for venue, item in cfg.get("venues",{}).items():
        if item.get("enabled") and item.get("market_types") is None:
            raise ConfigurationError(f"market_types_required:{venue}")
        if item.get("perpetual_status") not in ("VERIFIED","UNVERIFIED","NOT_SUPPORTED"):
            raise ConfigurationError(f"invalid_perpetual_status:{venue}")
    return cfg