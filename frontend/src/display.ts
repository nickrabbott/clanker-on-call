import type { Service } from './useSnapshot'

const names: Record<string, string> = {
  jellyfin: 'Jellyfin',
  'jellyfin-external': 'Jellyfin HTTPS',
  'jellyfin-guide': 'Jellyfin guide',
  export: 'Ubuntu export',
  'truenas-vms': 'TrueNAS VMs',
  'truenas-pools': 'TrueNAS pools',
  'ubuntu-mcp': 'Ubuntu MCP',
  'ubuntu-host': 'Ubuntu host',
  'xmltv-file': 'XMLTV file',
  truenas: 'TrueNAS',
  hdhomerun: 'HDHomeRun',
  'npm-admin': 'NPM admin',
  'npm-proxy': 'NPM proxy',
  grafana: 'Grafana',
  loki: 'Loki',
  'logs-fresh': 'Logs arriving',
  prometheus: 'Prometheus',
  'metrics-fresh': 'Metrics arriving',
  cloudflared: 'Cloudflare Tunnel',
  'calibre-web': 'Calibre-Web',
  pihole: 'Pi-hole DNS',
  'pihole-blocking': 'Pi-hole blocking',
}
export function serviceName(key: string) {
  return names[key] ?? key
}
export function local(time: number | string) {
  if (typeof time === 'number') return new Date(time * 1000).toLocaleString()
  return new Date(time).toLocaleString()
}
export function age(seconds: number) {
  if (seconds < 60) return 'just now'
  if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago'
  if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago'
  return Math.floor(seconds / 86400) + 'd ago'
}
export function displayStatus(service: Service, now: number) {
  const latest = service.samples[0]
  if (!latest) return 'waiting'
  if (now - latest.at > service.interval + 90) return 'overdue'
  return latest.status
}
