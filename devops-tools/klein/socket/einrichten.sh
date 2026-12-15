#!/bin/bash
# #6834: Neustart der auth-api ohne Ausfall am Hub. Als root: einrichten.sh | einrichten.sh --zurueck
# Der Wechsel selbst kostet einmal einen gewoehnlichen Neustart. Kommt der Dienst danach nicht gesund hoch,
# stellt das Skript selbst den alten Aufbau her.
set -eu
Q=$(cd "$(dirname "$0")" && pwd); U=/etc/systemd/system; D=$U/auth-api.service.d/zzz-socket-6834.conf
[ "$(id -u)" = 0 ] || { echo "nur als root"; exit 2; }
gesund(){ for _ in $(seq 1 20); do [ "$(curl -s -m 20 -o /dev/null -w '%{http_code}' http://127.0.0.1:8050/api/v1/health)" = 200 ] && return 0; sleep 1; done; return 1; }
zurueck(){ rm -f "$D"; systemctl stop auth-api.socket auth-api 2>/dev/null || true; systemctl disable -q auth-api.socket 2>/dev/null || true
  rm -f $U/auth-api.socket; systemctl daemon-reload; systemctl start auth-api; gesund && echo "alter Aufbau, gesund $(date -u +%H:%M:%SZ)"; }
if [ "${1:-}" = --zurueck ]; then zurueck; exit; fi
install -m 0644 "$Q/auth-api.socket" $U/auth-api.socket
install -m 0644 "$Q/zzz-socket-6834.conf" "$D"
systemctl daemon-reload; systemctl enable -q auth-api.socket
systemctl stop auth-api; systemctl start auth-api.socket; systemctl start auth-api
if gesund; then echo "Port liegt bei systemd, gesund $(date -u +%H:%M:%SZ)"; else echo "nicht gesund, stelle zurueck"; zurueck; exit 1; fi
