import { displayStatus, serviceName } from './display'
import type { Service } from './useSnapshot'

// Grouping changes presentation only. Incidents and schedules keep the original check IDs.
const groups = [
  { id: 'ubuntu', title: 'Ubuntu', checks: ['ubuntu-mcp', 'ubuntu-host', 'export'] },
  {
    id: 'jellyfin',
    title: 'Jellyfin',
    checks: ['jellyfin', 'jellyfin-external', 'jellyfin-guide'],
  },
  { id: 'truenas', title: 'TrueNAS', checks: ['truenas', 'truenas-pools', 'truenas-vms', 'xmltv-file'] },
  { id: 'hdhomerun', title: 'HDHomeRun', checks: ['hdhomerun'] },
  { id: 'npm', title: 'Nginx Proxy Manager', checks: ['npm-proxy', 'npm-admin'] },
  { id: 'grafana', title: 'Grafana', checks: ['grafana'] },
  { id: 'loki', title: 'Loki', checks: ['loki', 'logs-fresh'] },
  { id: 'prometheus', title: 'Prometheus', checks: ['prometheus', 'metrics-fresh'] },
  { id: 'cloudflared', title: 'Cloudflare Tunnel', checks: ['cloudflared'] },
  { id: 'calibre', title: 'Calibre-Web', checks: ['calibre-web'] },
  { id: 'pihole', title: 'Pi-hole', checks: ['pihole', 'pihole-blocking'] },
]

const labels = new Map([
  ['jellyfin', 'API health'],
  ['jellyfin-external', 'External HTTPS'],
  ['jellyfin-guide', 'Guide coverage'],
  ['export', 'TV guide export'],
  ['xmltv-file', 'XMLTV file coverage'],
  ['truenas-vms', 'Virtual machines'],
  ['truenas-pools', 'Storage pools'],
  ['ubuntu-mcp', 'MCP connectivity'],
  ['ubuntu-host', 'Host health'],
  ['truenas', 'API health'],
  ['hdhomerun', 'Tuner discovery'],
  ['npm-proxy', 'Proxy TLS'],
  ['npm-admin', 'Admin API'],
  ['grafana', 'API health'],
  ['loki', 'Readiness'],
  ['logs-fresh', 'Logs arriving'],
  ['prometheus', 'Readiness'],
  ['metrics-fresh', 'Metrics arriving'],
  ['cloudflared', 'Edge connections'],
  ['calibre-web', 'Reachability'],
  ['pihole', 'DNS resolution'],
  ['pihole-blocking', 'Blocking'],
])

export function checkLabel(name: string) {
  return labels.get(name) ?? serviceName(name)
}

export function groupChecks(cards: Service[]) {
  const remaining = new Map(cards.map((card) => [card.name, card]))
  const result = []
  for (const group of groups) {
    const checks = []
    for (const name of group.checks) {
      const check = remaining.get(name)
      if (check) checks.push(check)
      remaining.delete(name)
    }
    if (checks.length) result.push({ ...group, checks })
  }
  for (const check of remaining.values()) {
    result.push({ id: check.name, title: serviceName(check.name), checks: [check] })
  }
  return result
}

const availability = new Set(['jellyfin', 'truenas', 'hdhomerun', 'npm-proxy', 'grafana', 'loki', 'prometheus', 'cloudflared', 'calibre-web', 'pihole'])

export function serviceStatus(checks: Service[], now: number) {
  const failed = checks.filter((check) => displayStatus(check, now) === 'failing')
  if (failed.some((check) => availability.has(check.name))) return 'down'
  if (failed.length) return 'degraded'
  if (checks.some((check) => displayStatus(check, now) !== 'ok')) return 'unknown'
  return 'healthy'
}
