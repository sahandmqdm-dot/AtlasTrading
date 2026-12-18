# Atlas Account Adapter and Risk Phase 1

Date: 2026-12-13
Workspace: `F:\TradingProjects\AtlasTrading-Git`
Scope: private read-only Nobitex Margin account data, fail-closed account-risk diagnostics, specialist validation.

## Implemented

- Added `atlas.account.nobitex` as a security boundary separate from the existing public Spot provider.
- Added Ed25519 key loading (PEM and base64url 32/64-byte forms), deterministic request signing, environment-only credentials, HTTPS enforcement, sanitized errors and a strict private endpoint allow-list.
- Only the following read endpoints are allow-listed: margin wallet listing, active positions and delegation limits. The adapter currently calls wallet listing and active positions only.
- No order, cancel, transfer, withdrawal or other account-mutation method exists in this package. Non-idempotent POST wallet-list reads are never automatically retried.
- Added typed Decimal wallet/position records. Unknown values remain `None`; an empty wallet list is not converted into a zero balance.
- Account snapshots explicitly declare `source_as_of=None` and `consistency=NON_ATOMIC_READ`: the inspected API responses do not establish a shared exchange timestamp or an atomic account snapshot.
- Added `atlas.account.risk` with Decimal-only validation, payload-hash binding, timestamp freshness, isolated-margin-only scope, exchange-reported liquidation-price distance and NORMAL/WARNING/CRITICAL/LIQUIDATION_NEAR diagnostic tiers.
- The risk evaluator does not calculate or infer liquidation price, margin tiers, funding or exchange-specific liquidation formulas. A diagnostic pass is not an execution authorization.
- Added a 15-agent malformed-input/abstention validation matrix. It checks identity, finite bounded scores, HOLD behavior on absent/malformed evidence and risk-veto invariants.

## Validation

- Full Atlas test suite: **682 passed**.
- Ruff on all newly added account modules and tests: passed.
- `compileall -q atlas\\account`: passed.
- Tests use mocked HTTP responses and generated Ed25519 keys. No live private API request was made and no account credential was read by this implementation task.

## Explicit limitations

1. The private adapter is not yet wired into a running Atlas API/dashboard. No service was restarted.
2. The wallet and position endpoints are separate requests, so the snapshot is non-atomic. It must not be treated as certified account equity or margin state.
3. Request signatures use the local Unix clock. Server-clock skew calibration and live read-only endpoint compatibility have not yet been verified; perform a controlled probe before runtime activation.
4. The reference Nobitex implementation does not establish the exact semantics of all account fields. In particular, leverage, amount, available balance and liquidation fields are only mapped when explicitly present; absent values remain unknown.
5. The account-risk evaluator requires an independently source-bound account payload hash and an exchange-reported liquidation price. It cannot turn the current Nobitex Margin response into a certified Futures risk snapshot.
6. Cross margin is deliberately unsupported. Nobitex Margin and Perpetual Futures are not interchangeable.
7. The 15 specialists remain deterministic rule-based research agents, not independently trained or empirically validated models. New tests establish defensive input behavior, not profitability or statistical independence.

## Central reference-data status observed

The live APEX readiness API was queried read-only at 2026-12-13 15:41 UTC:
- Atlas shared API: `online`, `dry_run=true`, `live_trading_enabled=false`.
- APEX API: `ok`, PIT store connected read-only, collector accepted, 2,884 stored snapshots.
- Evaluation: `INSUFFICIENT_SAMPLE`.
- Common closed candles: 3,918 / 10,080 (38.87%); required: 9,879.
- Bitget coverage: 39.42%; Gate coverage: 46.88%.
- Common missing intervals: 1,765; maximum candle gap: 33,540 seconds.
- Bitget: `DEGRADED`, one consecutive failure, latest candle lag 169.7 seconds.
- Gate: `ACCEPTED`, latest candle lag 49.7 seconds.
- `risk_tiers_present=false`; futures account risk remains `BLOCKED_NOT_CERTIFIED`.
- Risk authorization, cross-engine voting, order routes and live execution remain disabled.

The reference worker and primary collector were observed running; neither was restarted or modified. Missing point-in-time observations cannot be recreated by relabeling historical candles as live captures. Historical backfill, if added, must be stored separately and must not count toward PIT certification. The 168-hour / 98% gate remains blocked until the independent capture window is genuinely complete and gap limits pass.

## Safety / repository state

- `DRY_RUN` and live-trading-disabled policy unchanged.
- No order endpoint, live order, account mutation or credential access used.
- No running process was restarted or terminated.
- No Git commit or push performed.
- Existing modified/untracked work was preserved; only new account package, tests, dependency declaration and this report were added, plus the isolated account-risk test fixture correction.
