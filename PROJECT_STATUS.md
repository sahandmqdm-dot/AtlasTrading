# Atlas Trading AI v6.0 â€” Project Status

Last verified: 2026-11-28 (Android / Termux; crypto-only scanner and bilingual UI acceptance)

## Current workspace and constraints
- Workspace: ~/AtlasTradingAI on Android 16 / Termux.
- Python: 3.14.8; Node.js: 24.22.1.
- This Android workspace is an extracted project snapshot and has no .git directory. Git status, commit history, branches, and safe pushes cannot be verified here.
- The Windows development computer DESKTOP-PL1LVKO was offline during this session. Changes here must not be represented as changes to the canonical Windows Git working tree.
- Available free storage at inspection: approximately 2.1 GB. Avoid heavyweight dependencies.
- Streamlit is not installed on this Android workspace; five Streamlit-dependent UI test modules cannot be collected here.

## Verified changes in this session
- Hardened mobile_server.py listener binding: it now discovers the private IPv4 address on Android hotspot interface swlan0 and binds only to that address. If discovery fails, it binds to 127.0.0.1; it no longer binds to 0.0.0.0.
- Added regression tests for private hotspot binding, fail-closed localhost fallback, and rejection of non-private addresses.
- Latest restart binds to 127.0.0.1:8765 because Android interface discovery is denied to Termux (ip netlink permission denied; ifconfig cannot read /proc/net/dev). This is fail-closed and safer than guessing a hotspot address.
- Confirmed loopback health and all nine read-only routes return HTTP 200 on the current local-only listener. Hotspot access is unavailable until the OS exposes a trustworthy swlan0 IPv4 address; do not weaken the bind policy.
- core/exchange.py remains fail-closed: DRY_RUN=True, LIVE_TRADING_ENABLED=False, and place_order() raises.

## Tests
- Android-compatible project suite: 428 passed when excluding five Streamlit-dependent test modules.
- Focused mobile dashboard tests: 10 passed after OHLC validation and HTTP security-header tests were added.
- Live read-only endpoint smoke test before listener hardening: /, /api/health, /api/symbols, /api/snapshot, /api/ohlcv, /api/analysis, /api/orderbook, /api/oi-delta, /api/scanner all returned HTTP 200.
- Post-restart endpoint smoke test through the hotspot address: all nine routes returned HTTP 200.
- Inline dashboard JavaScript passed Node.js syntax validation (fresh rerun); Python compileall passed for mobile_server.py, core, atlas and tests.

## Known limitations / risks
- Dashboard has no authentication. Binding only to the hotspot interface reduces exposure but does not protect against other clients on the same trusted hotspot. Do not expose it to public Wi-Fi, port-forward it, or make it internet-accessible.
- Bybit/OKX availability is network-dependent; HTTP 403 or endpoint failures must remain explicit and must not be bypassed.
- Mobile dashboard is a lightweight read-only interface; it is not the full Streamlit application and does not expose all 15 specialists or full backtesting workflows.
- Risk Lab liquidation output is a simplified isolated-margin estimate, not an exchange-calculated liquidation price.
- No API keys, wallet access, or live order placement are configured.
- No claim of calibrated predictive accuracy, positive trading edge, or production-grade live execution is made.

## Next work
1. Finish JavaScript and post-restart endpoint verification.
2. Add an opt-in, lightweight authentication mechanism for shared hotspot access without silently locking the user out.
3. Reconcile Android snapshot changes with the canonical Windows Git repository once that device is online; preserve all pre-existing user modifications.
4. Continue provider configuration, coherent snapshot provenance, risk-tier validation, event replay, and realistic paper execution testing.

 
## 2026-11-28 resumed verification and hardening
- analyze_candles rejects malformed, non-finite, non-positive and internally inconsistent OHLC candles before computing indicators.
- Added HTTP security headers to dashboard HTML and JSON responses: nosniff, frame denial, no-referrer, restricted permissions and same-origin CSP.
- Scanner validates USDT contract symbol format before including a row.
- Added three regression tests. Focused mobile tests: 10 passed.
- Android-compatible suite: 428 passed; five Streamlit UI test modules remain uncollectable because Streamlit is intentionally absent on this low-storage device.
- compileall and inline dashboard JavaScript node --check passed.
- Dashboard restarted as PID 25083 on 127.0.0.1:8765. Nine routes returned HTTP 200: /, /api/health, /api/symbols, /api/snapshot, /api/ohlcv, /api/analysis, /api/orderbook, /api/oi-delta, /api/scanner.
- Android interface discovery is restricted in Termux; bind resolution safely fell back to loopback. Hotspot reachability is not currently available.
- No authentication configured; keep dashboard local-only. Do not expose on shared/public Wi-Fi.

## Next work
1. Add safe first-run/opt-in authentication if it can be implemented without hardcoding or silently generating inaccessible credentials.
2. Improve provider provenance, stale-data and partial-data handling; test provider failure paths.
3. Validate real Bybit risk-tier and mark-price metadata; retain estimate labels when unavailable.
4. Continue event-driven replay/backtesting and 15-agent behavior audits.
5. Reconcile Android snapshot changes with canonical C:\AtlasTrading-Git when DESKTOP-PL1LVKO is online; preserve pre-existing modifications.


## 2026-11-28 â€” Router LAN access restored
- Android Termux netlink and /sys interface enumeration are permission-restricted, but termux-wifi-connectioninfo successfully returned the device current private IPv4: 192.168.43.182.
- Updated resolve_bind_host() to prefer the Termux:API Wi-Fi IPv4, validate it as a private non-loopback/non-link-local IPv4, and retain previous interface parsing plus localhost fail-closed fallback.
- Added tests for valid Termux Wi-Fi address and rejection of public addresses. Focused mobile suite: 12 passed.
- Restarted dashboard on 192.168.43.182:8765. Request to /api/health returned HTTP 200 with security headers.
- iPhone must join the same router/Wi-Fi LAN and open http://192.168.43.182:8765. Router client isolation/firewall can still prevent peer access. Dashboard has no authentication; use only a trusted private LAN.

## 2026-11-28 â€” Crypto-only futures universe, cross-sectional risk scanner, and bilingual dashboard upgrade (latest)

This section supersedes earlier mobile-runtime notes that describe the dropdown as a generic USDT-linear list or the listener as loopback-only. The current verified state is:

- Workspace: Android 16 / Termux, `~/AtlasTradingAI`; this remains an extracted snapshot with no `.git`. The canonical Windows repository `C:\\AtlasTrading-Git` is separate; `DESKTOP-PL1LVKO` was offline at the latest device check. No Git commit/push was attempted.
- Dashboard listener: private router IPv4 `192.168.43.182:8765`; current process is managed through `runtime/mobile_server.pid`. `termux-wifi-connectioninfo` confirms the current address. If DHCP changes it, rediscover the IP before connecting from iPhone.
- Crypto-only symbol universe: dropdown now uses active USDT perpetual instrument metadata, not a guessed symbol list. Bybit linear instruments with non-empty `symbolType` (stock/ETF/commodity and other typed RWAs) are excluded; Bitget fallback requires `isRwa == NO`. Spot markets are never mixed into futures. Latest Bybit catalogue returned **404 active crypto USDT perpetual contracts**; the dropdown has no artificial 150-symbol cap.
- Scanner is aligned with the same verified crypto instrument catalogue. Latest bulk scan returned **404 contracts**, source Bybit Linear, coverage `full_bulk_ticker_universe`. If Bybit bulk tickers are blocked, Bitget fallback filters ticker rows against Bitget's active non-RWA USDT perpetual catalogue. Coverage/source is returned explicitly; partial watchlists are labelled partial.
- Added Bitget public read-only USDT futures adapter for active crypto contracts, bulk tickers, mark/last/index prices, funding/current OI, OHLCV, and orderbook. It has no order-placement methods. Provider failures remain visible; Binance is not used.
- Market quality ranking is a transparent relative heuristic using turnover percentile, 24h change stability, funding quality, and 24h high-low range. Risk ranking uses large 24h movement, funding extremes, 24h range volatility, and relative turnover. Risk factors and tiers LOW/MODERATE/HIGH/EXTREME are exposed. These are screening heuristics, not fundamental valuation, calibrated probabilities, or trade signals.
- Dashboard shows separate higher-market-quality/liquidity and highest-risk lists. Selecting a scanner row opens that contract in Market.
- Persian/English UI was audited and expanded to **83 paired data-en/data-fa text nodes**, including scanner labels, quality/risk explanations, risk calculator notes, market data labels and footer. RTL/LTR is retained. Inline JavaScript passes `node --check`.
- Live API smoke test from the router address: `/`, `/api/health`, `/api/symbols`, `/api/snapshot?symbol=BTCUSDT`, `/api/ohlcv?symbol=BTCUSDT&timeframe=15m`, `/api/analysis?symbol=BTCUSDT`, `/api/orderbook?symbol=BTCUSDT`, `/api/oi-delta?symbol=BTCUSDT`, and `/api/scanner?limit=30` all returned **HTTP 200**. OHLCV returned 100 candles; analysis returned 15m/1h/4h; OI delta was available from Bybit during this check.
- Regression tests for mobile API, Bitget adapter, and Bybit crypto-only filtering: **50 passed**. Android-compatible full suite: **443 passed in 15.53s**, excluding exactly five Streamlit-dependent modules because Streamlit is intentionally not installed on the low-storage Android runtime. `compileall` and inline JS syntax checks passed.
- Runtime safety rechecked: `core/exchange.py` still has `DRY_RUN = True`, `LIVE_TRADING_ENABLED = False`, and the order function remains guarded. Mobile health reports no order-execution routes. No real orders, wallet access, credential provisioning, commits or pushes.
- Disk free space remains approximately 2.1 GB (96% used); no heavyweight dependencies were installed.
- Dashboard has no authentication. Keep it on a trusted private LAN only; no port forwarding or public exposure.

