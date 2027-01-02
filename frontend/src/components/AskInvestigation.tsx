import { useRef, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { MessageSquarePlus } from 'lucide-react'
import { Button } from './ui/button'

const examples = [
  'Which TrueNAS apps have been logging errors in the last 24 hours, and why?',
  'Web pages feel slow to load on the LAN',
  'Give me a health review of the homelab',
]

// Starts a manual investigation: triggered by a person, not by a failed check, like investigate "..." on
// the command line. Manual investigations are always read-only. The server applies the same access check,
// daily limit and one-at-a-time rule as launching from an incident.
export function AskInvestigation() {
  const navigate = useNavigate()
  const dialog = useRef<HTMLDialogElement>(null)
  const requestId = useRef('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function open() {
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
    const question = String(new FormData(event.currentTarget).get('question') ?? '').trim()
    try {
      const response = await fetch('/api/investigations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        redirect: 'error',
        body: JSON.stringify({ question, request_id: requestId.current }),
        signal: AbortSignal.timeout(15000),
      })
      const result = await response.json()
      if (!response.ok) {
        setError(result.error || 'Investigation refused.')
        return
      }
      if (!result.id) throw new Error()
      dialog.current?.close()
      await navigate('/investigations/' + result.id)
    } catch {
      setError('Start unconfirmed. Check the list below before retrying.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="ask">
      <Button className="bg-primary text-primary-foreground" onClick={open}>
        <MessageSquarePlus size={15} />
        Launch investigation
      </Button>
      <p>Ask Clanker-on-call to perform a read-only investigation into anything in the homelab.</p>
      <dialog
        ref={dialog}
        aria-labelledby="ask-title"
        onCancel={(event) => {
          if (busy) event.preventDefault()
        }}
      >
        <form onSubmit={submit}>
          <h2 id="ask-title">Launch investigation</h2>
          <p>
            A read-only investigation across the homelab's logs, metrics and services. It uses model
            quota and may send a Slack notification.
          </p>
          <label>
            What should it look into?
            <textarea
              name="question"
              required
              minLength={3}
              maxLength={1000}
              rows={4}
              placeholder={examples.join('\n')}
            />
          </label>
          <p className="hint">Keep credentials and secrets out of this field.</p>
          {error && <p role="alert">{error}</p>}
          <div className="row justify-end">
            <Button type="button" disabled={busy} onClick={() => dialog.current?.close()}>
              Cancel
            </Button>
            <Button className="bg-primary text-primary-foreground" type="submit" disabled={busy}>
              {busy ? 'Starting…' : 'Investigate'}
            </Button>
          </div>
        </form>
      </dialog>
    </div>
  )
}
