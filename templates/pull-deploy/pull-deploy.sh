#!/usr/bin/env bash
# pull-deploy.sh: holt einen Zweig mit fertig gebauten Dateien (z. B. `deploy`) aus einem
# fremden Repo und schaltet ihn atomar live. Für statische Seiten, deren Repo nicht in
# unserem Konto liegt: Der Server holt mit einem Leseschlüssel, im fremden Konto liegt
# kein Schlüssel zu unserem Server (#6291).
#
# Umgebung (aus /etc/pull-deploy/<kurz>.env):
#   REPO_URL   git@github.com:<owner>/<repo>.git
#   BRANCH     Zweig mit den fertigen Dateien (Vorgabe: deploy)
#   SITE_ROOT  /var/www/<host>; darin releases/<sha>/ und der Verweis current -> releases/<sha>
#   KEEP       wie viele Fassungen bleiben (Vorgabe: 5)
#   CHECK_URL  optional, z. B. https://<host>/stand.txt; nach dem Umschalten muss sie die neue
#              Fassung liefern, sonst wird zurückgeschaltet
#   CHECK_RESOLVE optional, curl --resolve-Wert (arkserver erreicht seine öffentliche IP nicht)
#
# Halten: Liegt $SITE_ROOT/gehalten, wird nichts umgeschaltet (für einen Rückweg von Hand).
set -euo pipefail

: "${REPO_URL:?REPO_URL fehlt}" "${SITE_ROOT:?SITE_ROOT fehlt}"
BRANCH="${BRANCH:-deploy}"
KEEP="${KEEP:-5}"
CACHE="${STATE_DIRECTORY:-$HOME}/repo.git"
export GIT_SSH_COMMAND="ssh -i $HOME/.ssh/deploy_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o BatchMode=yes"

if [ -e "$SITE_ROOT/gehalten" ]; then
  echo "gehalten: $SITE_ROOT/gehalten liegt, nichts zu tun"
  exit 0
fi

[ -d "$CACHE" ] || git init -q --bare "$CACHE"
git -C "$CACHE" fetch -q --depth=1 "$REPO_URL" "+refs/heads/$BRANCH:refs/heads/$BRANCH"
SHA=$(git -C "$CACHE" rev-parse "refs/heads/$BRANCH")

ALT=""
if [ -L "$SITE_ROOT/current" ]; then
  ALT=$(basename "$(readlink "$SITE_ROOT/current")")
fi
if [ "$ALT" = "$SHA" ]; then
  exit 0
fi

ZIEL="$SITE_ROOT/releases/$SHA"
TMP="$SITE_ROOT/releases/.neu-$SHA"
rm -rf "${TMP:?}"
mkdir -p "$TMP"
git -C "$CACHE" archive "$SHA" | tar -x -C "$TMP"
if [ ! -s "$TMP/index.html" ]; then
  echo "ABBRUCH: index.html fehlt in $BRANCH@$SHA" >&2
  rm -rf "${TMP:?}"
  exit 1
fi
printf '%s\n' "$SHA" > "$TMP/stand.txt"
rm -rf "${ZIEL:?}"
mv "$TMP" "$ZIEL"

umschalten() {  # <sha>
  ln -sfn "releases/$1" "$SITE_ROOT/.current-neu"
  mv -T "$SITE_ROOT/.current-neu" "$SITE_ROOT/current"
}
umschalten "$SHA"

if [ -n "${CHECK_URL:-}" ]; then
  resolve=()
  [ -n "${CHECK_RESOLVE:-}" ] && resolve=(--resolve "$CHECK_RESOLVE")
  got=$(curl -sf --max-time 10 "${resolve[@]}" "$CHECK_URL" || true)
  if [ "$got" != "$SHA" ]; then
    echo "FEHLER: $CHECK_URL liefert '${got}' statt $SHA" >&2
    if [ -n "$ALT" ] && [ -d "$SITE_ROOT/releases/$ALT" ]; then
      umschalten "$ALT"
      echo "zurückgeschaltet auf $ALT" >&2
    fi
    exit 1
  fi
fi
echo "live: $SHA (vorher: ${ALT:-keine})"

# Aufräumen: die neuesten $KEEP Fassungen bleiben, die laufende nie löschen.
find "$SITE_ROOT/releases" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -printf '%T@ %f\n' \
  | sort -rn | tail -n +"$((KEEP + 1))" | while read -r _ name; do
      if [ "$name" != "$SHA" ]; then
        rm -rf "${SITE_ROOT:?}/releases/${name:?}"
        echo "entfernt: $name"
      fi
    done
