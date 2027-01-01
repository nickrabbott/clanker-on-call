# Ubuntu MCP server

The server exposes diagnostic reads and one operation to anyone holding its
bearer token. The MCP client in Clanker on Call permits only the reads.

| Tool | Effect |
|---|---|
| `tvguide_export_status` | Last run, timer state, whether the NFS share is mounted |
| `tvguide_export_logs` | Up to 200 recent log lines, with `DeviceAuth` redacted |
| `tvguide_rerun_export` | Starts `tvguide.service`, at most once every 15 minutes |
| `host_status` | Uptime, load, memory, swap, local disk usage, systemd state and failed unit count, pending reboot, clock sync |

### Investigation readers

Investigations read the VM the way an engineer would while debugging. These
tools take arguments, and `readers.py` validates each one. They only read.

| Tool | Reads |
|---|---|
| `journal` | The systemd journal for the VM or one unit, by time range, priority, boot or regular expression |
| `journal_span` | First and last retained entries, and how many boots are retained |
| `list_units`, `unit_details` | Unit states, results, restart counts, timestamps, commands, dependencies and unit file age |
| `read_file` | Text under `/var/log`, `/etc`, the systemd unit directories, `/opt`, `/srv` and `/usr/local`, including rotated `.gz` logs |
| `file_info`, `list_dir` | Metadata only: existence, type, size, owner, mode, timestamps and symlink targets |
| `disk_usage` | The largest directories on one filesystem, measured as root through `clanker-du` |
| `packages`, `package_owner` | Installed packages with install times, and which package provides a path |
| `processes` | Processes now, by CPU over a one-second sample or by memory, with state counts and redacted command lines |
| `resources` | Load, CPU split including iowait and steal, memory, swap, pressure stall averages, open files and OOM kills |
| `network`, `connections` | Interfaces, routes, DNS servers, listening sockets, and established connections by peer and service port |
| `mounts` | The host's mount table, with space and inode use for local filesystems; network shares are never measured |
| `resolve` | A host name looked up through the VM's own resolver |

Guardrails, enforced in code:

- Paths are resolved, symlinks included, before they are checked. Home
  directories are refused here, and `ProtectHome=yes` hides them from the service.
- `/etc/shadow`, SSH host keys, `/etc/ssl/private`, `.key` files, files holding a
  private key and the server's own token and settings are never read.
- Values after words such as password, token, secret and API key, bearer
  credentials and private keys are redacted, in command lines too, including
  flags whose value follows a space.
- Unit names, times, priorities and patterns must match strict forms, and
  commands run as argument lists without a shell.
- Output is bounded: at most 1,000 lines of at most 2,000 characters, and
  commands time out within 25 seconds.
- The service account reads the journal through `systemd-journal`, and
  `/var/log` through `adm`. It cannot read files that neither grants.
- Directory sizes are the one root-level read. The root-owned
  `/usr/local/sbin/clanker-du` accepts exactly an absolute path and a depth
  from 0 to 3, refuses homes, `/proc`, `/sys`, `/dev` and `/run` in both their
  written and resolved forms, and builds the `du -x` command itself, so no
  caller option reaches `du`. It reports names and sizes, never contents. If
  sudo refuses, `disk_usage` measures as the service account and says so.

`host_status` reads `/proc`, `statvfs` and three fixed read-only `systemctl` and
`timedatectl` queries. It measures only the mounts listed in `HOST_DISKS`
(comma-separated, default `/`), set at install time, and never stats network
filesystems, because a hard NFS mount blocks while the NAS is down.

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
# Optional local mounts for host_status, comma-separated. Default /.
# HOST_DISKS=/,/srv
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
The installer records its settings in `/etc/clanker-on-call-mcp/install.env`, so later
installs, including deployments through the private runner, need no settings file:
`sudo ./install.sh`.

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

## Optional maintenance listener

The diagnostic installer leaves maintenance disabled. The optional HTTPS
listener has a separate account, systemd service and token. It reuses the
root-owned diagnostic Python environment without upgrading it. The initial
deployment permits previews only. Access to the maintenance token permits
direct submission of any scope later enabled on the guest.

### Private GitHub Actions deployment

Keep the runner registered only to a private deployment repository with
trusted administrators. Use a dedicated Linux account on the Ubuntu guest
without general sudo, Docker, LXD or service group membership. Add the
custom runner label `ubuntu-mcp` alongside the default labels. Keep public
CI on GitHub-hosted workers. Never run pull request jobs on this runner.

