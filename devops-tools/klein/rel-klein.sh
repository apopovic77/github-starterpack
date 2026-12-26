#!/bin/bash
# Eine Aenderung einzeln ausrollen und bei rotem Befund selbst zurueckstellen (#6834, Alex 15.12.2026).
#
#   rel-klein.sh <sha40> <zweig> <suite-log> [checkout auf dev]
#
# Voraussetzung: sauberer Checkout auf dev, dev = main = live; .devops/klein.conf (siehe klein.conf.beispiel);
# das Suite-Log endet mit der Abschlusszeile des ganzen Laufs, "Ende rc=0" oder "studio-ci: Ende rc=0 nach <n> s". Nur ohne Migration. Rechte, Anmeldung, Geld, Aussenwirkung und Daten brauchen
# vorher das Frei eines zweiten Pruefers, das prueft dieses Skript nicht.
# PROBE_ROT=1 wertet den ersten Befund absichtlich als rot: so belegt man den Rueckweg.
# Nach einem Zurueck traegt main den Widerruf: origin/main in den Zweig holen, den Widerruf widerrufen, Suite neu.
#
# Exit: 0 live, 1 Voraussetzung fehlt, 4 rot und zurueckgestellt, 5 zurueck gescheitert (sofort von Hand),
#       9 Suite nicht gruen, 75 gerade kein guter Moment (VORHER_CMD), spaeter wieder
set -uo pipefail
NEU=${1:?sha}; ZWEIG=${2:?zweig}; LOG=${3:?suite-log}; cd "${4:-.}" || exit 1
z(){ date -u +%H:%M:%SZ; }
# Ein Protokoll je Lauf und Schritt: das Zurueckstellen ueberschreibt sonst den Grund, aus dem es noetig wurde.
# --git-path statt .git/…: in einem verknuepften Arbeitsordner ist .git eine Datei
PROT=$(git rev-parse --git-path "klein-release-$(date -u +%Y%m%dT%H%M%SZ)-$$")
nein(){ echo "$1"; exit "${2:-1}"; }
KONF=${KLEIN_CONF:-.devops/klein.conf}               # anderer Ort nur fuer den ersten Lauf, bevor die Datei auf main ist
[ -f "$KONF" ] || nein "$KONF fehlt"
# shellcheck disable=SC1090
. "$KONF"
: "${REPO:?}" "${SSH_ZIEL:?}" "${BASIS:?}" "${HEALTH:?}" "${EINHEIT:?}"
suite_gruen(){ # genau eine Abschlusszeile, sie meldet 0, danach nur noch Begleitzeilen; kein roter Teil davor
  local enden nach
  [ -r "$LOG" ] || return 1
  enden=$(grep -cE '(^|[^[:alnum:]])Ende rc=' "$LOG"); [ "$enden" = 1 ] || return 1
  grep -qE '^(studio-ci: )?Ende rc=0( nach [0-9.]+ s)?$' "$LOG" || return 1
  ! grep -qE '^(FAILED|ERROR)|Teil [0-9]+/[0-9]+ rc=[1-9]|(^|[^0-9])[1-9][0-9]* (failed|error)' "$LOG" || return 1
  nach=$(awk 'f; /Ende rc=/ {f=1}' "$LOG" | grep -vE '^[[:space:]]*$|^studio-test: rc=0( |$)|^[0-9]+ s, [0-9:]{8}Z$')
  [ -z "$nach" ]
}
suite_gruen || nein "Suite nicht gruen, oder das Log ist nicht der eindeutige Abschluss eines ganzen Laufs" 9
git fetch -q origin || nein "git fetch scheitert: Stand des Servers unbekannt"
# Jede Abfrage einzeln: Eine gescheiterte gibt nichts aus, und nichts sieht hier aus wie "sauber" oder "gleich"
ALT=$(git rev-parse --verify -q origin/main) && KOPF=$(git rev-parse --verify -q HEAD) \
  && DEV=$(git rev-parse --verify -q origin/dev) && FERN=$(git rev-parse --verify -q "origin/$ZWEIG") \
  && HIER=$(git branch --show-current) && SCHMUTZ=$(git status --porcelain) \
  || nein "Stand des Ordners nicht lesbar (git), oder origin/main, origin/dev bzw. origin/$ZWEIG fehlt"
# dev darf main um Commits voraus sein, die zusammen nichts aendern (Rest eines abgebrochenen Laufs), nie um Inhalt
[ "$HIER" = dev ] && [ -z "$SCHMUTZ" ] && [ "$KOPF" = "$DEV" ] && git merge-base --is-ancestor "$ALT" HEAD \
  && git diff --quiet "$ALT" HEAD && [ "$FERN" = "$NEU" ] \
  || nein "Ausgangsstand passt nicht (dev sauber und gleich main? Zweig gepusht?)"
