import { test, expect } from '@playwright/test'

const incidentId = '11111111-1111-4111-8111-111111111111'
const runId = '22222222-2222-4222-8222-222222222222'
const incidentPath = '/incidents/' + incidentId
const runPath = '/investigations/' + runId
const now = 1700000200
const at = new Date(now * 1000).toISOString()
const incident = {
  id: incidentId,
  check: 'jellyfin',
  state: 'open',
  first_detected_at: at,
  opened_at: at,
  last_observed_at: at,
  latest_run_id: runId,
  opening_reason: 'failure',
  last_status: 'failing',
  streak: 2,
  can_launch: true,
  recurrence: {
    daily_streak: 3,
    prior: [1, 2].map((days) => ({
      id: 'prior-' + days, detected: new Date((now - days * 86400) * 1000).toISOString(),
      minutes: 20, action: null, outcome: null,
    })),
  },
  events: [{ at: now, event: 'open · failing', detail: 'Degraded', priority: 'high' }],
  runs: [],
}
const run = {
  id: runId,
  state: 'completed',
  at: now,
  summary: 'Check the service',
  source: 'manual',
  incident_id: incidentId,
  incident_check: 'jellyfin',
  events: [
    { turn: 1, at: now, input: 200, output: 30, model: 'test' },
    {
      tool: 'get_jellyfin_health',
      ms: 29,
      id: 'call-1',
      at: now + 2,
      evidence: { status_code: 503 },
    },
  ],
  report: {
    summary: '<img src=x onerror=alert(1)>',
    hypothesis: 'Degraded',
    recommendation: 'Check logs',
    evidence_ids: ['call-1'],
  },
}
const cards = [
  'jellyfin',
  'truenas',
  'hdhomerun',
  'export',
  'ubuntu-mcp',
  'jellyfin-external',
  'xmltv-file',
  'jellyfin-guide',
].map((name) => ({
  name,
  interval: 60,
  samples: [
    {
      at: now - 12,
      status: name === 'jellyfin' ? 'failing' : 'ok',
      detail: name === 'jellyfin' ? 'Degraded' : 'Healthy',
    },
  ],
}))
const snapshot = {
  now,
  cards,
  incidents: [incident],
  runs: [run],
  auto: true,
  guide_refresh: true,
  redeploy: false,
}

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/status') return route.fulfill({ json: snapshot })
    if (path === '/api' + incidentPath) return route.fulfill({ json: incident })
    if (path === '/api' + runPath) return route.fulfill({ json: run })
    return route.fulfill({ status: 404 })
  })
})

test('history, incident links, deep reload and safe expandable evidence', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByText('1 check needs attention')).toBeVisible()
  const jellyfin = page.getByRole('article', { name: 'Jellyfin' })
  await expect(jellyfin.getByText('down', { exact: true })).toBeVisible()
  const first = jellyfin.locator('.check-row').first()
  await expect(first.locator('.strip li')).toHaveCount(24)
  await first.getByRole('button').click()
  await page.getByRole('button', { name: 'Refresh dashboard' }).click()
  await expect(first.locator('.history')).toBeVisible()
  await first.getByText('Latest investigation').click()
  await page.reload()
  await expect(page.getByText(run.report.summary)).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
  await page.locator('main summary').click()
  await expect(page.getByText('503')).toBeVisible()
  await page.getByText(/Source incident/).click()
  await expect(page.getByText('Incident timeline')).toBeVisible()
  await expect(page.getByText(/Possible daily pattern/)).toBeVisible()
  await expect(page.locator('a[href="/incidents/prior-1"]')).toBeVisible()
  await page.goBack()
  await expect(page.getByText('Execution timeline')).toBeVisible()
})