### Remaining limitations / next engineering work
1. Bybit API access is intermittent (403/timeouts were observed earlier); Bitget is a read-only fallback. OKX remains a fallback candidate but its public endpoints were previously blocked in this network.
2. Risk Lab liquidation is still a simplified isolated-margin estimate, not exchange-tier-aware liquidation. Validate real maintenance tiers and margin deductions before upgrading the claim.
3. OI delta depends on provider historical OI availability; it was HTTP 200 from Bybit in the latest smoke test but may be unavailable during Bybit restrictions. Do not synthesize missing history.
4. Authentication remains unconfigured; same-LAN clients can reach the read-only dashboard.
5. The Android workspace is not the canonical Windows Git checkout. Reconcile changes into `C:\\AtlasTrading-Git` only after the Windows device is online, preserving its dirty working tree.

## 2026-11-28 â€” Final acceptance follow-up: fallback catalogue alignment and live API variance

- Tightened the scanner after discovering that Bybit's bulk linear ticker endpoint includes non-crypto instruments. Every scanner feed is now intersected with a separately verified crypto-only contract catalogue; if that catalogue cannot be verified, scanner rows are withheld rather than displaying unclassified instruments.
- Bybit crypto identification uses active USDT-settled linear perpetuals with empty `symbolType`; Bybit explicitly labels NVDA as `stock`, XAU as `commodity`, and QQQ as `ETF`, so these are excluded. Bitget fallback requires `isRwa == NO`.
- Latest live fallback check: Bitget crypto catalogue and scanner both contained **449 active crypto USDT perpetuals**; no test RWA symbols (NVDA/XAU/QQQ/MU/SOXL) leaked into the scanner. Bybit was intermittently blocked/timeouting during the same run, so source selection may vary between Bybit's 404 crypto catalogue and Bitget's 449 crypto catalogue. The dropdown and scanner use the same verified catalogue on each request.
- Latest scanner sample (not a recommendation): higher relative market-quality scores included BTCUSDT, ETHUSDT, XRPUSDT, SOLUSDT and HYPEUSDT. Highest heuristic risk included BLURUSDT, COOKIEUSDT, EVAAUSDT, WLFIUSDT and ACEUSDT. Rankings change with live turnover, funding, price change and range.
- Final router-LAN smoke after the latest code restart: home, health, symbols, BTC snapshot, 15m OHLCV, 15m/1h/4h analysis, orderbook and scanner returned HTTP 200. BTC OHLCV returned 100 bars. **OI historical delta returned HTTP 503** in this run because Bybit was blocked and the Bitget endpoint currently supplies current OI but not a verified historical series. The UI reports this as unavailable; no synthetic delta is fabricated. Current OI remains available in the market snapshot.
- Focused provider/mobile suite: **51 passed**. Android-compatible full suite: **444 passed in 15.16s** (five Streamlit-dependent modules excluded). Inline JavaScript syntax check and Python compileall passed; 83 paired Persian/English text nodes were verified.
- The current dashboard remains at `http://192.168.43.182:8765`, bound to the private router IP. The current IP is DHCP-dependent; rediscover it if it changes.
- Security invariants remain: `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`, no mobile order routes, no live orders. No commits or pushes. Android snapshot remains separate from canonical Windows Git checkout.

## 2026-11-28 â€” Final live catalogue synchronization

- Scanner now consumes the exact same 30-second cached crypto-only catalogue as the dropdown. This prevents provider-selection races from causing the scanner and selector to disagree when Bybit intermittently fails and Bitget fallback is selected.
- Latest post-restart live check: Bybit selected for both dropdown and scanner; **404** active crypto USDT perpetuals in each; scanner coverage `crypto_catalogue_verified_bybit`; no RWA symbols leaked.
- Current relative market-quality leaders: BTCUSDT, ETHUSDT, XRPUSDT, SOLUSDT, HYPEUSDT. Current highest heuristic risk: ACEUSDT, BLURUSDT, PORTALUSDT, WLFIUSDT, ICNTUSDT. These lists are live rankings, not trade recommendations.
- Current process: PID recorded in `runtime/mobile_server.pid`; router URL `http://192.168.43.182:8765`; health HTTP 200.
- Latest focused tests remain 51 passed; Android-compatible full suite 444 passed. No live trading, no Git operations.

## 2026-11-28 â€” Mobile dashboard restart on updated hotspot IP

- User supplied 10.253.181.193; Android interface inspection confirmed this address on swlan0 (subnet 255.255.255.0).
- Previous server PID 26109 was stale/non-listening and was stopped. Dashboard restarted cleanly as PID 17915; PID saved in runtime/mobile_server.pid.
- Server log confirms bind address 10.253.181.193:8765.
- Live self-address smoke test: / HTTP 200, /api/health HTTP 200 (status=online, dry_run=true, live_trading_enabled=false, order_execution_routes=false), /api/symbols HTTP 200 with 404 verified Bybit crypto USDT perpetual symbols.
- termux-wifi-connectioninfo still reports 0.0.0.0 / unknown SSID on this Android build, but ifconfig reports the actual swlan0 IPv4; host resolver correctly falls back to that interface.
- Current dashboard URL: http://10.253.181.193:8765. Dashboard remains unauthenticated; trusted private hotspot/LAN only. No live trading or Git operations.


## 2026-11-28 â€” Android follow-up validation

- Verified dashboard listener PID 19352 is `python mobile_server.py`; runtime PID file was corrected to this verified PID.
- Current private LAN bind address is `192.168.1.101:8765` (IP is DHCP-dependent).
- Read-only API smoke checks returned HTTP 200 for home, health, symbols, BTCUSDT snapshot, 15m OHLCV, MTF analysis, orderbook, and scanner.
- Android-compatible pytest subset: 441 passed in 16.06s. Five Streamlit UI test modules were excluded because Streamlit is not installed on Android.
- `tests/test_kill_switch.py` separately passed 4 tests with a temporary in-memory Streamlit import stub; no repo files or dependencies were changed for the stub.
- This adds verification only; no strategy, trading, or source-code changes are claimed. Dashboard remains read-only, unauthenticated, private-LAN only; avoid public exposure.


## 2026-11-29 Android continuation â€” scanner input validation
- `score_market_universe()` validates supplied `last_price`: non-finite or non-positive values are rejected. Existing rows that omit last price remain supported for legacy/internal tests.
- Added test cases for zero, NaN and infinity price; focused tests: **22 passed**. `compileall` passed.
- Restarted stale/non-listening process safely via lifecycle scripts. Managed server PID **12600**, private IP **192.168.1.101:8765**. Status/health and dashboard root GET confirmed HTTP 200.
- Full Android-compatible suite running; final result to be appended after completion.

## Android Market Data Reliability v1 (2026-11-29)
- Scanner API emits exchange timestamp freshness classification (`fresh`, `stale`, `clock_skew`, `unknown`) with no local-time substitution.
- Verified tests: mobile-server focused **23 passed**; Android-compatible suite **452 passed**; compileall and Android shell syntax checks passed.
- Server online PID 9664, port 8765, read-only mode, DRY_RUN on, live trading disabled, no order routes.
- Dashboard remains unauthenticated; trusted hotspot only.

## Live Scanner Verification / UI Freshness (2026-11-29)
- Scanner UI now displays the exchange timestamp and a localized freshness state (`fresh`, `stale`, `clock skew`, `unknown`). Missing provider timestamps are explicitly `unknown` rather than silently treated as fresh.
- Live scanner request succeeded with Bitget fallback: 337 contracts returned; `exchange_timestamp_ms` was absent, so freshness correctly reported `unknown`. Coverage label was crypto-catalogue verified, but data freshness cannot be confirmed from that provider payload.
- Mobile server restarted after UI change: PID 11429, health HTTP check OK; read-only, no order routes, live trading disabled.
- Focused server tests after UI patch: 23 passed.

