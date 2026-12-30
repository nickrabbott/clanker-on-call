import { useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQueryClient } from '@tanstack/react-query'
import { local } from '../display'
import { CircleCheck, TriangleAlert, RotateCcw, ShieldCheck, X } from 'lucide-react'
import { Button } from './ui/button'

import { labels, type Scope, type Controls } from '../maintenance'

interface Preview {
  id?: string
  expires?: number
  plan: {
    scope: Scope
    incident?: string
    current?: string
    target?: string
    installed?: string
    available?: string
    reboot_required?: boolean
    preview_only?: boolean
    packages?: { name: string; current: string | null; target: string; security: boolean }[]
  }
}

export function MaintenanceActions({ actions, activity, slack_approval, incident }: Controls & { incident?: string }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const title = useId()
  const previewRequest = useRef<AbortController | null>(null)
  const [selected, setSelected] = useState<Scope>()
  const [review, setReview] = useState<Preview>()
  const [message, setMessage] = useState('')
  const [sent, setSent] = useState(false)
  const [busy, setBusy] = useState(false)
  const client = useQueryClient()
  if (!actions?.length && !selected) return null

  function open(scope: Scope) {
    previewRequest.current = new AbortController()
    setSelected(scope)
    setReview(undefined)
    setSent(false)
    dialog.current?.showModal()
    void request({ op: 'preview', scope })
  }

  async function request(body: { op: 'preview'; scope: Scope } | { op: 'approve' | 'reject' | 'slack'; id: string }) {
    const preview = body.op === 'preview' ? previewRequest.current : null
    const timeout = AbortSignal.timeout(100000)
    setBusy(true)
    setMessage('')
    try {
      const response = await fetch('/api/maintenance/decision', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body.op === 'preview' && incident ? { ...body, incident } : body), redirect: 'error', signal: preview ? AbortSignal.any([timeout, preview.signal]) : timeout,
      })
      if (!response.ok) throw new Error()
      const result = await response.json()
      if (preview?.signal.aborted) return
      if (body.op === 'slack') {
        setSent(true)
        setMessage('Sent to Slack. The first valid decision here or in Slack applies.')
      } else if (body.op === 'preview') {
        setReview(result)
        setSent(false)
      } else {
        setReview(undefined)
        setMessage('Maintenance request · ' + result.state)
      }
    } catch {
      if (preview?.signal.aborted) return
      if (body.op === 'slack') {
        setMessage('Slack delivery unconfirmed. Check the channel or decide here.')
        return
      }
      setReview(undefined)
      setMessage(body.op === 'preview'
        ? 'Preview unavailable. Check access, service health and update eligibility.'
        : 'Decision could not be confirmed. Check activity and the host before retrying.')
    } finally {
      if (!preview?.signal.aborted) setBusy(false)
      void client.invalidateQueries({ queryKey: ['/api/maintenance'] })
    }
  }

  const decision = review?.id && activity?.find(item => item.reference === review.id?.slice(0, 8))
  const plan = review?.plan
  const pending = Boolean(review?.id && !decision)
  return (
    <div className="mt-4 flex flex-wrap gap-2">
      {actions?.filter(scope => Object.hasOwn(labels, scope)).map(scope => (
        <Button key={scope} onClick={() => open(scope)}>Review {labels[scope]}</Button>
      ))}
      {createPortal(
        <dialog ref={dialog} aria-labelledby={title} className="maintenance-dialog"
          onCancel={event => { if (busy && review) event.preventDefault() }}
          onClose={() => {
            previewRequest.current?.abort()
            setBusy(false)
            setSelected(undefined)
            setReview(undefined)
            setMessage('')
          }}>
          <header className="flex items-start justify-between gap-3">
            <div>
              <span className="kicker text-primary">Maintenance review</span>
              <h2 id={title} className="mt-1">{selected && labels[selected]}</h2>
            </div>
            <Button aria-label="Close" className="p-2" disabled={busy && !!review}
              onClick={() => dialog.current?.close()}><X size={18} /></Button>
          </header>
          <div className="my-4 space-y-4">
          {pending && <p className="text-sm font-medium text-amber-200">Awaiting your approval</p>}
          {busy && <p role="status">Checking maintenance request…</p>}
          {message && !decision && <p role="status">{message}</p>}
          {decision && <p role="status">Decision recorded · {decision.state}</p>}
          {review && plan && !decision && <>
            {plan.preview_only && <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <ShieldCheck size={16} aria-hidden className="shrink-0 text-primary" />
              Preview only · Execution is disabled on Ubuntu.
            </p>}
            {plan.scope === 'jellyfin' || plan.scope === 'redeploy' ?
              <JellyfinPreview plan={plan} /> : plan.scope === 'reboot' ?
              <p>{plan.reboot_required ? 'Reboot required. All guest services will be interrupted.' : 'No reboot required.'}</p> :
              <PackagePreview plan={plan} />}
            {pending && review.expires && <small className="block text-muted-foreground">
              Dashboard approval expires {local(review.expires)} · #{review.id?.slice(0, 8)}
            </small>}
          </>}
          </div>
          {review?.id && plan && !decision && (
            <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
                {slack_approval && !sent && (
                  <Button className="mr-auto" disabled={busy || slack_approval === 'offline'}
                    onClick={() => request({ op: 'slack', id: review.id! })}>
                    {slack_approval === 'connected' ? 'Send to Slack' : 'Slack offline'}
                  </Button>
                )}
                <Button disabled={busy} onClick={() => request({ op: 'reject', id: review.id! })}>Reject</Button>
                <Button className="bg-primary text-primary-foreground" disabled={busy}
                  onClick={() => request({ op: 'approve', id: review.id! })}>Approve {labels[plan.scope]}</Button>
            </footer>
          )}
        </dialog>, document.body)}
    </div>
  )
}