test('only a confirmed manual launch posts and reuses its request id on retry', async ({
  page,
}) => {
  const requests: Record<string, string>[] = []
  await page.route('**/api' + incidentPath + '/investigations', (route) => {
    requests.push(route.request().postDataJSON())
    if (requests.length === 1) return route.fulfill({ status: 409, json: { error: 'busy' } })
    return route.fulfill({ status: 202, json: { id: runId } })
  })
  await page.goto(incidentPath)
  await page.getByRole('button', { name: 'Investigate' }).click()
  await page.getByLabel('Optional guidance').fill('check availability')
  expect(requests).toHaveLength(0)
  await page.getByText('Start investigation').click()
  await expect(page.getByRole('alert')).toHaveText('busy')
  await page.getByText('Start investigation').click()
  await expect(page).toHaveURL(runPath)
  expect(requests).toHaveLength(2)
  expect(requests[0].guidance).toBe('check availability')
  expect(requests[0].request_id).toMatch(/^[a-f0-9-]{36}$/)
  expect(requests[0]).toEqual(requests[1])
})

test('mobile layout, missing data, overdue checks and disabled launches', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await page.route('**/api/status', (route) =>
    route.fulfill({
      json: {
        ...snapshot,
        now: now + 200,
        cards: [...cards, { name: 'other', interval: 30, samples: [] }],
      },
    }),
  )
  await page.goto('/')
  await expect(page.getByText('Checks overdue')).toBeVisible()
  await expect(page.getByText('Waiting for first check', { exact: true })).toBeVisible()
  await page.route('**/api' + incidentPath, (route) =>
    route.fulfill({ json: { ...incident, can_launch: false } }),
  )
  for (const path of ['/', incidentPath, runPath]) {
    await page.goto(path)
    await expect(page.locator('h1')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
    await expect(page.getByRole('button', { name: 'Investigate', exact: true })).toHaveCount(0)
  }
})

test('offline and expired records never imply health', async ({ page }) => {
  await page.route('**/api/status', (route) => route.fulfill({ status: 503 }))
  await page.goto('/')
  await expect(page.getByRole('alert')).toContainText('unavailable')
  await page.goto('/incidents/missing')
  await expect(page.getByRole('alert')).toContainText('expired')
})

test('a running investigation updates in place without losing expanded evidence', async ({
  page,
}) => {
  let complete = false
  await page.route('**/api' + runPath, (route) => {
    if (complete) return route.fulfill({ json: run })
    return route.fulfill({ json: { ...run, state: 'running', report: null } })
  })
  await page.goto(runPath)
  await expect(page.getByText('Investigation in progress…')).toBeVisible()
  await page.locator('main summary').click()
  complete = true
  await expect(page.getByText('Report submitted')).toBeVisible({
    timeout: 16000,
  })
  await expect(page.getByText('503')).toBeVisible()
  await expect(page.getByText('cited')).toBeVisible()
})

test('list routes show linked records and work after reload', async ({ page }) => {
  await page.goto('/')
  for (const label of ['Incidents', 'Investigations']) {
    await page.getByRole('navigation').getByRole('link', { name: label }).click()
    await page.reload()
    await expect(page.getByRole('heading', { name: label, level: 1 })).toBeVisible()
  }
  await page.locator('a.run').click()
  await expect(page).toHaveURL(runPath)
})

