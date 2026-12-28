# Builds and releases

Versioned releases simplify TrueNAS SCALE deployments and make it easy to
roll back to a known image. Each release includes an AMD64 build for the
TrueNAS server and an ARM64 build for development on an Apple Silicon Mac.

[Clanker CI](.github/workflows/clanker.yml) checks pull requests targeting
`main` and pushes to `main`, including documentation changes. It runs lint,
the React build and Playwright flows, both Python suites, Compose validation and an isolated AMD64 smoke test.
No homelab secrets or model credentials belong in GitHub Actions.

1. After checks pass on main, create a GitHub Release from the tested commit.
   Use a new tag such as `vX.Y.Z`. Publishing a stable release reruns verification
   and then publishes Linux AMD64 and ARM64 images. Prereleases only run checks.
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
