import argparse,json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .storage import EventStore
from .adapters.nobitex import NobitexPublicAdapter
from .adapters.centrifugo import NobitexCentrifugoPlan
from .config import load_config
from .health import build_health
ROOT=Path(__file__).resolve().parents[1]

def margin_adapter_ready(store, config):
    venue = config.get("venues", {}).get("nobitex", {})
    expected = set(venue.get("margin_symbols", []))
    if not venue.get("enabled") or "MARGIN" not in venue.get("market_types", []) or not expected:
        return False
    now = datetime.now(timezone.utc)
    with store.connect() as connection:
        rows = connection.execute(
            "SELECT symbol,market_type,status,updated_at FROM symbol_health "
            "WHERE venue='nobitex' AND market_type IN ('MARGIN','MARGIN_TRADES')"
        ).fetchall()
    ready = {"MARGIN": set(), "MARGIN_TRADES": set()}
    for row in rows:
        try:
            updated = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        age = now - updated
        if age < timedelta(seconds=0) or age > timedelta(seconds=90):
            continue
        if row["market_type"] == "MARGIN" and row["status"] == "ACTIVE":
            ready["MARGIN"].add(row["symbol"])
        if row["market_type"] == "MARGIN_TRADES" and row["status"] in ("ACTIVE", "SUBSCRIBED"):
            ready["MARGIN_TRADES"].add(row["symbol"])
    return expected.issubset(ready["MARGIN"]) and expected.issubset(ready["MARGIN_TRADES"])

def main():
    p=argparse.ArgumentParser(prog="atlas-edge")
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("self-check")
    probe=sub.add_parser("probe-nobitex"); probe.add_argument("--symbol",default="BTCIRT")
    a=p.parse_args()
    if a.cmd=="self-check":
        s=EventStore(ROOT/"state/edge_events.sqlite3")
        cfg=load_config(ROOT/"config/platform.json")
        h=build_health(s,cfg,dependencies_ready=margin_adapter_ready(s,cfg))
        print(json.dumps({"status":h.status,"readiness":h.readiness,
          "sqlite_integrity":h.storage_integrity,"blockers":h.blockers,
          "mode":"READ_ONLY","trading_enabled":False,"private_account_api":False},indent=2))
    else:
        adapter=NobitexPublicAdapter(); raw=adapter.fetch_orderbook(a.symbol)
        book=adapter.normalize_orderbook(a.symbol,raw)
        spec=NobitexCentrifugoPlan.orderbook(a.symbol)
        print(json.dumps({"rest":"OK","symbol":a.symbol,"bids":len(book["bids"]),
          "asks":len(book["asks"]),"last_update_ms":book["last_update_ms"],
          "ws_channel_plan":spec.channel,"persisted":False},indent=2))
if __name__=="__main__": main()