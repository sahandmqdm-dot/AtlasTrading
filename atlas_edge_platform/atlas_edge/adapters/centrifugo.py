from dataclasses import dataclass
@dataclass(frozen=True, slots=True)
class SubscriptionSpec:
    endpoint: str
    channel: str
    public_only: bool = True
    initial_snapshot_required: bool = True
    full_depth_replacement: bool = True
class NobitexCentrifugoPlan:
    ENDPOINT="wss://ws.nobitex.ir/connection/websocket"
    @classmethod
    def orderbook(cls,symbol,depth=24,interval_ms=1000):
        if depth not in (5,24) or interval_ms not in (100,1000):
            raise ValueError("unsupported_channel_variant")
        if not symbol or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in symbol):
            raise ValueError("invalid_symbol")
        return SubscriptionSpec(cls.ENDPOINT,
          f"public:orderbook-{symbol}-{depth}-{interval_ms}ms")

    @classmethod
    def trades(cls, symbol):
        if not symbol or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for c in symbol):
            raise ValueError("invalid_symbol")
        return SubscriptionSpec(
            cls.ENDPOINT, f"public:trades-{symbol}",
            public_only=True, initial_snapshot_required=False,
            full_depth_replacement=False,
        )