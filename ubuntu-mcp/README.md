# Ubuntu MCP server

The server exposes three operations to anyone holding its bearer token.
The MCP client in Clanker on Call permits only the two diagnostic reads.

| Tool | Effect |
|---|---|
| `tvguide_export_status` | Last run, timer state, whether the NFS share is mounted |
| `tvguide_export_logs` | Up to 200 recent log lines, with `DeviceAuth` redacted |
| `tvguide_rerun_export` | Starts `tvguide.service`, at most once every 15 minutes |

It listens at `http://<VM_IP>:<MCP_PORT>/mcp` and needs a bearer token. Traffic is
plain HTTP, so keep it on a trusted LAN and never forward the port.

## Install

The installer replaces the existing export script, installs a systemd
override and sudoers rule, restarts the MCP service and may add a UFW rule.
It expects an existing tvguide.service, tvguide.timer and mounted share.
Review the scripts and settings before running. The installer sources its
settings as root, so only supply a trusted shell file.

Create a separate, untracked `ubuntu-mcp.env` at the repo root. Replace
these example addresses and paths. Keep application credentials on the NAS.

```bash
VM_IP=192.0.2.10
NAS_IP=192.0.2.11
HDHOMERUN_IP=192.0.2.12
MCP_PORT=8765
XMLTV_MOUNT=/mnt/xmltv
```

From the repo root, set VM_USER to the Ubuntu SSH username and copy only the
installer inputs. Use a clean source tree.

```bash
. ./ubuntu-mcp.env
target="${VM_USER:?}@${VM_IP:?}"
ssh "$target" mkdir -p clanker-on-call/ubuntu-mcp
scp ubuntu-mcp.env "$target:clanker-on-call/"
scp -r ubuntu-mcp/deploy ubuntu-mcp/install.sh ubuntu-mcp/requirements.txt ubuntu-mcp/server.py "$target:clanker-on-call/ubuntu-mcp/"
```

Then on the VM run the installer.

```bash
cd ~/clanker-on-call/ubuntu-mcp
sudo ./install.sh ../ubuntu-mcp.env
```

The original export script is kept as `/opt/hdhomerun-xmltv/run.sh.bak`.

## Verify without starting an export

On the VM, inspect the existing service and timer.

```bash
systemctl status clanker-on-call-mcp.service tvguide.timer --no-pager
journalctl -u tvguide.service -n 20 --no-pager
sudo -u clanker-on-call-mcp sudo -n -l
```

From an authorized host, use the [agent preflight](../agent/README.md#local-preflight)
to verify `get_export_status`. Leave logs disabled unless needed. Both
`systemctl start tvguide.service` and `tvguide_rerun_export` can change
the production guide. Neither is required for verification.

## Test

```bash
uv run --no-project --with-requirements requirements.txt --with pytest python -m pytest
```
