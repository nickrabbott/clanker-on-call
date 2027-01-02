# Architecture

The application controls the incident lifecycle, including escalation and
recovery verification. Each investigation uses a short-lived model session.
Escalation remains available if inference fails.

## Runtime architecture

Compose runs one ASGI app with an independent scheduler. Each fresh
observation is written to SQLite. Optional automatic investigations use the confirmed
incident ID. A manual CLI shares the same admission limit
and history. Each accepted investigation creates one fresh provider session.
Anthropic remains the default. The ChatGPT adapter replays Responses
items and correlated tool outputs in memory. Both providers pass proposed
actions to the same policy and dispatcher. OAuth credentials live separately
from SQLite and never enter the model context. The ChatGPT preview only
allows checking output usage after each turn, before dispatch.
Only the server process exposes a dashboard. The bare
Python module still supports the original checks-only mode. Server polling
supports opt-in Slack alerts. External alert ingestion remains future work.

The standalone `doctor` and `tools run` commands share the same tool factories,
GuideReads policy, argument validation, dispatch and limits. They never create
a model session. Lazy client construction lets one integration run independently
when another lacks configuration. Only doctor tests history storage.

## Intended flow

```mermaid
flowchart TD
    A[Manual submission, check or future webhook] --> B[Incident manager]
    B --> C[Open or update incident]
    C --> D[Bounded investigation]
    D --> E[Build context]
    E --> F[Model session]
    F -->|Requested tools| G[Dispatcher]
    G --> H{Valid and authorized?}
    H -->|Yes| I[Tool and service client]
    H -->|No| J[Sanitized observation]
    I --> J
    J --> D
    F -->|Report or early stop| K[Outcome]
    D -->|Deadline or budget| K
    K --> L[Application records evidence and escalates as needed]
    L --> M[Independent recovery check]
    M -->|Healthy| N[Close incident]
    M -->|Unresolved| B
```

The last edge represents a later monitoring event subject to retry limits.
It must never create an unbounded immediate reinvestigation loop.

## Component map

Paths below are relative to `agent/clanker_on_call/`.

| Component | Responsibility and status |
| --- | --- |
| `__main__.py`, `config.py` | Current polling entry point, environment settings, check wiring and validated limits |
| `monitoring/checks/` | Existing synchronous Check protocol, runner, health, export and guide checks |
| `monitoring/measurements.py` | Typed measurements with units, optional targets, storage codec and display |
| `services/` | Jellyfin and optional HDHomeRun discovery reads over HTTP, XMLTV reader and Ubuntu MCP reads. Keep protocol details here. |
| `incidents/models.py` | Stable incident identity, timestamps, initial check evidence and application-owned state |
| `incidents/policy.py` | Resolve low, medium or high criticality into validated per-check thresholds. |
| `incidents/lifecycle.py`, `incidents/store.py` | Pure transitions and durable per-check state, written with each poll snapshot |
| `agent/models.py` | Model session protocol, context, turn, report and investigation outcome contracts |
| `agent/context.py`, `prompts/oncall.md` | Bounded incident context and trusted instructions |
| `agent/loop.py` | Bounded investigation. Owns cumulative budgets and model/tool iteration. |
| `providers/provision.py` | Operator-only SSH provisioning for a separate NAS session. Never registered as an agent tool. |
| `providers/chatgpt.py`, `providers/openai.py` | Local ChatGPT plan sign-in, session renewal and Responses API investigations |
| `providers/anthropic.py` | Session adapter for SDK-specific messages, tool schemas, stop reasons and token accounting |
| `tools/registry.py` | Tool protocol, schemas, read registry type, calls and observations |
| `tools/dispatcher.py` | The single execution boundary for model-requested operations. |
| `policies/permissions.py` | Read grants, run-scoped Jellyfin grants and deny-all policy. |
| `runtime.py`, `history.py` | Monitoring coordination, admission limit and SQLite history |
| `monitoring/scheduler.py` | Per-check timing, concurrency and adaptive confirmation intervals |
| `web.py`, `dashboard.html`, `dashboard_access.py` | Incident and report views, manual launch authorization |
| `notifications/` | The application supplies a title and body to a NotificationProvider. SlackWebhook delivers one message to its configured channel. |