test('configuration is read-only and grouped by service after reload', async ({ page }) => {
  await page.route('**/api/configuration', (route) =>
    route.fulfill({
      json: {
        provider: 'openai',
        model: 'test-model',
        daily: 12,
        slack: false,
        slack_approval: 'connected',
        history_days: 30,
        turns: 8,
        calls: 16,
        deadline: 120,
        tool_timeout: 15,
        tools: ['get_truenas_apps'],
      },
    }),
  )
  await page.goto('/')
  await page.getByRole('link', { name: 'Configuration' }).click()
  await expect(page).toHaveURL('/configuration')
  await page.reload()
  await expect(page.getByText('test-model')).toBeVisible()
  await expect(page.locator('dl > div').filter({ hasText: 'Slack approval connection' })).toContainText('connected')
  await expect(
    page.locator('dl > div').filter({ hasText: 'Jellyfin guide refresh' }),
  ).toContainText('Enabled')
  await expect(page.locator('dl > div').filter({ hasText: 'Jellyfin redeploy' })).toContainText(
    'Disabled',
  )
  await page.getByText('TrueNAS · 1 tool').click()
  await expect(page.getByText('get_truenas_apps')).toBeVisible()
  await expect(page.locator('.settings :is(input, button, select, textarea)')).toHaveCount(0)
  await page.setViewportSize({ width: 375, height: 800 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
})

test('guide failures degrade Jellyfin independently of production and Ubuntu', async ({ page }) => {
  await page.route('**/api/status', (route) =>
    route.fulfill({
      json: {
        ...snapshot,
        cards: cards.map(({ name, interval }) => ({
          name,
          interval,
          samples: [
            {
              at: now,
              detail: 'Sample',
              status:
                name === 'jellyfin-guide' ? 'failing' : name === 'ubuntu-mcp' ? 'unknown' : 'ok',
            },
          ],
        })),
      },
    }),
  )
  await page.goto('/')
  await expect(page.getByRole('article')).toHaveCount(4)
  const jellyfin = page.getByRole('article', { name: 'Jellyfin' })
  await expect(jellyfin.getByText('degraded')).toBeVisible()
  await expect(jellyfin.getByText('Guide coverage')).toBeVisible()
  const nas = page.getByRole('article', { name: 'TrueNAS' })
  await expect(nas.getByText('healthy')).toBeVisible()
  await expect(nas.getByRole('heading', { level: 4 })).toHaveText([
    'API health',
    'XMLTV file coverage',
  ])
  const ubuntu = page.getByRole('article', { name: 'Ubuntu' })
  await expect(ubuntu.getByRole('heading', { level: 4 })).toHaveText([
    'MCP connectivity',
    'TV guide export',
  ])
  await expect(ubuntu.locator('.badge').first()).toHaveText('unknown')
})

test('old services links land on a full-width two-by-two overview', async ({ page }) => {
  await page.setViewportSize({ width: 1720, height: 960 })
  await page.route('**/api/status', (route) =>
    route.fulfill({
      json: {
        ...snapshot,
        cards: cards.filter((card) => !['jellyfin-external', 'xmltv-file'].includes(card.name)),
      },
    }),
  )
  await page.goto('/services')
  await expect(page).toHaveURL('/')
  await expect(page.getByRole('link', { name: 'Services' })).toHaveCount(0)
  const groups = page.getByRole('article')
  await expect(groups).toHaveCount(4)
  const bounds = () =>
    groups.evaluateAll((items) => items.map((item) => item.getBoundingClientRect()))
  const [a, c, b, d] = await bounds()
  const area = await page.locator('.cards').boundingBox()
  expect(a.left).toBe(area!.x)
  expect(b.right).toBeCloseTo(area!.x + area!.width, 0)
  expect(a.top).toBe(b.top)
  expect(c.left).toBe(a.left)
  expect(d.right).toBe(b.right)
  expect(c.top - a.bottom).toBeCloseTo(14, 0)
  expect(d.top - b.bottom).toBeCloseTo(14, 0)
  const ubuntu = groups.filter({ hasText: 'Ubuntu' }).getByRole('button').first()
  const jellyfin = groups.filter({ hasText: 'Jellyfin' }).getByRole('button').first()
  await ubuntu.click()
  const [, nas, , tuner] = await bounds()
  expect(nas.top).toBeGreaterThan(c.top)
  expect(tuner.top).toBe(d.top)
  await jellyfin.click()
  const [, nasAfter, , tunerAfter] = await bounds()
  expect(nasAfter.top).toBe(nas.top)
  expect(tunerAfter.top).toBeGreaterThan(tuner.top)
  await page.setViewportSize({ width: 375, height: 812 })
  const mobile = await bounds()
  expect(new Set(mobile.map((card) => card.left)).size).toBe(1)
  expect(mobile[1].top).toBeGreaterThan(mobile[0].bottom)
})

test('overview keeps each activity link below its list across layouts', async ({ page }) => {
  await page.setViewportSize({ width: 1720, height: 960 })
  await page.goto('/')
  const sections = page.locator('.recent-activity > section')
  await expect(sections).toHaveCount(2)
  for (const name of ['incidents', 'investigations']) {
    const section = sections.filter({
      has: page.getByRole('heading', { name: new RegExp(name, 'i') }),
    })
    const link = section.getByRole('link', { name: 'View all ' + name })
    await expect(link).toHaveAttribute('href', '/' + name)
    const list = await section.locator('.panel').boundingBox()
    expect((await link.boundingBox())!.y).toBeGreaterThanOrEqual(list!.y + list!.height)
  }
  const bounds = () =>
    sections.evaluateAll((items) => items.map((item) => item.getBoundingClientRect()))
  const [left, right] = await bounds()
  expect(left.top).toBe(right.top)
  expect(left.right).toBeLessThan(right.left)
  await page.setViewportSize({ width: 375, height: 812 })
  const [top, bottom] = await bounds()
  expect(top.bottom).toBeLessThanOrEqual(bottom.top)
})

test('VM incidents degrade TrueNAS independently of guest MCP connectivity', async ({ page }) => {
  await page.route('**/api/status', (route) =>
    route.fulfill({
      json: {
        ...snapshot,
        cards: [
          { name: 'truenas-vms', interval: 60, samples: [{ at: now, status: 'failing', detail: 'build STOPPED' }] },
          { name: 'ubuntu-mcp', interval: 60, samples: [{ at: now, status: 'unknown', detail: 'Timeout' }] },
        ],
      },
    }),
  )
  await page.goto('/')
  const nas = page.getByRole('article', { name: 'TrueNAS' })
  await expect(nas.getByText('Virtual machines')).toBeVisible()
  await expect(nas.locator('.badge').first()).toHaveText('degraded')
  const ubuntu = page.getByRole('article', { name: 'Ubuntu' })
  await expect(ubuntu.locator('.badge').first()).toHaveText('unknown')
})

test('maintenance shows stale inventory, image-only updates and plain-text notes', async ({ page }) => {
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: {
    enabled: true, failed: true, scanned: now, apps: [
      { name: 'metrics', state: 'RUNNING', human_version: '1', upgrade_available: true,
        latest_version: '2', changelog: '<img src=x> Fix' },
      { name: 'reader', state: 'STOPPED', human_version: '1', image_updates_available: true },
    ],
  }}))
  await page.goto('/')
  await page.getByRole('link', { name: 'Maintenance' }).click()
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('Latest scan failed')
  await expect(page.getByText('Container image update available')).toBeVisible()
  await page.getByText('TrueNAS release notes').click()
  await expect(page.getByText('<img src=x> Fix')).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
})

