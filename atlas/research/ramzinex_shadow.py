"""Cross-market validation and conservative shadow-fill estimation; never places orders."""
from __future__ import annotations
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

class ShadowDataError(ValueError): pass

def _positive(v,name):
    try:x=Decimal(str(v))
    except (InvalidOperation,TypeError,ValueError) as exc: raise ShadowDataError(f"invalid {name}") from exc
    if not x.is_finite() or x<=0: raise ShadowDataError(f"invalid {name}")
    return x

def _timestamp(value, name):
    if not value:
        raise ShadowDataError(f"missing {name} timestamp")
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ShadowDataError(f"invalid {name} timestamp") from exc
    if parsed.tzinfo is None:
        raise ShadowDataError(f"{name} timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def compare_basis(ramzinex_book: dict, global_mark: dict, *, ramzinex_quote: str, global_quote: str,
                  max_spread_pct=1.0, max_mark_age_seconds=30, now=None):
    if ramzinex_quote.upper()!=global_quote.upper(): raise ShadowDataError("Quote currencies differ; explicit FX conversion is required")
    bid=_positive(ramzinex_book["best_bid"],"bid"); ask=_positive(ramzinex_book["best_ask"],"ask"); mark=_positive(global_mark["mark_price"],"global mark")
    if bid>=ask: raise ShadowDataError("crossed/locked local book")
    now = now or datetime.now(timezone.utc)
    retrieved = _timestamp(ramzinex_book.get("retrieved_at"), "Ramzinex retrieval")
    mark_ts = _timestamp(global_mark.get("timestamp"), "global mark")
    local_age = (now - retrieved).total_seconds()
    mark_age = (now - mark_ts).total_seconds()
    if local_age < -5 or mark_age < -5:
        raise ShadowDataError("future-dated market snapshot")
    if local_age > max_mark_age_seconds or mark_age > max_mark_age_seconds:
        freshness = "BLOCKED_STALE_CAPTURE_OR_MARK"
    else:
        # Ramzinex's per-order timestamps are not a verified order-book snapshot timestamp.
        # Do not mistake the newest resting order's timestamp for feed freshness.
        freshness = "BLOCKED_UNVERIFIED_LOCAL_BOOK_TIMESTAMP"
    spread=(ask-bid)/((ask+bid)/2)*100
    if spread>Decimal(str(max_spread_pct)): status="BLOCKED_WIDE_SPREAD"
    else: status=freshness
    mid=(bid+ask)/2
    return {"local_mid":str(mid),"global_mark":str(mark),"basis_pct":str((mid-mark)/mark*100),"local_spread_pct":str(spread),"status":status,
            "quote_currency":ramzinex_quote.upper(),"signal_transferable":False,"local_capture_age_seconds":round(local_age,3),"global_mark_age_seconds":round(mark_age,3),"freshness_status":freshness,"reason":"Basis is descriptive only; local book exchange snapshot time is unverified and no OOS transferability evidence exists"}

def estimate_shadow_fill(book: dict, *, side: str, quantity, fee_rate, max_slippage_pct=1.0):
    side=side.lower()
    if side not in {"buy","sell"}: raise ShadowDataError("side must be buy or sell")
    qty=_positive(quantity,"quantity"); fee=_positive(fee_rate,"fee rate") if Decimal(str(fee_rate))>0 else Decimal("0")
    levels=book["asks"] if side=="buy" else book["bids"]
    remaining=qty; notional=Decimal("0"); filled=Decimal("0")
    for level in levels:
        price=_positive(level["price"],"level price"); available=_positive(level["amount"],"level amount")
        take=min(remaining,available); notional+=take*price; filled+=take; remaining-=take
        if remaining<=0: break
    if filled<=0: raise ShadowDataError("no executable depth")
    avg=notional/filled; best=_positive(levels[0]["price"],"best price")
    slippage=(avg-best)/best*100 if side=="buy" else (best-avg)/best*100
    fee_cost=notional*fee
    return {"mode":"SHADOW_ONLY","side":side,"requested_quantity":str(qty),"filled_estimate":str(filled),"unfilled_quantity":str(remaining),
            "vwap_estimate":str(avg),"notional_estimate":str(notional),"fee_estimate":str(fee_cost),"slippage_pct_estimate":str(slippage),
            "within_slippage_limit":slippage<=Decimal(str(max_slippage_pct)),"execution_sent":False,
            "warning":"Depth is a snapshot; queue priority, latency, hidden liquidity and partial-fill dynamics are not simulated."}