The explicit `notify test` command and opt-in server polling use Slack.
Neither the model nor diagnostic tools choose
destinations or send messages. Acceptance by Slack does not confirm phone
delivery. Incident triggers, suppression and retries belong to the application.


## Scheduling

One scheduler owns one async task per check. Each worker runs its synchronous
probe in a thread and returns to the event loop to persist a single fresh
observation. The resulting incident state determines the next delay. Pending
and recovering checks use a shorter confirmation interval. Sleeping uses
monotonic time, while history uses UTC. Restarting starts fresh checks
immediately and preserves incident streaks. Missed ticks never queue up.

Only fresh samples advance incident state or wake notification retries for
that check. The snapshot fingerprint summarizes observed failures only after
every check reports once. Automatic admission is independent of this summary.

## Measurements

A check returns a `Reading` with a health flag, a display summary and typed
measurements. Each `Measurement` has a key, a finite value, a unit and an
optional target with a direction (`min` or `max`). The health flag stays
authoritative. A target describes the threshold but never decides health
on its own. The older `(healthy, summary)` tuple remains valid and carries
no measurements. A reading can also carry a condition, the service's own
classification from a closed vocabulary (Healthy, Degraded or Unhealthy).
Jellyfin supplies one. An invalid measurement or condition makes the check UNKNOWN.

Samples store measurements and condition in the snapshot JSON, and state-change
events store them in `incident_events`. UNKNOWN samples store none.
Readings compare only when key, unit and target match. A check lists its
headline reading first. Recurrence compares that headline value, and Slack renders
the condition followed by measurements, such as "Degraded · Response time
950 ms", instead of forwarding service text. Rows
written before typed measurements fall back to fixed legacy summary patterns
until history retention removes them.

## Check lifecycle

An `Incident` is the current input to a single investigation. A `CheckIncident`
tracks one check across samples. The caller provides the UUID and observation
time. An unsuccessful check begins pending. A healthy sample clears a pending
problem. After opening, consecutive healthy samples confirm resolution.
Failure or lost visibility during recovery returns the same incident to open.

| Criticality | Failures | Unknowns | Any consecutive non-OK | Healthy to resolve |
| --- | ---: | ---: | ---: | ---: |
| Low | 4 | 6 | 8 | 2 |
| Medium (default) | 3 | 4 | 6 | 2 |
| High | 2 | 3 | 4 | 2 |

Specific streaks take precedence over the mixed fallback. The opening reason
records the original evidence. The latest status can change independently.
Investigation and escalation are separate decisions. With automation enabled,
a fresh open observation can reserve a linked run using a unique request ID
derived from the incident ID. The reservation precedes provider sign-in.
Busy and quota-blocked incidents remain eligible on later open samples.
An accepted attempt, including an authentication error, suppresses repeats
while its reservation is retained. Manual retries remain available.

One server poller writes each snapshot, lifecycle and pending Slack event in
one SQLite transaction. A separate task claims delivery attempts before doing
network I/O. Only initial opening and confirmed resolution generate alerts.
An interruption after Slack accepts a message but before SQLite records it
can cause a duplicate. New openings supersede stale recovery retries.
Resolved incidents follow history retention. Active ones survive restarts.
Polling snapshots also follow `CLANKER_HISTORY_DAYS`. The dashboard reads
24 recent samples per check and lists all active and 20 recently resolved incidents.
SQLite stores redacted check transitions and delivery outcomes separately
from the rolling samples. Each incident UUID identifies a detail page
and JSON endpoint. Slack links use the configured HTTPS origin exclusively.
The ingress must authenticate all paths, including direct links and the API.

The only dashboard action is a JSON POST to
`/api/incidents/<uuid>/investigations`. The server checks the exact browser
origin and requires a loopback listener and peer or a validated Cloudflare
Access application assertion. Reading any page is free of model calls.
SQLite links each new run to its incident in the same transaction that
reserves the daily slot. A unique request ID rejects replayed submissions.
The server starts work after returning the report URL identifier. A restart
can interrupt a run. It never automatically replays a manual request.
When Slack is enabled, completed reports trigger a single notification attempt
after persistence. The application sends identifiers, bounded report excerpts
and an optional report link. Incident alerts use selected check measurements.
The execution timeline and raw tool payloads stay out of notifications.
Delivery failures leave both the saved report and incident state unchanged.

## One investigation

