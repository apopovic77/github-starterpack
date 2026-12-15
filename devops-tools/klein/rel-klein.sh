#!/bin/bash
# Eine Aenderung einzeln ausrollen und bei rotem Befund selbst zurueckstellen (#6834, Alex 15.12.2026).
#
#   rel-klein.sh <sha40> <zweig> <suite-log> [checkout auf dev]
#
# Voraussetzung: sauberer Checkout auf dev, dev = main = live; .devops/klein.conf (siehe klein.conf.beispiel);
# das Suite-Log endet mit "Ende rc=0". Nur ohne Migration. Rechte, Anmeldung, Geld, Aussenwirkung und Daten brauchen
# vorher das Frei eines zweiten Pruefers, das prueft dieses Skript nicht.
# PROBE_ROT=1 wertet den ersten Befund absichtlich als rot: so belegt man den Rueckweg.
# Nach einem Zurueck traegt main den Widerruf: origin/main in den Zweig holen, den Widerruf widerrufen, Suite neu.
#
# Exit: 0 live, 1 Voraussetzung fehlt, 4 rot und zurueckgestellt, 5 zurueck gescheitert (sofort von Hand),
#       9 Suite nicht gruen, 75 gerade kein guter Moment (VORHER_CMD), spaeter wieder
set -u
NEU=${1:?sha}; ZWEIG=${2:?zweig}; LOG=${3:?suite-log}; cd "${4:-.}" || exit 1
z(){ date -u +%H:%M:%SZ; }
PROT=$(git rev-parse --git-path klein-release.log)   # nicht .git/…: in einem verknuepften Arbeitsordner ist .git eine Datei
nein(){ echo "$1"; exit "${2:-1}"; }
KONF=${KLEIN_CONF:-.devops/klein.conf}               # anderer Ort nur fuer den ersten Lauf, bevor die Datei auf main ist
[ -f "$KONF" ] || nein "$KONF fehlt"
# shellcheck disable=SC1090
. "$KONF"
: "${REPO:?}" "${SSH_ZIEL:?}" "${BASIS:?}" "${HEALTH:?}" "${EINHEIT:?}"
grep -q "^.*Ende rc=0" "$LOG" 2>/dev/null && ! grep -qE "^(FAILED|ERROR)" "$LOG" || nein "Suite nicht gruen" 9
git fetch -q origin; ALT=$(git rev-parse origin/main)
# dev darf main um Commits voraus sein, die zusammen nichts aendern (Rest eines abgebrochenen Laufs), nie um Inhalt
[ "$(git branch --show-current)" = dev ] && [ -z "$(git status --porcelain)" ] \
  && [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/dev)" ] && git merge-base --is-ancestor "$ALT" HEAD \
  && git diff --quiet "$ALT" HEAD && [ "$(git rev-parse "origin/$ZWEIG")" = "$NEU" ] \
  || nein "Ausgangsstand passt nicht (dev sauber und gleich main? Zweig gepusht?)"
for p in ${MIGRATION:-alembic migrations}; do
  [ -z "$(git diff --name-only "$ALT...$NEU" -- "$p")" ] || nein "enthaelt eine Migration ($p): kein kleiner Weg"
done
[ -z "${VORHER_CMD:-}" ] || bash -c "$VORHER_CMD" || nein "gerade kein guter Moment" 75

pruefen(){ # am Ziel: Health, laufender Commit, feste Antworten, keine Tracebacks
  ssh "$SSH_ZIEL" "H=$1 B='$BASIS' P='$HEALTH' E='$EINHEIT' A='${ANTWORTEN:-}' bash -s" <<'ZIEL'
code(){ curl -s -m 20 -o /dev/null -w '%{http_code}' "$B$1"; }
for _ in $(seq 1 10); do s=$(code "$P"); [ "$s" = 200 ] && break; sleep 2; done
k=$(curl -s -m 20 "$B$P" | grep -oE '"commit": ?"[0-9a-f]+"' | grep -oE '[0-9a-f]{7,40}'); gut=1
[ "$s" = 200 ] || gut=0
[ -n "$k" ] && [ "${H#"$k"}" != "$H" ] || gut=0
for a in $A; do i=$(code "${a%=*}"); [ "$i" = "${a##*=}" ] || { echo "  ${a%=*} gibt $i statt ${a##*=}"; gut=0; }; done
t=$(journalctl -u "$E" --since '-2 min' --no-pager 2>/dev/null | grep -c Traceback); [ "$t" = 0 ] || gut=0
echo "  health=$s commit=${k:0:7} tracebacks=$t um $(date -u +%H:%M:%SZ)"; [ $gut = 1 ]
ZIEL
}
ausrollen(){
  local h id=""; h=$(git rev-parse HEAD); echo "$1 ${h:0:7} Start $(z)"
  git push -q origin dev || return 1
  ./devops release > "$PROT" 2>&1 || { echo "  ./devops release scheitert"; tail -3 "$PROT"; return 1; }
  for _ in $(seq 1 24); do
    id=$(gh run list -R "$REPO" -b main -L 5 --json databaseId,headSha -q ".[]|select(.headSha==\"$h\")|.databaseId" | head -1)
    [ -n "$id" ] && break; sleep 3
  done
  [ -n "$id" ] && gh run watch "$id" -R "$REPO" --exit-status > /dev/null 2>&1 || { echo "  Lauf rot (${id:-keiner})"; return 1; }
  pruefen "$h"
}
git merge -q --no-edit "$NEU" || { git merge --abort; nein "Zusammenfuehren scheitert"; }
# heraus muss genau der Inhalt kommen, ueber den die Suite gelaufen ist
git diff --quiet "$NEU" HEAD || { git reset -q --keep origin/dev; nein "main hat Inhalt, den die Suite nicht kennt: Zweig auffrischen"; }
if ausrollen vor && [ "${PROBE_ROT:-0}" != 1 ]; then echo "fertig $(z), Rueckweg: $ALT"; exit 0; fi
echo "ROT, zurueck auf ${ALT:0:7}"
git restore --source="$ALT" --staged --worktree :/ && git commit -q -m "revert: ${NEU:0:7} zurueck, Befund nach dem Ausrollen rot" \
  && git diff --quiet "$ALT" HEAD && ausrollen zurueck && nein "zurueckgestellt $(z)" 4
nein "ZURUECK GESCHEITERT, sofort von Hand" 5
