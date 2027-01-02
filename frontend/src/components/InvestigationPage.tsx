import { Markdown } from './Markdown'
import { Link } from 'react-router'
import { useRecord, type Investigation, type Call } from '../useSnapshot'
import { local, serviceName } from '../display'
import { Badge, Stats } from './Common'

function Evidence({ call, cited }: { call: Call; cited: boolean }) {
  const failed = call.error || call.read_failed
  const action = call.tool === 'refresh_jellyfin_guide' || call.tool === 'redeploy_jellyfin' || call.tool === 'start_truenas_vm'
  let state = cited ? 'cited' : 'read'
  if (failed) state = 'failed'
  if (action) state = String(call.evidence?.outcome || 'unconfirmed')
  const fields = Object.entries(call.evidence ?? {})
  return (
    <details>
      <summary>
        <span>{call.tool.replace(/^get_/, '').replaceAll('_', ' ')}</span> · {call.ms} ms{' '}
        <Badge state={state} />
      </summary>
      {failed && <p className="warning">{call.error || 'Operation unconfirmed'}</p>}
      {call.truncated && <p>Result exceeded the size limit.</p>}
      {!fields.length && <small>No evidence snapshot stored.</small>}
      <dl className="fields">
        {fields.map(([key, value]) => (
          <div key={key}>
            <dt>{key.replaceAll('_', ' ')}</dt>
            <dd>{typeof value === 'object' ? JSON.stringify(value) : String(value)}</dd>
          </div>
        ))}
      </dl>
      <small>{call.id}</small>
    </details>
  )
}

export function InvestigationPage({ id }: { id: string }) {
  const query = useRecord<Investigation>('/api/investigations/' + encodeURIComponent(id))
  if (query.error) return <p role="alert">{query.error.message}</p>
  const run = query.data
  if (!run) return <p role="status">Loading investigation…</p>
  const turns = run.events.filter((event) => 'turn' in event)
  const tokens = turns.reduce((sum, turn) => sum + turn.input + turn.output, 0)
  const last = run.events.at(-1)?.at
  const elapsed =
    run.state === 'completed' && last && last >= run.at
      ? '~' + (last - run.at).toFixed(1) + ' s'
      : '—'
  const report = run.report
  return (
    <>
      <div className="links">
        <Link to="/investigations">← Investigations</Link>
        {run.incident_id && (
          <Link to={'/incidents/' + run.incident_id}>
            Source incident · {serviceName(run.incident_check || 'Incident')} #
            {run.incident_id.slice(0, 8)} →
          </Link>
        )}
      </div>
      <div className="section-title">
        <h1>Investigation</h1>
        <Badge state={run.state} />
      </div>
      <p>
        {run.source} · {local(run.at)}
      </p>
      <p className="mt-3">{run.summary}</p>
      <Stats
        items={[
          ['Model', turns[0]?.model || 'Unrecorded'],
          ['Duration', elapsed],
          ['Tool calls', run.events.filter((event) => 'tool' in event).length],
          ['Tokens', tokens.toLocaleString()],
        ]}
      />
      <div className="split">
        <section className="panel inset report">
          {report ? (
            Object.entries(
              report.conclusion
                ? {
                    [`Conclusion · ${report.confidence ?? 'unknown'} confidence`]: report.conclusion,
                    'What happened': report.narrative,
                    'Recommended action': report.remediation,
                  }
                : {
                    Findings: report.summary,
                    Assessment: report.hypothesis,
                    'Recommended action': report.recommendation,
                  },
            ).map(
              ([label, text]) =>
                text && (
                  <div key={label}>
                    <h2>{label}</h2>
                    <Markdown text={text} />
                  </div>
                ),
            )
          ) : (
            <p>{run.state === 'running' ? 'Investigation in progress…' : 'No report submitted.'}</p>
          )}
        </section>
        <section className="panel inset">
          <h2>Execution timeline</h2>
          <ol className="timeline">
            <li>Investigation started</li>
            {run.events.map((event, index) => {
              if ('turn' in event)
                return (
                  <li key={index}>
                    <strong>Model turn {event.turn}</strong>
                    <small>
                      {event.input} input · {event.output} output tokens
                    </small>
                  </li>
                )
              if ('tool' in event)
                return (
                  <li key={event.id}>
                    <Evidence
                      call={event}
                      cited={Boolean(report?.evidence_ids?.includes(event.id))}
                    />
                  </li>
                )
            })}
            <li>
              {run.state === 'completed'
                ? 'Report submitted'
                : run.state === 'running'
                  ? 'Working…'
                  : 'Stopped · ' + run.state.replaceAll('_', ' ')}
            </li>
          </ol>
        </section>
      </div>
    </>
  )
}