## Cross-Exchange Price Validation v1 â€” 2026-11-29
- Added `/api/price-validation?symbol=BTCUSDT` to fetch mark prices from Bybit Linear, Bitget USDT Futures, and OKX Linear independently; provider failures are recorded instead of hidden.
- Added robust median-based dispersion check (default 0.5%) with positive/finite quote filtering, source count, dispersion, outlier source names, and `insufficient_sources` fail-closed status.
- Fixed endpoint symbol validation to accept common symbols such as `BTCUSDT` (previous prefix-length regex rejected BTC).
- Added three regression tests. Focused mobile tests: **26 passed**. Android-compatible suite excluding Streamlit-dependent tests: **455 passed**. `compileall` and shell syntax checks passed.
- Live endpoint verification: Bitget returned BTCUSDT mark price 59282.7 with timestamp; Bybit and OKX returned HTTP 403 in this Android network environment. Endpoint reported `insufficient_sources` (1 quote), not false agreement. Runtime PID **13755**, health OK, read-only, live trading disabled.
- Cross-exchange validator currently API-only; UI panel integration is still a future task. No arbitrage or trading action is inferred from the comparison.

## Cross-Exchange Validation UI Integration â€” 2026-11-29
- Added a Market dashboard panel with a `Compare prices` action; it displays provider quotes, median-based dispersion, threshold, status, and provider errors using escaped output.
- Root dashboard HTTP GET verified to include panel and loader. Focused server tests **26 passed**; full Android-compatible suite **455 passed**; compileall and shell checks passed.
- Runtime after integration: PID 14637, port 8765, read-only/paper; no live trading routes.

## Open Interest History Provider Fallback â€” 2026-11-29
- `/api/oi-delta` now tries Bybit hourly history first and falls back to OKX historical OI when Bybit fails. It returns only observed values; no synthetic OI changes are generated.
- Added shared finite/positive input validator and tests for observed change and invalid values. Focused mobile tests **28 passed**; Android-compatible suite **457 passed**; compileall and shell syntax checks passed.
- Live API check on current Android network: both Bybit and OKX OI-history endpoints returned HTTP 403, so endpoint reported unavailable with provider error details; no fake delta shown. Server PID 15920 remains in read-only mode.

## 2026-11-29 â€” Mobile Predictive Signal Center
- New OHLCV-only rule-scoring predictor in atlas/trading/mobile_predictor.py, with trend/momentum/RSI/breakout/volume evidence and ATR-based stop/target. Not a calibrated probability.
- Added /api/predict and dashboard signal panel; live BTCUSDT 15m endpoint test produced a LONG candidate with HTTP 200 (test-only snapshot).
- 2 predictor regression tests passed; Android-compatible suite 461 passed; JS and Python compile checks passed.
- Restarted mobile server, health check OK; PID 24130, read-only/paper, DRY_RUN enabled, no order routes. Network/provider availability remains intermittent.

## 2026-11-29 â€” Multi-Symbol Predictive Scanner v1
- Added `/api/predict-scanner`, bounded to 12 symbols and 3 concurrent fetches; per-symbol failures don't cancel the scan.
- Uses crypto-catalogue validation plus 24h turnover ranking where the bulk ticker is available; explicitly falls back to alphabetical deterministic selection if ranking feed is unavailable.
- Dashboard adds scan timeframe/size, LONG/SHORT signal rows with heuristic score, entry reference, stop and target, plus WAIT/errors/reasons.
- Android-compatible suite **461 passed**; Python compile and extracted inline JavaScript syntax checks passed. Smoke check returned 4 computed symbols, 3 LONG candidates (SOLUSDT, ETHUSDT, BTCUSDT), 1 WAIT, and no per-symbol errors; no performance or profitability claim.
- Read-only; no live trading or order execution.

## 2026-11-29 â€” Multi-Timeframe Confirmation v1
- Implemented pure MTF gate requiring 15m entry, 1h trend, and 4h macro context. Conflicts, missing data, or neutral entry fail closed to WAIT.
- Added `/api/predict-mtf?symbol=...` and dashboard confirmation panel. Providers and timeframe errors are visible.
- Focused tests 34 passed; Android-compatible suite 465 passed; compile and JavaScript checks passed. Read-only only; not yet coupled to scanner acceptance.

## Signal Lifecycle & Performance Tracking v1 (2026-11-29)
- SQLite signal journal; scanner fresh predictions persisted with dedupe/cooldown.
- Signal history/stats/evaluation API and dashboard section added. Conservative OHLC outcomes: same-candle stop and target collision = AMBIGUOUS.
- Metrics are gross R and omit fees, slippage, funding and real fills. 40 focused tests passed.

## Signal Quality Engine v2
- Market regime/quality filters added; score combines trend alignment, directional efficiency, momentum, RSI, volume, breakout, volatility.
- Predictor only exposes actionable LONG/SHORT when quality gate passes (>=60) and range/unknown/over-extreme volatility gates permit it; otherwise WAIT.
- Scanner UI now exposes quality grade/score and regime. Quality score is heuristic, not calibrated probability.
- Tests: 45 passed in focused regression.

## Signal Quality Engine v2
- Market regime/quality filters added; score combines trend alignment, directional efficiency, momentum, RSI, volume, breakout, volatility.
- Predictor only exposes actionable LONG/SHORT when quality gate passes (>=60) and range/unknown/extreme-volatility gates permit it; otherwise WAIT.
- Scanner UI exposes quality grade/score and regime. Quality score is heuristic, not calibrated probability.
- Tests: 45 passed in focused regression.

## Signal Quality Engine v2
- Market regime/quality filters added; score combines trend alignment, directional efficiency, momentum, RSI, volume, breakout, volatility.
- Predictor only exposes actionable LONG/SHORT when quality gate passes (>=60) and range/unknown/extreme-volatility gates permit it; otherwise WAIT.
- Scanner UI exposes quality grade/score and regime. Quality score is heuristic, not calibrated probability.
- Tests: 45 passed in focused regression.

## Walk-forward backtest harness â€” 2026-11-29
Added cost-aware walk-forward simulation in `atlas/trading/backtest.py` with prior-bars-only signal evaluation, next-open entries, bracket-based exits, ambiguous SL/TP collision exclusion, time exits, fee/slippage/funding estimates, and net R metrics. Added `tests/test_backtest.py`. Focused tests passed (19). Full test collection has 5 errors from missing Streamlit in Termux. No real market-history validation or profitability claim yet.


## 2026-12-01 â€” Android continuation checkpoint
- Android Termux workspace is reachable; mobile dashboard remains online at loopback port 8765 and health returns HTTP 200.
- Added a fail-closed research portfolio decision pipeline in `atlas/research/portfolio_decision.py`. It only permits research weights when fleet evidence, capital protection, correlation, and stress reports produce `RESEARCH_CLEAR`; otherwise allocation is zero.
- Added six integration tests. Focused risk/research suite: 30 passed. Full Android project suite: 950 passed. Python compileall and dashboard JavaScript syntax checks passed.
- `core/exchange.py`: `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`; live order function remains blocked.
- Only two new files are untracked on branch `android-baseline`; no commit/push. No mobile server restart was needed because runtime files were not changed.
- Remaining: build a read-only dashboard view only after verified OOS evidence inputs are available; current module is not yet wired to mobile UI/API.

## 2026-12-01 â€” VWAP diagnostics and Android research panel
- VWAP context now includes neutral-band position, slope direction, close-confirmed reclaim/rejection, and separate latest-candle volume confirmation.
- Android 15-specialist panel displays VWAP context as research-only and formats the VWAP price using the selected USD/Toman/IRR display mode.
- Focused validation: 74 tests passed across mobile server, analysis engine and VWAP suites. Full-suite validation follows after dashboard integration.
- No agent weights, directional votes, risk gates or execution permissions were changed.


## 2026-12-01 â€” Provider routing, snapshot identity, ICT experiment (Android)

Implemented in the Android/Termux working tree (not committed):

- Agent Engine market data route now uses Bitget â†’ OKX â†’ Bybit read-only OHLCV failover. Provider batches are never mixed; provider attempts and selected provider are returned. Binance is absent.
- Candle freshness is measured from the expected candle close, not raw candle-open timestamp. OKX `BASE-USDT-SWAP` symbol identity is canonicalized against the requested `BASEUSDT` symbol.
- Each agent run now has a `market_snapshot_id` plus provider, symbol, timeframe, last candle timestamp, receive timestamp, candle count, data age and quality status in its provenance payload.
- The API explicitly labels the run as single-provider evidence (`source_diversity=SINGLE_PROVIDER`, `provider_count=1`). Failover must not be presented as multi-source consensus.
- Added a multi-timeframe snapshot contract that rejects provider/symbol/contract mismatch, duplicate timeframes and excessive observation-time skew. It is not yet integrated into every dashboard analysis route.
- Added an isolated ICT + VWAP + RSI research detector and experimental protocol. No profitability claim has been tested; no connection to agent votes or execution.
- Hard execution safety unchanged: `core/exchange.py` has `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`, and `place_order` rejects requests.

Validation: focused suite after the latest code changes passed 106 tests; compileall and `git diff --check` passed. A final full-suite run is in progress; record its final result only after completion. No Git commit or push.

Known remaining gaps: shared snapshot identity is not yet enforced across `/api/analysis`, `/api/predict`, MTF confirmation and the agent engine; the 15-agent endpoint is now provider-agnostic but other routes still contain provider-specific Bybit paths; FX freshness/outlier policy and funding-inclusive net journal remain separate follow-up work; ICT A/B/C net-of-cost, walk-forward and OOS evaluation has not been run.

