import { MaintenanceActions } from './MaintenanceActions'
import { labels, type Scope, type Controls } from '../maintenance'
import { ArrowRight, Bell, Server } from 'lucide-react'
import { local } from '../display'
import { useRecord } from '../useSnapshot'
import { Badge, Stats } from './Common'

interface AppUpdate {
  name: string
  version: string
  human_version: string
  latest_version: string | null
  upgrade_human_version?: string
  state: string
  upgrade_available: boolean
  image_updates_available: boolean | null
  eligible_at?: number
  release_status?: string
  release_attempts?: string[]
  release?: { project: string; target: string; url: string; notes: string; truncated: boolean; ending?: string; prerelease?: boolean }
  assessment?: {
    urgency: 'high' | 'medium' | 'low' | 'unknown'
    summary: string
    deployment_risk?: 'high' | 'medium' | 'low' | 'unknown'
    risk_rationale?: string
    rationale: string
    breaking_changes: string
    evidence: string
  } | null
  changelog?: string
  changelog_truncated?: boolean
}

interface Inventory extends Controls {
  enabled: boolean
  scanned: number | null
  stale: boolean
  failed: boolean
  apps: AppUpdate[]
}

function appVersion(human?: string, catalog?: string | null) {
  if (!human || !catalog || !human.endsWith('_' + catalog)) return null
  return human.slice(0, -catalog.length - 1).replace(/^v(?=\d)/, '')
}

function versions(app: AppUpdate) {
  const current = appVersion(app.human_version, app.version)
  const target = app.upgrade_available && appVersion(app.upgrade_human_version, app.latest_version)
  return { current, target, unchanged: Boolean(current && current === target) }
}

function UpdateCard({ app, controls }: { app: AppUpdate; controls: Controls }) {
  const { current, target, unchanged } = versions(app)
  const catalogTarget = app.upgrade_available && app.latest_version !== app.version && app.latest_version
  const showStatus = app.release_status && !(unchanged && (app.release_status.startsWith('Catalog change') || app.release_status === 'No verified upstream mapping'))
  return (
    <article id={`app-${app.name}`} tabIndex={-1} className="panel inset resource-card">
      <div className="section-title">
        <h2>{app.name}</h2>
        <Badge state={app.state.toLowerCase()} />
      </div>
      <div className="versions">
        {(current || app.human_version !== app.version) && (
          <div className="version-change">
            <span className="sr-only">Installed </span>
            <strong>{current || app.human_version}</strong>
            {unchanged ? (
              <small>· app version unchanged</small>
            ) : target && (
              <>
                <ArrowRight size={20} aria-hidden />
                <span className="sr-only">Available </span>
                <strong>{target}</strong>
              </>
            )}
          </div>
        )}
        {(app.version || catalogTarget) && (
          <div className="catalog-version">
            <span>Catalog {app.version}</span>
            {catalogTarget && (
              <>
                {app.version && <ArrowRight size={14} aria-hidden />}
                <span className="sr-only">Available </span>
                <span>{catalogTarget}</span>
              </>
            )}
          </div>
        )}
      </div>
      {app.image_updates_available && <p>Container image update available</p>}
      {app.release?.truncated && (
        <p>Partial notes · The middle is omitted. Check the full release before upgrading.</p>
      )}
      {app.assessment && (
        <>
          <div className="flex flex-wrap gap-2">
            <Badge state={app.assessment.urgency + '_urgency'} />
            {app.assessment.deployment_risk && <Badge state={app.assessment.deployment_risk + '_deployment_risk'} />}
          </div>
          <details className="release-review">
            <summary>AI assessment</summary>
            <p>{app.assessment.summary}</p>
            <p><strong>Urgency</strong> · {app.assessment.rationale}</p>
            {app.assessment.risk_rationale && <p><strong>Deployment risk</strong> · {app.assessment.risk_rationale}</p>}
            <p><strong>Breaking changes</strong> · {app.assessment.breaking_changes}</p>
            <blockquote>“{app.assessment.evidence}”</blockquote>
          </details>
        </>
      )}
      {app.release && (
        <>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {app.release.prerelease && <Badge state="Pre-release" />}
            <a href={app.release.url} target="_blank" rel="noopener noreferrer">
              {app.release.project} · {app.release.target} ↗
            </a>
          </div>
          <details>
            <summary>Upstream release notes</summary>
            <p className="whitespace-pre-wrap">{app.release.notes}</p>
            {app.release.ending && (
              <>
                <small>… Middle omitted …</small>
                <p className="whitespace-pre-wrap">{app.release.ending}</p>
              </>
            )}
          </details>
        </>
      )}
      {showStatus && (
        <small>
          {app.release_status}
          {app.eligible_at && <span> · Eligible {local(app.eligible_at)}</span>}
        </small>
      )}
      {app.release_attempts?.map((url) => (
        <p key={url}>
          <a href={url} target="_blank" rel="noopener noreferrer">
            {url.replace('https://github.com/', '')} ↗
          </a>
        </p>
      ))}
      {app.changelog ? (
        <details>
          <summary>TrueNAS release notes</summary>
          <p className="whitespace-pre-wrap">{app.changelog}</p>
          {app.changelog_truncated && <small>Showing the first 2,000 characters.</small>}
        </details>
      ) : (
        !app.release && !app.release_status && <small>Release notes unavailable</small>
      )}
      {app.name === 'jellyfin' && controls.actions?.includes('jellyfin') ? <>
        <MaintenanceActions {...controls} actions={controls.availability?.jellyfin?.state === 'ready' ? ['jellyfin'] : []} />
        {controls.availability?.jellyfin?.state !== 'ready' && <small>{statusText(controls.availability?.jellyfin?.state)}</small>}
      </> : <small className="block pt-3">Monitoring only</small>}
    </article>
  )
}