test('incident without a comparison explains missing history', async ({ page }) => {
  await page.route('**/api' + incidentPath, (route) =>
    route.fulfill({ json: { ...incident, recurrence: null } }))
  await page.goto(incidentPath)
  await expect(page.getByText(/Comparisons need three prior days/)).toBeVisible()
})

test('release assessment links the target and displays evidence as text', async ({ page }) => {
  const url = 'https://github.com/amir20/dozzle/releases/tag/v2.0.0'
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: {
    enabled: true, scanned: now, apps: [{
      name: 'dozzle', state: 'RUNNING', version: '1', human_version: 'v1.0.0_1', upgrade_available: true,
      latest_version: '2', upgrade_human_version: '2.0.0_2',
      release: { project: 'amir20/dozzle', target: '2.0.0', url, prerelease: true, truncated: true, ending: 'Migration required', notes: '<img src=x> Updated parser' },
      assessment: { urgency: 'medium', deployment_risk: 'high', risk_rationale: 'Migration', summary: 'Parser updated', rationale: 'Reliability fix',
        breaking_changes: 'Not stated', evidence: 'Updated parser' },
    }],
  }}))
  await page.goto('/maintenance')
  await expect(page.locator('.version-change strong')).toHaveText(['1.0.0', '2.0.0'])
  await expect(page.locator('.version-change .sr-only')).toHaveText(['Installed', 'Available'])
  await expect(page.locator('.version-change svg')).toBeVisible()
  await expect(page.locator('.catalog-version svg')).toBeVisible()
  await expect(page.getByText('medium urgency')).toBeVisible()
  await expect(page.getByText('Pre-release')).toBeVisible()
  await expect(page.getByText('high deployment risk')).toBeVisible()
  await expect(page.getByText(/Partial notes/)).toBeVisible()
  await page.getByText('AI assessment').click()
  await expect(page.locator('blockquote')).toContainText('Updated parser')
  await expect(page.getByRole('link', { name: /amir20/ })).toHaveAttribute('href', url)
  await page.getByText('Upstream release notes').click()
  await expect(page.getByText('<img src=x> Updated parser')).toBeVisible()
  await expect(page.getByText('Migration required')).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
})