for p in ${MIGRATION:-alembic migrations}; do
  geaendert=$(git diff --name-only "$ALT...$NEU" -- "$p") || nein "Vergleich mit main scheitert: Migration nicht ausgeschlossen"
  [ -z "$geaendert" ] || nein "enthaelt eine Migration ($p): kein kleiner Weg"
done
[ -z "${VORHER_CMD:-}" ] || bash -c "$VORHER_CMD" || nein "gerade kein guter Moment" 75

pruefen(){ # <sha> <beginn, Uhr des Ziels> — am Ziel: Health und Commit aus derselben Antwort, feste Antworten, Journal
  ssh "$SSH_ZIEL" "H=$1 SEIT=$2 B='$BASIS' P='$HEALTH' E='$EINHEIT' A='${ANTWORTEN:-}' bash -s" <<'ZIEL'
set -o pipefail
hole(){ curl -q -s -m 20 -w '\n%{http_code}' "$B$1"; }          # Antwort, letzte Zeile der Status; rc von curl
gut=1; s=keine; k=""
for _ in $(seq 1 10); do
  if r=$(hole "$P"); then
    s=${r##*$'\n'}; k=$(grep -oE '"commit": ?"[0-9a-f]+"' <<< "${r%$'\n'*}" | grep -oE '[0-9a-f]{7,40}' | head -1)
    [ "$s" = 200 ] && break
  else s="curl $?"; fi
  sleep 2
done
[ "$s" = 200 ] || gut=0
[ -n "$k" ] && [ "${H#"$k"}" != "$H" ] || gut=0
for a in $A; do
  if r=$(hole "${a%=*}"); then i=${r##*$'\n'}; else i="curl $?"; fi
  [ "$i" = "${a##*=}" ] || { echo "  ${a%=*} gibt $i statt ${a##*=}"; gut=0; }
done
# Journal seit dem Beginn dieses Schritts. Der Dienst ist neu gestartet, leer heisst also: nicht lesbar
if j=$(journalctl -u "$E" --since "@$SEIT" --no-pager -o cat 2>/dev/null) && [ -n "$j" ]; then
  t=$(grep -c Traceback <<< "$j"); [ "$t" = 0 ] || gut=0
else t="Journal nicht lesbar"; gut=0; fi
echo "  health=$s commit=${k:0:7} tracebacks=$t um $(date -u +%H:%M:%SZ)"; [ $gut = 1 ]
ZIEL
}
ausrollen(){
  local h id="" seit; h=$(git rev-parse HEAD) || return 1; echo "$1 ${h:0:7} Start $(z)"
  seit=$(ssh "$SSH_ZIEL" 'date +%s') && [[ "$seit" =~ ^[0-9]{10}$ ]] || { echo "  Uhr des Ziels nicht lesbar"; return 1; }
  git push -q origin dev || return 1
  ./devops release > "$PROT-$1.log" 2>&1 \
    || { echo "  ./devops release scheitert, ganzes Protokoll: $(realpath "$PROT-$1.log")"; tail -3 "$PROT-$1.log"; return 1; }
  for _ in $(seq 1 24); do   # nur der Ausroll-Workflow: zu demselben Commit laufen oft noch andere
    id=$(gh run list -R "$REPO" -b main -w "${WORKFLOW:-deploy.yml}" -L 5 --json databaseId,headSha -q ".[]|select(.headSha==\"$h\")|.databaseId" | head -1) || id=""
    [ -n "$id" ] && break; sleep "${KLEIN_TAKT_S:-3}"
  done
  [ -n "$id" ] && gh run watch "$id" -R "$REPO" --exit-status > /dev/null 2>&1 || { echo "  Lauf rot (${id:-keiner})"; return 1; }
  pruefen "$h" "$seit"
}
find "$(dirname "$PROT")" -maxdepth 1 -name 'klein-release-*.log' -mtime +30 -delete   # aeltere braucht niemand mehr
git merge -q --no-edit "$NEU" || { git merge --abort; nein "Zusammenfuehren scheitert"; }
# heraus muss genau der Inhalt kommen, ueber den die Suite gelaufen ist
git diff --quiet "$NEU" HEAD || { git reset -q --keep origin/dev; nein "main hat Inhalt, den die Suite nicht kennt: Zweig auffrischen"; }
if ausrollen vor && [ "${PROBE_ROT:-0}" != 1 ]; then echo "fertig $(z), Rueckweg: $ALT"; exit 0; fi
echo "ROT, zurueck auf ${ALT:0:7}"
git restore --source="$ALT" --staged --worktree :/ && git commit -q -m "revert: ${NEU:0:7} zurueck, Befund nach dem Ausrollen rot" \
  && git diff --quiet "$ALT" HEAD && ausrollen zurueck && nein "zurueckgestellt $(z)" 4
nein "ZURUECK GESCHEITERT, sofort von Hand" 5
