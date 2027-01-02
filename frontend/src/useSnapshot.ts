import { useQuery } from '@tanstack/react-query'

export type ServiceStatus = 'ok' | 'failing' | 'unknown'
export type IncidentState = 'pending' | 'open' | 'recovering' | 'resolved'
export type InvestigationState =
  'running' | 'completed' | 'inconclusive' | 'budget_exhausted' | 'error' | 'interrupted'

export interface ServiceSample {
  at: number
  status: ServiceStatus
  detail: string
}
export interface Service {
  name: string
  interval: number
  verifying?: boolean
  samples: ServiceSample[]
}
export interface Incident {
  id: string
  check: string
  state: IncidentState
  last_status: ServiceStatus
  first_detected_at: string
  last_observed_at: string
  opened_at: string | null
  resolved_at: string | null
  latest_run_id?: string | null
  opening_reason: 'failure' | 'unknown' | 'no_healthy_sample' | null
  streak: number
}
export interface IncidentDetail extends Incident {
  recurrence?: {
    baseline: string | null
    daily_streak: number
    prior: { id: string; detected: string; minutes: number; action: string | null; outcome: string | null }[]
  } | null
  can_launch: boolean
  events: { at: number; event: string; detail: string; priority: string | null }[]
  runs: Pick<Investigation, 'id' | 'state' | 'at'>[]
}
export interface Call {
  id: string
  tool: string
  ms: number
  error?: string
  read_failed?: boolean
  truncated?: boolean
  evidence?: Record<string, unknown>
}
export interface Turn {
  turn: number
  model?: string
  input: number
  output: number
}
export interface Investigation {
  id: string
  summary: string
  state: InvestigationState
  source: string
  at: number
  incident_id: string | null
  incident_check: string | null
  events: ((Turn | Call) & { at: number })[]
  report: {
    // Narrative reports
    conclusion?: string
    confidence?: 'high' | 'medium' | 'low'
    narrative?: string
    remediation?: string
    // Reports stored before the narrative format
    summary?: string
    hypothesis?: string
    recommendation?: string
    evidence_ids?: string[]
  } | null
}
export interface Snapshot {
  now: number
  cards: Service[]
  incidents: Incident[]
  runs: Investigation[]
  auto: boolean
  guide_refresh: boolean
  vm_start: boolean
  redeploy: boolean
  // Whether this browser may start an investigation: loopback, or signed in through Cloudflare Access.
  can_ask?: boolean
}

export function useRecord<T>(path: string) {
  return useQuery({
    queryKey: [path],
    async queryFn({ signal }): Promise<T> {
      const response = await fetch(path, {
        cache: 'no-store',
        redirect: 'error',
        signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
      })
      if (response.status === 404) throw new Error('Record unavailable or expired.')
      if (!response.ok) throw new Error('Dashboard unavailable.')
      return response.json()
    },
    retry: false,
    refetchInterval: 10000,
  })
}

export function useSnapshot() {
  return useRecord<Snapshot>('/api/status')
}
