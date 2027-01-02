import { useEffect } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useParams } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Activity } from 'lucide-react'
import { MaintenancePage } from './components/MaintenancePage'
import { ConfigurationPage } from './components/ConfigurationPage'
import { Sidebar } from './components/Sidebar'
import { Button } from './components/ui/button'
import { Services } from './components/Services'
import { IncidentList, RunList } from './components/Common'
import { IncidentPage } from './components/IncidentPage'
import { InvestigationPage } from './components/InvestigationPage'
import { AskInvestigation } from './components/AskInvestigation'
import { useSnapshot, type Snapshot } from './useSnapshot'
import { displayStatus, local } from './display'
import './App.css'

function Overview({ data }: { data: Snapshot }) {
  const states = data.cards.map((card) => displayStatus(card, data.now))
  const healthy = states.filter((state) => state === 'ok').length
  const issues = states.filter((state) => state !== 'ok' && state !== 'waiting').length
  let title = 'All checks healthy'
  if (!states.length || states.includes('waiting')) title = 'Waiting for first checks'
  if (issues) title = issues === 1 ? '1 check needs attention' : issues + ' checks need attention'
  if (states.includes('overdue')) title = 'Checks overdue'
  const active = data.incidents.filter((item) => item.state !== 'resolved')
  return (
    <>
      <div className="hero-panel panel">
        <div>
          <div className="kicker">
            <Activity size={17} /> {data.auto ? 'Automatic investigations' : 'Monitoring only'}
          </div>
          <h1>{title}</h1>
          <p>
            {healthy} of {states.length} healthy · {active.length} active incidents
          </p>
        </div>
      </div>
      <Services data={data} />
      <div className="split recent-activity">
        <section>
          <div className="section-title">
            <h2>Recent incidents</h2>
          </div>
          <IncidentList items={data.incidents.slice(0, 4)} />
          <Link to="/incidents">View all incidents →</Link>
        </section>
        <section>
          <div className="section-title">
            <h2>Investigations</h2>
          </div>
          <RunList items={data.runs.slice(0, 4)} />
          <Link to="/investigations">View all investigations →</Link>
        </section>
      </div>
    </>
  )
}

function Detail({ kind }: { kind: 'incident' | 'investigation' }) {
  const { id } = useParams()
  if (!id) return null
  if (kind === 'incident') return <IncidentPage key={id} id={id} />
  return <InvestigationPage key={id} id={id} />
}

function IndexPages({ data, error }: { data?: Snapshot; error: Error | null }) {
  if (error) return <p role="alert">Status unavailable. Retrying every 10 seconds.</p>
  if (!data) return <p role="status">Loading checks…</p>
  return (
    <Routes>
      <Route path="configuration" element={<ConfigurationPage data={data} />} />
      <Route index element={<Overview data={data} />} />
      <Route
        path="incidents"
        element={
          <>
            <h1>Incidents</h1>
            <IncidentList items={data.incidents} />
          </>
        }
      />
      <Route
        path="investigations"
        element={
          <>
            <h1>Investigations</h1>
            {data.can_ask && <AskInvestigation />}
            <RunList items={data.runs} />
          </>
        }
      />
      <Route path="*" element={<Link to="/">Return to overview</Link>} />
    </Routes>
  )
}

export default function App() {
  const { pathname } = useLocation()
  const client = useQueryClient()
  const snapshot = useSnapshot()
  const page = pathname.split('/')[1] || 'overview'
  useEffect(() => {
    document.title = page.charAt(0).toUpperCase() + page.slice(1) + ' · Clanker on Call'
    window.scrollTo(0, 0)
  }, [page, pathname])
  return (
    <div className="shell">
      <Sidebar data={snapshot.error ? undefined : snapshot.data} />
      <main>
        <header>
          <div className="kicker">{page}</div>
          <small>
            {snapshot.error
              ? 'Status offline'
              : snapshot.data && 'Synced ' + local(snapshot.data.now)}
          </small>
          <Button onClick={() => client.invalidateQueries()} aria-label="Refresh dashboard">
            <RefreshCw size={15} />
            Refresh
          </Button>
        </header>
        <Routes>
          <Route path="/maintenance" element={<MaintenancePage />} />
          <Route path="/services" element={<Navigate to="/" replace />} />
          <Route path="/incidents/:id" element={<Detail kind="incident" />} />
          <Route path="/investigations/:id" element={<Detail kind="investigation" />} />
          <Route path="/*" element={<IndexPages data={snapshot.data} error={snapshot.error} />} />
        </Routes>
        <footer>Clanker on Call · Updates every 10 seconds · Local time</footer>
      </main>
    </div>
  )
}
