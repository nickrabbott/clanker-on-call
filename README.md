# Clanker on Call

Clanker on Call is a self-hosted incident response agent for my homelab.

The project explores agent architecture from first principles. When a service
breaks, the dashboard shows what Clanker checked, what it found and whether
someone needs to step in.

## Dashboard

The overview groups checks by service. In this example, Jellyfin responds
normally while its guide falls below the coverage target. The investigation
compares the imported listings with the source file.

![Overview showing a degraded Jellyfin guide and a healthy export](docs/screenshots/overview.png)

<details>
<summary>See the investigation and its supporting evidence</summary>

![Investigation findings and the five diagnostic calls behind them](docs/screenshots/investigation.png)

</details>

Screenshots use illustrative data. [Dashboard development guide](frontend/README.md)

## The TV guide

If Jellyfin runs out of guide listings, where did the pipeline break?

```mermaid
flowchart LR
    H[HDHomeRun Flex 4K] -->|Device authorization| U[Scheduled export on Ubuntu]
    G[HDHomeRun guide service] -->|Listings| U
    U -->|Writes XMLTV over NFS| T[TrueNAS SCALE dataset]
    T -->|Scheduled import| J[Jellyfin Live TV]
```

A successful export confirms the job finished. Clanker separately checks
how far into the future the XMLTV listings extend and what Jellyfin actually
imported. If the file has two days of listings but Jellyfin has only a few
hours, the next place to look is Jellyfin’s scheduled refresh.

## How Clanker responds

Clanker polls the tuner, Ubuntu export, XMLTV file and Jellyfin. It tracks
each check in SQLite and distinguishes a reported failure from a check that
couldn’t reach its target. Each check’s priority determines how many
consecutive problems open an incident. Slack can announce both the opening
and the confirmed recovery.

Investigations are read-only by default. Separate opt-in grants allow a
guide refresh for a guide incident or a playback-gated TrueNAS redeployment
for a Jellyfin availability incident.
The dashboard shows the evidence it collected, its assessment and the
actions it recommends. The operator decides whether to intervene.
Monitoring and Slack alerts work without a model.

Clanker runs on TrueNAS SCALE behind private ingress because the dashboard
has no built-in authentication. The Ubuntu MCP server can start exports
with the same token used for reads. Clanker exposes only the Ubuntu read operations.

[Architecture](ARCHITECTURE.md) · [Agent and deployment](agent/README.md) ·
[Ubuntu MCP](ubuntu-mcp/README.md) · [Builds and releases](RELEASING.md)

## License

[MIT](LICENSE)
