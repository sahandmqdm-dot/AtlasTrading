"""Shared-account treasury calculations. Read-only; no exchange or order client."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Mapping, Sequence

ZERO = Decimal("0")

def dec(value, name):
    if value is None or isinstance(value, bool):
        raise ValueError(f"{name} must be finite decimal")
    try: result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError): raise ValueError(f"{name} must be finite decimal") from None
    if not result.is_finite(): raise ValueError(f"{name} must be finite")
    return result

def nonneg(value, name):
    result = dec(value, name)
    if result < ZERO: raise ValueError(f"{name} must be non-negative")
    return result

def timestamp(value):
    if isinstance(value, str):
        try: value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError: raise ValueError("timestamp must be ISO-8601") from None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC)

@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    exchange: str; account_id: str; currency: str
    wallet_balance: Decimal; equity: Decimal; available_balance: Decimal
    used_margin: Decimal; unrealized_pnl: Decimal; realized_pnl: Decimal
    withdrawable_balance: Decimal; timestamp: datetime
    fees_paid: Decimal = ZERO; funding_paid: Decimal = ZERO
    @classmethod
    def from_mapping(cls, x: Mapping[str, object]):
        keys=("exchange","account_id","currency","wallet_balance","equity","available_balance",
              "used_margin","unrealized_pnl","realized_pnl","withdrawable_balance","timestamp")
        if any(k not in x for k in keys): raise ValueError("missing account fields")
        names=[str(x[k]).strip() for k in keys[:3]]
        if not all(names): raise ValueError("exchange/account/currency required")
        return cls(*names, nonneg(x["wallet_balance"],"wallet_balance"),
            nonneg(x["equity"],"equity"), nonneg(x["available_balance"],"available_balance"),
            nonneg(x["used_margin"],"used_margin"), dec(x["unrealized_pnl"],"unrealized_pnl"),
            dec(x["realized_pnl"],"realized_pnl"), nonneg(x["withdrawable_balance"],"withdrawable_balance"),
            timestamp(x["timestamp"]), dec(x.get("fees_paid",0),"fees_paid"),
            dec(x.get("funding_paid",0),"funding_paid"))

@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    position_id: str; symbol: str; side: str; quantity: Decimal
    entry_price: Decimal; mark_price: Decimal; unrealized_pnl: Decimal
    margin_used: Decimal; entry_fee: Decimal=ZERO; estimated_exit_fee: Decimal=ZERO
    funding_paid: Decimal=ZERO; bot_id: str|None=None
    @classmethod
    def from_mapping(cls, x: Mapping[str, object]):
        side=str(x.get("side","")).upper()
        pid,sym=str(x.get("position_id","")).strip(),str(x.get("symbol","")).strip().upper()
        if side not in ("LONG","SHORT") or not pid or not sym: raise ValueError("invalid position identity or side")
        q=nonneg(x.get("quantity"),"quantity"); ep=nonneg(x.get("entry_price"),"entry_price"); mp=nonneg(x.get("mark_price"),"mark_price")
        if min(q,ep,mp)<=0: raise ValueError("quantity and prices must be positive")
        bot=x.get("bot_id"); bot=str(bot).strip() if bot is not None else None
        if bot=="": raise ValueError("blank bot_id")
        return cls(pid,sym,side,q,ep,mp,dec(x.get("unrealized_pnl"),"unrealized_pnl"),
            nonneg(x.get("margin_used"),"margin_used"),nonneg(x.get("entry_fee",0),"entry_fee"),
            nonneg(x.get("estimated_exit_fee",0),"estimated_exit_fee"),
            dec(x.get("funding_paid",0),"funding_paid"),bot)
    @property
    def net_close_pnl(self):
        return self.unrealized_pnl-self.entry_fee-self.estimated_exit_fee-self.funding_paid

@dataclass(frozen=True, slots=True)
class BotAllocation:
    bot_id: str; allocated_capital: Decimal
    @classmethod
    def from_mapping(cls,x):
        bot=str(x.get("bot_id","")).strip()
        if not bot: raise ValueError("bot_id required")
        return cls(bot,nonneg(x.get("allocated_capital"),"allocated_capital"))

def build_shared_treasury(account: AccountSnapshot, positions: Sequence[PositionSnapshot],
    allocations: Sequence[BotAllocation], realized_net_by_bot: Mapping[str,object]|None=None,
    *, max_age_seconds=90, now=None, tolerance=Decimal("0.02")):
    if max_age_seconds<=0: raise ValueError("max_age_seconds must be positive")
    age=(timestamp(now or datetime.now(UTC))-account.timestamp).total_seconds()
    if age < -5: raise ValueError("future account snapshot")
    if len({p.position_id for p in positions})!=len(positions): raise ValueError("duplicate position id")
    if len({a.bot_id for a in allocations})!=len(allocations): raise ValueError("duplicate bot allocation")
    allocated=sum((a.allocated_capital for a in allocations),ZERO)
    if allocated>account.wallet_balance+tolerance: raise ValueError("allocations exceed wallet balance")
    realized={str(k):dec(v,f"realized[{k}]") for k,v in (realized_net_by_bot or {}).items()}
    ids={a.bot_id for a in allocations}; assigned={k:[] for k in ids}; unassigned=0
    for p in positions:
        if p.bot_id in assigned: assigned[p.bot_id].append(p)
        else: unassigned+=1
    bots=[]
    for a in allocations:
        ps=assigned[a.bot_id]; rp=realized.get(a.bot_id,ZERO)
        up=sum((p.net_close_pnl for p in ps),ZERO); margin=sum((p.margin_used for p in ps),ZERO)
        eq=a.allocated_capital+rp+up
        fees=sum((p.entry_fee+p.estimated_exit_fee for p in ps),ZERO)
        funding=sum((p.funding_paid for p in ps),ZERO)
        bots.append({"bot_id":a.bot_id,"allocated_capital":str(a.allocated_capital),
            "realized_net_pnl":str(rp),"unrealized_net_pnl":str(up),"net_pnl":str(rp+up),
            "equity":str(eq),"margin_used":str(margin),"virtual_available":str(max(ZERO,eq-margin)),
            "fees_paid_and_estimated":str(fees),"funding_paid_net":str(funding),
            "open_positions":len(ps),"attribution":"complete"})
    equity_delta=account.equity-account.wallet_balance-account.unrealized_pnl
    positions_pnl=sum((p.unrealized_pnl for p in positions),ZERO)
    position_delta=account.unrealized_pnl-positions_pnl
    warnings=[]
    if age>max_age_seconds: warnings.append("account_snapshot_stale")
    if abs(equity_delta)>tolerance: warnings.append("account_equity_wallet_unrealized_mismatch")
    if abs(position_delta)>tolerance: warnings.append("exchange_position_unrealized_mismatch")
    if unassigned: warnings.append("some_positions_are_not_attributed_to_a_bot")
    if any(p.bot_id is not None and p.bot_id not in ids for p in positions): warnings.append("position_references_unknown_bot")
    if account.available_balance+account.used_margin>account.equity+tolerance: warnings.append("available_plus_margin_exceeds_equity")
    if account.withdrawable_balance>account.available_balance+tolerance: warnings.append("withdrawable_exceeds_available_balance")
    status="STALE" if age>max_age_seconds else ("MISMATCH" if warnings else "RECONCILED")
    return {"status":status,"mode":"shared","connected":True,"exchange":account.exchange,
        "account_id":account.account_id,"currency":account.currency,"timestamp":account.timestamp.isoformat(),
        "wallet_balance":str(account.wallet_balance),"equity":str(account.equity),
        "available_balance":str(account.available_balance),"used_margin":str(account.used_margin),
        "unrealized_pnl":str(account.unrealized_pnl),"realized_pnl":str(account.realized_pnl),
        "withdrawable_balance":str(account.withdrawable_balance),"fees_paid":str(account.fees_paid),
        "funding_paid":str(account.funding_paid),"allocated_capital":str(allocated),
        "unallocated_wallet":str(max(ZERO,account.wallet_balance-allocated)),
        "account_equity_delta":str(equity_delta),"position_pnl_delta":str(position_delta),
        "reconciliation_status":status,"bots":bots,"unassigned_positions":unassigned,
        "warnings":warnings,"dry_run":True,"live_trading_enabled":False}

def disconnected_report(reason="read_only_exchange_account_adapter_not_configured"):
    return {"status":"DISCONNECTED","mode":"shared","connected":False,"source":None,
        "account":None,"bots":[],"reconciliation_status":"NOT_AVAILABLE","warnings":[reason],
        "paper_ledger_is_not_real_money":True,"dry_run":True,"live_trading_enabled":False}