test('failed lookup links the exact release tags attempted', async ({ page }) => {
  const tag = 'https://github.com/Sonarr/Sonarr/releases/tag/'
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: {
    enabled: true, scanned: now, apps: [{
      name: 'sonarr', state: 'RUNNING', human_version: '5.0.0.3119_1.3.44',
      release_status: 'Release lookup failed · GitHub returned HTTP 403',
      release_attempts: [tag + 'v5.0.0.3190', tag + '5.0.0.3190'],
    }],
  }}))
  await page.goto('/maintenance')
  await expect(page.getByText(/GitHub returned HTTP 403/)).toBeVisible()
  await expect(page.locator('article a')).toHaveCount(2)
  await expect(page.locator('article a').last()).toHaveAttribute('href', tag + '5.0.0.3190')
})

test('catalog-only update shows the application version once', async ({ page }) => {
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: {
    enabled: true, scanned: now, apps: [{
      name: 'dozzle', state: 'RUNNING', version: '1.1.81', human_version: 'v11.6.3_1.1.81',
      upgrade_available: true, latest_version: '1.1.86', upgrade_human_version: '11.6.3_1.1.86',
      release_status: 'Catalog change · application version unchanged',
    }],
  }}))
  await page.goto('/maintenance')
  await expect(page.locator('.version-change strong')).toHaveText(['11.6.3'])
  await expect(page.getByText('· app version unchanged')).toBeVisible()
  await expect(page.getByText(/Catalog change/)).toHaveCount(0)
  await expect(page.locator('.catalog-version span:not(.sr-only)')).toHaveText(['Catalog 1.1.81', '1.1.86'])
  await expect(page.locator('.catalog-version svg')).toBeVisible()
})

test('maintenance cards align despite differing metadata', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 920 })
  const app = { state: 'RUNNING', version: '1', human_version: '2.0_1', upgrade_available: true,
    latest_version: '2', upgrade_human_version: '2.0_2', release_status: 'No verified upstream mapping' }
  await page.route('**/api/maintenance', (route) => route.fulfill({ json: {
    enabled: true, scanned: now, apps: [
      { ...app, name: 'reader' },
      { ...app, name: 'metrics', upgrade_human_version: '3.0_2', changelog: 'Fixes',
        release_status: 'Assessment deferred · retry cooldown', eligible_at: now + 3600 },
      { ...app, name: 'video', image_updates_available: true },
      { ...app, name: 'music', state: 'STOPPED' },
    ],
  }}))
  await page.goto('/maintenance')
  await expect(page.getByText(/Eligible/)).toBeVisible()
  await expect(page.getByText('No verified upstream mapping')).toHaveCount(0)
  const cards = await page.locator('article').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))
  expect(new Set(cards.map(card => card.height)).size).toBe(1)
  expect(cards[1].left - cards[0].right).toBe(16)
  expect(cards[2].top - cards[0].bottom).toBe(16)
  expect(cards[3].top).toBe(cards[2].top)
})

test('Ubuntu approval discloses dependencies and submits only the preview ID', async ({ page }) => {
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, availability: { security: { state: 'ready' } }, actions: ['security'], apps: [], scanned: now,
  }}))
  const requests: unknown[] = []
  await page.route('**/api/maintenance/decision', route => {
    const data = route.request().postDataJSON()
    requests.push(data)
    return route.fulfill({ json: data.op === 'preview' ? {
      id: runId, plan: { scope: 'security', packages: [
        { name: 'patch', current: '1', target: '2', security: true },
        { name: 'lib', current: null, target: '3', security: false },
      ] },
    } : { state: 'verifying' } })
  })
  await page.goto('/maintenance')
  await page.getByText('Review Ubuntu security updates').click()
  await expect(page.getByText('Awaiting your approval')).toBeVisible()
  await page.getByText('New installations (1)').click()
  await expect(page.getByRole('listitem').filter({ hasText: 'Required dependency outside security pockets' })).toContainText('lib')
  await page.getByText('Approve Ubuntu security updates').click()
  await expect(page.getByText(/request · verifying/)).toBeVisible()
  const modal = page.getByRole('dialog')
  await expect(modal.getByRole('button')).toHaveCount(1)
  await modal.getByRole('button', { name: 'Close' }).click()
  await expect(modal).toBeHidden()
  expect(requests).toEqual([{ op: 'preview', scope: 'security' }, { op: 'approve', id: runId }])
})

