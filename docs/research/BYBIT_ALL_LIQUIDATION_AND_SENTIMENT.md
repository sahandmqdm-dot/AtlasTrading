# Liquidation and sentiment evidence integration

## Bybit liquidation events

Atlas subscribes to Bybit's public linear WebSocket topic `allLiquidation.{symbol}` at `wss://stream.bybit.com/v5/public/linear`. This is the current all-liquidation stream (not the deprecated one-event-per-second topic). The collector validates the topic and symbol, event timestamp, side, quantity and bankruptcy price; deduplicates events in SQLite; and retains a 15-minute rolling event window.

Bybit documents `S=Buy` as a liquidated long position and `S=Sell` as a liquidated short position. Atlas computes:

`imbalance = (short_liquidated_notional - long_liquidated_notional) / total_liquidated_notional`

A positive value means short liquidations dominate; a negative value means long liquidations dominate. The Liquidation Specialist receives this value only while the WebSocket is connected, its ping/pong heartbeat is fresh, and at least three valid events exist in the window. Otherwise the feature is absent and the specialist remains HOLD. No liquidation heatmap, estimated liquidation levels, or venue-wide liquidation total is inferred from this symbol-scoped stream.

The feed is public market data. It does not expose Atlas account positions, orders, or wallet information. A disconnect or stale heartbeat blocks liquidation evidence but does not fabricate zero flow.

## Sentiment

Atlas optionally consumes Alternative.me Fear & Greed as a **global crypto-market** observation. The source timestamp is validated (maximum age 48 hours), and the score is normalized from 0..100 to -1..1. It is not symbol-specific, exchange-specific, or an intraday order-flow feed. It is diagnostic evidence only and is cached briefly to avoid repeated external requests. If unavailable or stale, the Sentiment Specialist remains HOLD.

## Execution boundary

Neither feed can authorize execution. The Final Adjudicator, strategy setup, Data Quality Gate, Bybit Mark Price, exchange risk tier, Kill Switch, and paper-ledger controls remain mandatory. `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`; no exchange order endpoint is called.
