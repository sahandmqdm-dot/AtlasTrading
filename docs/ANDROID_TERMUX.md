# Atlas Trading AI — Android / Termux runtime

The Android build is a lightweight, read-only futures dashboard. It is not the full Streamlit desktop UI and does not expose order placement.

## Runtime control

From the project root in Termux:

```bash
bash scripts/android/start.sh
bash scripts/android/status.sh
bash scripts/android/stop.sh
```

The scripts use `runtime/mobile_server.pid` and `runtime/logs/mobile_server.log`. The start script checks for an existing healthy instance and refuses to create a duplicate; it does not replace an unhealthy process automatically. The stop script validates the PID command before sending SIGTERM and does not force-kill after timeout.

## Access and safety

- Server port: `8765`
- Bind resolution: validated private IPv4 when Termux Wi-Fi information is available; otherwise loopback `127.0.0.1`.
- When bound to a private LAN address, HTTP Basic Authentication is mandatory. Set `ATLAS_LAN_USERNAME` (at least 3 characters) and `ATLAS_LAN_PASSWORD` (at least 20 characters) in the device-local `.env`; keep that file private (mode 0600). Loopback-only mode does not require LAN credentials.
- Never port-forward the dashboard or expose it to the public Internet. Use only a trusted private LAN/hotspot.
- Read-only/paper mode; `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`, and no exchange order-execution routes.
- Bybit Linear is preferred for the integrated Futures agent path because its public Mark/Index, derivatives and risk-tier snapshot is validated. Bitget remains an OHLCV fallback; OKX is used only when reachable. An OHLCV-only fallback cannot pass the Futures risk gate and cannot open a paper position.
- Fifteen specialists, family-aware consensus, independent adjudication, Mark Price/risk-tier gate and paper-only ledger are connected. Paper entry requires every gate plus a READY strategy; otherwise the result is HOLD/WAIT.
- Existing paper positions are monitored from fresh public Bybit Mark Price every 15 seconds. The monitor only closes paper-ledger positions at stop/target; it never submits exchange orders. `/api/paper-overview` exposes positions, history, attribution, realized PnL and Kill Switch state.
- Paper PnL deducts configured trading fees and slippage. Funding accrual, partial fills, market impact and exchange-specific account liquidation are not fully modeled; paper results are not live performance.

## Diagnostics

```bash
curl -s http://127.0.0.1:8765/api/health
 tail -n 80 runtime/logs/mobile_server.log
```

If the server binds to a private Wi-Fi address instead of loopback, use that address for the health request and dashboard.

## Exchange risk tiers and FX diagnostics

- `GET /api/risk-tiers?symbol=BTCUSDT` returns the public Bybit Linear risk-limit table for the requested USDT perpetual. The response includes tier notional bounds, MMR/IMR decimal rates, maximum leverage, maintenance-margin deduction, source, and read-only status.
- The Risk Lab selects the tier using current mark-based position notional. It blocks the estimate when no published tier covers the position or when requested leverage exceeds the selected tier maximum. If Bybit tier data is unavailable, the manual MMR field is explicitly marked illustrative; it is not presented as an exchange tier.
- Isolated linear liquidation estimates include the tier MMR and maintenance-margin deduction. They do not reproduce account liquidation exactly: closing fees, funding, extra margin, cross/portfolio margin and wallet equity are not modeled.
- `GET /api/fx-rate` returns direct USDT/Toman quotes normalized to Toman. The consensus uses a robust MAD outlier filter; rejected sources are exposed in `outliers` and `errors`. Check `stale`, `source_count`, `raw_source_count`, `source_time_known_count` and `divergence_pct` before relying on the display.
- Both endpoints require LAN Basic Authentication when bound to a private address. Keep the service on a trusted private LAN/hotspot; do not expose or port-forward port 8765.

## Integrity-checked Android backups

Create a timestamped project archive in Termux home (default output: `~/AtlasBackups`):

```bash
python scripts/android/backup.py create
python scripts/android/backup.py verify ~/AtlasBackups/AtlasTradingAI-android-YYYYMMDDTHHMMSSZ.zip
```

The backup includes source, documentation, tests, runtime state and consistent SQLite snapshots created through SQLite's online backup API. It writes a SHA-256 manifest inside the ZIP and a sidecar checksum, then verifies ZIP CRCs, paths, file sizes and hashes before publishing the archive atomically. `.env` secrets, virtual environments, caches, logs, PID files and SQLite WAL/SHM sidecars are excluded. Keep the archive and `.sha256` sidecar together. Copy backups off-device; a second copy on the same phone is not disaster recovery. Restore into a new directory and verify before replacing any working project.

- Android interface compatibility: bind-host detection supports both `swlan0` and `wlan0` (the latter is used by some Wi-Fi configurations). It validates a private IPv4 address and falls back to loopback when no safe interface address is available. The status script resolves the current host and probes that host plus loopback.