test('full preview separates new drivers and flags an existing reboot', async ({ page }) => {
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, availability: { all: { state: 'ready' } }, actions: ['all'], apps: [], scanned: now,
  }}))
  await page.route('**/api/maintenance/decision', route => route.fulfill({ json: {
    id: runId, plan: { scope: 'all', reboot_required: true, packages: [
      { name: 'driver-535', current: '535.1', target: '535.2', security: true },
      { name: 'driver-580', current: null, target: '580.1', security: false },
      { name: 'other', current: '1', target: '2', security: false },
    ] },
  }}))
  await page.goto('/maintenance')
  await page.getByText('Review All Ubuntu updates').click()
  await expect(page.getByText('Reboot pending')).toBeVisible()
  await expect(page.getByText('3 package changes')).toBeVisible()
  await expect(page.getByText('driver-580', { exact: true })).toBeHidden()
  await page.getByText('New installations (1)').click()
  await page.getByText('Upgrades (2)').click()
  await expect(page.locator('details').filter({ hasText: 'New installations (1)' })).toContainText('driver-580')
  await expect(page.locator('details').filter({ hasText: 'Upgrades (2)' })).toContainText('535.1 → 535.2')
  await expect(page.getByRole('button', { name: /Approve Ubuntu reboot/ })).toHaveCount(0)
})

test('preview-only guest shows a pending reboot without an approval', async ({ page }) => {
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, availability: { reboot: { state: 'preview' } }, actions: ['reboot'], apps: [], scanned: now,
  }}))
  await page.route('**/api/maintenance/decision', route => route.fulfill({ json: {
    plan: { scope: 'reboot', reboot_required: true, preview_only: true },
  }}))
  await page.goto('/maintenance')
  await page.getByText('Review Ubuntu reboot').click()
  await expect(page.getByText(/Execution is disabled on Ubuntu/)).toBeVisible()
  await expect(page.getByText(/Reboot required/)).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve Ubuntu reboot/ })).toHaveCount(0)
})

test('Slack and dashboard share a single maintenance decision', async ({ page }) => {
  let sent = false
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, availability: { reboot: { state: 'ready' } }, actions: ['reboot'], slack_approval: 'connected', apps: [], scanned: now,
    activity: sent ? [{ reference: runId.slice(0, 8), created: now, scope: 'reboot', state: 'rejected' }] : [],
  }}))
  await page.route('**/api/maintenance/decision', route => {
    const body = route.request().postDataJSON()
    if (body.op === 'preview') return route.fulfill({ json: {
      id: runId, plan: { scope: 'reboot', reboot_required: true },
    } })
    expect(body).toEqual({ op: 'slack', id: runId })
    sent = true
    return route.fulfill({ json: { state: 'sent' } })
  })
  await page.goto('/maintenance')
  await page.getByText('Review Ubuntu reboot').click()
  await page.getByRole('button', { name: 'Send to Slack' }).click()
  await expect(page.getByText('Decision recorded · rejected')).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve Ubuntu reboot/ })).toHaveCount(0)
})

