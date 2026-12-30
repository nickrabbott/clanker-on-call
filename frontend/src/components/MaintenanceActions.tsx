import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { local } from '../display'
import { Stats } from './Common'
import { Button } from './ui/button'

const labels = {
  jellyfin: 'Jellyfin upgrade',
  security: 'Ubuntu security updates',
  all: 'All Ubuntu updates',
  reboot: 'Ubuntu reboot',
}
type Scope = keyof typeof labels
export interface Controls {
  actions?: Scope[]
  activity?: { scope: Scope; created: number; state: string }[]
}

interface Preview {
  id?: string
  expires?: number
  plan: {
    scope: Scope
    installed?: string
    available?: string
    reboot_required?: boolean
    preview_only?: boolean
    packages?: { name: string; current: string | null; target: string; security: boolean }[]
  }
}

export function MaintenanceActions({ actions, activity }: Controls) {
  const [review, setReview] = useState<Preview>()
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const client = useQueryClient()
  if (!actions?.length) return null

  async function request(body: { op: 'preview'; scope: Scope } | { op: 'approve' | 'reject'; id: string }) {
    setBusy(true)
    setMessage('')
    try {
      const response = await fetch('/api/maintenance/decision', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), redirect: 'error', signal: AbortSignal.timeout(100000),
      })
      if (!response.ok) throw new Error()
      const result = await response.json()
      if (body.op === 'preview') setReview(result)
      else {
        setReview(undefined)
        setMessage('Maintenance request · ' + result.state)
      }
    } catch {
      setReview(undefined)
      setMessage(body.op === 'preview'
        ? 'Preview unavailable. Check access, service health and update eligibility.'
        : 'Decision could not be confirmed. Check activity and the host before retrying.')
    } finally {
      setBusy(false)
      void client.invalidateQueries({ queryKey: ['/api/maintenance'] })
    }
  }

  const plan = review?.plan
  return (
    <section className="panel inset my-5 space-y-3">
      <h2>Operator approval</h2>
      {!review && <div className="flex flex-wrap gap-2">
        {actions.map(scope => <Button key={scope} disabled={busy}
          onClick={() => request({ op: 'preview', scope })}>Preview {labels[scope]}</Button>)}
      </div>}
      {busy && <p role="status">Checking maintenance request…</p>}
      {message && <p role="status">{message}</p>}
      {review && plan && <>
        <h3>{labels[plan.scope]}</h3>
        {plan.preview_only && <p>Preview only · Execution is disabled on Ubuntu.</p>}
        {plan.scope === 'jellyfin' ? <>
          <p>{plan.installed} → {plan.available}</p>
          <p>Playback is idle. Check DVR recordings manually before interrupting Jellyfin.</p>
        </> : plan.scope === 'reboot' ?
          <p>{plan.reboot_required ? 'Reboot required. All guest services will be interrupted.' : 'No reboot required.'}</p> :
          <PackagePreview plan={plan} />}
        {review.expires && <p>Approval expires {local(review.expires)}</p>}
        <div className="flex flex-wrap gap-2">
          {review.id ? <>
            <Button disabled={busy} onClick={() => request({ op: 'reject', id: review.id! })}>Reject</Button>
            <Button className="bg-primary text-primary-foreground" disabled={busy}
              onClick={() => request({ op: 'approve', id: review.id! })}>Approve {labels[plan.scope]}</Button>
          </> : <Button onClick={() => setReview(undefined)}>Close</Button>}
        </div>
      </>}
      {activity?.map(item => <p key={item.created}>{local(item.created)} · {labels[item.scope]} · {item.state}</p>)}
    </section>
  )
}


function PackagePreview({ plan }: { plan: Preview['plan'] }) {
  const packages = plan.packages ?? []
  const groups = [
    { label: 'New installations', items: packages.filter(pkg => pkg.current === null) },
    { label: 'Upgrades', items: packages.filter(pkg => pkg.current !== null) },
  ]
  return (
    <>
      {plan.reboot_required && (
        <p className="rounded-lg bg-amber-400/10 px-3 py-2 text-amber-200">
          <strong>Reboot pending</strong> · Ubuntu already requested a reboot before this update.
        </p>
      )}
      <Stats items={[
        ['Package changes', packages.length],
        ['Upgrades', groups[1].items.length],
        ['New installations', groups[0].items.length],
        ['Security', packages.filter(pkg => pkg.security).length],
      ]} />
      {packages.length === 0 ? <p>No eligible package changes.</p> : <>
        <p>Services may restart. Reboot requires separate approval.</p>
        {groups.map(({ label, items }) => items.length > 0 && (
          <details key={label} open>
            <summary className="cursor-pointer font-semibold">{label} ({items.length})</summary>
            <ul className="max-h-64 overflow-auto divide-y divide-border [overflow-wrap:anywhere]">
              {items.map(pkg => <li className="py-2" key={pkg.name}>
                <strong>{pkg.name}</strong>
                <span className="text-sm">{pkg.security ? ' · Security' : plan.scope === 'security'
                  ? ' · Required dependency outside security pockets' : ''}</span>
                <div className="text-sm">{pkg.current !== null && <>{pkg.current} → </>}{pkg.target}</div>
              </li>)}
            </ul>
          </details>
        ))}
      </>}
    </>
  )
}
