// Render the built app with synthetic API responses. Never proxy to the agent.
import { chromium } from '@playwright/test'
import { preview } from 'vite'

const now = Date.parse('2026-12-27T06:34:00Z') / 1000
const iso = (seconds) => new Date((now - seconds) * 1000).toISOString()
const id = 'c83aa021-68a9-41f3-a3cb-00f5c2503475'
const check = 'jellyfin-guide'
const tools = [
  'get_jellyfin_health',
  'get_export_status',
  'get_xmltv_coverage',
  'get_jellyfin_guide_coverage',
  'get_jellyfin_refresh_status',
]
const evidence = [
  { status_code: 200 },
  { timer_active: true, share_mounted: true },
  { minimum_hours: 47.5 },
  { minimum_hours: 23.5 },
  { state: 'Idle' },
]
const run = {
  id: 'f252d308-167f-490b-b311-63fe779a2373',
  state: 'completed',
  source: 'monitor',
  at: now - 48,
  incident_id: id,
  incident_check: check,
  summary: 'Investigate low Jellyfin guide coverage',
  events: [
    { turn: 1, model: 'gpt-6-luna', input: 464, output: 104, at: now - 46 },
    ...tools.map((tool, i) => ({
      tool,
      id: 'call_' + (i + 1),
      ms: [18, 67, 120, 93, 12][i],
      at: now - 45,
      evidence: evidence[i],
    })),
    { turn: 2, input: 1305, output: 298, at: now - 38 },
  ],
  report: {
    summary:
      'Jellyfin has 23.5 hours of listings left. The XMLTV file has 47.5 hours. The export completed successfully and the share is mounted.',
    hypothesis:
      'Jellyfin appears to be serving an earlier import. The guide refresh is idle and the source contains another day of listings.',
    recommendation:
      'Refresh the Jellyfin guide and verify that all three channels have at least 24 hours of coverage. Leave the export schedule unchanged.',
    evidence_ids: tools.map((_, i) => 'call_' + (i + 1)),
  },
}
const incident = {
  id,
  check,
  state: 'open',
  last_status: 'failing',
  streak: 3,
  first_detected_at: iso(185),
  opened_at: iso(65),
  last_observed_at: iso(65),
  resolved_at: null,
  opening_reason: 'failure',
  latest_run_id: run.id,
  can_launch: true,
  runs: [run],
  events: [
    {
      event: 'pending · failing',
      detail: 'Guide coverage dropped below 24 hours.',
      at: iso(185),
      priority: 'medium',
    },
    {
      event: 'open · failing',
      detail: 'Three consecutive checks below target.',
      at: iso(65),
      priority: 'medium',
    },
  ],
}
const cards = Object.entries({
  jellyfin: 'Healthy · 18 ms',
  'jellyfin-guide': '23.5 h minimum · 24 h target · 3 channels',
  'xmltv-file': '47.5 h minimum · 24 h target · 3 channels',
  export: 'Last export completed at midnight',
  'ubuntu-mcp': 'MCP session initialized',
  'ubuntu-host': 'Up 12.4 d · load 0.18/CPU · memory 62% available · fullest disk / 41%',
  truenas: 'READY',
  'truenas-pools': 'tank · 55% used · last scrub clean · limit 90%',
  'truenas-vms': 'media RUNNING (ID 1)',
  hdhomerun: '4 tuners reported · 21 ms',
  'npm-proxy': 'TLS OK · certificate 72.4 d left · 14 d target · 32.75 ms',
  'npm-admin': 'Status OK · 53.53 ms',
  cloudflared: 'Tunnel healthy · 4 edge connections',
  grafana: 'Database OK · 14.2 ms',
  loki: 'Ready · 8.9 ms',
  'calibre-web': 'Login page served · 26.26 ms',
  pihole: 'Upstream resolving · 12.5 ms · blocking effective',
  'pihole-blocking': 'Blocking enabled · 123,456 list domains · 18.2% blocked (today) · lists 2 d old',
}).map(([name, detail]) => ({
  name,
  interval: 60,
  samples: Array.from({ length: 24 }, (_, i) => ({
    detail,
    at: now - (name === check ? 65 : 5) - i * 60,
    status: name === check && i < 3 ? 'failing' : 'ok',
  })),
}))
const responses = {
  '/api/status': {
    now,
    cards,
    auto: true,
    guide_refresh: false,
    redeploy: false,
    vm_start: false,
    incidents: [incident],
    runs: [run],
  },
  ['/api/incidents/' + id]: incident,
  ['/api/investigations/' + run.id]: run,
  '/api/configuration': {
    provider: 'openai',
    model: 'gpt-6-luna',
    daily: 20,
    history_days: 30,
    slack: true,
    turns: 8,
    calls: 16,
    deadline: 120,
    tool_timeout: 15,
    tools: [
      ...tools,
      'get_hdhomerun_health',
      'get_truenas_apps',
      'get_truenas_health',
      'get_truenas_pools',
      'get_ubuntu_host',
      'get_npm_admin_health',
      'get_npm_proxy_health',
      'get_cloudflared_health',
      'get_grafana_health',
      'get_loki_health',
      'get_calibre_web_health',
      'get_pihole_dns',
      'get_pihole_stats',
      'get_jellyfin_recordings',
    ],
    settings_file: true,
  },
}
const server = await preview({
  configFile: false,
  preview: { host: '127.0.0.1', port: 5197, strictPort: true },
})
try {
  const browser = await chromium.launch({ channel: process.env.CI ? undefined : 'chrome' })
  try {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 900 },
      timezoneId: 'America/Chicago',
      locale: 'en-US',
    })
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url())
      if (url.origin !== 'http://127.0.0.1:5197') return route.abort()
      if (url.pathname.startsWith('/api/')) return route.fulfill({ json: responses[url.pathname] })
      return route.continue()
    })
    for (const [name, path, selector] of [
      ['overview', '/', '.cards'],
      ['incident', '/incidents/' + id, '.timeline'],
      ['investigation', '/investigations/' + run.id, '.report'],
      ['configuration', '/configuration', '.settings'],
    ]) {
      await page.goto('http://127.0.0.1:5197' + path)
      await page.locator(selector).first().waitFor({ timeout: 5000 })
      await page.screenshot({ path: '../docs/screenshots/' + name + '.png', fullPage: true })
    }
  } finally {
    await browser.close()
  }
} finally {
  await server.close()
}
