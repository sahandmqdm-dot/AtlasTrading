"""One-shot public trade collection with durable raw retention and fail-closed PIT audit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from atlas.market_data.trade_journal import TradeJournal


class PublicTradeCollectionService:
    def __init__(
        self,
        provider: Any,
        journal: TradeJournal,
        *,
        max_event_age_seconds: float = 30.0,
        max_future_skew_seconds: float = 5.0,
    ) -> None:
        if max_event_age_seconds <= 0 or max_future_skew_seconds < 0:
            raise ValueError("invalid temporal freshness policy")
        if not callable(getattr(provider, "fetch_public_trades", None)):
            raise TypeError("provider must implement fetch_public_trades")
        self.provider = provider
        self.journal = journal
        self.max_event_age_seconds = max_event_age_seconds
        self.max_future_skew_seconds = max_future_skew_seconds

    def collect_once(self, symbol: str, *, limit: int | None = None) -> dict[str, object]:
        trades = (
            self.provider.fetch_public_trades(symbol)
            if limit is None
            else self.provider.fetch_public_trades(symbol, limit=limit)
        )
        now = datetime.now(UTC)
        result = self.journal.append_batch(
            trades,
            as_of=now,
            max_event_age_seconds=self.max_event_age_seconds,
            max_future_skew_seconds=self.max_future_skew_seconds,
        )
        return {
            "status": "COLLECTED" if result.inserted else "NO_NEW_OBSERVATIONS",
            "source": self.provider.name,
            "symbol": symbol,
            "fetched": len(trades),
            "inserted": result.inserted,
            "already_present": result.already_present,
            "integrity_state": result.audit.state,
            "pit_eligible": result.audit.pit_eligible,
            "errors": list(result.audit.errors),
            "warnings": list(result.audit.warnings),
        }
