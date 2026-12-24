#!/bin/bash
# Dienstkonto agentos-portal auf studio (#8465): Browser-Pruefungen des Portals, deren Ergebnis fuer ein Portal-Release zaehlt.
#
# Eigenes Konto statt agentos-release: studio-ci trennt Laeufe desselben Benutzers nicht. Ein Portal-Zweig koennte sonst
# Arbeitsordner und Python-Umgebung der Takt-Suite aendern (45447). Nicht agentos-ci: dort testen alle Agenten.
#
#   sudo bash portal-konto.sh einrichten < schluessel.pub    # wiederholbar, gleicht Fehlendes an
#   sudo bash portal-konto.sh pruefen                        # aendert nichts, rc 1 bei Abweichung
#   sudo bash portal-konto.sh entfernen                      # Rueckweg; das Home bleibt liegen und wird aufgelistet
#
# Neben diesem Skript liegt launchd/com.arkturian.studio-ci-aufraeumen-portal.plist.
set -euo pipefail
K=agentos-portal; ID=5102; H=/Users/$K; CI=/Users/agentos-ci; GATE=$CI/bin/studio-ci
HIER="$(cd "$(dirname "$0")" && pwd)"; JOB=com.arkturian.studio-ci-aufraeumen-portal; PLIST=/Library/LaunchDaemons/$JOB.plist
# Ein normaler Platz. Der zweite kommt erst nach einer Messung unter Last (45448).
ZWANG="from=\"127.0.0.1,::1\",restrict,command=\"STUDIO_CI_ROLLE=portal STUDIO_CI_SLOTS=1 STUDIO_CI_SPEICHER_GB=8 STUDIO_CI_KURZ=1 STUDIO_CI_WS_GB=10 $GATE gate\""
ALLES=list,add_file,search,add_subdirectory,delete_child,readattr,readextattr,readsecurity
# Auf agentos-ci braucht das Konto den Weg zu studio-ci, darum ohne search und readattr.
DURCHGANG=list,add_file,add_subdirectory,delete_child,readextattr,readsecurity
[ "$(id -u)" = 0 ] || { echo "Bitte als root starten."; exit 2; }
[ "$(uname -s)" = Darwin ] || { echo "Nur fuer studio (macOS)."; exit 2; }

# Zeilen: ORDNER KONTO RECHTE. Die ersten fuenf sperren das neue Konto aus, die letzten zwei die beiden anderen aus seinem Home.
sperren() {
  printf '%s\n' "/Users/alex $K $ALLES" "/Users/arkturian $K $ALLES" "/Volumes/Daten $K $ALLES" \
    "/Users/agentos-release $K $ALLES" "$CI $K $DURCHGANG" "$H agentos-ci $ALLES" "$H agentos-release $ALLES"
}
hat_sperre() { ls -lde "$1" 2>/dev/null | grep -qE "^ *[0-9]+: user:$2 deny $3\$"; }
gibt() { dscl . -read "$1" "$2" >/dev/null 2>&1; }           # nur fuer den Eintrag selbst: Fehlt bloss das Feld, endet dscl auch mit 0
hat_passwort() { dscl . -read "/Users/$1" AuthenticationAuthority ShadowHashData 2>/dev/null | grep -qE "^(dsAttrTypeNative:)?(AuthenticationAuthority|ShadowHashData):"; }

