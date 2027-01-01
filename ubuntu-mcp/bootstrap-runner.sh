#!/bin/bash
# One-time administrator setup from a reviewed checkout, outside the runner.
set -euo pipefail
[[ $EUID == 0 && $# == 2 ]] || { echo "Usage: sudo ./bootstrap-runner.sh RUNNER_USER VM_IPV4"; exit 1; }
runner=$1
host=$2
[[ $runner =~ ^[a-z_][a-z0-9_-]*$ && $(id -u "$runner") != 0 ]] || exit 1
if id -nG "$runner" | tr ' ' '\n' | grep -Ex 'sudo|docker|lxd|clanker-maintenance|clanker-on-call-mcp'; then
    echo "Use a dedicated unprivileged runner account" >&2
    exit 1
fi
/usr/bin/python3 -I -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$host"
cd "$(dirname "$(realpath "$0")")"
umask 077
rule=$(mktemp)
trap 'rm -f -- "$rule"' EXIT
# Exactly two commands, each without arguments: the combined deploy and the original maintenance deploy.
printf '%s ALL=(root) NOPASSWD: /usr/local/sbin/deploy-clanker "", /usr/local/sbin/deploy-clanker-maintenance ""\n' \
    "$runner" > "$rule"
visudo -cf "$rule"
config=/etc/clanker-maintenance
if [[ ! -d $config ]]; then install -d -m 0700 "$config"; fi
if [[ -e $config/address ]]; then
    grep -Fxq "$host" "$config/address" || { echo "Address changed. Review the listener configuration." >&2; exit 1; }
else
    printf '%s\n' "$host" > "$config/address"
fi
install -m 0755 deploy/deploy-clanker-maintenance deploy/deploy-clanker /usr/local/sbin/
install -m 0440 "$rule" /etc/sudoers.d/clanker-maintenance-deploy
