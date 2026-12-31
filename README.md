# Clanker on Call

Clanker on Call is a self-hosted incident response agent for my homelab.

The application monitors services and tracks incidents in SQLite. A single
agent investigates failures. The dashboard links each incident to its
diagnostic evidence, remediation attempts and recovery status.

## Dashboard

The overview groups checks by service. In this example, Jellyfin responds
normally while its guide falls below the coverage target. The investigation
compares the imported listings with the source file.

![Overview showing a degraded Jellyfin guide and a healthy export](docs/screenshots/overview.png)

<details>
<summary>See the investigation and its supporting evidence</summary>

![Investigation findings and the five diagnostic calls behind them](docs/screenshots/investigation.png)

</details>

<details>
<summary>See incident alerts, an investigation and a recovery in Slack</summary>

![Slack alert opening an incident for the proxy with its response time](docs/screenshots/slack-incident-open.png)

![Slack recovery notice with readings at opening and recovery](docs/screenshots/slack-incident-resolved.png)

An automatic investigation of a short guide, with a guide refresh request and its findings:

![Slack guide incident followed by a completed investigation report](docs/screenshots/slack-investigation.png)

</details>

Dashboard screenshots use illustrative data. [Dashboard development guide](frontend/README.md)

## What it watches

Each service has its own checks, a dashboard card and read-only diagnostics
for investigations. Readings carry units and targets.

- **Media:** Jellyfin health and its HTTPS route, live TV guide coverage, DVR
  recordings and playback, HDHomeRun tuners and Calibre-Web
- **Storage and compute:** TrueNAS readiness, ZFS pools and virtual machines,
  plus Ubuntu host health and its scheduled guide export
- **Network:** Nginx Proxy Manager, Cloudflare Tunnel and Pi-hole
- **Observability:** Grafana and Loki

The [TV guide pipeline](docs/tv-guide-pipeline.md) shows how independent checks
narrow down where a short guide comes from.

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
dashboard has no built-in authentication. The Ubuntu MCP server can start exports
with the same token used for reads. The agent calls only its diagnostic reads.
All settings live in one TOML file, with secrets kept in separate files.

[Architecture](ARCHITECTURE.md) · [Agent and deployment](agent/README.md) ·
[Ubuntu MCP](ubuntu-mcp/README.md) · [Builds and releases](RELEASING.md)

## License

[MIT](LICENSE)
