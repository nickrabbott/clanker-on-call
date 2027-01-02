# Clanker on Call agent

## Local preflight

Run the preflight commands from `agent/`. They use the agent’s read policy.
No command in this section starts polling, sends a prompt or runs remediation.
For a fresh local setup, copy the [example settings](clanker.example.toml)
once and uncomment what you need.

```sh
(umask 077 && mkdir -p ../secrets/dev && cp -n clanker.example.toml ../secrets/dev/clanker.toml)
```

`./dev` points `CLANKER_CONFIG` at `secrets/dev/clanker.toml` and forwards
arguments to the CLI. Secret references in that file are relative to
`secrets/dev/`, for example `api_key = { file = "jellyfin_api_key" }`. To
store a secret without it appearing on screen or in shell history, paste it
at the silent prompt:

```sh
(umask 077 && read -rs value && printf '%s' "$value" > ../secrets/dev/jellyfin_api_key)
```

Earlier versions read three env files under `secrets/dev/`. Convert them once
as described under [Converting env files](#converting-env-files). `./dev`
no longer reads them and says so while they remain.

Use `services.guide.include_xmltv = false` when the live export is unavailable locally.
This skips the file check in polling and doctor, removes the tool from
investigations and leaves Ubuntu export status and Jellyfin reads available.
When unset, the flag defaults to true for existing deployments. Set
`services.guide.xmltv_path` to the live file when enabled. For Compose without a share,
disable the flag and leave `XMLTV_DATASET` empty to mount an empty volume.

Set `services.hdhomerun.ip` to the tuner's LAN IPv4 address to enable polling,
`doctor` and the `get_hdhomerun_health` investigation tool. Leave it blank
to disable all three for this device. The check reads HTTP `/discover.json`
with a five-second socket timeout and a 1 MiB limit. A valid device ID confirms reachability.
A positive reported tuner count passes, zero fails and inconclusive probes
yield UNKNOWN. Device credentials and identifiers are never returned.
This check cannot establish signal quality, playback or guide freshness.

Set `services.npm.ip` to the Nginx Proxy Manager LAN IPv4 address to enable the
`npm-admin` check and `get_npm_admin_health`. It reads the unauthenticated
HTTP status endpoint at `/api/` on `services.npm.admin_port` (default 81) and passes
when NPM reports status OK. No NPM login or token is used. Also set
`services.npm.tls_server_name` to one proxied hostname to enable `npm-proxy` and
`get_npm_proxy_health`. That check connects to `services.npm.ip` on `services.npm.tls_port`
(default 443) and presents the hostname by SNI, so DNS and external routing
are not involved. It verifies the certificate against the system trust store
and fails when the certificate is expired, mismatched or untrusted, when the
proxy does not serve the hostname, or when fewer than `services.npm.cert_min_days`
(default 14) remain. A refused or timed-out connection yields UNKNOWN. No HTTP
request is sent, so an upstream outage does not fail the proxy check. Each
service keeps its own checks. The hostname never appears in tool results.

When TrueNAS is configured, the `truenas-pools` check and `get_truenas_pools`
read ZFS pools over the same pinned connection and API key. `services.truenas.pool_names`
limits monitoring to a comma-separated list (default `*`, every pool). A pool
fails when it is not ONLINE, when TrueNAS reports it unhealthy, or when its
used space exceeds `services.truenas.pool_max_used_percent` (default 90). A degraded pool
fails with condition Degraded. Faulted, offline, unavailable and removed pools
report Unhealthy. A missing configured pool, no pools or an unrecognized state
yields UNKNOWN. Results include name, state, health flag, percent used and the
last scrub or resilver. Disk serials, paths and topology are excluded.

Set `services.ubuntu.host_metrics = true` to enable
the `ubuntu-host` check and `get_ubuntu_host` once the VM runs an MCP server
with the `host_status` tool. Upgrade the VM first; until then the check
would report UNKNOWN. It fails when a measured disk is above
`services.ubuntu.disk_max_used_percent` (default 90) or not mounted, available memory
is below `services.ubuntu.memory_min_available_percent` (default 10), systemd reports
failed units, or the clock is not synchronized. A pending reboot is shown
but does not fail. Measurements cover the fullest disk, available memory,
load per CPU and uptime. Unrecognized fields make the check UNKNOWN.

Set `services.pihole.ip` to enable the `pihole` check and `get_pihole_dns`. It needs
no credentials. The probe sends real DNS queries over UDP to port 53:
`pi.hole`, which Pi-hole answers itself, proves FTL is serving, and
`services.pihole.test_domain` (default `example.com`) proves upstream forwarding. An
optional `services.pihole.blocked_domain` must come back blocked (NXDOMAIN, an empty
answer, `0.0.0.0` or the Pi-hole's own address). An unanswered `pi.hole`
yields UNKNOWN. Local answers without upstream resolution fail as Degraded.

Set `services.pihole.api_version` to `5` or `6` to add the `pihole-blocking` check
and `get_pihole_stats`. A Pi-hole without a web password needs nothing else.
Otherwise set `services.pihole.password = { file = "pihole_password" }`. For v5 use the API token from
Settings → API. v5 sends it in the URL, so the Pi-hole's own web server may
log it. For v6 use an app password. Each v6 poll logs in, reads and logs out. Neither version offers read-only
credentials, and the agent only reads. The API defaults to `http://PIHOLE_IP`.
Set `services.pihole.api_url` to override it. The check fails when blocking is not
enabled, the blocklist has no domains, or the blocklist is older than
`services.pihole.gravity_max_days` (default 14). Counts cover today on v5 and the last
24 hours on v6. Query logs, clients and top domains are never requested.

cloudflared only connects outbound, so the tunnel is observed through the
Cloudflare API, which is free on every plan. Set `services.cloudflare.account_id`,
`services.cloudflare.tunnel_id` and `services.cloudflare.api_token` (a file reference) to enable the
`cloudflared` check and `get_cloudflared_health`. Create the token under
My Profile → API Tokens with only Account → Cloudflare Tunnel → Read for
that account. The check requests the fixed tunnel endpoint once per interval,
far below Cloudflare's API rate limit. A healthy tunnel passes. Degraded
fails with condition Degraded, and down or inactive fail as Unhealthy.
Active edge connections are a measurement with a target of at least one.
The public origin IP, data center codes, tunnel name and connector details
are never returned, and the token is redacted. The check does not test
Cloudflare Access, DNS or proxied applications.

Set `services.calibre_web.url` to the direct Calibre-Web Automated origin to enable
the `calibre-web` check and `get_calibre_web_health`. Calibre-Web has no
health endpoint, so the check reads `/login` without credentials. It passes
on HTTP 200 with a page that identifies Calibre-Web and fails on a 5xx
response. Other responses, timeouts and refused connections yield UNKNOWN.

Set `services.grafana.url` and `services.loki.url` to bare LAN origins such as
`http://192.0.2.7:3000` to enable the `grafana` and `loki` checks and
the `get_grafana_health` and `get_loki_health` tools. Neither sends
credentials. Grafana's `/api/health` passes when its database is `ok`, and a
503 reporting a failing database fails. Loki's `/ready` passes on `ready`, and
a 503 fails without forwarding Loki's reason text. Other HTTP errors,
timeouts and unrecognized responses yield UNKNOWN. HTTPS origins are verified
against the system trust store. These checks do not test dashboards, data
sources or alerting.

Shippers fail silently: logs and metrics just stop, which looks like a quiet
system. With Loki set, `logs-fresh` fails when a log job seen in the last day
has sent nothing for an hour. With `services.prometheus.url` set, `prometheus`
checks `/-/ready`, and `metrics-fresh` fails when a host that sent metrics in
the last hour has sent none for five minutes, or no host reports at all.

With `services.loki.url` set, investigations can also read Loki's logs.
`loki_labels` lists the labels and values of the streams Loki received, so the
model learns which hosts and files ship logs. `loki_query` runs any LogQL log
or metric query over at most 30 days and returns lines in chronological order
with their stream labels. Both use Loki's read API only. Results are bounded,
shortened to the newest lines when large, and secret-looking values are
redacted. Whatever Promtail ships becomes visible without code changes.

With `clanker.context_dir` set, every Markdown file in that directory is sent
with each investigation, `homelab.md` first and the rest in name order, up to 24 KiB: who operates the
homelab, what runs where, what depends on what, where logs and metrics live and
what is intended. The files are read per run, so edits apply without a restart.
Without the setting or the files, investigations run as before; doctor reports
what it found.

With `services.prometheus.url` set, investigations can read metric history.
`prometheus_metrics` lists metric names matching a search, with type and help,
and the labels that tell series apart. `prometheus_query` runs any PromQL
expression, as an instant query or over a range of at most 30 days at a step
that keeps each series to at most 1,000 points. Both use Prometheus's GET query
API only; keep its admin API disabled. Whatever the exporters send becomes
visible without code changes.

With TrueNAS configured, `truenas_get` reads the TrueNAS REST API with GET:
pools, datasets, disks, alerts, apps, VMs, services, network, shares,
snapshots, replication, SMART results and jobs. TrueNAS serves some actions as
GET, such as a boot pool scrub, so GET alone does not make a read. Only the
reviewed reads in `services/truenas_reads.py` are allowed, built from the
OpenAPI description TrueNAS serves at `/api/v2.0`; actions and endpoints that
return credentials are refused before anything is sent. Secret-named fields
are redacted, ZFS properties are reduced to their values, and the model can
page lists and choose fields.

`jellyfin_get` reads the Jellyfin API the same way: server info, log files
(their last matching lines), the activity log, scheduled tasks, sessions,
devices, users, libraries, live TV and plugins. Only the reviewed reads in
`services/jellyfin_reads.py` are allowed, built from the OpenAPI description
Jellyfin serves at `/api-docs/openapi.json`, and each accepts only the query
parameters that description declares. Endpoints that act, broadcast on the
network or call third parties, return API keys, or stream media are refused.

With `services.grafana.token` set to a Viewer service account token,
`grafana_get` reads what Grafana knows about monitoring: alert rules and their
state, firing alerts and silences, contact points, notification policies, data
sources and their health, dashboards and annotations. Its reviewed reads in
`services/grafana_reads.py` come from the description Grafana serves at
`/public/api-merged.json`, plus the alert state reads that description leaves
out. Endpoints that act, proxy to data sources or return credentials are
refused, and `decrypt` is never accepted.

With `services.npm.email` and `password` set for a user whose permissions are
all View, with item visibility set to all items, `npm_get` reads Nginx Proxy Manager: proxy, redirection and 404
hosts, streams, certificates, access lists, settings, the audit log, host
statistics. NPM serves `/logs` and `/audit-log` only to admins, so a View-only
user reads NPM's logs from Loki instead. It logs in with a fixed request,
then makes only the reviewed GETs in `services/npm_reads.py`, built from the
description NPM serves at `/api/schema`. Certificate downloads and tokens are
refused; DNS provider credentials and access list passwords are redacted.

With `services.pihole.api_version = 5`, `pihole_get` reads Pi-hole's totals,
queries over time, top domains and clients, upstream servers, cache, domain
lists and individual queries, decoded into words. Pi-hole v5 takes actions such
as disabling blocking as GET parameters, unauthenticated when no web password
is set, so the reader builds every query string itself from fixed read commands
and typed options.

```bash
./dev tools list
./dev doctor
./dev tools run get_export_status
./dev tools run get_hdhomerun_health
./dev tools run get_jellyfin_health
```

- `doctor` creates the local history database if absent and rolls back a test
  insert. It checks model settings locally without contacting the provider. It performs each enabled read through the dispatcher. It prints
  summaries and timings, never raw log lines. Exit 1 means at least one check
  needs attention. A missing local mount does not block independent probes.
- `tools list` needs no credentials. Set `clanker.include_logs = true` in the
  settings file to include the log tool. Keep it off for the initial smoke test.
- `tools run NAME` prints the JSON observation. Exit 0 means execution succeeded.
  A diagnostic can successfully report a failure such as HTTP 403. Exit 1 means
  dispatch failed. Exit 2 indicates invalid CLI input or configuration. Input
  is an optional `--args '{}'` JSON object. Some TrueNAS tools require an app name or job ID.
  Review output before sharing it, especially journal excerpts.
- Test MCP connectivity from the development host and the deployed container
  separately. The Ubuntu firewall may allow only the NAS address.
- Repeat `python -m clanker_on_call doctor` in the TrueNAS app shell after
  deployment. Confirm storage access, service routes and credentials before
  enabling automatic investigations.

## Manual investigations with ChatGPT

Run the CLI from `agent/` on the same host as the browser.
Use a ChatGPT account eligible for [plan sharing](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).
Review the permissions in the browser. The callback listener binds only to 127.0.0.1.

```bash
uv run --locked python -m clanker_on_call auth login
uv run --locked python -m clanker_on_call auth status
uv run --locked python -m clanker_on_call models list
```

Status checks the local session only. Listing contacts OpenAI without inference.
Set these values in `../secrets/dev/clanker.toml`, using a slug from the first column.

```toml
[model]
provider = "openai"
openai_auth_mode = "chatgpt"
openai_model = "replace-with-slug"

[clanker]
auto = false
include_logs = false
```

```bash
./dev doctor
./dev investigate "TV guide pipeline health check" --guidance "Assess Jellyfin coverage and the latest Ubuntu export."
```

Use `--guidance` only for trusted operator instructions. Put external alert text
in the positional summary. Guidance cannot grant new tool permissions.

Investigations send the incident and selected diagnostic observations to OpenAI
and consume [shared plan usage](https://chatgpt.com/settings/usage). The
[preview](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
rejects a request-side output cap. A turn can exceed the configured allowance.
The agent checks reported usage before acting on that turn. There is no API fallback.
Automatic runs consume the same shared plan usage as manual investigations.

The private directory `~/.clanker-on-call` stores renewable credentials in a
plaintext mode-600 file. Keep it outside project and shared storage. If setting
`clanker.auth_dir`, export it consistently for every command. Never share
callback URLs or session files. Use `uv run --locked python -m clanker_on_call auth logout`
to revoke the session and remove local tokens. Host and registration IDs remain.
### Provision a separate TrueNAS session

Run the provisioning command on a workstation with a browser and SSH access to TrueNAS.
The container needs a persistent writable directory mounted at `/auth`,
owned by its runtime user with mode 700. Set `clanker.auth_dir = "/auth"`,
`model.provider = "openai"`, `model.openai_auth_mode = "chatgpt"`, `model.openai_model` to a
model slug and `clanker.auto = false`. Verify the SSH host key independently
before connecting. Use an account with Docker access on a trusted NAS.

```bash
uv run --locked python -m clanker_on_call auth provision --host user@nas
```

The command connects twice via SSH. It selects the single running Compose
service named `clanker-on-call`, persists a host identity and opens the local
browser for sign-in. The CLI holds credentials in memory and sends them
over SSH stdin. The container manages token refreshes. The final check requests
the model catalog without inference. An existing session blocks installation.
If interrupted, check `python -m clanker_on_call auth status` inside the
container before retrying. Use `models list` there to retry verification.
Only run `auth logout` there if deliberately revoking the NAS session.
Keep the auth directory private and out of shared storage and Git.


## Deploy on TrueNAS

1. Run the commands below from `agent/`. Compare [deploy.env.example](deploy.env.example)
   with `../homelab.env`, which now holds only Compose-level values.
   Choose a new image tag. Compose targets linux/amd64. Use a single replica.
2. Create `AGENT_DIR/data` on local persistent storage writable by
   `AGENT_UID:AGENT_GID`. Keep the SQLite file off NFS. Mount the directory
   containing `xmltv.xml` as XMLTV_DATASET, readable by that account.
3. In `AGENT_DIR/secrets` provide `clanker.toml` and the secret files it
   references, such as `jellyfin_api_key` and `vm_mcp_token`, as separate files
   readable by the container user. Compose sets `CLANKER_CONFIG` to
   `/run/secrets/clanker.toml`, so references are bare names beside it. Set
   `clanker.data_dir = "/data"` and `services.guide.xmltv_path = "/xmltv/xmltv.xml"`. Restrict this directory
   to the agent container. The VM token is the existing server token. The active client
   refuses write calls even though this credential can authorize them.
4. Begin with `clanker.auto = false`. The dashboard and checks need no model
   key. The default host binding is 127.0.0.1:8080. For a tunnel in another
   container, choose an address reachable from that connector and restrict
   direct access to it. The application has **no login**. Protect the entire
   origin, including `/api/status`, with an Access policy. Verify
   that unauthenticated requests cannot reach the origin or bypass the tunnel.
5. Set `AGENT_IMAGE` to the [published image](../RELEASING.md) and render the Compose configuration.

```bash
docker compose --env-file ../homelab.env config -q
docker compose --env-file ../homelab.env config
```

Use the rendered Compose YAML in the TrueNAS custom app. Remove the
build section and top-level name. Keep the top-level volumes declaration
when the service uses the empty_xmltv volume. Preserve command, environment, port mapping,
volumes and user. The Dockerfile by itself defaults to checks-only polling.
To run Compose directly on the target host with the same paths and settings,
use `docker compose --env-file ../homelab.env up -d --no-build`.

### Check the configuration before switching

Run `config check` inside the image you're about to deploy, with the same
mounts and user as the app. It reads the settings file, opens every secret and
path it references, checks the data and sign-in directories, and builds every
component `serve` builds. It reports every problem at once, naming the TOML
key, the path and the reason (not found, permission denied for the container's
UID and GID, read-only file system), never a value. It contacts no services.

```bash
sudo docker run --rm --user 568:568 --read-only --tmpfs /tmp \
  -v AGENT_DIR/data:/data -v AGENT_DIR/auth:/auth -v AGENT_DIR/secrets:/run/secrets:ro \
  -v XMLTV_DATASET:/xmltv:ro -e CLANKER_CONFIG=/run/secrets/clanker.toml \
  ghcr.io/nickrabbott/clanker-on-call:<release-tag> python -m clanker_on_call config check
```

`doctor` includes the same checks before its service probes, so a passing
`doctor` means `serve` will start. A settings file that fails either check
must not go live. Secret and settings files in `AGENT_DIR/secrets` need the
same owner, group and mode as the existing ones (for example `root:apps` and
`640` on TrueNAS, where apps run in the `apps` group).

A change to how production is configured is its own deployment step.
Capture the current settings before anything replaces them, convert them,
compare the result, validate it in the target image, and only then switch.

### Verify the first round

Confirm the container runs the intended image and isn't restarting. TrueNAS
can roll back a failed app update and keep the previous image alongside the
new configuration:

```bash
c=$(sudo docker ps --format '{{.Names}}' | grep -m1 clanker)
sudo docker inspect "$c" --format 'image: {{.Config.Image}}  restarts: {{.RestartCount}}'
```

Open the private dashboard at / and check that three cards populate, plus
one each for XMLTV and HDHomeRun when enabled.
Compare their timestamps and guide coverage to Jellyfin. /healthz checks the
web process only. /api/status returns the latest 24 snapshots, 24 observations
per enabled check in `cards`, 20 runs, active incidents and the last 20
resolved incidents. The UI refreshes every 10 seconds.
An unavailable VM should produce UNKNOWN. Check routing, the MCP token and
the VM listener's exact host and port before enabling automated investigations.

### Enable Anthropic investigations in Compose

Provide `AGENT_DIR/secrets/anthropic_api_key`, reference it as
`model.anthropic_api_key = { file = "anthropic_api_key" }` and set `model.anthropic_model` to a
tool-capable model ID available to the configured account. Re-render and apply the
configuration. In the running app's shell, start one **billed** investigation.

```bash
python -m clanker_on_call investigate "Check the guide pipeline and identify any stale channels"
```

The dashboard will display the run, tool IDs, elapsed times, usage and cited
report. The CLI returns a nonzero exit status for an incomplete or skipped run.
Viewing the dashboard never starts an investigation. Set `clanker.auto = true`
to enable automatic investigations for ChatGPT or Anthropic. Each check must
reach its configured incident threshold first. An existing open incident can
trigger on its next open sample. Busy or quota-blocked checks retry admission
on later open samples. One initial automatic attempt per incident is recorded across
restarts within history retention. Retry failed runs manually. Recovery and a
new opening create a new incident. `--no-notify` only suppresses notifications.
The default
limit of 20 starts per rolling 24 hours includes manual and failed runs.
Set `clanker.daily_runs` to override it for the whole instance.
It limits usage, not dollars. Set an independent provider budget before enabling
automation. A process interruption can reserve a slot until the deadline plus
60 seconds expires.

The provider receives the incident summary, check states and requested tool
evidence including configured channels, timestamps and service details.
`clanker.include_logs = true` additionally permits export journal reads. Keep it
off unless comfortable with sending log excerpts. Redaction is best effort.
SQLite retains 30 days of polling rounds, resolved incidents, investigation
summaries, tool metadata, reports and selected evidence fields. Active
incidents keep their transition history until resolution. Set `clanker.history_days`
to change the 30-day window (minimum one day). Cleanup runs during polling
and investigation reservation. Each snapshot is capped at 2 KiB. Journal
text is excluded. Older runs retain their original metadata only. Reports can contain sensitive information. Raw tool
payloads and model conversations are not archived. Review recommendations
yourself. Remediation is disabled.

## Beta Slack routing

Set `slack.beta_webhook_url = { file = "slack_webhook_beta" }` in `../secrets/dev/clanker.toml`.
Use `notify test --beta`, `serve --beta` or `investigate "Check the guide" --beta`.
The flag selects the beta webhook for the process, including dashboard launches.
It never falls back to the default webhook. Test messages always send explicitly.
For incident and completion notifications set `slack.alerts = true`.
Leave the production webhook unset locally to avoid accidental delivery.
The flag does not isolate history, change links or enable automatic investigations.

## Test Slack delivery

The local CLI can test delivery without changing TrueNAS.

1. Create a Slack app in the target workspace and enable
   [incoming webhooks](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/).
   Create a webhook for the alert channel.
2. Save the URL alone in a private file outside Git. From `agent/` on macOS
   run these commands with the URL on the clipboard.

```bash
(umask 077 && mkdir -p ../secrets && set -C && pbpaste > ../secrets/slack_webhook_url)
pbcopy < /dev/null
./dev notify test
```

The test reads `slack.webhook_url`, so add
`webhook_url = { file = "../slack_webhook_url" }` under `[slack]` first.

The file creation command refuses to overwrite an existing file. Treat the
webhook URL as a password. The test sends one fixed message with no model
call or service probes. Verify channel delivery and mobile push notifications
separately. A timeout can occur after delivery, so check the channel before
retrying.

## Independent check schedules

Each check runs immediately at startup. A check waits for its own previous
request to finish before starting its timer. The following example keeps
service health checks frequent and limits guide reads.

```toml
[checks]
interval = 300

[checks.jellyfin]
interval = 30

[checks.hdhomerun]
interval = 60

[checks.npm-proxy]
interval = 60

[checks.cloudflared]
interval = 60

[checks.pihole]
interval = 60

[checks.xmltv-file]
interval = 900

[checks.jellyfin-guide]
interval = 900
```

Every other check uses `checks.interval`. Any check name shown on the
dashboard can have its own `[checks.<name>]` table.

The Ubuntu MCP check authenticates and initializes a session independently
of the TV Guide export check. It uses the existing VM URL and token.
An unsuccessful handshake yields UNKNOWN. It cannot establish VM power
state. Both checks can open separate incidents during an MCP outage.
Use `checks.ubuntu-mcp.priority` to override its medium priority.

Every interval uses positive whole seconds. Unset or blank check overrides
inherit `checks.interval`. During pending and recovering incidents, `serve`
shortens the wait to at most 15 seconds for Jellyfin health and HDHomeRun,
30 seconds for Ubuntu MCP and export, and 60 seconds for each guide check. Set
`checks.confirmation_interval` to override those ceilings globally. Open
incidents return to the normal interval unless verifying a remediation.
The checks-only command uses normal intervals without incident tracking.

For example, a high-priority Jellyfin failure needs two failed samples.
With the settings above, detection typically takes up to 30 seconds for the
first sample plus 15 seconds for confirmation, plus request time. Loss of
visibility needs three samples. A guide check can take up to 15 minutes
to notice the first healthy sample after a scheduled Jellyfin import.

Each card shows its own interval and observation age. The 24 history
marks represent samples of that check, so the time spans vary by card.
A card becomes overdue 90 seconds after its next expected sample.

## Incident alerts

`serve` tracks incidents even with alerts off.
After testing Slack, update the settings file and restart.

```toml
[slack]
alerts = true
webhook_url = { file = "slack_webhook_url" }

[checks.jellyfin]
priority = "high"
```

Compose uses `/run/secrets/slack_webhook_url` inside the container. Keep one
poller per database. The bare checks-only command does not deliver alerts.
Slack is off by default. Disabling delivery clears pending notices on the
next poll. Enabling delivery does not retroactively page for already open incidents.

Set `priority` in a check's `[checks.<name>]` table, for example
`[checks.pihole] priority = "low"`. Each defaults to `medium`. Low, medium and high
require 4, 3 and 2 consecutive failures respectively, or 6, 4 and 3 unknowns.
See the [mixed thresholds](../ARCHITECTURE.md#check-lifecycle). At the default
hourly interval even a high priority failure takes two samples to open.

Slack gets the check name, priority when recorded, short incident ID,
UTC time, reason and typed measurements rendered by the application. Opening alerts suggest a
diagnostic step. Recovery notices include elapsed time and available
before-and-after measurements. No model call is required. Two consecutive
healthy samples confirm recovery. An unconfirmed delivery is retried on
later observations of that check up to three total attempts. Check server logs for failures.
Timeouts or restarts can produce duplicate messages. Alert thresholds do
not change the separate automatic investigation setting.

### Incident pages and Slack links

Select a service card with a pending, open or recovering incident to see its
timeline. The separate **Latest investigation** link opens the newest run
for that incident, including a run in progress. Both links disappear on resolution.


Set `clanker.dashboard_url` to the external HTTPS origin, for example
`https://incidents.example.org`. Omit paths, credentials and query strings.
Leave it blank to send plain alerts. Opening and recovery messages link to
the same `/incidents/<uuid>` page. The test notification has no incident link.

Forward the entire hostname to the dashboard with paths preserved. Protect
both `/incidents/*` and `/api/*` with the same access policy as the root.
Check that signing in from a private browser window returns to the requested
incident. A page view only reads SQLite. It cannot trigger a model run.

The timeline records check transitions and delivery outcomes from upgrade
onward. Provider acceptance does not confirm a phone notification. After
retention expires the link returns 404.

With Slack alerts enabled, a completed investigation also sends one report
notice after SQLite saves the result. The notice includes the short run ID,
the incident ID when linked and a **View investigation** link when the
dashboard origin is configured. The notice includes bounded findings,
recommended action and assessment when present. Long recommendations
stay on the dashboard to preserve their conditions. Restrict channel access
because report excerpts can contain operational details. A report
notice has one delivery attempt and does not resolve an incident. Skipped,
failed or inconclusive runs send no completion notice. Use `--no-notify`
on `serve` for dashboard testing or on `investigate` for an individual CLI run.

### Launch a manual investigation

Open an incident and select **Investigate**. Review the opening evidence,
optionally add trusted operator guidance and confirm. The report opens at
`/investigations/<uuid>` and refreshes while the agent runs. The incident
lists all linked runs, including failures. A report links back to its
incident. Pending observations are excluded until the incident opens.
The CLI also accepts `investigate "Check the guide" --incident-id <uuid>`.
Earlier investigations without an explicit link remain independent.

Local launches require the default loopback listener. Anyone with access
to that listener can start a run. For TrueNAS, configure these values in
the settings file to reuse the existing Cloudflare Access login.

```toml
[clanker]
dashboard_url = "https://incidents.example.org"
access_team = "example-team"
access_aud = "application-audience-tag"
```

Use the team name before `.cloudflareaccess.com` and the dashboard Access
application's Audience (AUD) tag. Both are identifiers. The dashboard server fetches
public signing keys over HTTPS and verifies the Access assertion on each
launch. Everyone allowed by that application can launch investigations.
Without the Access settings, non-loopback listeners only serve read operations.
Continue to restrict direct origin access, since reads still rely on ingress.
Keep `clanker.auto = false` for manual-only operation. Launches consume
model quota and share the CLI daily limit even if provider setup fails.

## Jellyfin access paths

Point `services.jellyfin.host`, `services.jellyfin.scheme` and
`services.jellyfin.port` at the direct LAN service. All
authenticated operations use that path. Optionally set `services.jellyfin.external_url`
to a bare HTTPS origin such as `https://media.example.org`. This adds a
separate Jellyfin HTTPS card, incident and `get_jellyfin_external_health` tool.
Set its interval and priority independently in `[checks.jellyfin-external]`. The probe reads /health without credentials or redirects.
A 5xx indicates a failing route. Inconclusive responses, redirects and
transport errors yield UNKNOWN. Local DNS may bypass the public tunnel.
Test the route from inside the deployed container and from the development host.

## Optional Jellyfin redeployment

All write grants default to disabled. Leave them disabled for read-only use.
With `clanker.auto = true`, the additional `clanker.allow_jellyfin_redeploy = true`
grant exposes a parameterless redeployment only on automatic Jellyfin
availability runs. TrueNAS recreates the Jellyfin app containers. This can
interrupt all clients. It does not upgrade apps or target other services.

Before enabling, confirm the configured Jellyfin host matches the NAS host,
the port serves the catalog app named `jellyfin`, and the API key sees all
users' sessions. Run `tools run get_jellyfin_playback` when idle, playing
and paused to validate the counts. No session details are returned.
A running, non-custom app, a fresh unhealthy response, zero occupied
sessions and no DVR recording in progress or starting within 30 minutes are
required. Paused or uncertain playback, unreadable DVR state, unreachable services
and ambiguous state require human intervention. The incident records
approval requirements. Supervised redeployment has its own grant below.
An idle observation expires after five seconds. A client could still start
playback between that observation and the redeployment.

The guide and availability grants share a 15-minute cooldown. Both use
the verification process below. Neither beta routing nor notification
suppression prevents writes.

## Optional autonomous guide refresh

Keep `clanker.allow_guide_refresh = false` to disable guide changes. Enabling
both this flag and `clanker.auto = true` on the server lets the model request
`refresh_jellyfin_guide` during an automatic Jellyfin guide investigation.
An existing open incident without a prior automatic attempt may qualify at
startup. CLI diagnostics, manual investigations and dashboard launches stay
read-only. Neither `--beta` nor `--no-notify` disables writes.

The tool selects the configured Jellyfin server's idle RefreshGuide task.
Check its task ID format (32 hex characters), trusted network path and API
permissions before enabling. Expect at most one request per incident and a
15-minute cooldown. A timeout consumes the attempt. Check the incident
timeline and task status before any manual follow-up. A 204 means accepted.
Only subsequent healthy guide samples resolve the incident. The model may
finish before the task does.

During an eligible investigation and pending verification, the affected
check waits at most 30 seconds between probes. Two healthy samples confirm
recovery without another model call. If the first sample at or after ten
minutes is healthy, allow the second sample to confirm it. A failing or
unknown sample after the deadline (or after an explicit rejection) makes
one linked read-only follow-up eligible. This run shares the daily limit,
requires automation, and can investigate or recommend next steps. It cannot
repeat the refresh. An unconfirmed response still consumes the attempt.
The deadline persists across restarts. Disable the grant and restart to revoke future
access. This cannot cancel a refresh already running.

## Jellyfin investigation tools

`config.load_tools()` builds four direct tools and an optional independent HTTPS probe. The
runtime adds XMLTV coverage and Ubuntu status, plus optional export logs.
The dispatcher checks each call against the explicit GuideReads policy.

- `get_jellyfin_health` reports timing, HTTP evidence and nullable health.
  Scheduled checks preserve UNKNOWN when inconclusive. Unrecognized response
  bodies are omitted, and only selected response headers can reach the tool.
- `get_jellyfin_guide_coverage` uses `services.guide.channels` and reports UTC end times
  and remaining hours. Missing listings have a null end and zero hours.
- `get_jellyfin_playback` counts sessions and those showing evidence of playback.
- `get_jellyfin_recordings` counts DVR recordings in progress, timers starting
  within 30 minutes including padding, and scheduled timers, with minutes until
  the next start. Either `/LiveTv/Timers` or in-progress recordings can report a
  recording. Titles, channels and IDs are never returned. Unrecognized timer
  states or zone-less times make the read fail instead of reporting idle.
  Restarting Jellyfin interrupts a recording, so recordings gate redeploys and upgrades.
- `get_jellyfin_refresh_status` reads scheduled task state, triggers and the
  last outcome. It omits free-form failure text and never starts a refresh.

Service failures appear as diagnostic data with a code and message. HTTP
failures also carry the numeric status. Dispatcher failures such as denied
access and an expired execution budget use the observation's error field.

## Local development

Commit `uv.lock` alongside dependency changes in `pyproject.toml`.
Docker and CI install from the lock. Keep `.venv/` local.

Run from this directory with Python 3.13 and uv.

```bash
uv sync --locked
uv run --locked python -m pytest
```

The agent suite uses local fixtures and simulated services. It needs no
homelab credentials or paid inference.

Start with [the contracts](clanker_on_call/tools/registry.py) and
[the scripted scenario](tests/scenarios/test_stale_guide.py). The scenario
replays two model turns by hand. It does not exercise a real agent loop.

### Local dashboard development

See the [React walkthrough](../frontend/README.md). The image builds React
from the repository root with `docker build -f agent/Dockerfile .`.
For local development run `npm run build` in frontend before starting
Starlette to serve the compiled UI, or use Vite for hot reload. When
frontend/dist is absent Starlette serves the original HTML dashboard.

For local dashboard development use a separate local database and disable
Slack delivery. Keep `clanker.auto`, `clanker.allow_guide_refresh`,
`clanker.allow_jellyfin_redeploy`, `clanker.vm_start_names` and
`clanker.maintenance_actions` at their defaults in `secrets/dev/clanker.toml`.

```bash
./dev serve --no-notify
```

This reads the configured systems and defaults to 127.0.0.1:8080 with
history in ./data. Keep this database separate from production. As with
disabled alerts, polling clears pending deliveries in the local database.

## Run existing checks

Only run these commands after configuring the target systems. They read the
local guide file and contact Jellyfin. The Ubuntu client contacts the configured MCP server.

```bash
CLANKER_CONFIG=../secrets/dev/clanker.toml uv run --locked python -m clanker_on_call.checks
./dev
```

The first command prints details once and exits 1 for any non-OK result.
The second polls until interrupted. Both commands are read-only.

## Configuration

Every setting lives in one TOML file organized by service. `CLANKER_CONFIG`
names the file and is the only environment variable the agent reads. Start
from [clanker.example.toml](clanker.example.toml), which lists every key with
its default. A missing key uses its default. Unknown keys and wrong types stop
startup naming the key, never its value. The file is read once per process,
so restart to apply changes. The Configuration page shows whether a settings
file is loaded.

Secrets never go in the file. A secret key takes a reference such as
`api_key = { file = "jellyfin_api_key" }`, relative to the file's directory or
absolute. A literal value is rejected. Keep the file and its secrets outside
version control.

| Key | Meaning |
| --- | --- |
| `services.jellyfin.host`, `services.jellyfin.api_key` | Required host and API key |
| `services.jellyfin.port`, `services.jellyfin.scheme` | Default to 8096 and http |
| `services.ubuntu.mcp_url`, `services.ubuntu.mcp_token` | MCP endpoint including /mcp and bearer token |
| `services.guide.xmltv_path` | Required only when `services.guide.include_xmltv` is true |
| `services.guide.channels` | Channel numbers |
| `services.guide.min_days` | Minimum coverage, default 1 |
| `checks.interval` | Fallback delay between observations in seconds, default 3600 |
| `checks.<check>.interval` | Optional per-check normal delay in seconds |
| `checks.<check>.priority` | `low`, `medium` (default) or `high` |
| `checks.confirmation_interval` | Optional maximum delay while pending or recovering |

`[limits]` sets the per-investigation ceilings.

| Key | Default |
| --- | ---: |
| `limits.max_turns` | 20 |
| `limits.max_calls` | 60 |
| `limits.deadline_seconds` | 600 |
| `limits.tool_timeout_seconds` | 30 |
| `limits.max_result_bytes` | 32768 |
| `limits.max_output_tokens` | 8192 per turn |

### Converting env files

`python -m clanker_on_call.migrate_env` converts dotenv files into a settings
file. It types each value, turns `*_FILE` secret paths into file references,
validates the result with the agent's parser and writes it with owner-only
permissions. It never opens secret files, and its report names settings
without printing values. Anything it cannot convert, such as a literal
secret, is listed for you to handle. It refuses to replace an existing file
unless `--force` is given, which keeps a `.bak` copy. From `agent/`:

```sh
uv run --locked python -m clanker_on_call.migrate_env \
  ../secrets/dev/infra.env ../secrets/dev/credentials.env ../secrets/dev/clanker.env \
  --output ../secrets/dev/clanker.toml
```

For a deployment configured through Compose environment lines, capture the
running container's environment. It holds file paths, not secret values. Use
`--relative-to` for the directory the settings file will live in.

```sh
ssh nas 'sudo docker exec <container> env' > ../secrets/prod/container.env
uv run --locked python -m clanker_on_call.migrate_env ../secrets/prod/container.env \
  --output ../secrets/prod/clanker.toml --relative-to /run/secrets
```

## Isolated Docker smoke test

From `agent/`, run `sh smoke-docker.sh` with Docker Desktop running.
It builds a local image for the current architecture and runs two successive
non-root containers with networking disabled. Unavailable probes are expected.
The test checks the dashboard, health route and SQLite persistence across
recreation, then removes the temporary containers and volume. It keeps the
local image. It writes a temporary settings file with dummy values, uses no homelab settings or
credentials and pushes nothing.

## Optional TrueNAS SCALE 24.10 diagnostics

Set `services.truenas.url` to the direct HTTPS origin including port,
`services.truenas.cert_sha256` to the verified leaf fingerprint (64 hex digits,
optionally colon-separated) and `services.truenas.api_key` to a file reference
such as `{ file = "truenas_api_key" }`. Leave the URL empty to disable this integration.
Treat the key as administrative. The upgrade preview uses a read-only POST. Optional Jellyfin redeploys and operator-approved Jellyfin catalog upgrades change app state.

The SHA-256 pin replaces CA, expiry and hostname checks for this connection.
Obtain it independently on the NAS console. On rotation, verify the new
fingerprint there, update the setting and restart the agent. A mismatch blocks
the request before authentication and produces UNKNOWN.

Run `doctor` to check readiness and authenticated inventory access.
System readiness is polled by default. Use `tools run get_truenas_apps` for app
states or `tools run get_truenas_app_updates` for upgrade flags. Both can
send app names and installed versions to the configured model during an
investigation. Neither checks for OS updates or performs upgrades.

From the agent directory, select an installed app or a known app job ID.
Replace the examples with values from the current inventory or job submission.

```sh
./dev tools run get_truenas_app_status --args '{"app":"jellyfin"}'
./dev tools run get_truenas_app_updates
./dev tools run get_truenas_app_update_details --args '{"app":"grafana"}'
./dev tools run get_truenas_job_status --args '{"job_id":123}'
```

Status includes container service names and states when available. Update
details request a catalog preview only when the app reports an upgrade.
Image-only updates may have no catalog preview. Treat any catalog changelog
as untrusted text. Up to 2,000 characters can reach the model. Job status
returns only the ID, method and state for supported app lifecycle jobs.
Verify recovery through service checks even when the job succeeds.

### TrueNAS virtual machines

With TrueNAS configured, `get_truenas_vms` and the `truenas-vms` check share
one selection policy. Each inventory read discovers guests through the pinned
TrueNAS API, independently of guest MCP connectivity.

```toml
[services.truenas]
vm_names = ["build", "media"]
vm_expect_running = ["media"]
```

Omit `services.truenas.vm_names` or set it to `*` for all VMs, including new guests.
A blank value also selects all. Otherwise use exact, comma-separated names.
With `services.truenas.vm_expect_running` unset or blank, each poll uses the current
TrueNAS autostart flag as the default running expectation. A comma-separated
list replaces that default for all selected guests. Set it to `@none` for
inventory only. A stopped or suspended guest fails the check only when
expected to run. Planned downtime can therefore trigger an alert. Missing
configured guests or invalid state or autostart data produce UNKNOWN.

Run `./dev tools run get_truenas_vms` to inspect the filtered inventory.
The model can see selected guest IDs, names, power states, autostart and expected-running
flags and missing names. The inventory tool is read-only.
All guests share one check and incident lifecycle.

### Optional TrueNAS VM startup

With `clanker.auto = true`, set `clanker.vm_start_names = "build,media"` to grant
startup for specific monitored guests. Leave blank to disable. Wildcards
are invalid. Clear the grant before planned downtime. Autostart alone
cannot distinguish a maintenance shutdown from a failure.

Only an automatic investigation of a confirmed VM failure can request
`start_truenas_vm`. The tool takes no arguments. TrueNAS must be ready and
exactly one expected guest must be down, stopped and on the grant list.
A fresh inventory must match the original name and ID. Suspended guests,
ambiguous failures and missing inventory require human review. No stop,
restart or power cycle is available.

One attempt is allowed per incident with a separate 15-minute VM cooldown.
The scheduler verifies that the same guest returns to RUNNING. MCP and
application readiness remain independent checks. Beta mode honors grants.

### Deployment and remediation notices

With Slack alerts enabled, the agent announces its version after every
configured check has reported once, whatever the results. The message counts
healthy checks, names any failing or unknown ones, and includes the automation
grants, release link and optional dashboard link. Set
`slack.notify_deploy = false` to opt out. Monitoring results cover services
only. Model access requires separate verification.

Deployment messages are off unless `slack.notify_deploy = true`. Production
settings should enable it. To try it in beta, enable it in
`secrets/dev/clanker.toml` with the beta webhook and alerts configured, then run
`./dev serve --beta`.

SQLite tracks production and beta versions separately. The first notice
has no previous version. Restarts on the same version are silent. Rolling
back to a version with this feature also announces the transition.
The notification service reserves one attempt before sending to avoid duplicate posts.
An interrupted or unconfirmed deployment notice is not retried.

After an automatic Jellyfin refresh or redeploy, monitoring sends a separate
remediation notice with the reason, request outcome, elapsed verification
time and incident link when configured. A later confirmed recovery can
follow an unverified result. Manual TrueNAS operations outside the incident
workflow are not tracked.

Run `./dev notify test-redeploy --beta` to send one labeled simulation to
the beta webhook. The command replays a failing Jellyfin check, simulated
request acceptance and recovery in temporary SQLite storage. It skips
inference, live service calls and dashboard links. Only Slack delivery is
live. Regular `serve --beta` changes notification routing and still uses
the configured infrastructure and action grants.

### Inspecting runtime configuration

The React dashboard’s **Configuration** page shows the selected model,
limits, Slack notification setting, diagnostics and effective automatic
actions. The notification setting does not verify delivery. The read-only
`GET /api/configuration` endpoint requires the same proxy protection as
the dashboard. Change settings in the deployment environment and restart
the agent to apply them.

### Historical context

Open an incident to compare it with up to seven earlier resolutions for
the same check and opening reason in the preceding 14 days. Links lead to
the earlier timelines. Three successive detections spaced 23–25 hours
apart flag a possible daily pattern.

Every check can show a same-time comparison after three sampled days.
Each day contributes the closest poll within 30 minutes of the first
detection's UTC time. Missing days are excluded. Unknown results count
separately. Recognized response times and guide coverage also show the
range and median for at least three comparable readings. Guide comparisons
require the same target and channel count. Channel membership can change.

Linked investigations receive this context automatically. Frequent failures
can still indicate a service problem. Recommendations may cover operational
changes, alert tuning and the warning time at risk. Configuration changes
require operator review. History retention limits the available evidence.

### Application maintenance

With TrueNAS configured, open **Maintenance** to review available catalog
and image updates. Discovery runs at startup and every six hours. A failed
scan retries after 15 minutes and leaves the last successful inventory visible.
Dashboard refresh rereads the stored inventory. The first 20 eligible catalog
updates in name order share a 45-second preview budget. Missing release notes
do not indicate a low-risk update. The page defaults to read-only access.

Optional Slack digests require both `slack.alerts = true` and
`slack.notify_app_updates = true`. Production uses a dedicated
`slack.app_updates_webhook_url` (Compose mounts
`/run/secrets/app_updates_slack_webhook_url`). Beta uses the beta Slack
webhook. The first enabled scan announces outstanding updates. Subsequent
digests cover changed versions or availability flags. Two successive image
changes with identical versions and flags cannot be distinguished. Delivery
is attempted once per change. Use `--no-notify` to suppress delivery.

### Upstream release review

Set `clanker.release_review` in the runtime environment and restart the server.

| Value | Behavior |
|---|---|
| `off` (default) | Use TrueNAS inventory and catalog notes only |
| `notes` | Fetch public GitHub notes for verified target versions |
| `assess` | Also request an advisory summary, urgency, rationale, evidence and breaking changes from the configured model |

Both opt-in modes disclose project and version requests to GitHub. The
application mapping covers Dozzle, Grafana, Sonarr, Radarr, SABnzbd, wger,
Glance and Jellyfin. Discovery compares installed and target application
versions after removing the matching TrueNAS catalog suffix. Custom apps,
unchanged application versions and unknown image targets skip upstream
lookup. Exact numeric tags with or without a leading v are eligible for both
published releases and pre-releases. Drafts are excluded. The target notes can omit changes from intermediate releases.

Assessment sends the public project, target version and release text to the
configured provider. It uses model quota independently of `clanker.auto`,
`--no-notify` and incident limits. Beta also uses real upstream and model
services when enabled. Each scan has a 90-second enrichment budget. Notes
over 16,000 characters use the first 12,000 and last 4,000 characters in
one assessment. The dashboard and Slack flag partial notes. SQLite limits
attempts to `clanker.daily_release_reviews` (default 8) per rolling 24 hours,
including failures, and caches
successful assessments for 30 days. Changed notes can trigger a new review.

Urgency and deployment risk are rated independently as high, medium, low
or unknown. A pre-release label alone does not establish urgency. The cited excerpt must occur
in the notes. Review the linked release before acting. Matching a quote
cannot establish local impact or the accuracy of every model claim.
Slack digests include available assessments at delivery time. A later
assessment alone does not trigger another notification.

#### Add GitHub repositories

The bundled [registry](clanker_on_call/repositories.toml) maps catalog names
to GitHub repositories. Set `clanker.release_registry_path` to a local TOML
file to add entries or replace individual defaults. For example, set
`clanker.release_registry_path = "../secrets/dev/repositories.toml"` in the local
infrastructure settings when running from agent/. Compose can read
`/run/secrets/repositories.toml` from the existing secrets mount.

```toml
[repositories]
example-app = "example-org/example-project"
```

Review ownership before adding an entry. Use the exact catalog name and
an owner/repository pair. Restart the server to reload. Existing numeric
version and published tag rules apply. Invalid registry files prevent startup
when review is enabled with TrueNAS configured.

The Maintenance page links attempted tags when lookup fails. Assessment
failures preserve the release link and notes. Log messages identify the
stage, application, target version and public tag links. Missing image
versions and unchanged application versions skip GitHub requests.

Deferred assessments distinguish the rolling daily limit from a 24-hour
retry cooldown for an unsuccessful review. Eligibility is the earliest
possible time. A subsequent scan must still find the update and have
capacity. Raising the daily limit does not clear a retry cooldown.

### Operator-approved maintenance

Leave `clanker.maintenance_actions` empty to disable execution. Select a
comma-separated subset of the following operations to show previews in
Maintenance. Every execution needs a fresh approval. Beta mode also targets
the configured hosts. Notification settings do not restrict maintenance.

| Grant | Scope | Verification |
|---|---|---|
| `jellyfin` | Running Jellyfin catalog app on the direct TrueNAS host, exact catalog target | Successful upgrade job, running target version, healthy API and authenticated session read |
| `redeploy` | Recreate the installed Jellyfin version for an open, failing API incident | Successful redeploy job, same running version, healthy API and authenticated session read |
| `security` | Trusted Ubuntu security candidates plus required dependencies disclosed in the preview | Installed package versions and export readiness |
| `all` | All eligible upgrades from trusted repositories, including third-party packages and new dependencies | Same package and export checks |
| `reboot` | Separate Ubuntu reboot when the guest reports a pending reboot | Changed boot ID and export readiness |

Use the local loopback dashboard or configure Cloudflare Access as for
manual investigations. Restrict the Access application to trusted operators.
Any admitted identity can approve enabled actions. Active and paused
playback, DVR recordings in progress or starting within 30 minutes, and
unreadable DVR state block both a Jellyfin upgrade and a redeploy.

Add `redeploy` to `clanker.maintenance_actions` to require approval for
Jellyfin redeployment. This takes precedence over `clanker.allow_jellyfin_redeploy`
on that agent. Disable the automatic grant on any other agent monitoring
the same host. An open Jellyfin availability incident prompts a Slack check
when interactive approvals are connected. Guide failures, external HTTPS
failures and unknown API health do not qualify. Approval rechecks the
incident, installed version, direct API failure and idle playback. Each
incident permits one submission. The `jellyfin` upgrade grant remains separate.
Other catalog apps and standalone image pulls remain read-only.

Ubuntu operations require the [separate guest listener](../ubuntu-mcp/README.md#optional-maintenance-listener).
Set `services.ubuntu.maintenance_url` to its HTTPS /mcp endpoint on the same hostname
as `services.ubuntu.mcp_url`. Set `services.ubuntu.maintenance_token` to the separate credential
(Compose uses `/run/secrets/ubuntu_maintenance_token`). For a private CA,
set `services.ubuntu.maintenance_ca_path` to its PEM file inside the agent container.
An empty guest allowlist permits previews without issuing an approval ID.
The export timer must be active, the share mounted and the last export
successful and idle. Updates can restart services. Monitoring continues
during maintenance and may generate incidents.

Dashboard previews expire after five minutes. Delivered Slack requests have no time limit. Review the exact changes before approval.
A blocked decision requires a new preview. Check the host directly after
a failed or unconfirmed operation before attempting further changes. The
inventory follows its normal six-hour scan interval. Activity tracks
verification separately. There is no automatic rollback or retry.

### Maintenance availability

The dashboard links each actionable plan to its resource card. The Ubuntu
guest appears under Virtual machines even without TrueNAS inventory.
Preview-only plans stay on the card. Jellyfin upgrades appear under
Applications. Open the matching availability incident to review a redeploy.
Background checks run every 15 minutes even with Slack disabled. Each
review fetches a fresh plan and each approval repeats the safety checks.

### Slack maintenance approvals

Clanker on Call checks for actionable maintenance when Slack connects at
startup and every 15 minutes afterward. Each eligible scope gets a Slack
message when its plan first appears or changes. SQLite remembers delivery
across restarts. Rejecting a plan silences that unchanged plan until it
clears or changes. Discovery never executes maintenance.
Approvals are off by default. This is independent of incoming webhook alerts.
`--no-notify` disables the interactive connection as well. The authenticated
dashboard remains an alternative decision channel. Enabling Slack delegates
decision authority for automatic and manually shared previews to one Slack
member. Keep the channel private. App names, versions and counts are visible
to channel members. The detailed plan opens for the authorized member only.

1. Create a dedicated Slack app from [the beta manifest](config/slack-approvals.yaml).
   Install it in the workspace, enable interactivity and Socket Mode, and
   invite the bot to the intended channel. The bot needs only `chat:write`.
   No inbound callback or Cloudflare Access exception is required.
2. In Basic Information generate an app-level token with `connections:write`.
   Store that token (`xapp-`) and the installed bot token (`xoxb-`) in separate
   private files and reference them as `bot_token` and `app_token` under
   `[slack.beta_approvals]` (or `[slack.approvals]` for production).
   Keep tokens out of Git, chat and Actions.
3. Copy the workspace ID (T), app ID (A), channel ID (C or G) and approver
   member ID (U or W) into the same table as `team_id`, `app_id`,
   `channel_id` and `user_id`.
   Set `slack.beta_approvals.enabled = true` and start `./dev serve --beta`.
   Beta uses only `[slack.beta_approvals]`. Run one receiver per app. For production
   create a separate Slack app, remove the beta prefix from settings and mount
   `slack_approval_bot_token` and `slack_approval_app_token` under `/run/secrets`.
4. Look in the approval channel for eligible actions. Preview-only scopes
   stay silent. The dashboard also supports **Send to Slack** for manual
   previews. Test **Review plan** and **Reject** first on a test
   system. Beta can change real infrastructure when execution is granted.
   Large plans exceeding the modal budget trigger a notice and require dashboard review.
   The original Slack buttons remain available until a decision or a change in the plan.

**Review plan** opens a Slack modal. The impact label is a deterministic
estimate covering driver, kernel, reboot and service restart risks. It does
not establish that maintenance is safe. **Approve** requires confirmation.
A decision retires matching requests in the same agent database, even
when the dashboard and Slack created separate previews. A changed plan
or confirmed disappearance of an update supersedes the old request.
Approval always rechecks the exact plan and current service conditions.
A new version requires a separate approval. Reboot requires its own decision. The original Slack
message updates with the result. If a click or delivery is uncertain,
check dashboard activity before starting a new request.

Slack references — [Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/),
[posting cards](https://docs.slack.dev/reference/methods/chat.postMessage/),
[interactive modals](https://docs.slack.dev/reference/methods/views.open/).

For a connection test, leave `clanker.maintenance_actions` empty. Start
`./dev serve --beta` with beta Slack approvals enabled. Look for
`Slack approvals connected · Beta · connection only` or open Configuration
and check Slack approval connection. This verifies Socket Mode without
granting maintenance access. It does not test channel delivery.
