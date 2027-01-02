import { useState } from 'react'
import { Link } from 'react-router'
import { ChevronDown, Server } from 'lucide-react'
import jellyfin from '../assets/services/jellyfin.png'
import truenas from '../assets/services/truenas.png'
import ubuntu from '../assets/services/ubuntu.png'
import hdhomerun from '../assets/services/hdhomerun.png'
import cloudflared from '../assets/services/cloudflare.svg'
import calibre from '../assets/services/calibre.svg'
import pihole from '../assets/services/pihole.png'
import npm from '../assets/services/nginx.png'
import grafana from '../assets/services/grafana.svg'
import loki from '../assets/services/loki.png'
import prometheus from '../assets/services/prometheus.svg'
import { age, displayStatus, local, serviceName } from '../display'
import type { Service, Incident, Snapshot } from '../useSnapshot'
import { checkLabel, groupChecks, serviceStatus } from '../serviceGroups'
import { Badge } from './Common'

const logos: Record<string, string> = {
  jellyfin,
  truenas,
  ubuntu,
  hdhomerun,
  cloudflared,
  pihole,
  npm,
  grafana,
  loki,
  prometheus,
  calibre,
}

function HistoryStrip({ service }: { service: Service }) {
  const cells = []
  // The API orders newest first. Draw the oldest slot on the left.
  for (let slot = 23; slot >= 0; slot--) {
    const sample = service.samples[slot]
    let label = 'No observation'
    if (sample) label = local(sample.at) + ' · ' + sample.status
    cells.push(
      <li key={slot} data-state={sample?.status} title={label}>
        <span className="sr-only">{label}</span>
      </li>,
    )
  }
  return (
    <ol className="strip" aria-label="Last 24 observations">
      {cells}
    </ol>
  )
}

interface CheckProps {
  service: Service
  now: number
  incident?: Incident
}

function CheckRow({ service, now, incident }: CheckProps) {
  const [expanded, setExpanded] = useState(false)
  const latest = service.samples[0]
  const hasSamples = latest !== undefined
  function toggleExpanded() {
    setExpanded(!expanded)
  }
  return (
    <div className="check-row">
      <div className="row">
        <h4>{checkLabel(service.name)}</h4>
        <Badge state={displayStatus(service, now)} />
      </div>
      <p>{hasSamples ? latest.detail : 'Waiting for first check'}</p>
      <HistoryStrip service={service} />
      <button type="button" className="expand" aria-expanded={expanded} onClick={toggleExpanded}>
        <span>
          {hasSamples ? 'Checked ' + age(now - latest.at) : 'Waiting'} · {service.interval}s
          interval
        </span>
        <ChevronDown size={16} />
        <span className="sr-only">Check history for {serviceName(service.name)}</span>
      </button>
      {service.verifying && <small>Accelerated checks</small>}
      {incident && (
        <div className="links">
          <Link to={'/incidents/' + incident.id}>{incident.state} incident →</Link>
          {incident.latest_run_id && (
            <Link to={'/investigations/' + incident.latest_run_id}>Latest investigation →</Link>
          )}
        </div>
      )}
      {expanded && (
        <div className="history">
          {!hasSamples && 'No observations yet.'}
          {service.samples.map((sample) => (
            <div key={sample.at}>
              <small>
                {local(sample.at)} · {sample.status}
              </small>
              {sample.detail}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export function Services({ data }: { data: Snapshot }) {
  const groups = groupChecks(data.cards)
  function renderCheck(service: Service) {
    const incident = data.incidents.find(
      (item) => item.check === service.name && item.state !== 'resolved',
    )
    return <CheckRow key={service.name} service={service} now={data.now} incident={incident} />
  }
  function renderGroup(group: (typeof groups)[number]) {
    const logo = Object.hasOwn(logos, group.id) && logos[group.id]
    return (
      <article className="panel service" key={group.id} aria-label={group.title}>
        <div className="row">
          <span className="symbol" data-service={group.id}>
            {logo ? <img src={logo} alt="" /> : <Server size={19} />}
          </span>
          <h3>{group.title}</h3>
          <Badge state={serviceStatus(group.checks, data.now)} />
        </div>
        {group.checks.map(renderCheck)}
      </article>
    )
  }
  return (
    <>
      <div className="section-title">
        <h2>Service checks</h2>
        <small>Last 24 observations per check · newest at right</small>
      </div>
      <div className="cards">
        {groups.length === 4 ? (
          <>
            <div className="card-stack">
              {groups.filter((_, i) => i % 2 === 0).map(renderGroup)}
            </div>
            <div className="card-stack">
              {groups.filter((_, i) => i % 2 === 1).map(renderGroup)}
            </div>
          </>
        ) : (
          groups.map(renderGroup)
        )}
      </div>
      {!groups.length && <p className="empty">Waiting for service checks.</p>}
    </>
  )
}