## Android â€” Unified MTF Snapshot (2026-12-02)
- /api/analysis now obtains 15m/1h/4h from one provider as an atomic bundle; a failure in any timeframe discards the entire provider bundle and triggers provider-level failover.
- Enforces completed candles, minimum 55 bars per timeframe, 15-second receive-time skew, and shared market_snapshot_id.
- Returns provider/source diversity, provider count, per-timeframe last candle timestamp, receive timestamp, count and data age.
- Tests: full Android suite 981 passed in 53.27s; compileall and diff check passed.
- Android-only change. Live execution remains disabled (DRY_RUN=True, LIVE_TRADING_ENABLED=False).

## Latest research validation (2026-12-01)
- Multi-symbol Bitget linear 15m OOS: BTC/ETH/SOL/XRP/DOGE, 999 completed candles each; 2 folds each.
- Existing mobile_predictor: 96 trades, net expectancy -0.37941R, PF 0.4913, total -36.4234R after estimated fees/slippage/funding. Only XRP slightly positive; sample is too short for inference.
- This run does not validate ICT/VWAP/RSI. No strategy promotion. DRY_RUN remains true and live trading disabled.
- Provider-specific DB isolation is supported via ATLAS_RESEARCH_DB; original dataset remains untouched after detecting a Bybit-vs-Bitget candle conflict.

## 2026-12-01 â€” 30-day historical data and ICT/VWAP/RSI OOS
- Historical Bitget pagination now supports `history --days N`; 5 USDT perpetuals x 2,879 15m candles = 14,395 candles, 30-day window, no detected 15m gaps.
- New `compare-ict` runs matched A/B/C historical simulations; `validate-ict` runs non-overlapping OOS folds. Streaming detector parity is tested against the existing detector.
- Walk-forward A/B/C results: all 15 per-symbol/variant expectancies negative. Aggregate OOS report: `docs/research/ICT_VWAP_RSI_WALK_FORWARD_OOS_2026-12-01.md`.
- No promotion; DRY_RUN=True; LIVE_TRADING_ENABLED=False. 30-day sample and estimated costs remain insufficient for production.

## Final status â€” 2026-12-01
- Full test suite: 991 passed. Compileall and git diff --check passed.
- Historical dataset: 14,395 Bitget 15m candles across BTC/ETH/SOL/XRP/DOGE, ~30 days, zero detected gaps.
- ICT/VWAP/RSI 3-fold OOS across all 5 symbols: all 15 symbol/variant expectancies negative. Aggregates: A -0.57197R (PF 0.4025, 100 trades); B -0.66462R (PF 0.3553, 44 trades); C -0.70283R (PF 0.3295, 28 trades). No promotion.
- `history`, `compare-ict`, and `validate-ict` CLI commands added. Streaming detector parity validated.
- Caveats: only 30 days, correlated symbols, cumulative VWAP (not session anchored), estimated funding, no historical spread/order-book impact.
- `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`; no live orders. Changes remain uncommitted on `android-baseline`.

## 90-day data expansion â€” 2026-12-01
- Corrected historical acquisition to Bitget `/api/v2/mix/market/history-candles`; regular candles endpoint had returned only ~31 days. Full coverage is now explicitly measured.
- Isolated 90-day dataset: 42,985 closed 15m candles (8,597 each across BTC/ETH/SOL/XRP/DOGE), 43 pages per symbol, zero detected gaps.
- 90-day ICT A/B/C walk-forward OOS: all 15 symbol/variant expectancies negative. See `docs/research/ICT_VWAP_RSI_WALK_FORWARD_OOS_90D_2026-12-01.md`.
- 90-day mobile_predictor BTC OOS only: 218 trades, 33.03% win rate, -0.41578R expectancy, PF 0.5139, -90.6396R. 90-day predictor runs for other assets remain pending.
- No promotion; DRY_RUN=True; LIVE_TRADING_ENABLED=False.

## Correction to 90-day data/OOS (authoritative clean dataset)
- The first 90-day pagination run had one missing 15m bar per page boundary (42 gaps per symbol); all earlier OOS results based on `research_90d_history.sqlite3` are superseded.
- Fixed exclusive `endTime` cursor: use the oldest returned candle timestamp, not timestamp minus 1ms. Rebuilt `research_90d_clean.sqlite3` with 8,639 bars per symbol (43,195 total), 89.979 days and zero 15m gaps.
- Re-ran all ICT A/B/C walk-forward tests on clean data; see the corrected `ICT_VWAP_RSI_WALK_FORWARD_OOS_90D_2026-12-01.md`.
- BTC mobile_predictor clean 90-day OOS: 226 trades, 33.63% win rate, -0.40995R expectancy, PF 0.5193, -92.6485R total; 3 folds and zero gaps.

## Execution-cost data engine â€” 2026-12-02
- Added realized Bitget funding history ingestion, 90-day page-based retrieval, immutable provenance, and SQLite storage. 1,350 settlements collected across BTC/ETH/SOL/XRP/DOGE.
- ICT OOS simulator now uses actual timestamped funding settlements when present, with directional funding cashflows. Estimated fallback remains clearly labeled.
- Added timestamped Bitget top-of-book snapshots, spread calculation and storage; initial snapshots captured for five assets. Forward collector: `scripts/android/collect_execution_costs.py`.
- Spread-aware backtests use contemporaneous snapshots only and fail closed for stale/missing observations. No 90-day historical order-book data exists, so spread is not modeled in the 90-day realized-funding report.
- Updated OOS report: `docs/research/ICT_VWAP_RSI_REALIZED_FUNDING_OOS_90D_2026-12-02.md`. All variants remain negative; no strategy promotion.
- DRY_RUN=True; LIVE_TRADING_ENABLED=False; no orders sent.
- Final validation 2026-12-02: 1,008 tests passed; compileall and diff checks passed; Android dashboard online; dry-run enforced and live trading disabled.
- `collect_execution_costs.py` smoke-tested for one full five-symbol cycle. It is not running as an unmanaged background daemon.

## 2026-12-02 â€” UTC Session VWAP + entry-time regime attribution
- Added daily UTC Session VWAP to calculate_vwap(mode=session), configurable by UTC session start hour; kept legacy cumulative and explicit one-time anchored modes separate.
- Integrated UTC session reset into both direct and streaming ICT/VWAP/RSI evaluators; matched A/B/C OOS defaults to 00:00 UTC and records the anchor in output metadata.
- Added causal regime attribution to backtest trades using the existing ADX/DI + ATR regime classifier on the completed prefix only. Labels are descriptive metadata, not a trade filter; per-regime buckets under 20 trades are marked insufficient.
- Added prefix/future-mutation test confirming the regime label at an entry index is unchanged by later candles, plus direct-vs-streaming session VWAP parity test.
- Re-ran 3-fold OOS on the clean 90-day Bitget dataset for BTC/ETH/SOL/XRP/DOGE using 270 realized funding settlements per symbol; historical spread remains unavailable/not modeled.
- Pooled descriptive results: A 325 trades, expectancy -0.51675R, PF 0.4819, total -167.9422R; B 190 trades, expectancy -0.56899R, PF 0.4462, total -108.1077R; C 165 trades, expectancy -0.54797R, PF 0.4585, total -90.4153R. All pooled variants remain negative.
- Regime note: pooled TRENDING_DOWN bucket B (26 trades) was +0.26276R / PF 1.4227 and C (20 trades) +0.22639R / PF 1.3488, but these are correlated multi-asset observations from one market era and not independent validation. No regime filter, promotion, or agent reweighting.
- Report: docs/research/SESSION_VWAP_REGIME_AWARE_OOS_2026-12-02.md; machine summary: runtime/state/oos_90d/session_vwap_regime_aggregate.json.
- Runtime health: /api/health HTTP 200 on 192.168.1.104:8765; dashboard root requires Basic Auth (HTTP 401 unauthenticated, expected). DRY_RUN=True; LIVE_TRADING_ENABLED=False; no live orders.
- Current code remains on Android/Termux, branch android-baseline; no commit or push.

## Runtime correction after research load â€” 2026-12-02
- The previous Android dashboard process became unresponsive after the multi-symbol regime OOS workload; the managed PID file was stale and no listener remained on port 8765.
- Stopped the verified orphaned mobile_server.py process and restarted through scripts/android/start.sh. New managed PID 25711 is healthy on 127.0.0.1:8765.
- Health and dashboard root return HTTP 200 on loopback; health confirms read-only/paper, DRY_RUN true, live trading disabled, and no order-execution routes.
- Termux could not reliably discover the private Wi-Fi interface, so startup correctly failed closed to loopback. The dashboard is currently local to the Android device and is not reachable from the iPhone/LAN until a trustworthy private interface address is available. Do not weaken the bind policy or expose the port to WAN.
- Full suite after session VWAP and regime-attribution changes: 1,012 passed, 1 skipped (no private Wi-Fi interface available). compileall and git diff --check passed.