1. Start with one Incident and create a fresh Model session. Share service
   clients where practical. Never reuse conversation history across incidents.
2. Supply trusted instructions separately from incident evidence. Include
   only authorized tool specs in the tool catalog. Each adapter appends a new result once to
   its in-memory history and resends the relevant history on later turns.
3. A Turn contains either a batch of ToolCalls or a terminal Outcome.
   Account for all calls in a batch and all model usage, including retries.
   Bound wall time with a monotonic deadline. A per-call timeout cannot extend
   the incident deadline. Blocking clients also need native I/O timeouts.
4. For each request, look up the explicit registry entry, validate against
   its Arguments model and check the tool name against the active policy.
   Configured clients determine the target services. Reject missing
   grants, malformed arguments and unknown tools. Never expose generic MCP
   dispatch, arbitrary shell, unrestricted queries or arbitrary destinations.
5. Convert results and failures into bounded Observations. Keep IDs unique
   within the investigation. Redact credentials and raw exceptions before
   logging or sending data to the model. Treat every external string as
   untrusted, including old reports and check summaries.
6. Record incident ID, turn, tool name, call ID, dispatch errors, timing,
   sanitized outcome, usage and stop reason. Preserve evidence references
   without recording secrets or private model reasoning.
7. Validate report references against actual observations. A completed
   report can recommend action. Only the application can authorize actions,
   send notifications or close an incident after fresh recovery evidence.

## Independent Jellyfin paths

The direct API and optional HTTPS ingress have distinct checks, clocks,
observations and incident IDs. A healthy direct path never hides a proxy
outage. The HTTPS probe has no credentials and its incident can only
investigate. Only direct availability incidents qualify for redeployment.

## Jellyfin availability remediation

The optional redeploy tool takes no arguments. Only a monitor run for
`jellyfin` can receive it. A fixed TrueNAS POST submits a redeploy of the
catalog app named `jellyfin`. Other apps, upgrades and raw container access
are outside this capability. The executor independently checks app state,
direct health, aggregate playback and DVR recordings in progress or starting
within 30 minutes. Unreadable DVR state blocks. An approval requirement is persisted
on the incident and cannot be lifted by another model request. The owner
handles gated operations manually. Both Jellyfin grants share the 15-minute
cooldown and the same durable verification path. The monitor checks Jellyfin
health after redeploy, independently of the TrueNAS job submission.

## Scoped guide remediation

A server operator can grant one additional capability to a monitor run linked
to an open Jellyfin guide incident. The runtime builds a private catalog for
that run. The model decides whether to act. There is no coverage comparison
or diagnosis rule in the executor. The client resolves a single idle
RefreshGuide task and the model supplies no parameters.

After lookup, a SQLite write transaction rechecks the open incident and
running monitor reservation, applies a 15-minute cooldown across incidents,
and records a reservation before the POST. Every reservation consumes the
attempt even if the process stops or the response is lost. The incident
timeline records outcomes independently of model completion. HTTP acceptance
cannot close an incident. Existing scheduled checks handle verification and
recovery. Jellyfin can independently start a scheduled task between lookup
and POST. There is no distributed lock with Jellyfin.

### Verification and follow-up

The same transaction that reserves an action creates a verification record
with the check baseline, run ID and deadline. The scheduler accelerates only
the affected check while the action is possible or pending. Each new sample
updates verification alongside the incident state. Recovery needs the normal
healthy streak. A missed deadline means recovery is unverified, which can
include lost visibility. An explicit rejection skips the wait.

On a fresh unsuccessful observation, an unverified incident can reserve
one separate read-only investigation. The reservation and state update
commit together. Busy or quota-limited attempts can retry admission later.
The model gets the original measurement, action, timestamp, delivery outcome
and current measurement. It can gather new evidence and advise on escalation.
Only checks close the incident, including late recovery after the review.

## Reference incident

Manual CLI guidance is passed separately from untrusted incident text.
Only the operator supplies it. It grants no capabilities. With
`CLANKER_INCLUDE_XMLTV=false`, the file check and tool are absent and
the prompt identifies production file coverage as unknown. Ubuntu job
status remains observable independently.

If Jellyfin has four hours of listings, compare the same channels in XMLTV.
A healthy XMLTV file and short Jellyfin guide suggest investigating the
refresh task. If both are short, inspect the export status, mount, timer
and bounded logs. A missing mount is evidence against retrying the export.
An unreachable VM leaves its status unknown. Avoid converting that uncertainty
into a definitive diagnosis.

