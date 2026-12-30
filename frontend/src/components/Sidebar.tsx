import { Activity, Bot, Wrench, LayoutDashboard, ClipboardList, TriangleAlert, Settings } from 'lucide-react'
import { NavLink } from 'react-router'
import type { Snapshot } from '../useSnapshot'

const links = [
  { path: '/', label: 'Overview', icon: LayoutDashboard },
  { path: '/incidents', label: 'Incidents', icon: TriangleAlert },
  { path: '/investigations', label: 'Investigations', icon: ClipboardList },
  { path: '/maintenance', label: 'Maintenance', icon: Wrench },
  { path: '/configuration', label: 'Configuration', icon: Settings },
]

export function Sidebar({ data }: { data?: Snapshot }) {
  const active = data?.incidents.filter((item) => item.state !== 'resolved').length
  return (
    <aside className="sidebar">
      <div className="brand">
        <Bot size={34} aria-hidden />
        Clanker on Call
      </div>
      <nav aria-label="Dashboard">
        {links.map(function renderLink({ path, label, icon: Icon }) {
          return (
            <NavLink key={path} to={path}>
              <Icon size={18} aria-hidden />
              {label}
              {path === '/incidents' && Boolean(active) && <b>{active}</b>}
            </NavLink>
          )
        })}
      </nav>
      {data && (
        <small className="runtime-mode">
          <Activity size={16} aria-hidden />
          {data.auto ? 'Automatic investigations' : 'Monitoring only'}
        </small>
      )}
    </aside>
  )
}
