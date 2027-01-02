import { useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { ChevronRight, ClipboardList, Search, ShieldCheck, SquareActivity, User, Zap } from 'lucide-react'
import type { Investigation, Snapshot } from '../useSnapshot'
import { serviceName } from '../display'
import { Button } from './ui/button'

// Presets fill the box instead of launching, so a stray click never spends model quota.
const presets: [string, string][] = [
  ['Audit homelab health', 'Give me a health review of the homelab: anything failing, alerting or trending badly?'],
  ['Find recurring errors', 'Which services have logged the same errors repeatedly in the last 24 hours, and why?'],
  [
    'Check storage health',
    'Check storage health: pools, disks, SMART results, snapshots and free space on TrueNAS and the Ubuntu VM.',
  ],
]

const statusLabels: Record<string, string> = {
  running: 'Investigating',
  completed: 'Completed',
  inconclusive: 'Inconclusive',
  budget_exhausted: 'Budget exhausted',
  error: 'Error',
  interrupted: 'Interrupted',
}

type Filter = 'all' | 'manual' | 'incident'

// A manual investigation was started by a person, from the dashboard or the command line. An
// incident-driven one was started because a check opened an incident.
function isManual(run: Investigation) {
  return run.source === 'manual' || run.source === 'cli'
}

function ago(seconds: number) {
  if (seconds < 60) return 'just now'
  const units: [number, string][] = [
    [86400, 'day'],
    [3600, 'hour'],
    [60, 'minute'],
  ]
  for (const [size, name] of units) {
    if (seconds >= size) {
      const count = Math.floor(seconds / size)
      return `${count} ${name}${count === 1 ? '' : 's'} ago`
    }
  }
  return 'just now'
}

function title(run: Investigation) {
  if (isManual(run) && run.summary && !run.incident_check) return run.summary
  if (run.incident_check) return serviceName(run.incident_check)
  return run.summary || 'Investigation ' + run.id.slice(0, 8)
}

// Starts a manual investigation, like investigate "..." on the command line. Manual investigations are
// always read-only. The server applies the same access check, daily limit and one-at-a-time rule as
// launching from an incident.
function Composer() {
  const navigate = useNavigate()
  const box = useRef<HTMLTextAreaElement>(null)
  const requestId = useRef(crypto.randomUUID())
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function preset(text: string) {
    setQuestion(text)
    setError('')
    box.current?.focus()
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const text = question.trim()
    if (busy || text.length < 3) return
    setBusy(true)
    setError('')
    try {
      const response = await fetch('/api/investigations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        redirect: 'error',
        body: JSON.stringify({ question: text, request_id: requestId.current }),
        signal: AbortSignal.timeout(15000),
      })
      const result = await response.json()
      if (!response.ok) {
        setError(result.error || 'Investigation refused.')
        return
      }
      if (!result.id) throw new Error()
      requestId.current = crypto.randomUUID()
      await navigate('/investigations/' + result.id)
    } catch {
      setError('Start unconfirmed. Check the list below before retrying.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <form className="composer" onSubmit={submit}>
        <textarea
          ref={box}
          aria-label="What would you like Clanker to investigate?"
          placeholder="What would you like Clanker to investigate?"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          maxLength={1000}
          rows={3}
        />
        {error && <p role="alert">{error}</p>}
        <div className="composer-footer">
          <span className="read-only" title="Manual investigations read logs, metrics and services. They never change anything.">
            <ShieldCheck size={15} />
            Read-only
          </span>
          <Button
            className="bg-primary text-primary-foreground"
            type="submit"
            disabled={busy || question.trim().length < 3}
          >
            <Search size={16} />
            {busy ? 'Starting…' : 'Launch investigation'}
          </Button>
        </div>
      </form>
      <div className="presets">
        {presets.map(([label, text]) => (
          <button type="button" key={label} onClick={() => preset(text)}>
            {label}
          </button>
        ))}
      </div>
    </>
  )
}

function Row({ run, now }: { run: Investigation; now: number }) {
  const manual = isManual(run)
  return (
    <Link className="run" to={'/investigations/' + run.id}>
      {manual ? <ClipboardList size={20} /> : <SquareActivity size={20} />}
      <div>
        <strong>{title(run)}</strong>
        <span className="run-meta">
          <span className="run-kind" data-kind={manual ? 'manual' : 'incident'}>
            {manual ? <User size={13} /> : <Zap size={13} />}
            {manual ? 'Manual' : 'Incident-driven'}
          </span>
          <time dateTime={new Date(run.at * 1000).toISOString()} title={new Date(run.at * 1000).toLocaleString()}>
            {ago(Math.max(0, now - run.at))}
          </time>
        </span>
      </div>
      <span className="run-status" data-state={run.state}>
        {statusLabels[run.state] ?? run.state}
      </span>
      <ChevronRight size={18} />
    </Link>
  )
}

export function InvestigationsPage({ data }: { data: Snapshot }) {
  const [params, setParams] = useSearchParams()
  const filter = (['manual', 'incident'].includes(params.get('show') ?? '') ? params.get('show') : 'all') as Filter
  const runs = data.runs.filter((run) =>
    filter === 'all' ? true : filter === 'manual' ? isManual(run) : !isManual(run),
  )
  const tabs: [Filter, string][] = [
    ['all', 'All'],
    ['manual', 'Manual'],
    ['incident', 'Incident-driven'],
  ]
  return (
    <>
      <h1>Investigations</h1>
      {data.can_ask && <Composer />}
      <h2 className="recent">Recent investigations</h2>
      <div className="tabs" role="tablist" aria-label="Filter investigations">
        {tabs.map(([value, label]) => (
          <button
            type="button"
            role="tab"
            key={value}
            aria-selected={filter === value}
            onClick={() => setParams(value === 'all' ? {} : { show: value })}
          >
            {label}
          </button>
        ))}
      </div>
      {runs.length ? (
        <div className="panel runs">
          {runs.map((run) => (
            <Row run={run} now={data.now} key={run.id} />
          ))}
        </div>
      ) : (
        <p className="empty">
          {filter === 'all' ? 'No investigations recorded.' : 'No investigations of this kind recorded.'}
        </p>
      )}
    </>
  )
}