## 2026-12-02 â€” Forward execution data quality controls
- Added atlas/research/execution_data_quality.py and scripts/android/orderbook_quality.py to quantify per-symbol top-of-book coverage, cadence density, median/p95/max gaps, staleness, duplicate timestamps, source purity, and eligibility.
- Quality checks scope to the current collector run's started_at, preventing outages from an earlier collector run from permanently contaminating the new forward sample.
- Raised the preliminary technical spread-OOS collection gate to 168 hours (7 days), density >=80%, max gap <=600s, latest sample age <=120s, Bitget-only source, and zero duplicate timestamps. This is a technical minimum, not statistical proof.
- Collector now writes JSONL cycle logs and an atomic heartbeat, reports per-cycle success/failure counts, stops after 10 consecutive cycles with all symbols failing, and uses an OS file lock to prevent duplicate collectors.
- Verified lock behavior: a second collector instance exits with code 3 (already_running) and does not start another data feed.
- New collector PID 4427 is active; initial cycle captured all five symbols successfully. New forward epoch started 2026-12-02T04:53:52Z. First four snapshots/symbol have ~99.5% density and ~31s max gap; duration is only ~0.025h, so all symbols remain ineligible pending 7 days.
- Current quality JSON: runtime/state/execution_costs/quality_latest.json; collector JSONL: runtime/logs/execution-cost-collector.log; heartbeat: runtime/state/execution_costs/collector_state.json.
- Final full regression after all forward-quality refinements: 1,017 passed; compileall and git diff --check passed.

## 2026-12-02 â€” Historical signal audit and Bybit Demo isolation

- Added `atlas/trading/signal_history_validation.py` and `scripts/android/validate_signal_history.py` for conservative historical evaluation of stored OPEN signals.
- Historical audit is read-only by default; `--apply` is required to persist outcomes. It requires the next 48 contiguous, fully closed candles, exact timeframe alignment, and a single source. It excludes the signal candle and refuses gaps, forming candles, mixed providers, and missing history.
- Dry-run audit of the current signal DB: 15 OPEN signals; 5 had eligible 48-bar Bitget history and all 5 resolved as LOSS (-1R each); 10 were skipped for unavailable/incomplete history. Production `signals.sqlite3` was not modified.
- Added `atlas/execution/bybit_demo.py` and `scripts/android/bybit_demo_smoke.py`. Client is pinned to `https://api-demo.bybit.com`, supports read-only account/position/status checks and capped PostOnly limit create/cancel only; max notional 25 USDT. No mainnet host override, market order, leverage change, transfer or withdrawal support.
- Added `docs/research/BYBIT_DEMO_EXECUTION_PROTOCOL.md`. Demo API credentials must be created in Bybit Demo Trading and supplied locally as environment variables; never send credentials in chat.
- `core/exchange.py` remains `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`.
- Targeted tests: 22 passed; full suite: 1,034 passed; compileall and `git diff --check` passed.
- Bybit Demo account authentication/order test is not yet run because no Demo API credentials are configured on the device.
- Network check: Android Termux received HTTP 200 from `api-testnet.bybit.com/v5/market/time`; `api-demo.bybit.com` returned HTTP 403 from CloudFront. Added a separate pinned Testnet client using `BYBIT_TESTNET_API_KEY` / `BYBIT_TESTNET_API_SECRET`; no silent environment fallback. Authenticated account/order smoke test remains pending credentials.

- Final regression verification after the Testnet client addition: **1,029 tests passed**. Targeted suite: 22 passed. `compileall` and `git diff --check` passed. Ruff is not installed in the current Termux environment, so lint was not run.

## 2026-12-02 â€” Specialist forecast capture and outcome worker

- Added `record_market_scan` bridge and wired it into `/api/agent-engine` after the validated data-quality gate and audit envelope. Captures successful specialist forecasts, orchestrator consensus and final adjudicator for 1/4/12-bar horizons; failed specialists are excluded and HOLD/ineligible outputs remain HOLD.
- Added `source_candle_ts_ms` migration and a partial unique key by symbol/timeframe/horizon/agent/provider/model/source candle to prevent repeated dashboard requests inflating the sample. Actual capture time is retained separately; the resolver excludes any candle already in progress.
- Added `scripts/android/ai_outcome_worker.py`: single-instance, read-only periodic resolver using public Bitget â†’ OKX â†’ Bybit linear-futures fallback; missing/gapped/incomplete outcomes remain pending. No API credentials or order endpoints.
- Added `docs/research/AGENT_FORECAST_CAPTURE_PROTOCOL.md`. Forecast scores are heuristic, outcomes are directional candle-close results (not net PnL); no agent weights are changed.
- Existing `ai_predictions.sqlite3` was empty before integration. After restarting the Android server, a real authenticated BTCUSDT/15m analysis wrote 51 observations (17 agents Ã— 3 horizons). Repeating the same scan left the database at 51 rows, confirming source-candle de-duplication.
- Started the single-instance outcome worker (PID 23689, 5-minute interval). First cycle examined 51 observations, resolved 0, and left all 51 pending because the first future 15m candle had not opened/closed yet. An initial resolver edge case incorrectly labeled this normal wait as a gap; fixed it and restarted the worker. New cycle: 0 errors, 51 waiting for horizon.
- Android dashboard restarted and healthy on its verified private Wi-Fi IPv4 with Basic Auth enforced; unauthenticated dashboard request returned HTTP 401. It is not bound to `0.0.0.0`.

- Resolver regression: no future candle before its scheduled open is a normal pending state, not a gap. Targeted resolver/service tests: 29 passed.

- Full regression after forecast-capture and resolver fixes: **1,034 passed**. `compileall` and `git diff --check` passed. Runtime forecast API verified: 51 pending records, 17 agents, 3 separate horizons; dashboard scorecard endpoint returns the same counts. No resolved outcomes yet because the first future candles have not matured.


## Android forward forecast capture â€” 2026-12-02

- Added `scripts/android/ai_forecast_capture_worker.py`: single-instance scheduled capture for BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT and DOGEUSDT at 15m, public Bitget â†’ OKX â†’ Bybit, audited/data-quality gated, deduplicated by source candle, read-only.
- Added a regression fix in `PredictionJournal.resolve`: because the OHLCV router removes the forming candle, the resolver now waits until the first eligible candle CLOSES before declaring a missing-candle gap.
- Expanded `ai_outcome_worker.py` batch limit to 5,000 (default 500); verified one cycle examined all 306 pending observations across five symbols with zero fetch/resolution errors.
- Live capture smoke cycle: five markets captured/deduplicated, 51 observations per market (17 agents Ã— 3 horizons), all on Bitget; current journal total 306 pending.
- No matured outcome had closed at the latest check; this is expected because the first post-prediction 15m candle was still forming.
- Regression: 20 prediction-journal tests passed; final full suite after all code/documentation changes: 1,035 passed. `py_compile` for both workers, `compileall`, and `git diff --check` passed.
- Safety unchanged: `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`; no commit or push.

## Historical order-book archive groundwork (2026-12-02)
- Fixed Bitget order-book adapter to use the current public `/api/v3/market/orderbook` schema (`a`/`b` arrays and `category=USDT-FUTURES`); live smoke test returned valid snapshots for all five research symbols.
- Added normalized L2 storage (`order_book_levels`) without lossy collapse; top-of-book table remains a derived compatibility view.
- Added strict CSV/CSV.GZ/ZIP normalized archive importer with validation-only default and explicit `--apply` for writes.
- Archive importer currently expects the documented normalized interchange schema; original Bitget/OKX exports still require format inspection/conversion before import. No historical archive has been downloaded or imported yet.
- Live collector was restarted after the Bitget API adapter fix; 5/5 symbols succeeded in the smoke cycle. It remains configured to stop after 10 consecutive all-symbol failure cycles.
- Final validation after the archive groundwork: full test suite **1,039 passed**; `py_compile` and `git diff --check` passed. Live Bitget collector PID 10309 is active and has been succeeding after the v3 adapter correction; AI forecast capture, outcome resolver, and read-only dashboard processes remain active. `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False` unchanged.
- Hardened archive writes: L2 levels and derived top-of-book projection now commit atomically; identical re-imports are counted as duplicates, while conflicting snapshots fail closed.
- Importer smoke test on a synthetic 4-level BTCUSDT file passed: validation-only wrote nothing; first apply wrote 4 L2 levels + 1 top row; second apply wrote 0 and counted 1 duplicate.
- Full suite after these changes: 1,041 passed in 74.40s. `git diff --check` clean. No commit/push performed.
- Added a read-only archive inspector that lists ZIP/TAR members and samples bounded CSV/NDJSON text records; it never extracts or imports data. Targeted archive/storage/provider tests: 39 passed after adding inspector coverage.

## 2026-12-02 â€” Forecast scorecard dependence control