einrichten() {
  local pub; read -r pub; printf '%s\n' "$pub" | ssh-keygen -lf /dev/stdin >/dev/null || { echo "kein oeffentlicher Schluessel auf stdin"; exit 2; }
  [[ "$pub" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ [A-Za-z0-9@._#\ -]+$ ]] || { echo "Schluessel: ssh-ed25519 mit Kommentar erwartet"; exit 2; }
  if ! gibt "/Users/$K" UniqueID; then
    [ -z "$(dscl . -list /Users UniqueID | awk -v i=$ID '$2==i')$(dscl . -list /Groups PrimaryGroupID | awk -v i=$ID '$2==i')" ] || { echo "Nummer $ID ist vergeben"; exit 1; }
    [ ! -e "$H" ] || { echo "$H gibt es schon, erst ansehen"; exit 1; }
    dscl . -create "/Groups/$K"; dscl . -create "/Groups/$K" PrimaryGroupID $ID; dscl . -create "/Groups/$K" Password '*'
    dscl . -create "/Users/$K"; dscl . -create "/Users/$K" UniqueID $ID; dscl . -create "/Users/$K" PrimaryGroupID $ID
    dscl . -create "/Users/$K" UserShell /bin/zsh; dscl . -create "/Users/$K" NFSHomeDirectory "$H"
    dscl . -create "/Users/$K" RealName "AgentOS Portal-Pruefungen (#8465)"; dscl . -create "/Users/$K" IsHidden 1
    dscl . -create "/Users/$K" Password '*'
    echo "Konto angelegt"
  fi
  install -d -o root -g wheel -m 0755 "$H" "$H/.ssh"
  # Sperren vor dem Zugang: Solange authorized_keys fehlt, kommt niemand als dieses Konto herein.
  while read -r ordner konto rechte; do
    hat_sperre "$ordner" "$konto" "$rechte" || { chmod +a "user:$konto deny $rechte" "$ordner"; echo "gesperrt: $konto an $ordner"; }
  done < <(sperren)
  for d in .cache .config .npm ci Library; do install -d -o $K -g $K -m 0700 "$H/$d"; done
  install -o root -g $K -m 0440 "$CI/.npmrc" "$H/.npmrc"
  plutil -lint -s "$HIER/launchd/$JOB.plist"; install -o root -g wheel -m 0644 "$HIER/launchd/$JOB.plist" "$PLIST"
  launchctl print "system/$JOB" >/dev/null 2>&1 || launchctl bootstrap system "$PLIST"
  dseditgroup -o edit -a $K -t user com.apple.access_ssh
  printf '%s %s\n' "$ZWANG" "$pub" > "$H/.ssh/authorized_keys.neu"; chown root:wheel "$H/.ssh/authorized_keys.neu"
  chmod 0644 "$H/.ssh/authorized_keys.neu"; mv -f "$H/.ssh/authorized_keys.neu" "$H/.ssh/authorized_keys"
  pruefen
}

pruefen() {
  local rc=0; soll() { if eval "$2"; then echo "ok    $1"; else echo "FEHLT $1"; rc=1; fi; }
  als() { sudo -n -H -u $K "$@" >/dev/null 2>&1; }
  soll "Konto $ID, eigene Gruppe, ohne Passwort" '[ "$(id -u $K 2>/dev/null)/$(id -g $K 2>/dev/null)" = $ID/$ID ] && ! hat_passwort $K'
  soll "nicht admin, nicht staff" 'gibt /Users/$K UniqueID && ! id -Gn $K | tr " " "\n" | grep -qxE "admin|staff|wheel"'
  soll "Home, .ssh und authorized_keys gehoeren root" '[ "$(stat -f %Su:%Lp "$H" "$H/.ssh" "$H/.ssh/authorized_keys" 2>/dev/null | tr "\n" " ")" = "root:755 root:755 root:644 " ]'
  soll "genau eine Zeile mit Zwangsbefehl" '[ "$(wc -l < "$H/.ssh/authorized_keys")" -eq 1 ] && grep -qF "$ZWANG ssh-ed25519 " "$H/.ssh/authorized_keys"'
  soll ".npmrc root:$K 440, gleich agentos-ci" '[ "$(stat -f %Su:%Sg:%Lp "$H/.npmrc")" = root:$K:440 ] && cmp -s "$CI/.npmrc" "$H/.npmrc"'
  while read -r ordner konto rechte; do soll "Sperre $konto an $ordner" 'hat_sperre "$ordner" "$konto" "$rechte"'; done < <(sperren)
  # Und wirklich probiert, als das Konto selbst.
  for o in /Users/alex /Users/arkturian /Volumes/Daten /Users/agentos-release $CI $CI/.npmrc $CI/ci; do
    soll "kommt nicht an $o" 'als true && ! als ls "$o/" && ! als cat "$o"'; done
  soll "schreibt nicht ins eigene Home oder .ssh" 'als true && ! als touch "$H/x" && ! als touch "$H/.ssh/x" && ! als touch "$H/.ssh/authorized_keys"'
  soll "erreicht studio-ci, sieht die Takt-Sperre" 'als test -x $GATE && als test -r /Users/Shared/agentos-ci/takt.lock && ! als test -w /Users/Shared/agentos-ci/takt.lock'
  soll "Aufraeum-Dienst geladen" 'launchctl print system/$JOB'" >/dev/null 2>&1"
  return $rc
}

# Prozesse des Kontos ohne die Hausprozesse, die macOS je Konto dauerhaft laufen laesst (distnoted, lsd, cfprefsd, CoreSimulator ...).
# Auch die SSH-Sitzung selbst zaehlt nicht: studio-test haelt seine Verbindung 15 min offen (ControlPersist), ein Lauf darin
# hat eigene Prozesse.
laeufe() { ps -axo user=,pid=,comm= | awk -v k=$K '$1==k && $3 !~ "^(/System/|/usr/libexec/|/usr/sbin/|/Library/Developer/PrivateFrameworks/|sshd-session:)" {print $2, $3}'; }
sitzungen() { ps -axo user=,pid=,comm= | awk -v k=$K '$1==k && $3 ~ "^sshd-session:" {print $2}'; }

entfernen() {
  # Reihenfolge: zuerst der Zugang, dann der Dienst, dann Konto und Sperren.
  rm -f "$H/.ssh/authorized_keys"
  halt() { [ -z "$(laeufe)" ] || { echo "Es rechnet noch etwas unter $K, neue Anmeldungen gehen nicht mehr. Spaeter noch einmal:"; laeufe; exit 75; }; }
  halt
  # Ueber eine offene Verbindung ginge auch ohne Schluessel noch ein Aufruf: leere Sitzungen beenden, dann noch einmal nachsehen.
  sitzungen | while read -r p; do kill "$p" 2>/dev/null || true; done; sleep 1; halt
  launchctl bootout "system/$JOB" 2>/dev/null || true; rm -f "$PLIST" "$H/.npmrc"
  # Hausprozesse beenden, sonst blieben sie ohne Konto stehen.
  launchctl bootout "user/$ID" 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -U $ID >/dev/null 2>&1 || break; sleep 1; done
  if pgrep -U $ID >/dev/null 2>&1; then echo "Prozesse von $K enden nicht, das Konto bleibt vorerst:"; ps -U $ID -o pid=,comm=; exit 75; fi
  while read -r ordner konto rechte; do
    [ "$konto" != $K ] || ! hat_sperre "$ordner" "$konto" "$rechte" || chmod -a "user:$konto deny $rechte" "$ordner"
  done < <(sperren)
  dseditgroup -o edit -d $K -t user com.apple.access_ssh 2>/dev/null || true
  dscl . -delete "/Users/$K" 2>/dev/null || true; dscl . -delete "/Groups/$K" 2>/dev/null || true
  echo "Konto entfernt. $H bleibt, bitte ansehen und dann von Hand loeschen:"; du -sh "$H" 2>/dev/null || true; ls -A "$H" 2>/dev/null || true
}

case "${1:-}" in einrichten|pruefen|entfernen) "$1" ;; *) echo "einrichten|pruefen|entfernen"; exit 2 ;; esac
