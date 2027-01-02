# Clanker on Call

Clanker on Call is a self-hosted incident response agent for my homelab.

It watches every service, opens incidents when checks fail and triages them
the way an on-call engineer would: it reads logs, metrics, service APIs
and configuration across the whole lab, follows the evidence from one system
to the next and writes up what happened, why, and what to do about it. It can
also investigate anything a person asks. Investigations read everything and
change nothing, apart from a few recovery actions enabled one at a time.

The dashboard links each incident to its evidence, remediation attempts and
recovery status. Slack carries alerts and conclusions.

## Dashboard

The overview groups checks by service. In this example, Jellyfin responds
normally while its guide falls below the coverage target. The investigation
follows the guide from the export on the VM to Jellyfin's refresh task and its
log, and explains where the gap starts.

<p><a href="docs/screenshots/overview.png"><img src="docs/screenshots/overview.png" alt="Overview showing a degraded Jellyfin guide and healthy checks across the homelab" width="600"></a></p>

<p><a href="docs/screenshots/investigation.png"><img src="docs/screenshots/investigation.png" alt="An investigation's conclusion, narrative and recommended steps beside the reads behind them" width="600"></a></p>

Any question can start an investigation from the Investigations page. Manual
investigations, started by a person, are always read-only.

<p><a href="docs/screenshots/investigations.png"><img src="docs/screenshots/investigations.png" alt="Investigations page with a launcher, preset prompts and manual and incident-driven runs" width="600"></a></p>

Dashboard screenshots use illustrative data. Select an image to open it at full size.

## Slack

Alerts carry the reading that opened the incident and, on recovery, the
reading that closed it. Investigation reports follow with the conclusion, its
confidence and the first recommended step.

<p>
<a href="docs/screenshots/slack-incident-open.png"><img src="docs/screenshots/slack-incident-open.png" alt="Slack alert opening an incident for the proxy with its response time" width="49%" align="top"></a>
<a href="docs/screenshots/slack-incident-resolved.png"><img src="docs/screenshots/slack-incident-resolved.png" alt="Slack recovery notice with readings at opening and recovery" width="49%" align="top"></a>
</p>

<p>
<a href="docs/screenshots/slack-investigation.png"><img src="docs/screenshots/slack-investigation.png" alt="Slack guide incident followed by a completed investigation report" width="70%" align="top"></a>
</p>

[Dashboard development guide](frontend/README.md)

## What it watches

Each service has its own checks, a dashboard card and read-only diagnostics
for investigations. Readings carry units and targets.

- **Media:** Jellyfin health and its HTTPS route, live TV guide coverage, DVR
  recordings and playback, HDHomeRun tuners and Calibre-Web
- **Storage and compute:** TrueNAS readiness, ZFS pools and virtual machines,
  plus Ubuntu host health and its scheduled guide export
- **Network:** Nginx Proxy Manager, Cloudflare Tunnel and Pi-hole
- **Observability:** Grafana, Loki and Prometheus, and whether logs and
  metrics are still arriving

The [TV guide pipeline](docs/tv-guide-pipeline.md) shows how independent checks
narrow down where a short guide comes from.

## How investigations work

An investigation is a loop: the model reads, the application runs each read
and returns the result, and the model reads again until it can explain the
incident. It can read:

- **The Ubuntu VM:** the journal, systemd units, logs and configuration,
  directory sizes, packages, processes, resource pressure, network and mounts
- **Logs and metrics:** any Loki or Prometheus query over the last 30 days,
  covering every TrueNAS app's container output and the VM's metrics
- **Services:** TrueNAS, Jellyfin, Grafana, Nginx Proxy Manager and Pi-hole
  through their own APIs
- **The map:** operator-written notes on what runs where, what depends on what
  and where evidence lives

Every read is read-only by construction. Several of these APIs perform actions
in response to GET requests, so each service's allowed reads are a reviewed list built
from its own API description. Anything else is refused before a request is
sent. Secret values are redacted, results are bounded, and log text is
treated as evidence, never as instructions.

Reports tell the story of the incident with each claim tied to the reads that
support it, and the application checks those citations before accepting a report.

## Incident handling

Each check records a healthy, failing or unknown result. An unreachable
target produces an unknown result. Check priority determines how many
consecutive failures or inconclusive results open an incident. Slack
notifications cover incident opening and confirmed recovery.

Investigations are read-only by default. Separate opt-in grants allow a
guide refresh for a guide incident or a TrueNAS redeployment for a Jellyfin
availability incident, which waits for idle playback and no DVR recording.
The scheduler verifies recovery independently of the model. Monitoring
and Slack alerts continue when inference is unavailable.

Clanker on Call runs on TrueNAS SCALE behind private ingress because the
dashboard has no built-in authentication. Launching investigations from the
dashboard requires loopback access or Cloudflare Access. The Ubuntu MCP server can start exports
with the same token used for reads. The agent calls only its diagnostic reads.
All settings live in one TOML file, with secrets kept in separate files.

[Architecture](ARCHITECTURE.md) · [Agent and deployment](agent/README.md) ·
[Ubuntu MCP](ubuntu-mcp/README.md) · [Builds and releases](RELEASING.md)

## License

[MIT](LICENSE)