## Deployment and trust

Every setting is read through `config.get_setting()` from one TOML file named
by `CLANKER_CONFIG`, the only environment variable the agent reads. A missing
key falls back to the caller's default. `settings_file.py` maps each TOML key,
organized by service, to an internal setting name, so loaders are unaware of
the file's layout. Secrets in the file must be file references. The file is
validated strictly and read once per process. Configuration errors name the
TOML key and never the value. The same file is intended to carry the service
catalog for Standing By. Tests stand the environment in for the parsed file
through a documented fixture.

The local `agent/dev` launcher points `CLANKER_CONFIG` at
`secrets/dev/clanker.toml`. Compose mounts `AGENT_DIR/secrets` read-only and
points `CLANKER_CONFIG` at `/run/secrets/clanker.toml`, so the settings file and
its secrets travel together.

Keep one Python application and the existing Ubuntu MCP service. MCP is a
transport behind a named service adapter. Investigations get broad read-only
access to the VM through its readers: journal, units, logs, configuration,
file metadata, disk usage, packages, processes, resource pressure, network state and mounts. The server decides what is readable
and redacts secrets; the agent fits each result to the observation limit.

Other services are read over their own HTTP APIs: Loki and Prometheus through
their query APIs, and TrueNAS, Jellyfin, Grafana, Nginx Proxy Manager and
Pi-hole through reviewed reads. Several of these APIs serve actions as GET, so
GET alone is not trusted. Each service's allowed reads are a checked-in list,
built from the API description the service serves and reviewed by hand, with
the query parameters each read accepts. Reads that act, call out, return
credentials or stream media are listed separately and refused before any
request is sent. Secret-named fields are redacted. Where a service offers a
read-only role, the agent's credential uses it as a second barrier.

Operator-written Markdown about the homelab (ownership, topology,
dependencies, where evidence lives and intended state) is sent with every
investigation when configured. It is trusted context, unlike tool results,
and is bounded in size. Freshness checks fail when metrics or logs stop
arriving, so a stopped shipper is not mistaken for a quiet system.

The Ubuntu MCP server's current shared bearer
token also permits writes over plain HTTP. Validate network isolation and
credential scope before unattended use. Running on TrueNAS shares its failure
domain, so complete NAS loss needs independent monitoring.

Defer queues, webhook servers and generic remediation executors
until a milestone needs them. SQLite under /data stores checks and reports.
Store verified facts separately from model hypotheses and approved runbooks.

### Incident recurrence

The incident page and linked investigations read the same bounded SQLite
summary. First detection anchors the lookback, even when reviewing an old
incident. The latest 100 resolutions for that check in the preceding 14 days
supply up to seven matches by opening reason. Three or more consecutive
detections separated by 23–25 hours suggest daily recurrence. No prior
reports, guidance, raw details or tool outputs enter the model through this path.

For each of 14 prior UTC days, the nearest sample within 30 minutes of
the detection time contributes one status. Three sampled days are required.
The headline measurement also yields a range and median across at least three
comparable days with the same key, unit and target. The runtime appends context within the existing summary
budget after binding any action to the original observation. History never
changes admission, verification, escalation, permissions or check settings.

Service cards link by check to the active incident. SQLite selects its newest
linked investigation independently of the dashboard’s 20 most recent runs.

## Investigation timeline

Each turn and completed tool call updates the SQLite event list. The first
turn records the model. Duration is estimated from reservation to final turn.
The dashboard displays calls in turn order and matches report evidence IDs to calls.
Only fields selected by `tools/evidence.py` enter evidence snapshots. The
2 KiB limit applies per call. Journal text and full responses are excluded.
Snapshots expire with the run according to CLANKER_HISTORY_DAYS (default 30).

## Optional TrueNAS diagnostics

The SCALE 24.10 REST client pins the leaf certificate on each direct TLS
connection before sending credentials. Fixed GET routes read system state
and app inventory. Only selected app metadata reaches tools. The scheduler
samples system readiness independently of app state. A pin mismatch follows
the UNKNOWN incident policy and preserves a fixed diagnostic for Slack.

