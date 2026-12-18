# Futures Risk-Tier and Contract-Spec Evidence Contract

Status: implemented as read-only, current-observation evidence. Risk authorization remains blocked unless APEX's PIT risk contract independently passes.

## 1. Evidence classes

### SOURCE_VERSIONED

Historical/PIT-eligible tiers remain in `payload.risk_tiers[]`. Every tier row must have a matching source-manifest evidence item (`risk_tiers[n]`) with source identity, raw payload hash, timestamp precision, and ordered clocks:

`observed_at <= available_at <= received_at <= snapshot.as_of`

Only this class may enter historical replay. A missing source observation timestamp is never repaired with local receipt time.

### LOCAL_CONFIG_OBSERVATION

OKX public position tiers use `apex.risk-tier-observation.v1`. Public instrument metadata uses `apex.contract-spec-observation.v1`.

Both carry the exact raw response, SHA-256 hash, instrument identity, endpoint and local `received_at`. Neither contains a fabricated `observed_at` or `source_event_id`. Both are included in the content-addressed snapshot payload, but not in PIT evidence or the APEX input-clock table.

FFE inspection defaults to denying current-only use. The fresh signal-candidate path explicitly opts in only after checking snapshot age. Historical/archive inspection does not opt in.

## 2. Contract conversion

For a verified live USDT-settled linear swap:

`notional_usdt = contracts * ctVal * ctMult * mark_price`

The implementation uses Decimal arithmetic and rejects:
- inverse or non-USDT-settled instruments;
- mismatched base currency / ctValCcy;
- non-live instruments;
- non-positive or non-finite contract metadata;
- quantities below minSz or not divisible by lotSz;
- unordered tier contract boundaries.

Tier boundary conversion is a unit conversion only. It does not select an executable tier, calculate position size, infer a maintenance-margin deduction, estimate liquidation price, or grant risk authorization.

A live read-only conversion returned 1 contract = 475.264 USDT at Mark Price 47,526.4; the first observed tier boundary of 0–1,000 contracts converted to 0–475,264 USDT. This is a unit-conversion check, not a margin or sizing result.

## 3. Eligibility rules

| Use | SOURCE_VERSIONED | LOCAL_CONFIG_OBSERVATION |
|---|---:|---:|
| Historical PIT replay | Allowed after validation | Prohibited |
| Current observation audit | Allowed | Allowed |
| Current-only freshness check | Allowed | Required |
| Position sizing authorization | Separate APEX risk gate required | Not granted |
| Order execution | Prohibited | Prohibited |

## 4. Fail-closed behavior

- Mark Price must independently pass source-provenance and freshness checks.
- Tier evidence must belong to the same immutable snapshot.
- Current local tiers do not fill the PIT `risk_tiers[]` field.
- Current contract metadata does not become historical PIT evidence.
- Missing PIT tiers keep the risk gate at `BLOCKED_MISSING_RISK_TIERS`.
- Position sizing and execution authorization remain false.
- No liquidation estimate is permitted until the position mode, account-effective tier, position margin balance, fee schedule, funding adjustments and exchange-specific liquidation formula are independently validated.

## 5. Verification

- Atlas full suite: 646 passed (using the project virtual environment).
- APEX full suite: 108 passed, 1 skipped.
- FFE full suite after leverage-aware isolated-margin diagnostic: 65 passed.
- Live public OKX -> Atlas export -> APEX snapshot adapter -> FFE evidence inspection: passed.
- Live BTC-USDT-SWAP metadata observed: ctVal=0.01 BTC, ctMult=1, lotSz=0.01 contracts, lever=100. These are observations from that run, not constants.

No commit or push was performed.

## 6. Current-only isolated margin requirement diagnostic

The live OKX public endpoint /api/v5/public/position-tiers was queried read-only for BTC-USDT with tdMode=isolated. It returned 99 rows. The observed first rows included:

| Tier | Contract range | IMR | MMR | Max leverage |
|---:|---:|---:|---:|---:|
| 1 | 0–1,000 | 1.00% | 0.40% | 100x |
| 2 | 1,000.01–5,000 | 1.50% | 0.50% | 66.66x |

These are a point-in-time public endpoint response, not a promise that the table remains unchanged or matches any account-specific effective tier.

FFE now provides okx_isolated_margin_requirements() as a Decimal-only, current-only diagnostic. It requires:
- an isolated-mode local observation from the exact OKX public endpoint;
- a matching instrument identity and a verified raw-payload SHA-256;
- an explicit snapshot as_of timestamp and a configurable freshness limit;
- a live USDT-settled linear contract specification;
- valid contract quantity aligned to minSz and lotSz;
- an explicit requested leverage between 1x and the selected tier maxLever;
- exactly one matching tier by contract count;
- an explicit taker-fee-rate assumption.

For USDT linear swaps, the diagnostic applies the documented relations:

notional = contracts × ctVal × ctMult × mark_price

initial_margin_requirement = notional × tier.imr

maintenance_margin_requirement = notional × tier.mmr

liquidation_fee_reserve_assumption = notional × taker_fee_rate

The fee reserve is a separately disclosed assumption, not part of the raw MMR field. The requested leverage is checked against tier maxLever, and the initial margin rate is the greater of the tier IMR floor and 1 / requested_leverage. The function does not calculate liquidation price, account equity, funding adjustments, cross-margin portfolio risk, or effective VIP/MM account tiers. account_effective_tier_verified is always false. Its output is explicitly CURRENT_ONLY_DIAGNOSTIC; position sizing and execution authorization remain false.

The caller must pass the same immutable snapshot's as_of and a Mark Price already validated by the PIT provenance gate. A local receipt timestamp is used only for freshness, never as an exchange observation timestamp. The function rejects cross mode and stale/future observations.

### Verification addendum

- OKX live public position-tier read: 99 rows; isolated mode; read-only.
- FFE isolated-margin diagnostic tests cover Decimal arithmetic, tier selection, exact tier boundary, tier gaps, stale observation, payload tampering, and cross-mode rejection.
- No account credentials, private account endpoints, order endpoints, or live execution paths were used.

### Live leverage-aware diagnostic sample

A subsequent read-only live run used the Mark Price timestamp 2026-12-08T23:06:54.154Z and Mark Price 47,377.0. With 1 contract, a 20x leverage assumption, and an explicitly supplied 0.05% taker-fee assumption, the diagnostic returned:

- Notional: 473.770 USDT
- Initial margin rate: 5.00% (the greater of the tier IMR floor and 1 / 20x)
- Initial margin requirement: 23.68850 USDT
- Maintenance margin rate: 0.40%
- Maintenance margin requirement: 1.895080 USDT
- Assumed liquidation-fee reserve: 0.2368850 USDT

The taker-fee rate is a test assumption, not an account fee-tier lookup. This output remains diagnostic only and does not establish margin balance, account-effective tier, liquidation price, or trade authorization.
