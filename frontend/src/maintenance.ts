export const labels = {
  jellyfin: 'Jellyfin upgrade',
  redeploy: 'Jellyfin redeploy',
  security: 'Ubuntu security updates',
  all: 'All Ubuntu updates',
  reboot: 'Ubuntu reboot',
}
export type Scope = keyof typeof labels
export interface Controls {
  actions?: Scope[]
  availability?: Partial<Record<Scope, {
    state: 'ready' | 'preview' | 'blocked' | 'checking' | 'clear' | 'unknown' | 'busy'
    changes?: number
    incident?: string
    installed?: string
    available?: string
    version?: string
    target?: string
  }>>
  slack_approval?: 'connected' | 'offline'
  activity?: { reference: string; scope: Scope; created: number; state: string }[]
}
