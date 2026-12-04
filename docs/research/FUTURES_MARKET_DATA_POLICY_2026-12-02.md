# Atlas Futures Market-Data and Risk Policy — 2026-12-02

## Decision status

This is an engineering policy, not a claim that any venue has been proven profitable or operationally superior in every jurisdiction. All execution remains disabled unless separately authorized through an explicit user confirmation workflow.

## 1. Market universe

- Crypto perpetual futures only for strategy research; exclude tokenized equities/commodities and spot instruments from the futures signal universe.
- Normalize each contract by venue, market type, settlement currency, contract multiplier, tick size, quantity step, minimum notional, and trading status. A symbol string alone is not an instrument identity.
- Do not silently substitute spot prices for futures prices, or linear contracts for inverse contracts.

## 2. Venue roles

- Primary research feed: Bybit Linear USDT perpetual when endpoint access and data-quality checks pass.
- Independent secondary feed: Bitget USDT perpetual for cross-venue sanity checks and realized funding history; it is not an automatic execution fallback.
- Ramzinex: treat current verified capability as spot pairs/order-book only. Do not label its spot book as futures liquidity, and do not infer leveraged account positions, maintenance margin, risk tiers, mark/index price, or liquidation price from public spot data.
- Binance is excluded from Atlas routing and research decisions per project constraint.

## 3. Price hierarchy

- Strategy fills/backtests: executable bid/ask and depth from the exact futures venue and contract, with fees, funding, slippage, latency and partial fills.
- Liquidation-distance monitoring: venue-reported mark price plus venue-reported liquidation price/position data. Last traded price is not a substitute.
- Index/mark/basis diagnostics: retain separate fields and timestamps; never merge them into one generic `price` field.
- Cross-venue basis is descriptive until quote currency, contract type, timestamp quality, and out-of-sample transferability are validated.

## 4. Data-quality gates

- Reject malformed, crossed, future-dated, stale, symbol-mismatched, or wrong-contract snapshots.
- Distinguish local retrieval time from exchange source time. A local retrieval timestamp proves when Atlas fetched a response, not when the venue generated the book.
- Ramzinex level timestamps are per-order timestamps; they are not a verified order-book snapshot timestamp. Therefore Ramzinex-vs-futures basis remains blocked for signal transfer and shadow execution until a trustworthy book-level source timestamp is available.
- Missing timestamps are `UNKNOWN`, never assumed fresh.
- Repeated one-minute captures are observations, not independent samples. Use non-overlapping time blocks, autocorrelation-aware effective sample size, and regime coverage before ranking agents or strategies.

## 5. Risk and execution controls

- Default to isolated margin for strategy experiments unless a separately reviewed portfolio-level cross-margin model is available.
- Size by stop distance and stressed loss, not nominal leverage. Apply caps for notional, per-symbol exposure, correlated cluster exposure, daily loss, drawdown, and liquidation buffer.
- Include funding at actual settlement timestamps, maker/taker fees, spread, depth impact, slippage, latency and adverse selection in every execution-quality evaluation.
- Never invent liquidation formulas or risk tiers. Prefer venue instrument metadata and account/position-reported liquidation data; fail closed when unavailable.
- Use reduce-only protection where supported and validate order state after every accepted/rejected/timeout response. A timeout is an unknown state, not proof of failure; do not blindly retry order creation.
- Keep `DRY_RUN = True` and `LIVE_TRADING_ENABLED = False`. AI agents remain advisory; no private account writes or live orders are part of this data-quality work.

## 6. Promotion criteria

A venue/strategy can only move from research to paper/demo after: (1) contract metadata coverage, (2) timestamp/freshness validation, (3) depth and execution-cost measurement, (4) funding-aware walk-forward and untouched OOS tests, (5) drawdown and tail-risk limits, (6) operational failure/recovery tests, and (7) explicit human approval. Passing software tests alone is not market validation.
