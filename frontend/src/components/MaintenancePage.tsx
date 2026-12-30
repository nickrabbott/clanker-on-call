import { MaintenanceActions, type Controls } from './MaintenanceActions'
import { ArrowRight } from 'lucide-react'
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

function UpdateCard({ app }: { app: AppUpdate }) {
  const { current, target, unchanged } = versions(app)
  const catalogTarget = app.upgrade_available && app.latest_version !== app.version && app.latest_version
  const showStatus = app.release_status && !(unchanged && (app.release_status.startsWith('Catalog change') || app.release_status === 'No verified upstream mapping'))
  return (
    <article className="panel inset">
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
    </article>
  )
}

export function MaintenancePage() {
  const { data, error } = useRecord<Inventory>('/api/maintenance')
  if (error) return <p role="alert">Maintenance unavailable. Retrying every 10 seconds.</p>
  if (!data) return <p role="status">Loading maintenance…</p>
  if (!data.enabled) return <><MaintenanceActions {...data} /><p>Configure TrueNAS to discover application updates.</p></>
  const apps = data.apps
  const upgrades = apps.filter((app) => {
    const { current, target } = versions(app)
    return current && target && current !== target
  })
  const catalogOnly = apps.filter((app) => versions(app).unchanged && !app.image_updates_available)
  const warning = data.failed || data.stale
  return (
    <>
      <h1>Application updates</h1>
      <MaintenanceActions {...data} />
      <p>TrueNAS · Read-only inventory · Scans every 6 hours</p>
      {warning && (
        <p role="alert">
          {data.failed ? 'Latest scan failed.' : 'Scan overdue.'}
          {data.scanned ? ' Showing the last successful scan.' : ' No results yet.'}
        </p>
      )}
      {!data.scanned && !warning && <p role="status">Waiting for the first scan…</p>}
      {data.scanned && (
        <>
          <p>Last successful scan · {local(data.scanned)}</p>
          <Stats items={[
            ['Apps with updates', apps.length],
            ['App upgrades', upgrades.length],
            ['Catalog only', catalogOnly.length],
            ['Image updates', apps.filter((app) => app.image_updates_available).length],
          ]} />
          {!apps.length && !warning && <p>No application updates available.</p>}
          <div className="split maintenance-grid">
            {apps.map((app) => <UpdateCard key={app.name} app={app} />)}
          </div>
        </>
      )}
    </>
  )
}