const guestScopes: Scope[] = ['security', 'all', 'reboot']

function statusText(state?: string) {
  switch (state) {
    case 'blocked': return 'Currently ineligible'
    case 'busy': return 'Maintenance in progress'
    case 'unknown': return 'Check unavailable'
    case 'clear': return 'Up to date'
    case 'preview': return 'Preview only'
    case 'ready': return 'Ready for review'
    default: return 'Checking…'
  }
}

function MaintenanceSummary({ controls }: { controls: Controls }) {
  const { actions, availability, activity } = controls
  const ready = (['jellyfin', ...guestScopes] as Scope[]).filter(scope =>
    actions?.includes(scope) && availability?.[scope]?.state === 'ready')
  return <>
    {ready.length > 0 && <section className="panel maintenance-notice my-5" aria-label="Maintenance available">
      <div className="notice-icon"><Bell size={19} aria-hidden /></div>
      <div className="min-w-0">
        <h2 className="kicker">Maintenance available</h2>
        <div className="divide-y divide-border">
          {ready.map(scope => <a key={scope} className="flex items-center justify-between gap-3 py-3"
            href={scope === 'jellyfin' ? '#app-jellyfin' : '#vm-ubuntu'}>
            <span className="text-foreground">{scope === 'reboot' ? 'Ubuntu reboot required' : labels[scope]}</span>
            <span className="inline-flex items-center gap-1 text-sm">Review <ArrowRight size={15} aria-hidden /></span>
          </a>)}
        </div>
      </div>
    </section>}
    {!!activity?.length && <details className="my-4 text-sm text-muted-foreground">
      <summary>Recent maintenance ({activity.length})</summary>
      {activity.map(item => <p className="mt-2" key={item.reference}>
        {local(item.created)} · {item.reference} · {labels[item.scope] ?? item.scope} · {item.state}
      </p>)}
    </details>}
  </>
}

function VirtualMachines({ controls }: { controls: Controls }) {
  const scopes = guestScopes.filter(scope => controls.actions?.includes(scope))
  if (!scopes.length) return null
  const availability = controls.availability
  const reviewable = scopes.filter(scope => ['ready', 'preview'].includes(availability?.[scope]?.state ?? ''))
  return <section className="mt-8">
    <h2 className="mb-4">Virtual machines</h2>
    <article id="vm-ubuntu" tabIndex={-1} className="panel inset resource-card">
      <h3 className="flex items-center gap-2 text-lg font-semibold"><Server size={19} aria-hidden /> Ubuntu</h3>
      <dl className="mt-3 divide-y divide-border">
        {scopes.map(scope => {
          const entry = availability?.[scope]
          const changes = entry?.changes
          return <div key={scope} className="flex flex-wrap justify-between gap-2 py-3">
            <dt>{scope === 'security' ? 'Security updates' : scope === 'all' ? 'All updates' : 'Reboot'}</dt>
            <dd className="text-sm text-muted-foreground">
              {changes ? changes + ' package changes · ' : ''}
              {scope === 'reboot' && entry?.state === 'clear' ? 'Not required' : statusText(entry?.state)}
            </dd>
          </div>
        })}
      </dl>
      <MaintenanceActions {...controls} actions={reviewable} />
    </article>
  </section>
}

export function MaintenancePage() {
  const { data, error } = useRecord<Inventory>('/api/maintenance')
  if (error) return <p role="alert">Maintenance unavailable. Retrying every 10 seconds.</p>
  if (!data) return <p role="status">Loading maintenance…</p>
  const apps = [...(data.apps ?? [])]
  const live = data.availability?.jellyfin
  if (live?.state === 'ready' && live.target && live.version && live.installed && live.available) {
    const index = apps.findIndex(app => app.name === 'jellyfin')
    const existing = apps[index]
    if (!existing || existing.latest_version !== live.target || existing.version !== live.version) {
      apps.splice(index < 0 ? 0 : index, existing ? 1 : 0, {
        name: 'jellyfin', state: 'RUNNING', version: live.version, latest_version: live.target,
        human_version: live.installed, upgrade_human_version: live.available,
        upgrade_available: true, image_updates_available: null,
      })
    }
  }
  const upgrades = apps.filter((app) => {
    const { current, target } = versions(app)
    return current && target && current !== target
  })
  const catalogOnly = apps.filter((app) => versions(app).unchanged && !app.image_updates_available)
  const warning = data.failed || data.stale
  return (
    <>
      <h1>Maintenance</h1>
      <MaintenanceSummary controls={data} />
      <VirtualMachines controls={data} />
      {data.enabled && <>
      <h2 className="mt-8 mb-2">Applications</h2>
      <p>TrueNAS · Read-only inventory · Scans every 6 hours</p>
      {warning && (
        <p role="alert">
          {data.failed ? 'Latest scan failed.' : 'Scan overdue.'}
          {data.scanned ? ' Showing the last successful scan.' : ' No results yet.'}
        </p>
      )}
      {!data.scanned && !warning && <p role="status">Waiting for the first scan…</p>}
      {(data.scanned || apps.length > 0) && (
        <>
          {data.scanned && <p>Last successful scan · {local(data.scanned)}</p>}
          <Stats items={[
            ['Apps with updates', apps.length],
            ['App upgrades', upgrades.length],
            ['Catalog only', catalogOnly.length],
            ['Image updates', apps.filter((app) => app.image_updates_available).length],
          ]} />
          {!apps.length && !warning && <p>No application updates available.</p>}
          <div className="split maintenance-grid">
            {apps.map((app) => <UpdateCard key={app.name} app={app} controls={data} />)}
          </div>
        </>
      )}
      </>}
      {!data.enabled && <p>Configure TrueNAS to discover application updates.</p>}
    </>
  )
}
