"""Fail-closed Ramzinex leveraged-position risk interface.
No exchange-specific liquidation formula is invented here: position metrics must come
from an authenticated, read-only exchange source or an explicitly verified user export.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

class MarginDataUnavailable(RuntimeError): pass

def _d(value, name):
    try: x=Decimal(str(value))
    except (InvalidOperation,TypeError,ValueError) as exc: raise ValueError(f"invalid {name}") from exc
    if not x.is_finite(): raise ValueError(f"non-finite {name}")
    return x

@dataclass(frozen=True, slots=True)
class RamzinexLeveragedPosition:
    position_id: str
    symbol: str
    side: str
    leverage: Decimal
    collateral: Decimal
    debt: Decimal
    mark_price: Decimal
    liquidation_price: Decimal
    commitment_ratio: Decimal
    exchange_timestamp: datetime
    source: str

    @classmethod
    def from_exchange_payload(cls, payload: dict):
        required=("position_id","symbol","side","leverage","collateral","debt","mark_price","liquidation_price","commitment_ratio","exchange_timestamp","source")
        missing=[k for k in required if k not in payload or payload[k] is None]
        if missing: raise MarginDataUnavailable("Missing exchange-reported fields: "+", ".join(missing))
        side=str(payload["side"]).lower()
        if side not in {"long","short"}: raise ValueError("side must be long or short")
        ts=payload["exchange_timestamp"]
        if isinstance(ts,str): ts=datetime.fromisoformat(ts.replace("Z","+00:00"))
        if ts.tzinfo is None: raise ValueError("exchange_timestamp must be timezone-aware")
        vals={k:_d(payload[k],k) for k in ("leverage","collateral","debt","mark_price","liquidation_price","commitment_ratio")}
        if vals["leverage"]<=0 or vals["collateral"]<=0 or vals["debt"]<0 or vals["mark_price"]<=0 or vals["liquidation_price"]<=0 or vals["commitment_ratio"]<=0:
            raise ValueError("position metrics outside valid range")
        return cls(str(payload["position_id"]),str(payload["symbol"]).upper(),side,**vals,exchange_timestamp=ts,source=str(payload["source"]))

def assess_position(position: RamzinexLeveragedPosition, *, now=None, max_age_seconds=30, warning_distance_pct=5, critical_distance_pct=2):
    now=now or datetime.now(timezone.utc)
    age=(now-position.exchange_timestamp).total_seconds()
    if age < -5 or age > max_age_seconds: raise MarginDataUnavailable(f"Position snapshot stale/future (age={age:.1f}s)")
    distance=(position.mark_price-position.liquidation_price)/position.mark_price*100 if position.side=="long" else (position.liquidation_price-position.mark_price)/position.mark_price*100
    if distance<=0: level="LIQUIDATION_BREACH"
    elif distance<=critical_distance_pct: level="CRITICAL"
    elif distance<=warning_distance_pct: level="WARNING"
    else: level="NORMAL"
    return {"position_id":position.position_id,"symbol":position.symbol,"side":position.side,"leverage":str(position.leverage),"collateral":str(position.collateral),"debt":str(position.debt),
            "mark_price":str(position.mark_price),"liquidation_price":str(position.liquidation_price),"distance_to_liquidation_pct":str(distance),
            "commitment_ratio_exchange_reported":str(position.commitment_ratio),"risk_level":level,"snapshot_age_seconds":round(age,3),
            "source":position.source,"formula":"distance_to_exchange_reported_liquidation_price","is_exchange_liquidation_calculation":False}
