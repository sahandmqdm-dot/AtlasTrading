# Adaptive Paper Capital Advisor — 2026-12-03

## Scope

The advisor is a read-only recommendation layer. It does not write `runtime/bot_allocations.json`, mutate the bot ledger, route signals, open positions, or call exchange order APIs. It always reports `persisted=false`, `ledger_mutation=false`, `dispatch_enabled=false`, and `live_trading_enabled=false`.

## Eligibility gates

- At least 30 closed paper trades for the bot, with complete net PnL, fees, funding, profit factor, and drawdown fields.
- Positive net PnL and net profit factor greater than 1.0.
- Valid capital policy and valid ledger integrity.
- No open positions during a proposed capital change; stale/missing marks also block.
- Immutable strategy ID/version and a matching `RESEARCH_ONLY` edge report passing the costed OOS gate (30 unique OOS evaluations, at least three regimes, positive net expectancy, PF > 1, consistency >= 60%, drawdown <= 10R).
- Positive bounded ranker score. Score is a sizing heuristic, not a probability.

If any gate fails, the recommendation is zero. Eligible recommendations can only scale down the configured per-bot capital cap; no unused capital is redistributed. Recommendations are never persisted automatically.

## Current Android runtime finding

`runtime/bot_registry.json` is currently an empty list. Therefore the live `/api/bot-fleet` response correctly reports `BLOCKED_NO_ELIGIBLE_BOTS`, with 0 registered bots and 0 eligible bots. The current bot profile schema also does not provide an immutable strategy version, so strategy evidence cannot yet be linked to a bot. No bot profiles or strategy versions were invented.

## Verification

- Focused adaptive-capital and fleet tests pass.
- Android `/api/bot-fleet` returns HTTP 200 with the advisor state.
- Android LAN health remains online at `192.168.1.103:8765`; `DRY_RUN=true`, live trading disabled, and exchange order routes disabled.

## Versioned strategy evidence binding (2026-12-03)

- BotProfile.strategy_version is an optional, validated immutable version identifier. Legacy list-based registry files remain readable; missing versions are preserved as None and remain ineligible for capital advice.
- Enabling/disabling a profile preserves its strategy version.
- Edge reports are resolved by exact strategy identity (strategy_id@version, or nested {strategy_id: {version: report}}). A bot-ID keyed report is deliberately rejected to prevent evidence from being attached to the wrong strategy.
- The advisor emits a deterministic SHA-256 fingerprint of canonical report content. This detects content changes for audit comparison; it is not a digital signature or proof of report provenance.
- The mobile fleet inventory now displays each bot strategy version. The registry remains empty ([]), so no bot was invented or registered and no capital recommendation is available.
- No allocation policy, ledger, dispatch setting, or live-trading state is modified by this change.

## Controlled paper-bot registration CLI (2026-12-03)

`scripts/android/register_paper_bot.py` adds an explicit local registration workflow:

1. Without `--confirm-register`, arguments are validated and no registry file is written.
2. With `--confirm-register`, a validated profile is persisted with `enabled=false`.
3. Duplicate bot IDs and invalid strategy versions are rejected.
4. The tool has no exchange, order, allocation, ledger, or dispatch integration.
5. The registry now rolls back its in-memory state if durable persistence fails, preventing memory/disk divergence.

Example validation-only invocation:

```bash
python scripts/android/register_paper_bot.py \\
  --bot-id btc_momo \\
  --strategy-id momentum_v2 \\
  --strategy-version 2.0.1 \\
  --symbols BTCUSDT,ETHUSDT \\
  --timeframes 15m,1h \
  --manifest runtime/strategies/momentum_v2/2.0.1/manifest.json
```

The manifest schema is strict: `schema_version`, `strategy_id`, `strategy_version`, `artifact`, and `sha256`. The artifact path is resolved inside the repository root and its bytes are hashed before registration. Identity mismatch, path escape, missing artifacts, and digest mismatch all block registration. Only after independently verifying the strategy artifact and configuration should an operator repeat the command with `--confirm-register`. This registers a disabled paper profile only; it does not enable routing or create capital allocation.

- Registration now requires a versioned strategy manifest and verifies the SHA-256 digest of the referenced artifact. The manifest is evidence of artifact identity, not proof that the strategy is profitable or safe.
