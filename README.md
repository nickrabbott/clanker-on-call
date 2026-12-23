# Clanker on Call · v0

A self-hosted autonomous incident response agent for my homelab.

I’m building Clanker to learn how to write an agent from scratch and to
give myself a hand when something breaks at home. I want to open my phone,
see what Clanker checked, and decide whether I need to step in.

## First Watch · The TV guide

I started with a question that sounds simple. If Jellyfin runs out of guide
listings, where did the pipeline break?

```mermaid
flowchart LR
    H[HDHomeRun Flex 4K] -->|Device authorization| U[Scheduled export on Ubuntu]
    G[HDHomeRun guide service] -->|Listings| U
    U -->|Writes XMLTV over NFS| T[TrueNAS SCALE dataset]
    T -->|Scheduled import| J[Jellyfin Live TV]
```

A successful export tells me the job finished. It takes a separate check
to see how far into the future the file has listings, and another to see
what Jellyfin actually imported. During development, a stale copy of the
file on my Mac led Clanker to suspect an upstream problem. Now I can disable
that check when the live dataset is unavailable, and Clanker reports the
gap in its evidence.

One process polls the services, records results in SQLite and serves the
dashboard. I’ve tested manual ChatGPT investigations on my Mac. Anthropic
also supports manual runs and is currently the only option for automatic
investigations.

**[Deploy the agent](agent/README.md#deploy-on-truenas)** · [Architecture](ARCHITECTURE.md) ·
[Ubuntu MCP](ubuntu-mcp/README.md)

The [Ubuntu MCP server](ubuntu-mcp/README.md) also supports starting an
export. Its shared token grants that permission even though the agent only
requests reads. The dashboard starts empty
and has no built-in authentication. Keep it behind your private ingress.
Paid inference, export log access and automated investigation are off by
default. The agent has no remediation tools. The development CLI supports a
[manual Slack delivery test](agent/README.md#test-slack-delivery). Server
polling supports [opt-in incident alerts](agent/README.md#incident-alerts).

## Builds and releases

I publish releases so I can deploy a specific image to my TrueNAS SCALE
server and return to a known version if an upgrade goes wrong. I use the
ARM64 image on my Apple Silicon Mac and the AMD64 image for TrueNAS.
Release names like *First Watch* mark milestones in my homelab. The version
tag identifies the image I deploy.

[Clanker CI](.github/workflows/clanker.yml) checks pull requests targeting
`main` and pushes to `main`, including documentation changes. It runs lint,
both Python suites, Compose validation and an isolated AMD64 smoke test.
No homelab secrets or model credentials belong in GitHub Actions.

1. After checks pass on main, create a GitHub Release from the tested commit.
   Use a new tag such as `v0.2.0`. Publishing a stable release reruns verification
   and then publishes Linux AMD64 and ARM64 images. Prereleases only run checks.
2. Wait for the publish job. Check both platforms in its summary and confirm
   the GHCR package is private. Record the image index digest and previous
   deployment reference before upgrading. A release can exist even if CI fails.
3. Give TrueNAS pull access to the private package using its registry settings.
   Keep registry credentials out of Compose. Set `AGENT_IMAGE` to
   `ghcr.io/nickrabbott/clanker-on-call:v0.2.0` or pin the index with
   `ghcr.io/nickrabbott/clanker-on-call@sha256:<digest>`.
4. Apply the [TrueNAS deployment steps](agent/README.md#deploy-on-truenas)
   manually. Check the dashboard and persistent history. Roll back by restoring
   the previous image reference and redeploying with the same dataset mounts.
   Check schema compatibility before rolling back across database changes.

Each published image also gets a `sha-<full commit SHA>` tag. No floating
`latest` tag or automated NAS rollout is configured.

## License

[MIT](LICENSE)
