#!/usr/bin/env bash
# Usage: sudo ./install.sh SETTINGS_FILE   (first install)
#        sudo ./install.sh                 (later installs reuse the recorded settings)
set -euo pipefail

RECORD=/etc/clanker-on-call-mcp/install.env
[[ $EUID -eq 0 ]] || { echo "Run this with sudo" >&2; exit 1; }
if [[ $# -ge 1 ]]; then
  SETTINGS=$(realpath "$1")
elif [[ -f $RECORD ]]; then
  SETTINGS=$RECORD
else
  echo "No settings. Pass a settings file once: sudo ./install.sh ../ubuntu-mcp.env" >&2
  exit 1
fi
cd "$(dirname "$(realpath "$0")")"

# shellcheck source=/dev/null
. "$SETTINGS"
: "${VM_IP:?}" "${NAS_IP:?}" "${HDHOMERUN_IP:?}" "${MCP_PORT:?}" "${XMLTV_MOUNT:?}"
if [[ "$VM_IP" == *X* ]]; then
  echo "Set VM_IP in $SETTINGS first" >&2
  exit 1
fi

APP=/opt/clanker-on-call-mcp
CONFIG=/etc/clanker-on-call-mcp
EXPORT=/opt/hdhomerun-xmltv/run.sh

# Check everything that could stop us before changing the system.
visudo -cf deploy/clanker-on-call-mcp.sudoers
[[ -f "$EXPORT" ]] || { echo "$EXPORT not found" >&2; exit 1; }
apt-get install -y python3-venv curl jq openssl

echo "== Settings and token"
id clanker-on-call-mcp &>/dev/null ||
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin clanker-on-call-mcp
install -d "$APP" "$CONFIG"
cat > "$CONFIG/env" <<SETTINGS_END
MCP_HOST=$VM_IP
MCP_PORT=$MCP_PORT
HDHOMERUN_IP=$HDHOMERUN_IP
XMLTV_MOUNT=$XMLTV_MOUNT
HOST_DISKS=${HOST_DISKS:-/}
SETTINGS_END
if [[ ! -s "$CONFIG/token" ]]; then
  install -m 640 -g clanker-on-call-mcp /dev/null "$CONFIG/token"
  openssl rand -hex 32 > "$CONFIG/token"
fi

echo "== Python packages"
install -m 644 server.py readers.py requirements.txt "$APP/"
[[ -x "$APP/venv/bin/pip" ]] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet -r "$APP/requirements.txt"

echo "== TV guide export"
[[ -e "$EXPORT.bak" ]] || cp -p "$EXPORT" "$EXPORT.bak"
install -d /etc/systemd/system/tvguide.service.d
sed "s#@XMLTV_MOUNT@#$XMLTV_MOUNT#" deploy/tvguide-override.conf \
  > /etc/systemd/system/tvguide.service.d/override.conf
install -m 755 deploy/run.sh "$EXPORT"

echo "== MCP server"
install -o root -g root -m 755 deploy/clanker-du /usr/local/sbin/clanker-du
install -m 440 deploy/clanker-on-call-mcp.sudoers /etc/sudoers.d/clanker-on-call-mcp
install -m 644 deploy/clanker-on-call-mcp.service /etc/systemd/system/
# Record the installed revision. Root reads the caller's checkout, so trust it for this one read.
# deploy-clanker replaces this with the SHA it verified.
REVISION="unknown (installed outside a Git checkout)"
if COMMIT=$(git -c safe.directory='*' rev-parse --short=12 HEAD 2>/dev/null); then
  REVISION=$COMMIT
  [[ -z $(git -c safe.directory='*' status --porcelain --untracked-files=no -- . 2>/dev/null) ]] ||
    REVISION="$COMMIT-dirty"
fi
printf '%s\n' "$REVISION" > "$CONFIG/revision"
chmod 644 "$CONFIG/revision"

systemctl daemon-reload
systemctl enable clanker-on-call-mcp.service
systemctl restart clanker-on-call-mcp.service

if command -v ufw >/dev/null && ufw status | grep -q '^Status: active'; then
  ufw allow from "$NAS_IP" to any port "$MCP_PORT" proto tcp
fi

# Record the settings so deployments through the runner need no settings file.
umask 077
{
  printf 'VM_IP=%q\n' "$VM_IP"
  printf 'NAS_IP=%q\n' "$NAS_IP"
  printf 'HDHOMERUN_IP=%q\n' "$HDHOMERUN_IP"
  printf 'MCP_PORT=%q\n' "$MCP_PORT"
  printf 'XMLTV_MOUNT=%q\n' "$XMLTV_MOUNT"
  printf 'HOST_DISKS=%q\n' "${HOST_DISKS:-/}"
} > "$RECORD.new"
mv "$RECORD.new" "$RECORD"

echo "Installed. Follow the Verify section of README.md next."
