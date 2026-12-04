# Atlas Android LAN + VPN Architecture

## Goal
Expose the Android dashboard to trusted devices on the same home/router Wi-Fi while keeping market-data egress compatible with Android VPN routing. Never expose the dashboard to the public internet.

## Current intended deployment
- Dashboard: `mobile_server.py`, TCP port `8765`.
- Bind: detected private IPv4 of Android Wi-Fi interface (`wlan0` / `swlan0`), not `0.0.0.0`.
- Current observed Android Wi-Fi address during deployment: `192.168.1.104/24`. This may change when DHCP lease changes.
- LAN access: HTTP Basic Authentication required for dashboard page and every data/settings API. Only the minimal `/api/health` endpoint is unauthenticated.
- Credentials: `ATLAS_LAN_USERNAME` and `ATLAS_LAN_PASSWORD` in local `.env`; password must be at least 20 characters. The generated password is stored with file mode 0600 and must not be committed or printed to logs.
- The server refuses to start on a non-loopback interface unless both LAN credentials are configured.
- The process remains read-only/paper-only: DRY_RUN=true, LIVE_TRADING_ENABLED=false, no order execution routes.

## Router / client access
1. Connect the phone/tablet/computer to the same trusted Wi-Fi SSID as the Android device.
2. Open `http://<ANDROID_WIFI_IPV4>:8765`; for the current lease, `http://192.168.1.104:8765`.
3. Enter the Atlas LAN username/password when the browser prompts. The username is `atlas`; use the locally generated password stored in the Android project's private `.env`.
4. If the IP changes, re-check Android Wi-Fi details and update the browser bookmark. A DHCP reservation on the router is recommended.
5. Router AP/client isolation must be disabled for the trusted private SSID. Do not create a WAN port-forward, UPnP mapping, or DMZ rule for port 8765.

## Security model and limitations
- The server binds to one detected private Wi-Fi IPv4 address, not all interfaces.
- Dashboard and data endpoints require Basic Auth on LAN. `/api/health` exposes only minimal operational/safety status.
- HTTP Basic Auth does not encrypt traffic. Use only a trusted WPA2/WPA3 home network; do not use public Wi-Fi. For untrusted networks, use an authenticated HTTPS reverse proxy or private VPN overlay instead.
- Never share the password in screenshots, public channels, or source control. Rotate it by changing `ATLAS_LAN_PASSWORD` in `.env` and restarting the server.
- Do not expose port 8765 to WAN. Router firewall should allow this port only from trusted LAN clients where supported.
- Android -> Gemini/exchange market-data requests may continue through VPN. LAN access can fail if the VPN blocks local subnet traffic; enable LAN/private-network bypass in the VPN client if available.
- Health endpoint is unauthenticated only to support process monitoring; it contains no account balances, API keys, or trading data.

## Diagnostics
- Android Wi-Fi IPv4: `ip -4 addr show dev wlan0` (or inspect Termux:API Wi-Fi connection info).
- Listener: `ss -ltn | grep 8765`.
- Local health: `curl http://127.0.0.1:8765/api/health`.
- LAN test from another client: open the dashboard URL and verify the browser prompts for credentials.
- If local health works but LAN does not, verify same subnet, router AP/client isolation, VPN LAN bypass, and Android network permission.
- Never solve reachability by binding to `0.0.0.0` or opening WAN access.

## VPN routing
1. Android -> Gemini/API endpoints: VPN tunnel.
2. LAN/private destinations: bypass VPN where the VPN app supports LAN bypass or split tunneling.
3. No public port forwarding, UPnP, or unrestricted interface binding.