function JellyfinPreview({ plan }: { plan: Preview['plan'] }) {
  const upgrade = plan.scope === 'jellyfin'
  function version(value?: string, catalog?: string) {
    return catalog && value?.endsWith('_' + catalog) ? value.slice(0, -catalog.length - 1) : value
  }
  const installed = version(plan.installed, upgrade ? plan.current : plan.target)
  const available = version(plan.available, plan.target)
  return <>
    <dl className="divide-y divide-border rounded-lg border border-border bg-background/40 px-4">
      <div className="flex flex-wrap justify-between gap-2 py-3">
        <dt className="text-muted-foreground">Application</dt>
        <dd className="font-semibold">{installed}{upgrade && (installed === available ? ' (unchanged)' : ' → ' + available)}</dd>
      </div>
      {plan.target && <div className="flex flex-wrap justify-between gap-2 py-3">
        <dt className="text-muted-foreground">Catalog</dt>
        <dd>{upgrade && plan.current + ' → '}{plan.target}</dd>
      </div>}
    </dl>
    {!upgrade && <p>Recreate Jellyfin · Incident {plan.incident}</p>}
    <ul className="space-y-2 text-sm">
      <li className="flex items-center gap-2">{upgrade
        ? <CircleCheck size={17} className="text-primary" />
        : <TriangleAlert size={17} className="text-amber-200" />}
        {upgrade ? 'Jellyfin is healthy' : 'Jellyfin API failure confirmed'}</li>
      <li className="flex items-center gap-2"><CircleCheck size={17} className="text-primary" />No active or paused streams</li>
      <li className="flex items-start gap-2 text-amber-200"><TriangleAlert size={17} className="mt-0.5 shrink-0" />
        Check DVR recordings manually before interrupting Jellyfin.</li>
    </ul>
  </>
}

function PackagePreview({ plan }: { plan: Preview['plan'] }) {
  const packages = plan.packages ?? []
  const groups = [
    { label: 'New installations', items: packages.filter(pkg => pkg.current === null) },
    { label: 'Upgrades', items: packages.filter(pkg => pkg.current !== null) },
  ]
  const security = packages.filter(pkg => pkg.security).length
  return (
    <>
      {packages.length > 0 && <p className="text-muted-foreground">
        <strong className="text-foreground">{packages.length} package changes</strong>
        {' · '}{groups[1].items.length} upgrades · {groups[0].items.length} new installations
        {' · '}{security} security packages
      </p>}
      {plan.reboot_required && (
        <p className="flex flex-wrap items-center gap-2 text-sm text-amber-200">
          <RotateCcw size={15} aria-hidden /><strong>Reboot pending</strong>
          <span>Ubuntu requested a reboot before this update.</span>
        </p>
      )}
      {packages.length === 0 ? <p>No eligible package changes.</p> : <>
        <p className="text-sm text-muted-foreground">Services may restart. Reboot requires separate approval.</p>
        {plan.scope === 'security' && security < packages.length &&
          <p className="text-sm text-amber-200">{packages.length - security} dependencies outside security pockets</p>}
        {groups.map(({ label, items }) => items.length > 0 && (
          <details key={label} className="rounded-lg border border-border bg-background/40 px-3 py-2 text-sm">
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
