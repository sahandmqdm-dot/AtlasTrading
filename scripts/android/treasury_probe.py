#!/usr/bin/env python3
"""Read-only Ramzinex wallet connectivity probe; never prints balances or secrets."""
from __future__ import annotations
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import mobile_server
from atlas.treasury.ramzinex_wallet import fetch_wallet_snapshot


def main() -> int:
    metadata = mobile_server._read_exchange_metadata()
    if metadata.get("ramzinex", {}).get("configured") is not True:
        print(json.dumps({"status": "DISCONNECTED", "reason": "ramzinex_credentials_not_configured"}))
        return 2
    credentials, _ = mobile_server._load_exchange_vault(mobile_server._local_vault_secret())
    item = credentials.get("ramzinex", {})
    try:
        report = fetch_wallet_snapshot(item.get("api_key", ""), item.get("api_secret", ""))
    except Exception as exc:
        print(json.dumps({"status": "ERROR", "error_type": type(exc).__name__, "message": str(exc)[:160]}))
        return 1
    print(json.dumps({
        "status": report["status"],
        "connected": report["connected"],
        "exchange": report["exchange"],
        "nonzero_asset_count": report["nonzero_asset_count"],
        "symbols": [asset["symbol"] for asset in report["wallet_assets"][:20]],
        "reconciliation_status": report["reconciliation_status"],
        "read_only": report["read_only"],
        "live_trading_enabled": report["live_trading_enabled"],
        "warnings": report["warnings"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