- Identified a statistical weakness in the AI reliability scorecard: pooling multiple symbols/agents on the same market timestamp as independent rows can overstate effective sample size and narrow Wilson confidence bounds.
- Changed journal-backed scorecards to group all symbols and intraday forecasts by UTC calendar day. Reports now include raw directional accuracy, UTC day-block accuracy, number of day blocks, and a Wilson lower bound computed from day blocks rather than raw rows.
- Agent ranking now requires both >=100 resolved directional forecasts and >=30 UTC day blocks per agent/horizon. Horizons remain separated; same-day observations across symbols share one block.
- Legacy journal rows without source-candle timestamps derive their UTC block from the forecast timestamp. Current rows use source candle timestamps.
- Updated `/api/ai-agent-scorecard` and the bilingual mobile dashboard scorecard to show day-block counts and block accuracy. API remains read-only and `execution_enabled=false`.
- Statistical limitation: UTC-day blocking reduces same-day pseudo-replication but does not establish independence between adjacent days. A moving/block-bootstrap evaluation is still required before any agent reweighting.
- Targeted scorecard/journal tests: 30 passed. Final full regression after the UTC-day block implementation: 1,047 passed in 64.13s; compileall and git diff --check passed.
- No agent weights changed; no strategy promoted; no live orders. `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`.
- Live verification after restart: `/api/ai-agent-scorecard?minimum_samples=100&minimum_time_blocks=30` returned HTTP 200 with `read_only=true`, `execution_enabled=false`; latest check showed 357 resolved directional forecasts and 1,606 pending. All three horizons had zero ranked agents because the journal currently spans only one UTC day block per agent/horizon.
- Dashboard HTML returned HTTP 200 with the UTC day-block and block-accuracy columns present. Dashboard PID 17155 is bound to private Wi-Fi IPv4 `10.76.202.193:8765`; unauthenticated access remains blocked by Basic Auth.
- Order-book collector health at 2026-12-02T10:57Z: about 0.985 hours of current-run data; 116–119 snapshots per symbol, density 97.3–99.8%, max gaps about 59–67s, zero eligibility yet because the 168-hour minimum has not elapsed. The quality status is correctly `collecting`.
- Final full suite after UTC-day block refinement: **1,047 passed in 64.13s**; `compileall` and `git diff --check` passed. No commit or push.


2026-12-02 continuation - fractional day-block confidence correction
- Fixed scorecard Wilson lower bound to preserve fractional UTC-day block accuracy rather than rounding block successes to an integer.
- Added regression test for 30 day blocks at 75% within-day accuracy. Targeted suite: 31 passed. Full suite: 1,048 passed in 65.43s; compileall and git diff --check passed.
- Restarted only the mobile dashboard process (PID 24536); LAN health HTTP 200 on 10.76.202.193:8765. Authenticated scorecard endpoint HTTP 200; dashboard HTML includes day-block count and block-accuracy column. Read-only true, execution_enabled false.
- Latest scorecard snapshot: 381 resolved directional forecasts, 1,486 pending; 0 ranked agents at 1/4/12-bar horizons because only one UTC day block exists so far.
- Forward order-book collector PID 10309: 127 cycles, 5/5 symbols each cycle, zero failures, density approx. 96.7-99.8%, max observed gap <68s; current epoch duration ~1.05h, still collecting against the 168h technical gate.
- Forecast capture PID 31314: 22 cycles, 5/5 markets, no blocked/failed markets, Bitget source. Outcome resolver PID 4652: cycle 66, 500 examined, 120 resolved in last cycle, zero errors.
- DRY_RUN=True and LIVE_TRADING_ENABLED=False. No agent weights changed, no trades, no commit/push.


## 2026-12-02 — Symbol/regime forecast diagnostics
- Extended `PredictionJournal.agent_scorecard()` with per-symbol and per-regime diagnostic slices for each forecast horizon.
- Each slice reports sample count, distinct UTC day blocks, directional accuracy, Brier score, and mean confidence.
- Slices are explicitly `DESCRIPTIVE_ONLY`; if fewer than the configured minimum UTC day blocks are present they are marked `DESCRIPTIVE_ONLY_INSUFFICIENT_BLOCKS`. They never rank agents or alter weights.
- Added regression coverage for BTC/ETH and TREND/RANGE slice separation and the insufficient-block guard.
- Validation: 32 focused tests passed; full suite 1,049 passed; compileall and `git diff --check` passed.
- Dashboard service restarted and health returned HTTP 200. Read-only scorecard currently has 443 resolved directional forecasts across 1/4/12-bar horizons; all observed forecasts are still within one UTC day, so per-symbol/regime slices remain descriptive and statistically ineligible for promotion.
- Safety unchanged: DRY_RUN=True, LIVE_TRADING_ENABLED=False; no live orders, no commit/push.

## 2026-12-02 — Moving-block bootstrap scorecard diagnostics

- Added deterministic moving-block bootstrap over contiguous UTC calendar-day blocks to `atlas/ai/scorecard.py` (default 3-day blocks, 2,000 resamples, minimum 30 observed day blocks).
- Missing calendar days split runs; sampled windows never bridge gaps. Scorecard now reports exploratory 95% bootstrap interval, probability that mean daily block accuracy exceeds 50%, and explicit unavailable statuses.
- Bootstrap is deliberately excluded from ranking and agent-weight updates. Existing Wilson/Brier ranking gate remains unchanged.
- Updated bilingual dashboard scorecard columns and research protocol documentation.
- Added regression coverage for determinism, missing-day boundaries, and ranking-policy isolation.
- Validation: scorecard tests 12 passed; full suite 1,052 passed; dashboard JavaScript `node --check` passed; Python compilation and `git diff --check` passed.
- Live journal currently has 764 resolved directional forecasts, but only one UTC day block per horizon; bootstrap correctly reports `INSUFFICIENT_DAYS`, and no agent ranks are eligible.
- Dashboard restarted and health endpoint returned HTTP 200. `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`; no order routes enabled.

## 2026-12-02 — Directional funding correction (latest)
- Corrected estimated funding sign in the mobile Predictor and ICT A/B/C backtest: positive funding debits longs and credits shorts; negative funding reverses the effect. Fees/slippage remain separate.
- Re-ran the 90-day Predictor OOS on BTC/ETH/SOL/XRP/DOGE (1,101 trades total). Net expectancy: BTC -0.40024R, ETH -0.13731R, SOL -0.19806R, XRP -0.26245R, DOGE -0.27426R. All five PF<1 and all 15 folds non-positive. ETH's 5-trade block bootstrap CI includes zero; the other four are below zero. No strategy promotion.
- Full suite: 1,054 passed before metadata-only additions; focused regression after metadata additions: 31 passed. Compileall and git diff --check pass.
- LAN dashboard: `http://10.76.202.193:8765`; health HTTP 200; unauthenticated scorecard HTTP 401; authenticated scorecard HTTP 200; `read_only=true`, `execution_enabled=false`. 850 resolved, 1,915 pending, zero ranked agents because the minimum UTC day-block requirement is not yet met.
- Bitget order-book forward collector active, ~4.75h coverage at last quality report, 86.0–89.5% density, 0 duplicates, max gap ~340–345s. Still below the 168h eligibility gate.
- Safety: `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`. No commit/push.
- Postmortem: pooled gross expectancy is effectively zero (+0.00073R) across 1,101 trades; 5+2 bps/side execution assumptions consume 0.25744R/trade on average. Long side is negative before costs; short side has a small positive gross expectancy but remains negative after execution costs. Neither TREND nor TRANSITION regime is profitable net. See `docs/research/MOBILE_PREDICTOR_COST_DIAGNOSTICS_2026-12-02.md`.

## 2026-12-02 — Bybit Futures Risk-Tier Integration
- Bybit linear futures snapshot assembly now includes exchange risk tiers, including notional bounds, MMR, IMR, maximum leverage and maintenance-margin deduction.
- Added retrieval-time provenance and fail-closed freshness/consistency validation; missing or empty exchange tiers block snapshot assembly.
- Full suite: 1,056 passed; targeted suite: 134 passed; compileall and diff checks passed.
- Liquidation assessor remains isolated-linear only. Cross Margin and inverse contracts are explicitly unsupported pending account-level calculations; no live execution enabled.
- See `docs/research/BYBIT_RISK_TIER_SNAPSHOT_2026-12-02.md`.


## 2026-12-02 — Bybit public archive acquired
- Android/Termux dataset stored at `data/external/bybit/trades/2026-12-01/`: 5 symbols, 4,546,963 raw trades, 163,498,096 compressed bytes; gzip and SHA-256 verified.
- Collection audit found AI capture active for 10h 15m 33s, latest cycle 42; current cycle sourced from Bitget, although 357 historical prediction rows have Bybit as provider. Research OHLCV/funding/order-book snapshot tables are Bitget-only.
- Execution-cost collector stale since 15:06:54 UTC after 10 consecutive failed cycles; do not describe it as currently collecting.
- Audit and data limitations documented in `docs/research/BYBIT_PUBLIC_TRADES_DATASET_2026-12-01.md`.


