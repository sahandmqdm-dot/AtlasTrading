#!/usr/bin/env bash
# Safe Atlas Android LAN diagnostics. Does not change routes, VPN, firewall, or trading flags.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

echo "=== ATLAS LAN DIAGNOSTICS ==="
echo "Timestamp: $(date -Iseconds 2>/dev/null || date)"
echo "Server process:"
pgrep -af 'mobile_server.py' || echo "mobile_server.py process not found"

echo
echo "Wi-Fi details (Termux:API, secrets excluded):"
WIFI="$(termux-wifi-connectioninfo 2>/dev/null || true)"
if [[ -n "$WIFI" ]]; then
  python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print("IP:",d.get("ip","unknown")); print("SSID:",d.get("ssid","unknown")); print("RSSI:",d.get("rssi","unknown")); print("Link speed Mbps:",d.get("link_speed_mbps","unknown"))' <<< "$WIFI" 2>/dev/null || echo "Could not parse Wi-Fi info"
else
  echo "Termux:API unavailable; install/authorize Termux:API if needed."
fi

HOST="$(python3 -c 'import mobile_server; print(mobile_server.HOST)' 2>/dev/null || echo 127.0.0.1)"
echo
echo "Resolved Atlas bind host: $HOST"
echo "Dashboard port: 8765"

probe() {
  local address="$1"
  echo -n "Health $address: "
  python3 "$ROOT/scripts/android/health_probe.py" "$address" --quiet --timeout 4 || echo "UNREACHABLE"
  echo
}
probe "$HOST"
if [[ "$HOST" != "127.0.0.1" ]]; then probe 127.0.0.1; fi

echo
echo "=== iPhone test checklist ==="
echo "1) Connect iPhone and Android to same Wi-Fi."
echo "2) VPN OFF on iPhone; open http://$HOST:8765"
echo "3) If successful, enable iPhone VPN and repeat."
echo "4) If VPN-on fails only, use VPN LAN/private-network bypass if supported."
echo "5) Do not port-forward 8765 to the internet."
echo
echo "This script is read-only: no VPN, firewall, server, or trading settings changed."