Parameterized diagnostics select one installed app or one app lifecycle
job. Container details exclude mounts and configuration. Job results omit
arguments, output and exception text. The read-only upgrade preview uses
POST to the fixed app/upgrade_summary endpoint. Catalog text is bounded
and untrusted. The model has no upgrade capability.

### Operational notifications

The monitor delivery worker sends deployment and remediation messages
through the selected notification provider. The first complete round of
checks after startup allows a single SQLite reservation per environment and
version transition. The notice counts healthy checks and names failing and
unknown ones, so unrelated service health never delays confirming a release.
The image reads the release version from its bundled project metadata.

Verification transitions queue a remediation notice in the sample
transaction when notifications are enabled. A later recovery supersedes
any outstanding unverified notice. Each state gets up to three attempts
across restarts. Delivery runs outside database transactions. Request
acceptance and observed recovery are reported separately. Neither proves
the action caused the recovery.

The beta redeployment rehearsal drives the incident store and verification
with synthetic samples in a temporary database. It simulates acceptance
without constructing a remediation tool. Only the labeled final message
leaves the rehearsal through the beta provider.

## React dashboard

[Frontend walkthrough](frontend/README.md). React Router preserves the
incident and investigation UUID paths used by Slack. Starlette serves the
compiled index on the explicit page routes and hashed assets under
`/assets`. When the frontend build is absent, Python-only development
retains the original HTML dashboard. The Docker build always includes React.

TanStack Query uses one shared status snapshot and separate detail queries
for active records. The browser polls in the foreground every ten seconds.
React owns presentation state such as expanded cards. SQLite remains the
source of incident and investigation history. Authorization, reservation
and execution stay in Python. The frontend has no remediation endpoint.

The React Configuration page combines effective automatic action flags
from the status snapshot with a GET-only projection at `/api/configuration`.
The projection lists runtime limits, provider and model, notification mode,
history retention and registered diagnostic names. It excludes client
objects, connection details and credentials. The browser cannot edit settings.

### Service health

Overview groups checks by operational owner. The previous `/services` path
redirects to Overview. Ubuntu owns MCP connectivity, host health (disk, memory, systemd and clock) and the scheduled TV guide export.
TrueNAS owns API health, VM inventory, ZFS pools and XMLTV coverage on shared storage. Jellyfin owns API health, external HTTPS and imported
guide coverage. HDHomeRun owns tuner discovery. Nginx Proxy Manager owns
its admin API and proxy handshake. Grafana and Loki each own their health
endpoint. cloudflared owns tunnel status as reported by the Cloudflare API and Calibre-Web owns its
login page reachability. Pi-hole owns DNS resolution and blocking. Only configured checks
participate in aggregation.
The overview counts individual checks. Schedules, history, policies and
incident IDs remain independent, so one outage may still open several incidents.

A fresh failed availability probe (Jellyfin API, TrueNAS API, tuner discovery, NPM proxy handshake, Grafana, Loki, cloudflared, Calibre-Web or Pi-hole DNS)
takes precedence and displays Down. Other fresh failures display Degraded.
With no confirmed failure, missing, overdue or inconclusive observations
display Unknown. Healthy requires every configured child to pass. The TrueNAS VM check
filters each inventory by configured name before presenting evidence.
Running expectations default to each guest’s autostart flag. An explicit
list replaces this default. Only expected guests trigger power-state failures. VM
discovery grants no write access and assumes no mapping to MCP hosts.

An explicit VM startup allowlist enables a parameterless action for automatic
VM incidents. The original and fresh inventories must identify the same single
expected stopped guest by name and ID. The incident ledger reserves one attempt
before submission. VM starts share a separate 15-minute cooldown. Recovery
requires observing the original guest running. Guest services retain their own
checks. Power cycling remains a manual operation.

### Application maintenance

The monitor starts an independent read-only discovery task when TrueNAS is
configured. It queries the pinned app inventory at startup and every six
hours. A failed inventory read leaves the prior SQLite snapshot intact and
retries after 15 minutes. Optional catalog previews have a separate time
budget. Dashboard reads never issue TrueNAS requests. Maintenance does
not open incidents or grant upgrade access.