test('maintenance links to eligible resources and omits unknown controls', async ({ page }) => {
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, actions: ['security', 'reboot', 'redeploy', 'jellyfin', 'future'], apps: [], scanned: now,
    availability: {
      security: { state: 'preview', changes: 12 }, reboot: { state: 'ready' },
      jellyfin: { state: 'ready', installed: '12_1', available: '13_2', version: '1', target: '2' },
      redeploy: { state: 'ready', incident: incidentId },
    },
  }}))
  await page.goto('/maintenance')
  const alerts = page.getByRole('region', { name: 'Maintenance available' })
  await expect(alerts.getByRole('link')).toHaveCount(2)
  await alerts.getByText('Jellyfin upgrade').click()
  await expect(page).toHaveURL(/#app-jellyfin$/)
  await expect(page.locator('#app-jellyfin button')).toHaveText('Review Jellyfin upgrade')
  await alerts.getByText('Ubuntu reboot required').click()
  await expect(page).toHaveURL(/#vm-ubuntu$/)
  await expect(page.locator('#vm-ubuntu')).toContainText('12 package changes')
  await expect(page.getByRole('button', { name: /redeploy|future|^Preview$/i })).toHaveCount(0)
  await page.route('**/api/maintenance/decision', route => route.fulfill({ json: {
    id: runId, plan: { scope: 'redeploy', incident: incidentId, installed: '12_1' },
  }}))
  await page.goto(incidentPath)
  const preview = page.waitForRequest('**/api/maintenance/decision')
  await page.getByRole('button', { name: 'Review Jellyfin redeploy' }).click()
  expect((await preview).postDataJSON()).toEqual({ op: 'preview', scope: 'redeploy', incident: incidentId })
  await expect(page.getByText(/Check DVR/)).toBeVisible()
})

test('Jellyfin review leaves the grid in place and dismisses without a decision', async ({ page }) => {
  const app = { state: 'RUNNING', version: '1.3.27', human_version: '12.4_1.3.27',
    latest_version: '1.3.29', upgrade_human_version: '12.4_1.3.29', upgrade_available: true }
  await page.route('**/api/maintenance', route => route.fulfill({ json: {
    enabled: true, scanned: now, actions: ['jellyfin'], availability: { jellyfin: { state: 'ready' } },
    slack_approval: 'connected', apps: ['grafana', 'jellyfin', 'radarr'].map(name => ({ ...app, name })),
  }}))
  const calls: string[] = []
  await page.route('**/api/maintenance/decision', route => {
    calls.push(route.request().postDataJSON().op)
    return route.fulfill({ json: { id: runId, expires: now, plan: {
      scope: 'jellyfin', installed: app.human_version, available: app.upgrade_human_version,
      current: app.version, target: app.latest_version,
    } } })
  })
  await page.goto('/maintenance')
  const trigger = page.getByRole('button', { name: 'Review Jellyfin upgrade' })
  await trigger.scrollIntoViewIfNeeded()
  const grid = page.locator('.maintenance-grid')
  const before = await grid.boundingBox()
  await trigger.click()
  const modal = page.getByRole('dialog', { name: 'Jellyfin upgrade' })
  await expect(modal.getByText('12.4 (unchanged)')).toBeVisible()
  await expect(modal.getByText('1.3.27 → 1.3.29')).toBeVisible()
  await expect(modal.getByText('No active or paused streams')).toBeVisible()
  expect(await grid.boundingBox()).toEqual(before)
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
  await trigger.click()
  await modal.getByRole('button', { name: 'Close' }).click()
  await expect(modal).toBeHidden()
  expect(calls).toEqual(['preview', 'preview'])
})

test('narrative reports render a safe subset of Markdown', async ({ page }) => {
  let alerted = false
  page.on('dialog', async (dialog) => {
    alerted = true
    await dialog.dismiss()
  })
  const narrative = [
    '## Incident account',
    '',
    'At 01:10 the export ran `run.sh` and **succeeded**.',
    '',
    '- First finding',
    '- Second finding',
    '',
    '<img src=x onerror=alert(1)><script>alert(2)</script>',
    '',
    'See [the log](https://example.invalid/phish) for details.',
  ].join('\n')
  await page.route('**/api' + runPath, (route) =>
    route.fulfill({
      json: {
        ...run,
        report: {
          conclusion: 'The export is healthy.',
          confidence: 'medium',
          narrative,
          remediation: '1. Check the file.\n2. Recheck after the next run.',
          evidence_ids: ['call-1'],
        },
      },
    }),
  )
  await page.goto(runPath)
  const report = page.locator('.report')
  // The model's heading sits below the page's own section heading.
  await expect(report.getByRole('heading', { name: 'Incident account', level: 3 })).toBeVisible()
  await expect(report.locator('code', { hasText: 'run.sh' })).toBeVisible()
  await expect(report.locator('strong', { hasText: 'succeeded' })).toBeVisible()
  await expect(report.locator('ul > li')).toHaveCount(2)
  await expect(report.locator('ol > li')).toHaveCount(2)
  await expect(report.locator('ol')).toHaveCSS('list-style-type', 'decimal')
  await expect(report.locator('ul')).toHaveCSS('list-style-type', 'disc')
  // No raw HTML, no images and no clickable links from model output.
  await expect(report.locator('img, script')).toHaveCount(0)
  await expect(report.locator('a')).toHaveCount(0)
  await expect(report.getByText('the log')).toBeVisible()
  expect(alerted).toBe(false)
})

