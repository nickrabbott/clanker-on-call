#!/bin/bash
# Run from trusted source as root. The private runner uses a root-owned checkout.
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
cd "$(dirname "$(realpath "$0")")"
umask 077
user=clanker-maintenance
config=/etc/$user
app=/opt/clanker-on-call-mcp
host=$(cat "$config/address")
/usr/bin/python3 -I -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$host"
visudo -cf deploy/clanker-maintenance.sudoers
# Reuse the diagnostic MCP dependencies without modifying its environment.
"$app/venv/bin/python" -I -c 'import importlib.metadata as m,sys; assert "mcp=="+m.version("mcp")==sys.argv[1]' "$(grep '^mcp==' requirements.txt)"
if ! /usr/bin/python3 -I -c 'import apt, apt_pkg'; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-remove python3-apt
fi
id "$user" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$user"
install -d -m 0750 -o root -g "$user" "$config"
if [[ ! -e $config/token ]]; then
    openssl rand -hex 32 > "$config/token"
fi
[[ $(wc -c < "$config/token") -ge 32 ]] || exit 1
if [[ ! -e $config/server.key && ! -e $config/server.pem ]]; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 365 -subj "/CN=$host" \
        -addext "subjectAltName=IP:$host" -addext 'basicConstraints=critical,CA:FALSE' \
        -keyout "$config/server.key" -out "$config/server.pem" 2>/dev/null
fi
openssl x509 -checkend 0 -noout -in "$config/server.pem"
openssl verify -CAfile "$config/server.pem" -verify_ip "$host" "$config/server.pem"
chown root:"$user" "$config"/{token,server.key,server.pem}
chmod 0640 "$config"/{token,server.key,server.pem}
if [[ ! -e $config/env ]]; then
    cat > "$config/env" <<SETTINGS
MAINTENANCE_HOST=$host
MAINTENANCE_PORT=8766
MAINTENANCE_SCOPES=
MAINTENANCE_TOKEN_FILE=$config/token
MAINTENANCE_CERT=$config/server.pem
MAINTENANCE_KEY=$config/server.key
SETTINGS
fi
# Fixed host and port for the deployment health check.
grep -Fxq "MAINTENANCE_HOST=$host" "$config/env"
grep -Fxq 'MAINTENANCE_PORT=8766' "$config/env"
install -d -m 0755 "$app/maintenance"
install -m 0644 server.py readers.py maintenance_server.py "$app/maintenance/"
install -m 0755 deploy/maintenance_helper.py /usr/local/sbin/clanker-maintenance
install -m 0440 deploy/clanker-maintenance.sudoers /etc/sudoers.d/clanker-maintenance
install -m 0644 deploy/clanker-maintenance.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable "$user.service"
systemctl restart "$user.service"
for attempt in {1..20}; do
    if systemctl is-active --quiet "$user.service" &&
        [[ $(curl -s --max-time 3 --noproxy '*' --cacert "$config/server.pem" \
            -o /dev/null -w '%{http_code}' "https://$host:8766/mcp") == 401 ]]; then
        echo "HTTPS listener rejected unauthenticated access as expected."
        exit 0
    fi
    sleep 1
done
echo "Maintenance listener failed its startup check. Inspect the journal locally." >&2
exit 1
