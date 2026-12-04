# Chief Intelligence → Paper Bot Fleet Integration

## Current boundary

The integration is deliberately split into three layers:

1. Chief Intelligence produces a `PAPER_CANDIDATE` only after the 15-specialist roster, consensus, independent adjudicator, market-quality, Futures Mark Price, exchange risk-tier, bracket, and cost-aware reward/risk checks pass.
2. `atlas.agents.chief_fleet_bridge.PaperFleetBrainBridge` revalidates the candidate expiry, exact symbol/direction, risk report, Mark Price source/value/timestamp, and allocation inputs. It does not accept a caller-supplied risk-approved boolean.
3. `PaperFleetCoordinator` performs per-bot eligibility, stale-mark checks for existing positions, portfolio exposure preflight, and an atomic ledger batch under the persistent Kill Switch entry guard.

The bridge is paper-only. It has no exchange client, API-key access, or live-order path.

## Read-only fleet inventory API

`GET /api/bot-fleet` returns the configured bot profiles, allowed symbols/timeframes/directions, per-bot open paper positions, paper performance, and mark-to-market diagnostics.

The endpoint is read-only. It explicitly returns:

- `dispatch_enabled: false`
- `control_api_enabled: false`
- `live_trading_enabled: false`
- `exchange_order_routes: false`

A profile's `enabled_in_registry` flag is only a registry preference. It does not authorize dispatch or override data/risk/Kill Switch gates.

## Remaining integration work

- Add a guarded paper-only control API for profile enable/disable, with Android-host and same-origin protections.
- Persist per-bot quantity/risk-budget configuration with schema validation and bounded portfolio limits.
- Wire the live `/api/agent-engine` Chief result into the bridge only after the Futures risk report and matching Mark snapshot are available in the same request context.
- Add an end-to-end HTTP test proving blocked candidates cannot mutate the bot ledger and approved paper candidates are idempotent.
- Add fleet lifecycle management for mark updates, stop/target processing, funding settlement, reconciliation, and operator-visible audit events.

No bot is activated by this integration. No live trading is enabled. Git commit/push and Windows synchronization are not part of this change.

## Fleet allocation preview added

The Agent Engine now attaches a read-only `fleet_management` preview to the same response that contains `chief_decision`, `chief_risk_report`, and the verified Mark snapshot. It uses those exact in-request objects; it does not fetch a second market snapshot and does not mutate any ledger.

Allocation policies are loaded from `runtime/bot_allocations.json` only when explicitly configured. The version-1 schema is:

```json
{
  "version": 1,
  "quote_asset": "USDT",
  "max_total_notional_quote": 500.0,
  "max_total_risk_quote": 10.0,
  "bots": [
    {
      "bot_id": "trend_btc",
      "allocation_weight": 0.5,
      "capital_quote": 250.0,
      "max_notional_quote": 250.0,
      "max_risk_quote": 5.0
    }
  ]
}
```

This is a schema example only; it is not installed as a live configuration. The allocator enforces USDT quote units, 1x paper notional not exceeding per-bot capital, per-bot notional/risk caps, total notional/risk caps, unique bot IDs, and a sum of allocation weights no greater than 1.0. It can only reduce the Chief-approved size; it cannot increase it.

The preview requires an exact match between registered bot IDs and policy bot IDs. The `/api/bot-fleet` read-only inventory reports each bot's capital/risk policy when present. The dashboard decision panel reports the fleet preview status.

## Persistent signal idempotency

`BotLedger.open_positions_batch` now checks previously used central signal IDs inside its `BEGIN IMMEDIATE` transaction. A signal can fan out to multiple bots within one atomic batch, but the same central signal cannot be replayed in a later batch after process restart or after a prior position has closed. This closes the in-memory-only router deduplication gap for the multi-bot ledger path.

Current runtime remains unconfigured: `runtime/bot_registry.json` is empty and no `runtime/bot_allocations.json` is installed. Therefore fleet preview reports `NOT_CONFIGURED`; no multi-bot dispatch is enabled.