test('the investigations page launches a read-only investigation from the composer', async ({ page }) => {
  let posted: { question?: string; request_id?: string } = {}
  await page.route('**/api/status', (route) => route.fulfill({ json: { ...snapshot, can_ask: true } }))
  await page.route('**/api/investigations', async (route) => {
    posted = route.request().postDataJSON()
    return route.fulfill({ status: 202, json: { id: runId } })
  })
  await page.goto('/investigations')
  const box = page.getByRole('textbox', { name: 'What would you like Clanker to investigate?' })
  const launch = page.getByRole('button', { name: 'Launch investigation' })
  await expect(page.getByText('Read-only')).toBeVisible()
  await expect(launch).toBeDisabled()
  // A preset fills the box and never launches by itself.
  await page.getByRole('button', { name: 'Check storage health' }).click()
  await expect(box).toHaveValue(/^Check storage health: pools, disks/)
  expect(posted).toEqual({})
  await box.fill('Web pages feel slow to load on the LAN')
  await launch.click()
  await expect(page).toHaveURL(runPath)
  expect(posted.question).toBe('Web pages feel slow to load on the LAN')
  expect(posted.request_id).toMatch(/^[0-9a-f-]{36}$/)
})

test('launch refusals show under the box and the composer hides without launch access', async ({ page }) => {
  await page.route('**/api/status', (route) => route.fulfill({ json: { ...snapshot, can_ask: true } }))
  await page.route('**/api/investigations', (route) =>
    route.fulfill({ status: 409, json: { error: 'Another investigation is running. Try again when it finishes.' } }))
  await page.goto('/investigations')
  await page.getByRole('textbox', { name: 'What would you like Clanker to investigate?' }).fill('Check DNS')
  await page.getByRole('button', { name: 'Launch investigation' }).click()
  await expect(page.getByRole('alert')).toHaveText('Another investigation is running. Try again when it finishes.')
  await expect(page).toHaveURL('/investigations')

  await page.route('**/api/status', (route) => route.fulfill({ json: { ...snapshot, can_ask: false } }))
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Recent investigations' })).toBeVisible()
  await expect(page.getByRole('textbox')).toHaveCount(0)
})

test('tabs separate manual and incident-driven investigations and survive reload', async ({ page }) => {
  const monitored = { ...run, id: '33333333-3333-4333-8333-333333333333', source: 'monitor', state: 'running',
    incident_check: 'ubuntu-host', summary: 'Investigate ubuntu-host' }
  const asked = { ...run, id: '44444444-4444-4444-8444-444444444444', source: 'manual', incident_id: null,
    incident_check: null, summary: 'Web pages feel slow to load on the LAN', at: now - 28 * 60 }
  await page.route('**/api/status', (route) => route.fulfill({ json: { ...snapshot, runs: [asked, monitored] } }))
  await page.goto('/investigations')
  const rows = page.locator('a.run')
  await expect(rows).toHaveCount(2)
  await expect(rows.first()).toContainText('Web pages feel slow to load on the LAN')
  await expect(rows.first()).toContainText('Manual')
  await expect(rows.first()).toContainText('28 minutes ago')
  await expect(rows.nth(1)).toContainText('Incident-driven')
  await expect(rows.nth(1).locator('.run-status')).toHaveText('Investigating')
  await page.getByRole('tab', { name: 'Incident-driven' }).click()
  await expect(rows).toHaveCount(1)
  await page.reload()
  await expect(page.getByRole('tab', { name: 'Incident-driven' })).toHaveAttribute('aria-selected', 'true')
  await expect(rows).toHaveCount(1)
  await page.getByRole('tab', { name: 'Manual' }).click()
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('Web pages feel slow')
})