## Ramzinex leveraged-market research integration (2026-12-02)
- Added read-only Ramzinex order-book parsing with validation for depth, malformed levels, empty/crossed books; public pairs and order-book endpoints were live-probed successfully.
- Added fail-closed leveraged-position risk contract. It requires exchange-reported collateral, debt, leverage, mark, liquidation price, commitment ratio and timestamp; stale/missing data blocks risk assessment. No unsupported liquidation formula or margin mode is assumed.
- Added local/global same-quote basis comparison and depth-based shadow VWAP/fee/slippage estimator. It never submits orders and rejects IRR/USDT direct comparisons.
- Added bounded forward collector: 60-second polling, 10 levels, 7-day retention, JSONL daily rotation. Live sample recorded; some pairs are blocked for excessive local spread. Seven-day validation period has just begun.
- Tests: 11 focused tests passed; compileall and git diff --check passed. core/exchange.py safety remains DRY_RUN=True, LIVE_TRADING_ENABLED=False.
- Blocker: official Ramzinex leveraged position API schema and sanitized position sample remain unverified. This prevents claiming completion of authenticated position ingestion or exchange-accurate liquidation calculations. See docs/research/RAMZINEX_LEVERAGED_INTEGRATION_STATUS_2026-12-02.md.

- Post-integration full-suite verification: 1063 passed in 76.33s. Live smoke check: 18 valid JSONL records; collector running. Latest 5-symbol sample was blocked by the conservative 1% local-spread gate for every symbol; do not relax this gate merely to produce signals.

## 2026-12-03 — Android Futures evidence-chain completion pass

- Added `atlas/market_data/bybit_liquidations.py`: read-only Bybit V5 `allLiquidation.{symbol}` WebSocket collector for USDT linear contracts. It validates topic/symbol, side, event timestamp, quantity and bankruptcy price; records deduplicated events in SQLite/WAL; reconnects with ping/pong heartbeat; and exposes a 15-minute rolling notional imbalance only when the stream is connected, heartbeat is fresh, and at least three events are present.
- Side mapping follows Bybit documentation: `S=Buy` means long liquidation; `S=Sell` means short liquidation. Atlas imbalance is `(short_liquidated_notional - long_liquidated_notional) / total_liquidated_notional`. It is not a heatmap or venue-wide liquidation estimate.
- Added `websocket-client>=1.8,<2` to requirements and installed 1.9.2 in Android Termux. The collector connected to Bybit public linear WS and a live BTCUSDT sample contained 43 liquidation events in the rolling window; long-liquidated notional was ~474,458 USDT, short-liquidated notional ~297,489 USDT, imbalance -0.2293. The liquidation specialist correctly remained HOLD because the absolute imbalance did not reach its 0.30 threshold.
- Integrated Alternative.me Fear & Greed as a global crypto-market context feed, cached briefly and validated for a maximum 48-hour age. Live sample: value 13/100, Extreme Fear. Crucial guard: global sentiment is not symbol-specific and cannot cast a directional specialist vote; the Sentiment Agent now requires explicit `symbol_specific` scope.
- Added feed provenance to `/api/agent-engine` and bilingual dashboard diagnostics for sentiment and liquidation stream status. Added documentation in `docs/research/BYBIT_ALL_LIQUIDATION_AND_SENTIMENT.md`.
- Added tests for liquidation frame validation, Bybit side mapping, stale/future/malformed values, SQLite aggregation, heartbeat/disconnect fail-closed behavior, and global-vs-symbol sentiment scope.
- Validation on Android/Termux Python 3.14.8: `python3 -m compileall -q atlas core mobile_server.py`, `node --check` for extracted dashboard JS, `git diff --check`, full suite **1,129 passed** in 98.79s. One preceding full-suite run had a single Kill Switch response assertion failure; the test passed in isolation and the subsequent full-suite run passed all 1,129 tests.
- Restarted Android LAN dashboard successfully. Health HTTP 200; `/api/agent-engine` HTTP 200; `/api/paper-overview` HTTP 200. Current dashboard address at restart: `http://192.168.1.103:8765`; Basic Auth configured. Mark/Tier gate PASS, 15 specialists present, sentiment feed VALID, liquidation WebSocket VALID after connection warm-up.
- Last live decision remained `INCONCLUSIVE` / `WAIT`; Paper Execution `NOT_READY` / `NO_ACTION`; zero open positions. Kill Switch is not tripped. `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`, no exchange order endpoint invoked.
- Local Android worktree remains intentionally uncommitted and without a Git remote. Preserve existing local modifications/backups; no commit, push, Windows sync, live order, or credential handling performed.

## 2026-12-03 — Android Kill Switch / LAN health hardening

- System dashboard now exposes a bilingual persistent Paper Kill Switch control. Emergency trip latches HALTED and blocks new paper entries; reset requires exact `RESET EMERGENCY STOP` confirmation and returns only to PAPER. Existing paper positions remain monitored. Live order routes remain disabled.
- Added authenticated, same-origin `POST /api/paper/kill-switch`; the endpoint validates local-host request origin, bounded JSON body and explicit action, and reports live execution/order routing as disabled. Added endpoint tests for trip, state readback, invalid/valid reset and cross-origin rejection.
- Fixed LAN health probes: the previous start/status/network diagnostic scripts called a Basic-Auth-protected endpoint without credentials. New `scripts/android/health_probe.py` reads local `.env` without logging secrets and validates `status=online` plus `live_trading_enabled=false`. `start.sh`, `status.sh`, and `network-diagnostics.sh` now use the helper.
- Full suite: **1,129 passed in 97.50s**. Python compile, shell syntax, focused HTTP tests, authenticated health check and live dashboard/Kill Switch smoke test passed.
- Dashboard restarted successfully at `http://192.168.1.103:8765`; Basic Auth active. Live smoke test returned to `PAPER_ONLY`, Kill Switch released, and no paper trade was created.
- Synchronization is not complete: Android `android-baseline` has no Git remote; local HEAD is absent from GitHub; Windows Desktop Commander device is offline. There are 113 preserved local changes (42 tracked modified, 71 untracked). No commit/push or Windows overwrite was attempted. `.env` and runtime state remain ignored.


## 2026-12-03 — Fleet paper-entry Kill Switch coverage

- Audit found a second paper-entry route: `PaperFleetCoordinator.process()` wrote directly through `BotLedger.open_positions_batch()` and did not consult the persistent Kill Switch.
- Added an injectable `PersistentKillSwitch` to the fleet coordinator and a fail-closed check before signal routing, risk preflight, or ledger mutation. A tripped or unreadable safety store blocks all new fleet allocations; existing position valuation/monitoring and close paths remain available.
- Added regression tests for an explicitly tripped switch and an unreadable SQLite store. Both assert zero new positions and no signal delivery.
- Call-site audit: `open_positions_batch()` is only called by `PaperFleetCoordinator`; the standard paper engine's only `PaperLedger.open_position()` call remains behind its own entry/reversal Kill Switch guard. Mobile dashboard and Streamlit construct the standard engine with the persistent default switch.
- Validation: focused safety/trading suite **75 passed**; full project suite **1,131 passed in 78.67s**; Python compilation and `git diff --check` passed.
- No server restart was required (the changed coordinator is not a mobile dashboard route module). No live order route, commit, push, or Windows sync was performed. `DRY_RUN=True` / `LIVE_TRADING_ENABLED=False` constraints remain unchanged.


### Fleet-entry preflight race-window refinement (2026-12-03)
- Added a second Kill Switch read immediately before `open_positions_batch()` after routing and portfolio-risk computation. This narrows the time-of-check/time-of-use window; it does not claim a cross-database atomic lock between the safety store and paper ledger.
- Added a deterministic regression test that trips the switch between the initial gate and final preflight; the fleet batch remains unopened.
- Focused safety suite: **76 passed**. Final full suite after this refinement: **1,132 passed in 85.77s**. Python compile and `git diff --check` passed.
- Authenticated dashboard health rechecked at `http://192.168.1.103:8765`: online, `PAPER_ONLY`, Kill Switch released, 0 open paper positions, `live_trading_enabled=false`, `read_only=true`. No restart was needed for this coordinator-only change.


## 2026-12-03 — Atomic paper-entry authorization

- Added a shared interprocess lock file adjacent to the persistent Kill Switch SQLite database. Paths are normalized to absolute paths; lock-file permissions are restricted to owner-only on POSIX. POSIX uses `flock`; Windows uses `msvcrt` byte-range locking.
- `PersistentKillSwitch.entry_guard()` holds the lock across the final state read and the caller's paper-ledger transaction. `trip()` and `reset()` use the same lock, so the state transition and entry transaction have a single serialized order for cooperating application paths. Lock acquisition errors fail closed.
- Applied the guard to the standard `PaperTradingEngine` open and reversal transactions and to `PaperFleetCoordinator` batch opens. Reversal is denied before closing the existing position if the atomic gate sees a latched stop. Position monitoring and close-only operations remain outside the entry lock and are still allowed.
- Added regression coverage for concurrent stop from a second Kill Switch instance, stop winning the final entry gate, lock-file failure, fleet atomic gate, and reversal preservation.
- Validation: full suite **1,136 passed in 90.59s**; focused safety/engine/fleet suite after the final test refinement **43 passed in 8.91s**; compile and `git diff --check` passed.
- Restarted Android mobile dashboard to load the updated execution module. Authenticated health and paper overview: online at `http://192.168.1.103:8765`, `PAPER_ONLY`, Kill Switch released, 0 open paper positions, `live_trading_enabled=false`, read-only.
- Scope: all in-repository entry paths now use the shared `PersistentKillSwitch` guard. Any future direct call to `SQLiteExecutionStateStore.emergency_stop/reset_kill_switch` or direct Ledger entry that bypasses the wrapper would bypass this coordination and is prohibited by design. This is a local-host coordination guarantee, not a distributed lock across multiple devices or network filesystems.
- No live orders, commit, push, or Windows sync performed. Existing unrelated local changes and backups were preserved.


