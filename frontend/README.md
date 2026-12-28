# Clanker on Call dashboard

The React dashboard uses Starlette for application data and authorization.
The production image serves the compiled frontend and API on one port.
No model or homelab credentials belong in the frontend.

## Run locally

From this directory with Node 24 and npm:

```sh
npm ci
npm run dev
```

Open the loopback URL printed by Vite. It forwards the status, incident,
launch and investigation endpoints to Starlette on 127.0.0.1:8080. It
preserves Host and Origin so the backend can check the browser origin.
Keep Vite local. Without Starlette the dashboard reports that status
is unavailable. To use real services, follow the
[agent development instructions](../agent/README.md#local-dashboard-development)
and start the dashboard server in another terminal. The server polls
the configured systems. A confirmed investigation uses model quota even
when automatic investigation is off.

## Follow a service card through the code

1. In `src/main.tsx`, BrowserRouter owns navigation and QueryClientProvider
   makes one cache available to the component tree.
2. `src/useSnapshot.ts` describes the API. The path is the query key.
   Each active query polls every ten seconds while the tab is in focus.
   Changing pages cancels unused requests. Refresh invalidates the cache.
3. `src/App.tsx` reads the shared snapshot once and chooses a route.
   Overview uses two independent stacks for four services on desktop and a single
   column on phones. Other service counts use up to three balanced columns.
   Old `/services` links redirect to Overview.
   Overview derives counts from observations. A pending incident can
   exist even when the latest sample is healthy.
4. `src/serviceGroups.ts` groups configured checks and derives a summary
   from fresh samples. Unmapped checks retain their own card.
   `src/components/Services.tsx` renders each child as a CheckRow keyed
   by check name. Expansion belongs to that row. Replacing the server
   snapshot leaves expansion intact while the row stays mounted. The
   history strip draws slots 23 through 0 because slot 0 is newest.
5. `src/display.ts` handles time and status calculations. A check without
   a sample is waiting. An overdue result takes precedence over its old
   status. Times from samples and runs use Unix seconds. Incident dates
   use ISO strings.
6. `IncidentPage.tsx` and `InvestigationPage.tsx` load by UUID. A Slack
   link can reach a record outside the overview window. Opening a dialog
   generates a request ID. Only confirming sends a POST. Retrying the
   same submission reuses its ID so the backend can reject duplicates.
   Evidence is rendered as text and native details elements.

## Verify without infrastructure

```sh
npm run lint
npm run build
npm test
```

The browser suite serves the built bundle on a separate loopback port,
intercepts API requests and uses synthetic records. Local tests use
installed Chrome. CI installs Chromium. Rebuild before testing edits.
For a manual preview of the compiled app with Starlette, build first,
then restart the agent server. Vite preview alone does not start the agent.

From the repository root, `sh agent/smoke-docker.sh` tests the complete
image with isolated storage and no runtime network. The Docker build uses
the repository root as context and the root .dockerignore allowlist.

## Service logos

The PNGs in `src/assets/services` come from
[Dashboard Icons](https://github.com/homarr-labs/dashboard-icons/tree/main/png)
(jellyfin, truenas, ubuntu-linux and hdhomerun). The marks belong to their
respective owners. Vite bundles them locally. Each image has empty alt text
because the adjacent heading names the service.

## Configuration

Open `/configuration` to inspect runtime settings and limits. In
`src/components/ConfigurationPage.tsx`, the shared snapshot supplies
effective automatic action permissions. A separate query loads the settings
and registered diagnostic names only while this page is mounted. Expand a
service to see its tool names. All controls on this page are for viewing.

## Documentation screenshots

From this directory, run `npm run build` and then `node screenshots.mjs`
with Chrome installed. The script previews the compiled app on loopback
port 5197, intercepts API requests with illustrative data and writes four
PNGs to `docs/screenshots/`. It does not need a running agent.
