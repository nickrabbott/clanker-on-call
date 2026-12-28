# Builds and releases

Each stable release publishes a multi-platform container image for TrueNAS
SCALE (`linux/amd64`) and local development (`linux/arm64`). Versioned tags
identify deployment and rollback targets.

[Clanker on Call CI](.github/workflows/clanker.yml) checks pull requests targeting
`main` and pushes to `main`, including documentation changes. It runs lint,
the React build and Playwright flows, both Python suites, Compose validation and an isolated AMD64 smoke test.
No homelab secrets or model credentials belong in GitHub Actions.

1. After checks pass on main, create a GitHub Release from the tested commit.
   Use a new tag such as `vX.Y.Z`. Publishing a stable release reruns verification
   before publishing the image. Prereleases only run checks.
2. Wait for the publish job. Check both platforms in its summary and confirm
   the GHCR package is private. Record the image index digest and previous
   deployment reference before upgrading. A release can exist even if CI fails.
3. Give TrueNAS pull access to the private package using its registry settings.
   Keep registry credentials out of Compose. Set `AGENT_IMAGE` to
   `ghcr.io/nickrabbott/clanker-on-call:<release-tag>` or pin the index with
   `ghcr.io/nickrabbott/clanker-on-call@sha256:<digest>`.
4. Apply the [TrueNAS deployment steps](agent/README.md#deploy-on-truenas)
   manually. Check the dashboard and persistent history. Roll back by restoring
   the previous image reference and redeploying with the same dataset mounts.
   Check schema compatibility before rolling back across database changes.

Each published image also gets a `sha-<full commit SHA>` tag. No floating
`latest` tag or automated NAS rollout is configured.
