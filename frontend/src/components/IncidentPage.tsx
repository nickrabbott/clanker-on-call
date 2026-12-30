import { useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import { Play } from 'lucide-react'
import { useRecord, type IncidentDetail } from '../useSnapshot'
import { local, serviceName } from '../display'
import { Badge, RunList, Stats } from './Common'
import { Button } from './ui/button'

import { MaintenanceActions } from './MaintenanceActions'
import { type Controls } from '../maintenance'

function IncidentMaintenance({ id }: { id: string }) {
  const { data } = useRecord<Controls>('/api/maintenance')
  const entry = data?.availability?.redeploy
  const eligible = data?.actions?.includes('redeploy') && entry?.incident === id && entry.state === 'ready'
  return <MaintenanceActions {...data} incident={id} actions={eligible ? ['redeploy'] : []} />
}

const reasons = {
  failure: 'Repeated failed checks',
  unknown: 'Repeated inconclusive checks',
  no_healthy_sample: 'No healthy sample across repeated checks',
}

function Launch({ incident }: { incident: IncidentDetail }) {
  const navigate = useNavigate()
  const dialog = useRef<HTMLDialogElement>(null)
  const requestId = useRef('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const opening = incident.events.find((event) => event.event.startsWith('open · '))
  function review() {
    setError('')
    dialog.current?.querySelector('form')?.reset()
    requestId.current = crypto.randomUUID()
    dialog.current?.showModal()
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    const guidance = new FormData(event.currentTarget).get('guidance')
    try {
      const response = await fetch('/api/incidents/' + incident.id + '/investigations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        redirect: 'error',
        body: JSON.stringify({ guidance, request_id: requestId.current }),
        signal: AbortSignal.timeout(15000),
      })
      const result = await response.json()
      if (!response.ok) {
        setError(result.error || 'Launch refused.')
        return
      }
      if (!result.id) throw new Error()
      await navigate('/investigations/' + result.id)
    } catch {
      setError('Launch unconfirmed. Check linked investigations before retrying.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <Button className="bg-primary text-primary-foreground" onClick={review}>
        <Play size={15} />
        Investigate
      </Button>
      <dialog
        ref={dialog}
        aria-labelledby="review-title"
        onCancel={(event) => {
          if (busy) event.preventDefault()
        }}
      >
        <form onSubmit={submit}>
          <h2 id="review-title">Investigate {serviceName(incident.check)}</h2>
          <p>
            {incident.state} · Last check {incident.last_status} ·{' '}
            {local(incident.last_observed_at)}
          </p>
          {opening?.detail && <p>Opening evidence · {opening.detail}</p>}
          <p>This read-only investigation uses model quota and may send a Slack notification.</p>
          <label>
            Optional guidance
            <textarea
              name="guidance"
              maxLength={1024}
              rows={4}
              placeholder="Keep credentials and secrets out of this field."
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="row justify-end">
            <Button disabled={busy} onClick={() => dialog.current?.close()}>
              Cancel
            </Button>
            <Button className="bg-primary text-primary-foreground" type="submit" disabled={busy}>
              {busy ? 'Starting…' : 'Start investigation'}
            </Button>
          </div>
        </form>
      </dialog>
    </>
  )
}

export function IncidentPage({ id }: { id: string }) {
  const query = useRecord<IncidentDetail>('/api/incidents/' + encodeURIComponent(id))
  if (query.error) return <p role="alert">{query.error.message}</p>
  const item = query.data
  if (!item) return <p role="status">Loading incident…</p>
  const priority = item.events.findLast((event) => event.priority)?.priority
  const minutes = Math.floor(
    (Date.parse(item.resolved_at || item.last_observed_at) - Date.parse(item.first_detected_at)) /
      60000,
  )
  const running = item.runs.some((run) => run.state === 'running')
  return (
    <>
      <Link to="/incidents">← Incidents</Link>
      <div className="section-title">
        <h1>{serviceName(item.check)}</h1>
        <Badge state={item.state} />
      </div>
      <p>
        {item.opening_reason ? reasons[item.opening_reason] : 'Waiting for confirmation'} · #
        {item.id.slice(0, 8)}
      </p>
      {item.check === 'jellyfin' && item.state === 'open' && item.last_status === 'failing' &&
        <IncidentMaintenance key={item.id} id={item.id} />}
      <Stats
        items={[
          ['Last check', item.last_status],
          ['Priority', priority || 'Unrecorded'],
          ['Observed', minutes + ' min'],
          ['Streak', item.streak + ' checks'],
        ]}
      />
      <div className="section-title">
        <h2>Investigations</h2>
        {item.can_launch && !running && <Launch incident={item} />}
      </div>
      <RunList items={item.runs} />
      <div className="split">
        <section className="panel inset">
          <h2>Incident timeline</h2>
          {!item.events.length && <p>No events recorded.</p>}
          <ol className="timeline">
            {item.events.map((event, index) => (
              <li key={index}>
                <strong>{event.event}</strong>
                <small>{local(event.at)}</small>
                {event.detail && <p>{event.detail}</p>}
              </li>
            ))}
          </ol>
        </section>
        <section className="panel inset">
          <h2>Check history</h2>
          <dl className="fields">
            {Object.entries({
              'First detected': item.first_detected_at,
              Opened: item.opened_at,
              'Last observed': item.last_observed_at,
              Resolved: item.resolved_at,
            }).map(
              ([label, time]) =>
                time && (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{local(time)}</dd>
                  </div>
                ),
            )}
          </dl>
          <small>{item.id}</small>
          <h3>Historical context</h3>
          {!item.recurrence ? (
            <p>No earlier matches or enough same-time samples yet. Comparisons need three prior days.</p>
          ) : (
            <section>
              {item.recurrence.baseline && <p>{item.recurrence.baseline}</p>}
              {item.recurrence.prior.length > 0 && (
                <p>Same check and opening reason · up to 7 matches in the prior 14 days</p>
              )}
              {item.recurrence.daily_streak > 0 && (
                <strong>Possible daily pattern · {item.recurrence.daily_streak} detections 23–25 hours apart</strong>
              )}
              {item.recurrence.prior.map((prior) => (
                <p key={prior.id}>
                  <Link to={'/incidents/' + prior.id}>{local(prior.detected)}</Link>
                  {' · '}Resolved in ~{prior.minutes} min
                  {prior.action && <small>{prior.action} request · {prior.outcome ?? 'unknown'}</small>}
                </p>
              ))}
            </section>
          )}
        </section>
      </div>
    </>
  )
}