## 2026-12-03 — Durable paper-signal idempotency and recovery audit

- Added optional `TradeSignal.signal_id` with bounded input validation. When upstream does not supply an ID, the paper engine derives a stable SHA-256 identity from normalized symbol, timeframe, UTC candle timestamp, and direction.
- Added backward-compatible `paper_positions.signal_id` SQLite migration and a partial unique index. The signal ID is written in the same SQLite transaction as the position open or reversal; the unique constraint remains authoritative under concurrent workers and after process restart.
- Added `PaperLedger.position_by_signal_id()` and an early durable duplicate check. Replayed signals are explicitly BLOCKED whether their original position is still OPEN or already CLOSED. Reversal uniqueness conflicts roll back the old close and new open together.
- Added tests for explicit-ID replay after close/restart, deterministic fallback IDs, duplicate replay while open, and two concurrent engine instances racing on the same signal; only one allocation may commit.
- Added `scripts/android/paper_ledger_audit.py`, a read-only integrity tool checking SQLite integrity, signal-ID unique index, duplicate IDs, duplicate open symbols, orphan events, and foreign-key violations. Added a unit test for the audit tool.
- Focused validation: **32 passed** across paper engine and audit tests. A full-suite run before the final early-duplicate guard was **1,140 passed**; final full-suite validation is being rerun after the guard change.
- Existing local DB is `runtime/paper_ledger.sqlite3`; the next controlled dashboard restart will apply the additive schema migration. No ledger rows are rewritten or assigned fabricated legacy IDs.
- Scope note: the durable ID is a per-symbol/timeframe/candle/direction fallback, not a global strategy identity. Upstream systems should supply their own stable `signal_id` where available. This guarantees at-most-once paper allocation, not guaranteed replay of the exact prior response after a crash.


### Final validation after durability hardening (2026-12-03)
- Paper ledger now explicitly configures SQLite `WAL`, `synchronous=FULL` (level 2), and `foreign_keys=ON` for its writer connection.
- Read-only audit against the Android runtime DB passed: `integrity_check=ok`, signal-ID unique index present, no duplicate IDs, no duplicate open symbols, no orphan events, no FK violations. Current ledger contains 0 positions (0 open, 0 closed); no historical rows were modified.
- Full project suite after all idempotency, audit, and durability changes: **1,140 passed in 77.96s**.
- Android dashboard restarted and authenticated API smoke check passed: online, `PAPER_ONLY`, Kill Switch released, 0 open positions, live trading disabled.
- `git diff --check` passed. Working tree still has 125 changed/untracked paths from the broader ongoing project work; no commit/push or destructive cleanup performed.


## 2026-12-03 — Ramzinex wallet / Treasury integration
- Root cause of empty Treasury: `/api/treasury` only read an optional local `treasury_snapshot.json`; saved Ramzinex credentials were not connected to the account snapshot path.
- Added `atlas/treasury/ramzinex_wallet.py`: authenticates through Ramzinex `getToken`, then reads only `summaryDesktop` and public currency metadata. Bearer token is short-lived/in-memory cached; no secrets or balances are logged.
- Treasury API now uses the encrypted Ramzinex credential vault and returns native per-asset total, available (`total - in_order`) and locked balances. No cross-asset summation or unsupported FX valuation.
- Added wallet asset table to Android dashboard and 30-second refresh while Treasury tab is visible. Unsupported Futures/account-equity/PnL fields remain `N/A`; status is PARTIAL, not falsely reconciled.
- Ramzinex read-only credential verification enabled; successful verification metadata is non-secret. No order, cancel, transfer, withdrawal or address-generation endpoint is used. DRY_RUN/PAPER-only and LIVE_TRADING_ENABLED=False remain unchanged.
- Live device probe: Ramzinex authenticated successfully; 1 non-zero native asset row (IRR) returned. Diagnostic output omitted all balance values.
- Added unit, schema, fail-closed and HTTP route tests for the adapter.

- Final validation: full test suite **1,145 passed**; dashboard inline JavaScript passed `node --check`; Python compile and `git diff --check` passed.
- Android mobile server restarted successfully at `http://192.168.1.103:8765`; authenticated `/api/treasury` returned `CONNECTED`, 1 non-zero IRR asset row, `PARTIAL` reconciliation, `read_only=true`, `live_trading_enabled=false`; health probe passed.


## 2026-12-04 — 168h historical candle backfill and dashboard coverage

- Inspected the Android runtime directly: Termux/Android connected; Atlas mobile server PID 8159 healthy at 192.168.1.103:8765; DRY_RUN=true, live_trading_enabled=false, order_execution_routes=false, read-only/paper mode.
- Found the continuous 1m replay collector only fetched the latest 200 candles per cycle. The 15m archive already had about 8,881 rows per core symbol, while the 1m archive had only about 1,111 rows, so a 168h historical backfill was materially needed.
- Added scripts/android/backfill_bitget_futures_history.py: bounded historical pagination using Bitget's public USDT-Futures history-candles endpoint (max 200/page), strict backward cursor progress, UTC window filtering, closed-candle grace, idempotent source-separated writes, storage guard, lock, gap/coverage reporting and no execution authorization.
- Added atlas/research/historical_backfill_status.py and read-only GET /api/historical-backfill-status. Added a bilingual dashboard table showing 168h closed-bar coverage, expected bars, missing intervals, latest data age, and separate history/freshness states. It loads once at dashboard startup and on explicit refresh, not on the 30-second treasury refresh loop.
- Added docs/research/HISTORICAL_BACKFILL_168H_2026-12-04.md and tests for pagination, no-progress rejection, closed-bar/window filtering, page limits, source isolation, gaps and freshness.
- Initial tests: historical backfill + Bitget adapter + OHLCV store: 51 passed. Broader data-quality/cost/point-in-time/worker/storage/Chief/mobile group: 133 passed.
- A live 168h 1m Bitget backfill was started for BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT and DOGEUSDT. At the latest mid-run checkpoint BTC and DOGE had reached roughly 10,080 rows each; ETH/SOL/XRP were still in progress. Final completion and per-symbol coverage must be verified before claiming success.
- Bitget public API docs confirm history-candles supports a maximum 200 records/page and a 90-day query range; this operation backfills trade-price OHLCV only. It does not reconstruct historical L2, Mark, Index, OI or liquidation history.
- No order execution, bot registration, capital allocation, Git commit or push. Existing local changes preserved.


## 2026-12-04 — Final validation checkpoint
- Full repository test suite: **1,331 passed in 187.95s**, exit code 0.
- Python compile passed for the new historical backfill and status modules plus mobile_server.py; dashboard inline JavaScript passed Node syntax check; git diff --check passed.
- Live 168h archive audit: 10/10 COMPLETE, 10/10 FRESH, zero missing internal intervals. The read-only dashboard API returned HTTP 200 and never sets execution_authorized or dispatch_enabled.
- Android mobile server restarted cleanly as PID 20586 at 192.168.1.103:8765; final health probe online, DRY_RUN=true, live_trading_enabled=false, order_execution_routes=false.
- Storage guard remained HEALTHY with about 3.62 GB free and research writes allowed.
- The costed-walk-forward HTTP diagnostic for BTC/SOL was still running at the last checkpoint; do not claim a refreshed OOS result until it returns. Existing costed OOS blockers (same-venue Mark, L2 continuity/depth, fees/slippage/funding verification) remain independent of the candle backfill.
- No commit, push, bot registration, capital allocation or live order. All prior uncommitted changes preserved.


## Final post-quarantine validation — 2026-12-04 09:18 UTC
- Full repository suite after conflict quarantine and collector changes: **1,334 passed in 181.02s**, exit code 0.
- Python compilation, inline dashboard JavaScript `node --check`, and `git diff --check` passed.
- Authenticated historical status API returns 10 reports: **9 COMPLETE, 1 PARTIAL, 10 FRESH, 1 quarantined timestamp, 0 missing symbol/timeframe reports**. XRPUSDT 1m is intentionally PARTIAL at 99.96% with one quarantined internal gap; it is FRESH and continues collecting. All other nine reports remain COMPLETE/FRESH.
- XRP 1m live collector now runs with 120s finalization grace. Latest cycle shows all five symbols status=ok, zero new conflicts, and latest closed timestamp 09:15 UTC. The original 09:00 XRP candle is preserved but excluded from research/replay; its old/new values are stored in candle_conflicts.
- Dashboard server PID 5680 is online at 192.168.1.103:8765; DRY_RUN=true, live_trading_enabled=false, order_execution_routes=false. No commit/push; 81 tracked files and 159 untracked files existed in the local working tree and were preserved.
- SOL costed replay remains BLOCKED by unverified fee/funding coverage, insufficient/invalid OOS windows, quote gaps, uncalibrated slippage and unresolved end-of-window position. The 168h OHLCV backfill did not grant strategy or execution eligibility.