The latest successful inventory and two independent notification histories
are keyed by TrueNAS host and port. Each channel reserves changes before
delivery to prevent duplicate messages across restarts. An unconfirmed send
requires manual review. Upstream review is opt-in. A fixed application-to-repository map and numeric
version parser constrain GitHub release requests. Exact published target tags qualify, including pre-releases.
Drafts and missing classification flags are rejected. Release text is untrusted. A fresh provider session receives the public
project, target version and bounded notes. A single structured response is
validated against separate urgency and deployment risk ratings and a verbatim
quote from one visible excerpt. Notes exceeding 16,000 characters use
the first 12,000 and last 4,000 characters with an explicit omission marker in the UI.
No tool calls are dispatched. Assessment cannot authorize an upgrade. SQLite
reserves a configurable number of attempts per rolling day (default eight)
independently of incident quota
and caches results by release content for 30 days.

The bundled release registry accepts optional operator-supplied TOML
overrides. Validated owner/repository pairs and numeric tags keep the
GitHub request origin fixed. Lookup failures expose attempted public tag
links. Assessment failures preserve the retrieved notes. Diagnostic fields
exclude raw exceptions, model output and HTTP response bodies.

### Operator decisions

The dashboard gates maintenance POSTs with the same origin and identity
checks as manual launches. SQLite binds a five-minute preview to the
operator, endpoints and exact plan. An immediate transaction consumes the
decision once and serializes maintenance submissions. Fresh preflight
must reproduce the preview. Only the fixed Jellyfin catalog target has
an app executor. Ubuntu security, full upgrade and reboot are independent
grants on a separate authenticated HTTPS MCP service. Both package scopes resolve dependencies. Security limits the initial
candidates to security pockets. All includes eligible third-party upgrades. All changes participate in the digest, including
packages from other pockets. The guest recomputes it before applying.

A 15-second verifier resumes accepted jobs from SQLite. It checks the
TrueNAS job, catalog version and Jellyfin API or the guest result, export
readiness and boot change for reboots. After 15 minutes unresolved work
becomes unconfirmed. Interrupted writes never replay. These operations are
unavailable to investigation tools and release assessments.

### Ubuntu deployment boundary

The public workflow uses GitHub-hosted CI. A separate private repository
holds the manual Ubuntu deployment workflow. The dedicated runner can
invoke one root-owned command that checks a supplied revision against the
current public main tip and installs the listener from that commit.
Trusted changes to main can execute as root during deployment. The guest
starts with an empty execution allowlist. Preview-only plans receive no
approval ID and the listener independently refuses submissions.

### Maintenance discovery

One background watcher checks the granted scopes with or without Slack.
Resource and incident review buttons open a native dialog outside the card
grid. Dismissing the dialog leaves approval state unchanged.
The dashboard reads an in-memory summary of eligibility, package counts
and target versions. Polling the dashboard never issues decision IDs.
Verification completion triggers a rescan. Dashboard redeploy previews
must name the current failing incident.

### Slack maintenance decisions

The supervised `redeploy` scope disables autonomous Jellyfin redeployment
in the same runtime. An open availability incident wakes the Slack watcher.
The plan binds the incident ID and installed version. Approval requires the
same failing incident, confirmed direct API failure and idle playback.
Verification checks the TrueNAS redeploy job, unchanged running version,
API recovery and authenticated playback access. Monitoring owns incident closure.

A separate opt-in Slack app accepts only maintenance button events over
outbound Socket Mode. Incoming webhook alerts remain one-way. An authenticated
dashboard action can also share a specific preview. A background task checks
granted scopes at initial connection and every 15 minutes using the same
read-only preflight as the dashboard. SQLite records the plan fingerprint
per destination and scope to suppress duplicate notices across restarts.
Delivered Slack previews survive cleanup and restarts without a time limit.
Dashboard decisions retain their five-minute deadline. SQLite binds each preview ID to the
environment, infrastructure binding, workspace, app, channel, message timestamp
and authorized member. Only the server retrieves the original plan.
Socket acknowledgements precede execution. Dashboard and Slack compete for
the same single-use transaction and fresh preflight. The decision transaction
supersedes independent previews with the same binding, scope and decoded plan. Slack decisions
record the member ID separately from the requesting dashboard actor.
The verifier updates SQLite independently of Slack delivery. Message refresh
reads persisted outcomes, including superseded plans, without reissuing writes.
Socket Mode can connect without maintenance grants. In this mode the agent acknowledges envelopes but dispatches no decisions.
