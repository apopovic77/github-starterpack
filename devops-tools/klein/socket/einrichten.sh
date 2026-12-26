#!/bin/bash
# #6834: Neustart der auth-api ohne Ausfall am Hub. Als root: einrichten.sh | einrichten.sh --zurueck
# Der Wechsel selbst kostet einmal einen gewoehnlichen Neustart. Scheitert ab dem ersten Eingriff irgendein Schritt, wird
# der Dienst nicht gesund oder bricht das Skript ab, stellt es selbst den vorigen Aufbau her und prueft ihn.
# Dateien, die nicht genau so aussehen wie die neben diesem Skript, fasst es nie an, auch nicht mit --zurueck.
# Exit: 0 gelungen, 1 zurueckgestellt und gesund, 2 nichts geaendert, 5 zurueckstellen gescheitert (sofort von Hand)
set -u
Q=$(cd "$(dirname "$0")" && pwd); U=${SYSTEMD_ORDNER:-/etc/systemd/system}; N=auth-api     # Ordner nur in Tests anders
S=$U/$N.socket; D=$U/$N.service.d/zzz-socket-6834.conf
[ "$(id -u)" = 0 ] || { echo "nur als root"; exit 2; }
gesund(){ # 200 zaehlt nur, wenn curl die Antwort auch ganz bekam
  local c
  for _ in $(seq 1 "${GESUND_VERSUCHE:-20}"); do
    c=$(curl -q -s -m 20 -o /dev/null -w '%{http_code}' http://127.0.0.1:8050/api/v1/health) && [ "$c" = 200 ] && return 0; sleep 1
  done; return 1
}
fremd(){ # <liegt dort> <sollte so aussehen>
  [ -L "$1" ] || { [ -e "$1" ] && ! cmp -s "$2" "$1"; }
}
ohne_socket(){ # rc 0 nur, wenn der alte Aufbau wirklich dasteht und gesund ist; ein Fehler haelt die naechsten Schritte nicht auf
  local ok=1
  rm -f "$D" || ok=0
  if [ -f "$S" ]; then systemctl disable -q "$N.socket" || ok=0; systemctl stop "$N.socket" || ok=0; fi
  systemctl stop "$N" || ok=0
  rm -f "$S" || ok=0
  systemctl daemon-reload || ok=0
  systemctl start "$N" || ok=0
  gesund || ok=0
  [ ! -e "$D" ] && [ ! -e "$S" ] && [ "$(systemctl is-active "$N.socket" 2>/dev/null)" != active ] || ok=0
  [ $ok = 1 ]
}
if fremd "$S" "$Q/auth-api.socket" || fremd "$D" "$Q/zzz-socket-6834.conf"; then
  echo "$S oder $D weicht von der Vorlage ab: nichts geaendert, von Hand ansehen"; exit 2
fi
if [ "${1:-}" = --zurueck ]; then
  ohne_socket && { echo "alter Aufbau, gesund $(date -u +%H:%M:%SZ)"; exit 0; }
  echo "ZURUECKSTELLEN GESCHEITERT, sofort von Hand"; exit 5
fi
if [ -e "$S" ] || [ -e "$D" ]; then
  [ -e "$S" ] && [ -e "$D" ] && [ "$(systemctl is-active "$N.socket" 2>/dev/null)" = active ] \
    && gesund && { echo "schon eingerichtet, gesund"; exit 0; }
  echo "nur halb eingerichtet oder nicht gesund: nichts geaendert, erst --zurueck"; exit 2
fi
gesund || { echo "$N ist schon vorher nicht gesund: nichts geaendert"; exit 2; }
FERTIG=0; GRUND=abgebrochen
ende(){
  [ $FERTIG = 1 ] && return; FERTIG=1
  echo "$GRUND, stelle zurueck"
  ohne_socket && { echo "alter Aufbau, gesund $(date -u +%H:%M:%SZ)"; exit 1; }
  echo "ZURUECKSTELLEN GESCHEITERT, sofort von Hand"; exit 5
}
trap ende EXIT
trap 'exit 1' HUP INT TERM
schritt(){ "$@" || { GRUND="gescheitert: $*"; exit 1; }; }
schritt mkdir -p "$(dirname "$D")"
schritt install -m 0644 "$Q/auth-api.socket" "$S"
schritt install -m 0644 "$Q/zzz-socket-6834.conf" "$D"
schritt systemctl daemon-reload
schritt systemctl enable -q "$N.socket"
schritt systemctl stop "$N"
schritt systemctl start "$N.socket"
schritt systemctl start "$N"
gesund || { GRUND="nicht gesund"; exit 1; }
FERTIG=1; echo "Port liegt bei systemd, gesund $(date -u +%H:%M:%SZ)"
