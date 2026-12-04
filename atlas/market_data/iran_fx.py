"""Iran local-market USDT/Toman FX aggregator (public, read-only).

Only direct USDT quotes are accepted. USD/USDT substitution is forbidden.
Each provider quote is normalized to Toman and retains source metadata.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from statistics import median
from time import time
from typing import Any
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import json
from pathlib import Path


class IranFXError(RuntimeError):
    pass


def _positive(value: Any) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise IranFXError("Invalid quote value") from exc
    if not number.is_finite() or number <= 0:
        raise IranFXError("Quote must be finite and positive")
    return number


def _get_json(url: str, timeout: float = 5.0) -> Any:
    req = Request(url, headers={"User-Agent": "AtlasTradingAI-FX/1.0", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IranFXError(f"Public source unavailable: {type(exc).__name__}") from exc


def _nobitex_quote() -> dict[str, Any]:
    payload = _get_json("https://apiv2.nobitex.ir/v3/orderbook/USDTIRT")
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise IranFXError("Nobitex orderbook malformed/status not ok")
    bids, asks = payload.get("bids"), payload.get("asks")
    if not isinstance(bids, list) or not bids or not isinstance(asks, list) or not asks:
        raise IranFXError("Nobitex orderbook has no bid/ask")
    bid_rial = _positive(bids[0][0])
    ask_rial = _positive(asks[0][0])
    if bid_rial >= ask_rial:
        raise IranFXError("Nobitex spread is invalid")
    mid_toman = (bid_rial + ask_rial) / Decimal(20)
    stamp = payload.get("lastUpdate")
    timestamp = int(stamp) / 1000 if stamp else None
    return {"provider": "Nobitex", "rate_toman": float(mid_toman), "timestamp": timestamp,
            "basis": "top_of_book_midpoint", "bid_toman": float(bid_rial / 10),
            "ask_toman": float(ask_rial / 10), "unit_raw": "IRR"}


def _ramzinex_quote() -> dict[str, Any]:
    from atlas.market_data.ramzinex import RamzinexMarketDataProvider
    rows = RamzinexMarketDataProvider(timeout_seconds=6).fetch_market_pairs()
    matches = [row for row in rows if row.get("base") == "USDT" and row.get("quote") == "IRR"]
    if len(matches) != 1:
        raise IranFXError("Ramzinex direct USDT/IRR pair missing or ambiguous")
    row = matches[0]
    price_rial = _positive(row.get("last"))
    return {"provider": "Ramzinex", "rate_toman": float(price_rial / 10),
            "timestamp": None, "basis": "last_trade_or_ticker", "unit_raw": "IRR"}


def _wallex_quote() -> dict[str, Any]:
    payload = _get_json("https://api.wallex.ir/v1/depth?symbol=USDTTMN")
    result = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(result, dict):
        raise IranFXError("Wallex depth response malformed")
    bids = result.get("bid") or result.get("bids")
    asks = result.get("ask") or result.get("asks")
    def price(level):
        if isinstance(level, dict):
            return level.get("price")
        if isinstance(level, (list, tuple)) and level:
            return level[0]
        return None
    if not bids or not asks:
        raise IranFXError("Wallex depth has no bid/ask")
    bid, ask = _positive(price(bids[0])), _positive(price(asks[0]))
    if bid >= ask:
        raise IranFXError("Wallex spread invalid")
    return {"provider": "Wallex", "rate_toman": float((bid + ask) / 2),
            "timestamp": None, "basis": "top_of_book_midpoint", "bid_toman": float(bid),
            "ask_toman": float(ask), "unit_raw": "TMN"}


def _bitpin_quote() -> dict[str, Any]:
    payload = _get_json("https://api.bitpin.org/api/v1/mth/orderbook/USDT_IRT/")
    if not isinstance(payload, dict):
        raise IranFXError("Bitpin orderbook malformed")
    bids, asks = payload.get("bids"), payload.get("asks")
    if not bids or not asks:
        raise IranFXError("Bitpin orderbook has no bid/ask")
    def price(level):
        if isinstance(level, dict):
            return level.get("price")
        if isinstance(level, (list, tuple)) and level:
            return level[0]
        return None
    bid, ask = _positive(price(bids[0])), _positive(price(asks[0]))
    if bid >= ask:
        raise IranFXError("Bitpin spread invalid")
    return {"provider": "Bitpin", "rate_toman": float((bid + ask) / 2),
            "timestamp": None, "basis": "top_of_book_midpoint", "bid_toman": float(bid),
            "ask_toman": float(ask), "unit_raw": "IRT"}


PROVIDERS = (_nobitex_quote, _wallex_quote, _bitpin_quote, _ramzinex_quote)
_LAST_GOOD: dict[str, Any] | None = None
_CACHE_FILE = Path(__file__).resolve().parents[2] / "runtime" / "fx_usdt_toman_last_good.json"


def _load_last_good() -> dict[str, Any] | None:
    global _LAST_GOOD
    if _LAST_GOOD is not None:
        return _LAST_GOOD
    try:
        payload = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and float(payload.get("rate_toman", 0)) > 0:
            _LAST_GOOD = payload
            return payload
    except (OSError, ValueError, TypeError):
        pass
    return None


def _save_last_good(result: dict[str, Any]) -> None:
    global _LAST_GOOD
    if result.get("source_count", 0) < 2 or not result.get("rate_toman"):
        return
    _LAST_GOOD = dict(result)
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(_LAST_GOOD, ensure_ascii=False), encoding="utf-8")
    except OSError:
        # Memory cache remains available; disk cache is best-effort only.
        pass


def aggregate_quotes(quotes: list[dict[str, Any]], received_at: float | None = None,
                    stale_after_seconds: int = 30) -> dict[str, Any]:
    """Aggregate direct USDT/Toman quotes with robust small-sample outlier handling."""
    received = received_at if received_at is not None else time()
    valid: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for quote in quotes:
        try:
            if not isinstance(quote, dict):
                raise IranFXError("Quote must be an object")
            rate = _positive(quote.get("rate_toman"))
            ts = quote.get("timestamp")
            age = max(0.0, received - float(ts)) if ts is not None else None
            if age is not None and age > stale_after_seconds:
                errors[str(quote.get("provider", "unknown"))] = "stale source timestamp"
                continue
            item = dict(quote)
            item["rate_toman"] = float(rate)
            item["age_seconds"] = age
            valid.append(item)
        except (IranFXError, TypeError, ValueError, OverflowError):
            errors[str(quote.get("provider", "unknown"))] = "invalid quote"
    if not valid:
        return {
            "status": "unavailable", "pair": "USDT/TOMAN", "rate_toman": None,
            "provider": None, "timestamp": received, "sources": [], "outliers": [],
            "errors": errors, "stale": True, "divergence_pct": None,
            "source_count": 0, "raw_source_count": 0,
        }
    accepted = list(valid)
    outliers: list[dict[str, Any]] = []
    if len(valid) >= 3:
        values = [item["rate_toman"] for item in valid]
        center = float(median(values))
        mad = float(median([abs(value - center) for value in values]))
        if mad > 0:
            for item in valid:
                modified_z = 0.67448975 * abs(item["rate_toman"] - center) / mad
                if modified_z > 3.5:
                    rejected = dict(item)
                    rejected["modified_z_score"] = round(modified_z, 3)
                    rejected["rejection_reason"] = "robust_median_outlier"
                    outliers.append(rejected)
                    errors[str(item.get("provider", "unknown"))] = "quote rejected as robust median outlier"
            if outliers:
                rejected_names = {item.get("provider") for item in outliers}
                accepted = [item for item in valid if item.get("provider") not in rejected_names]
    if not accepted:
        accepted, outliers = list(valid), []
    values = [item["rate_toman"] for item in accepted]
    reference = float(median(values))
    divergence = max(abs(value - reference) / reference * 100 for value in values) if reference else 0.0
    status = "multi_source" if len(accepted) >= 3 else ("two_sources" if len(accepted) == 2 else "single_source")
    return {
        "status": status, "pair": "USDT/TOMAN", "rate_toman": reference,
        "provider": "robust multi-source median" if len(accepted) > 1 else accepted[0]["provider"],
        "timestamp": received, "sources": accepted, "outliers": outliers,
        "errors": errors, "stale": False, "source_count": len(accepted),
        "raw_source_count": len(valid),
        "source_time_known_count": sum(item.get("timestamp") is not None for item in accepted),
        "divergence_pct": divergence, "received_at": received,
        "consensus_method": "median_after_mad_outlier_filter",
    }

def fetch_iran_fx(timeout: float = 6.0) -> dict[str, Any]:
    """Collect public provider quotes concurrently and normalize into Toman."""
    quotes, errors = [], {}
    with ThreadPoolExecutor(max_workers=min(len(PROVIDERS), 4)) as executor:
        future_map = {executor.submit(provider): provider.__name__ for provider in PROVIDERS}
        for future, name in future_map.items():
            try:
                quotes.append(future.result(timeout=timeout))
            except Exception as exc:
                errors[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
    result = aggregate_quotes(quotes)
    result["errors"] = {**errors, **result.get("errors", {})}
    result["source_count"] = len(result.get("sources", []))
    if result.get("source_count", 0) >= 2 and result.get("rate_toman"):
        _save_last_good(result)
        return result
    previous = _load_last_good()
    if previous:
        age = max(0.0, time() - float(previous.get("received_at", previous.get("timestamp", time()))))
        fallback = dict(previous)
        fallback.update({"status": "stale", "stale": True, "fallback": True,
                         "last_good_age_seconds": age, "timestamp": time(),
                         "errors": result.get("errors", {}), "source_count": result.get("source_count", 0),
                         "active_sources": result.get("sources", [])})
        return fallback
    return result
