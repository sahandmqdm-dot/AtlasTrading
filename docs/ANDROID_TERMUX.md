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
- No authentication is configured. LAN access is only appropriate on a trusted private network; never port-forward or expose it to the Internet.
- Read-only/paper mode; `DRY_RUN=True`, `LIVE_TRADING_ENABLED=False`, and no order-execution routes.

## Diagnostics

```bash
curl -s http://127.0.0.1:8765/api/health
 tail -n 80 runtime/logs/mobile_server.log
```

If the server binds to a private Wi-Fi address instead of loopback, use that address for the health request and dashboard.
