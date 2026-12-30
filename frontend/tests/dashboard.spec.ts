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
  await page.locator('a.record').click()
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

test('incident without a comparison explains missing history', async ({ page }) => {
  await page.route('**/api' + incidentPath, (route) =>
    route.fulfill({ json: { ...incident, recurrence: null } }))
  await page.goto(incidentPath)
  await expect(page.getByText(/Comparisons need three prior days/)).toBeVisible()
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
