from datetime import UTC, datetime, timedelta
from decimal import Decimal

from atlas.market_data.base import OHLCV
from atlas.trading.models import Direction
from atlas.trading.signals import generate_signal


def make_candles(mode: str, n: int = 120):
    base = datetime(2026, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(n):
        if mode == "up":
            price = 100 + i * 0.22
        elif mode == "down":
            price = 150 - i * 0.22
        else:
            price = 100 + (0.02 if i % 2 else -0.02)
        rows.append(OHLCV(
            base + timedelta(minutes=15 * i),
            Decimal(str(price - 0.1)),
            Decimal(str(price + 0.3)),
            Decimal(str(price - 0.3)),
            Decimal(str(price)),
            Decimal("1000"),
            "BTC-USDT-SWAP", "15m", "okx",
        ))
    return rows


def test_scored_engine_emits_directional_signals_on_clean_trends():
    assert generate_signal(make_candles("up")).direction == Direction.LONG
    assert generate_signal(make_candles("down")).direction == Direction.SHORT



def test_scored_engine_preserves_neutral_and_hard_data_gate():
    neutral = generate_signal(make_candles("flat"))
    assert neutral.direction is None
    assert any("score LONG" in reason for reason in neutral.reasons)
    assert generate_signal(make_candles("up"), data_valid=False).direction is None
