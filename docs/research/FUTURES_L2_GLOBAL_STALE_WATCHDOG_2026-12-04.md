# Futures L2 global stale-feed watchdog — 2026-12-04

## Diagnosis

The five-symbol Bitget Futures L2 archive showed nearly simultaneous long gaps across BTCUSDT, ETHUSDT, SOLUSDT, XRPUSDT and DOGEUSDT. The largest common gap was approximately 689 seconds; other common gaps were approximately 375–392 seconds and 144 seconds. This pattern points to a shared collector/network/scheduler interruption rather than isolated symbol liquidity.

The WebSocket log contained 28 connection errors, zero book rejections, and more than 1,000 stale-frame skips. Observed connection failures included a socket abort and DNS resolution failure. The exact root cause of historical outages is not proven; Android scheduling, network/DNS interruption or shared WebSocket stalls remain plausible.

## Collector change

File: `scripts/android/collect_bitget_futures_l2_ws.py`

- Added `global_feed_is_stale`, which trips only when every subscribed symbol has stopped producing fresh exchange-timestamped frames.
- Added `--max-global-stale-seconds`, default 15 seconds (accepted range 10–300 seconds).
- The watchdog is checked both on WebSocket receive timeouts and when stale frames continue arriving.
- On a global stale condition, the shared socket is closed and all symbols require a fresh exchange snapshot before their books can become valid again.
- A single stale symbol does not force a shared reconnect; this avoids creating artificial gaps for the other four symbols.
- Future-dated and stale frames are rejected before persistence.
- Reconnect backoff is capped at 10 seconds to bound recovery delay after transient network/DNS failures.
- Existing sequence continuity, snapshot resynchronization, freshness, depth and authorization checks remain intact.

The collector was restarted with:
`--max-global-stale-seconds 15 --persist-interval-ms 2000`.

## Verification

- Unit tests for the WebSocket collector and legacy L2 collector: 10 passed after watchdog addition.
- Follow-up focused validation including mobile dashboard/server and JavaScript tests: 62 passed.
- The latest one-hour-history audit at 2026-12-03 22:51 UTC showed all five symbols passing sequence integrity, freshness and depth checks; historical temporal coverage still failed because old gaps remain in the archive.
- A rolling sample of the latest 300 snapshots per symbol after the new worker restart showed:
  - BTCUSDT max gap: 6.41 seconds
  - ETHUSDT max gap: 6.44 seconds
  - SOLUSDT max gap: 6.60 seconds
  - XRPUSDT max gap: 6.46 seconds
  - DOGEUSDT max gap: 6.42 seconds
  - No gaps above 30 seconds in that recent sample.

A later health check at 2026-12-03 22:54 UTC confirmed latest L2 age below one second for BTCUSDT, with the same freshness trend across the five symbols. No global stale-watchdog trigger had occurred since the restart at that checkpoint. This is an early short-horizon health signal, not proof of long-term continuity. Historical gaps are not erased or reclassified. The 168-hour costed OOS gate remains blocked until sufficient continuous forward capture is accumulated.

## Dashboard

The Futures Cost Evidence card now includes the age of the latest L2 observation per symbol, in addition to snapshot count, coverage hours, density, maximum gap and funding settlement coverage.

## Safety

The collector only stores market observations. It does not submit orders or authorize execution. Strategy promotion, bot registration, capital allocation, paper dispatch and live trading remain disabled by this work.
