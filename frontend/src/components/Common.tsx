import { Link } from 'react-router'
import { ArrowUpRight, ClipboardList, TriangleAlert } from 'lucide-react'
import { local, serviceName } from '../display'
import type { Incident, Investigation } from '../useSnapshot'

export function Badge({ state }: { state: string }) {
  return (
    <span className="badge" data-state={state}>
      {state.replaceAll('_', ' ')}
    </span>
  )
}

export function Stats({ items }: { items: [string, string | number][] }) {
  return (
    <dl className="stats">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function IncidentList({ items }: { items: Incident[] }) {
  if (!items.length) return <p className="empty">No incidents recorded.</p>
  return (
    <div className="panel">
      {items.map((item) => (
        <Link className="record" to={'/incidents/' + item.id} key={item.id}>
          <TriangleAlert size={18} />
          <div>
            <strong>{serviceName(item.check)}</strong>
            <small>
              #{item.id.slice(0, 8)} ·{' '}
              {local(item.resolved_at || item.opened_at || item.first_detected_at)}
            </small>
          </div>
          <Badge state={item.state} />
          <ArrowUpRight size={16} />
        </Link>
      ))}
    </div>
  )
}

type RunRow = Pick<Investigation, 'id' | 'state' | 'at'> &
  Partial<Pick<Investigation, 'summary' | 'source' | 'incident_check'>>
export function RunList({ items }: { items: RunRow[] }) {
  if (!items.length) return <p className="empty">No investigations recorded.</p>
  return (
    <div className="panel">
      {items.map((item) => (
        <Link className="record" to={'/investigations/' + item.id} key={item.id}>
          <ClipboardList size={18} />
          <div>
            <strong>
              {item.incident_check
                ? serviceName(item.incident_check)
                : item.summary || '#' + item.id.slice(0, 8)}
            </strong>
            <small>
              {item.source && item.source + ' · '}
              {local(item.at)}
            </small>
          </div>
          <Badge state={item.state} />
          <ArrowUpRight size={16} />
        </Link>
      ))}
    </div>
  )
}
