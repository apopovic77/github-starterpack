#!/usr/bin/env bash
# install.sh <kurz> <host> <repo-ssh-url> [zweig]
# Richtet auf arkserver das Abholen einer statischen Seite aus einem fremden Repo ein (#6291).
# Idempotent. Als root ausführen. Danach: öffentlichen Schlüssel als Deploy-Key (nur Lesen)
# im Repo eintragen lassen, vhost + Zertifikat anlegen, Timer starten.
set -euo pipefail
KURZ="${1:?kurz fehlt, z. B. koflerkali}"
HOST="${2:?host fehlt, z. B. koflerkali.arkserver.arkturian.com}"
REPO="${3:?repo-ssh-url fehlt, z. B. git@github.com:owner/repo.git}"
ZWEIG="${4:-deploy}"
case "$KURZ" in *[!a-z0-9-]*|'') echo "kurz nur a-z, 0-9, -" >&2; exit 2;; esac

NUTZER="pull-$KURZ"
HOME_DIR="/home/$NUTZER"
SITE_ROOT="/var/www/$HOST"
HIER="$(cd "$(dirname "$0")" && pwd)"

id "$NUTZER" >/dev/null 2>&1 || useradd --system --create-home --home-dir "$HOME_DIR" --shell /usr/sbin/nologin "$NUTZER"
install -d -m 700 -o "$NUTZER" -g "$NUTZER" "$HOME_DIR/.ssh"
[ -f "$HOME_DIR/.ssh/deploy_key" ] || sudo -u "$NUTZER" ssh-keygen -q -t ed25519 -N '' \
  -C "arkserver-pull $KURZ (read-only deploy key)" -f "$HOME_DIR/.ssh/deploy_key"
# github.com ED25519, Fingerabdruck SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU (von GitHub veröffentlicht)
printf '%s\n' 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' \
  > "$HOME_DIR/.ssh/known_hosts"
chown "$NUTZER:$NUTZER" "$HOME_DIR/.ssh/known_hosts"; chmod 644 "$HOME_DIR/.ssh/known_hosts"

# Ohne setgid: RestrictSUIDSGID in der Einheit verbietet Verzeichnisse mit setgid-Bit. Lesen darf jeder (o=rx).
install -d -m 755 -o "$NUTZER" -g "$NUTZER" "$SITE_ROOT" "$SITE_ROOT/releases"
chmod g-s "$SITE_ROOT" "$SITE_ROOT/releases"
install -m 755 "$HIER/pull-deploy.sh" /usr/local/bin/pull-deploy

install -d -m 755 /etc/pull-deploy
cat > "/etc/pull-deploy/$KURZ.env" <<ENV
REPO_URL=$REPO
BRANCH=$ZWEIG
SITE_ROOT=$SITE_ROOT
KEEP=5
CHECK_URL=https://$HOST/stand.txt
CHECK_RESOLVE=$HOST:443:127.0.0.1
ENV
chmod 644 "/etc/pull-deploy/$KURZ.env"

cat > "/etc/systemd/system/pull-deploy-$KURZ.service" <<UNIT
[Unit]
Description=Statische Seite $HOST aus $REPO ($ZWEIG) holen (#6291)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$NUTZER
Group=$NUTZER
EnvironmentFile=/etc/pull-deploy/$KURZ.env
ExecStart=/usr/local/bin/pull-deploy
UMask=0022
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=tmpfs
BindPaths=$HOME_DIR
ReadWritePaths=$SITE_ROOT
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
CapabilityBoundingSet=
SystemCallArchitectures=native
SystemCallFilter=@system-service
TimeoutStartSec=120
UNIT

cat > "/etc/systemd/system/pull-deploy-$KURZ.timer" <<UNIT
[Unit]
Description=$HOST regelmäßig holen (#6291)

[Timer]
OnBootSec=2min
OnUnitInactiveSec=2min
RandomizedDelaySec=15s

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
echo "Öffentlicher Schlüssel (als Deploy-Key, nur Lesen, eintragen lassen):"
cat "$HOME_DIR/.ssh/deploy_key.pub"
echo "Danach: vhost (vhost.conf.template), certbot, dann: systemctl enable --now pull-deploy-$KURZ.timer"