Copy [deploy/ubuntu-mcp.yml](deploy/ubuntu-mcp.yml) into
`.github/workflows/ubuntu-mcp.yml` on the private repository's main branch.
Restrict workflow edits and dispatch access to trusted operators. Configure
the `ubuntu-maintenance` environment for main only and require reviewers
where the account supports it. The manual dispatch is the deployment
decision. The template does not enforce CI status or an additional reviewer.

On Ubuntu, use an administrator account and a clean reviewed checkout
outside the runner workspace. Prerequisites include the diagnostic MCP
installation, Git, curl, OpenSSL, sudo, systemd and Python 3. Bootstrap once,
replacing the example account and VM address.

```bash
cd ubuntu-mcp
sudo ./bootstrap-runner.sh gha-runner 192.0.2.10
sudo -l -U gha-runner
```

Bootstrap installs two fixed deploy commands and a sudo rule that allows each
without arguments: `deploy-clanker`, which deploys the diagnostic MCP server,
the maintenance listener or both, and the original `deploy-clanker-maintenance`.
Repeat only after reviewing changes to either wrapper. The diagnostic server
must have been installed by hand once with a settings file (see Install).
`install.sh` records those settings in `/etc/clanker-on-call-mcp/install.env`,
owned by root with mode 600, and later installs reuse them. The runner never
supplies settings. Restrict inbound TCP
8766 to authorized agent hosts before starting the listener. The installer
does not edit firewall rules.

After public CI passes, copy the full reviewed commit SHA from main. In the
private repo select **Actions → Deploy Ubuntu services → Run workflow**,
supply that SHA and choose a target: `both` (default), `mcp` or `maintenance`. The workflow ignores surrounding whitespace and rejects
short or malformed SHAs. The root-owned wrapper fetches the current main tip
independently, rejects mismatches and extracts only the deployment files.
The runner cannot supply an installer path or repository URL. Public main
is a root-code trust boundary. Protect it accordingly. To roll back, review
and revert the change on main and dispatch the resulting commit.

The installer checks the SDK version, installs missing python3-apt if needed,
and provisions a separate service user, sudo rule, token and one-year
self-signed IP certificate. It preserves existing credentials and grants.
A maintenance deployment restarts only the maintenance listener and verifies
HTTPS returns 401 without credentials. An MCP deployment reinstalls the
diagnostic server with the recorded settings, then confirms the service is
running and the installed `server.py` matches the commit. The last successful
SHAs are in `/etc/clanker-on-call-mcp/revision` and
`/etc/clanker-maintenance/revision`. A failed check requires inspection and does not
automatically roll back.

A hand install with `install.sh` records the checkout's commit in
`/etc/clanker-on-call-mcp/revision`, marked `-dirty` when tracked files under
`ubuntu-mcp/` differ from it, or `unknown` outside a Git checkout. A runner
deployment then replaces it with the SHA it verified. `host_status` reports the
recorded revision, and `doctor` shows it.

### Validate before granting writes

Transfer only `/etc/clanker-maintenance/server.pem` and the separate
`/etc/clanker-maintenance/token` through a trusted channel to the agent's
private storage. Keep the TLS private key on Ubuntu. Never put either
credential in Actions logs or a repository. Set the agent CA path to the
certificate and follow [operator configuration](../agent/README.md#operator-approved-maintenance).
Use the same IPv4 address as the diagnostic VM endpoint. Plan certificate
renewal before expiry and refresh the agent trust file when rotating it.

With the guest allowlist empty, select the desired Ubuntu scopes on a
beta agent and verify the preview-only banner, package counts and reboot
status. The server rejects submissions independently of dashboard controls.
Only after a separate grant, edit `MAINTENANCE_SCOPES` in
`/etc/clanker-maintenance/env` as root and restart
`clanker-maintenance.service`. Use a comma-separated subset of
`security,all,reboot`. Clear the value and restart to revoke submissions.

The helper uses local APT indexes. Refresh them through normal guest
maintenance. Only candidates currently published in trusted Ubuntu security
pockets seed the security plan. A newer candidate from another pocket can
supersede a security version. Both scopes allow new dependencies. The all option also selects
upgradable installed packages from other trusted repositories. Plans reject removals, downgrades, held changes,
untrusted candidates, broken dependencies and more than 500 changes.
A transient systemd unit recomputes the approved digest and checks that
the export is idle. It verifies installed versions after the transaction.
Each digest is reserved once in /var/lib/clanker-maintenance. If a job fails
or times out, inspect the host and the clanker-maintenance-job transient unit
journal before clearing a reservation. Package scripts can restart services.
A guest reboot always requires a separate request and a reboot-required marker.
