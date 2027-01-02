// Each invocation starts a fresh browser. The fixture retains the completed
// report digest separately from the experiment's earlier, planned-only report.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { chromium } from 'playwright-core'

const input = []
for await (const chunk of process.stdin) input.push(chunk)
const { site, origin, graph, token, phase, experiment_id, digest } = JSON.parse(Buffer.concat(input).toString('utf8'))
assert(['compare', 'restart'].includes(phase))
for (const url of [site, origin]) assert.match(url, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/)
assert.match(graph, /^[A-Za-z0-9_-]{1,128}$/)
assert.match(experiment_id, /^[0-9a-f-]{36}$/)
const sha = /^[0-9a-f]{64}$/
assert.match(digest, sha)
const endpoint = origin + '/api/native-launch/experiments/' + graph
const hash = bytes => createHash('sha256').update(bytes).digest('hex')
const limit = 2 * 1024 * 1024
const browser = await chromium.launch({
  executablePath: process.env.NEXAWEAVE_EXPERIMENT_CHROMIUM || undefined, headless: true,
  args: ['--disable-background-networking', '--disable-component-update'],
})
const context = await browser.newContext({
  viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce', acceptDownloads: true, serviceWorkers: 'block',
})
const page = await context.newPage()
page.setDefaultTimeout(30000)
const panel = page.locator('#controlled-experiments')
const cx = name => panel.locator('.cx-' + name)
const report = cx('report')
const faults = [], replies = []
let step = 'connect', expected = null, observed = null

async function connect() {
  page.on('pageerror', () => faults.push('pageerror'))
  // All actions share one endpoint. Admit each exact expected request once,
  // before dispatch, including for downloads. Never admit a launch or cancel.
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url())
    if (req.method() === 'GET' && url.origin === site) return route.continue()
    if (req.method() === 'GET' && url.origin === 'https://fonts.googleapis.com' &&
        req.resourceType() === 'stylesheet') return route.abort()
    if (url.origin === origin && url.pathname.startsWith('/api/') && !url.search) {
      if (['GET', 'OPTIONS'].includes(req.method())) return route.continue()
      // The Workbench checks the project's allowance on connect and refresh.
      // Only the empty read is permitted alongside the planned experiment calls.
      if (req.method() === 'POST' && url.href === origin + '/api/operations/' + graph + '/allowance' &&
          req.postData() === '{}') return route.continue()
      if (url.href === endpoint && req.method() === 'POST' && expected &&
          isDeepStrictEqual(req.postDataJSON(), expected)) {
        expected = null
        // The client releases its reader after consuming the stream. Keep the
        // single upstream response before Chromium retires its network handle.
        const upstream = await route.fetch({ maxRedirects: 0, maxRetries: 0, timeout: 120000 })
        try {
          assert.equal(upstream.status(), 200)
          assert.equal(upstream.headers()['cache-control'], 'no-store')
          observed = await upstream.body()
          assert(observed.length <= limit)
          await route.fulfill({ response: upstream })
        } finally { await upstream.dispose() }
        return
      }
    }
    faults.push('unexpected ' + req.resourceType())
    return route.abort()
  })
  await page.goto(site + '/research')
  await page.locator('#workbench-language').selectOption('en')
  await page.locator('#api-origin').fill(origin)
  await page.locator('#graph-id').fill(graph)
  await page.locator('#bearer-token').fill(token)
  await page.locator('#bearer-token').press('Enter')
  await page.locator('.graph-overview').waitFor()
  assert.equal(await page.locator('#bearer-token').inputValue(), '')
  step = 'comparison setup'
  const comparePanel = page.locator('.experiment-comparison')
  const [status] = await Promise.all([
    page.waitForResponse(r => r.url() === origin + '/api/experiments/status' && r.request().method() === 'GET'),
    comparePanel.locator('.catalog-check').press('Enter'),
  ])
  assert.equal(status.status(), 200)
  assert.equal(status.headers()['cache-control'], 'no-store')
  assert.deepEqual(await status.json(), { success: true, data: { configured: false } })
  await comparePanel.getByRole('status').filter({ hasText: 'No configured experiment collection' }).waitFor()
  assert.equal(await comparePanel.locator('.catalog-load').count(), 0)
  await comparePanel.locator('.controlled-history').press('Enter')
  await cx('list:enabled').waitFor()
}

async function invoke(control, query) {
  assert(['list', 'open', 'read'].includes(query.action) || phase === 'compare' && query.action === 'report')
  assert.equal(expected, null)
  await control.waitFor()
  assert(await control.isEnabled())
  assert.equal(observed, null)
  expected = query
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === endpoint && r.request().method() === 'POST', { timeout: 120000 }),
    control.press('Enter'),
  ])
  replies.push([query.action, response.status()])
  assert.equal(expected, null)
  assert.equal(response.status(), 200)
  assert.equal(response.headers()['cache-control'], 'no-store')
  const bytes = observed
  observed = null
  assert(Buffer.isBuffer(bytes))
  assert(bytes.length <= limit)
  const { success, data } = JSON.parse(bytes.toString('utf8'))
  assert.equal(success, true)
  await cx('list:enabled').waitFor()
  return data
}

async function history() {
  step = 'saved plan'
  const list = await invoke(cx('list'), { action: 'list' })
  const item = list.plans.find(p => p.experiment_id === experiment_id)
  assert(item && Array.isArray(list.models))
  const plan = await invoke(cx('open[data-id="' + experiment_id + '"]'), { action: 'open', experiment_id })
  assert.equal(plan.experiment_id, experiment_id)
  assert.equal(plan.revision, item.revision)
  assert.equal(plan.factor, 'population')
  assert.deepEqual(plan.members.map(m => [m.ordinal, m.state, m.actors]), [[1, 'completed', 2], [2, 'completed', 3]])
  assert.equal(plan.members[0].seed, plan.members[1].seed)
  assert.equal(await cx('start').count(), 0)
  assert(await cx('cancel-remaining').isDisabled())
  for (const member of plan.members) {
    const row = panel.locator('article[data-ordinal="' + member.ordinal + '"]')
    assert.equal(await row.locator('details > code').textContent(), member.launch_id)
  }
  return plan
}

const readQuery = { action: 'read', experiment_id, digest }
const reopen = () => invoke(cx('read[data-digest="' + digest + '"]'), readQuery)
async function displayed(data, plan, left, right, question = 'summary') {
  assert.match(data.digest, sha)
  assert.equal(data.version, 3)
  assert.equal(data.experiment_id, experiment_id)
  assert.equal(data.plan_revision, plan.revision)
  assert.deepEqual([data.left, data.right, data.language, data.question], [left, right, 'en', question])
  assert.equal(data.parent_revision, question === 'summary' ? null : digest)
  assert.deepEqual(data.roster.map(r => r.launch_id), plan.members.map(r => r.launch_id))
  await cx('report[data-digest="' + data.digest + '"]').waitFor()
  assert.equal(await report.locator('.answer[lang=en]').textContent(), data.answer)
  assert.deepEqual(await report.locator('ul[lang=en] > li').allTextContents(), data.limits)
  assert.equal(await cx('left').inputValue(), String(left))
  assert.equal(await cx('right').inputValue(), String(right))
}

async function table(data, inspect) {
  const number = new Intl.NumberFormat('en', { maximumFractionDigits: 9 })
  let checked = 0
  for (const platform of data.platforms) {
    step = 'signed values ' + platform
    await cx('platform').selectOption(platform)
    const rows = data.metrics.filter(r => r.platform === platform)
    const rendered = await report.locator('tr[data-metric]').evaluateAll(trs => trs.map(tr => ({
      metric: tr.dataset.metric, values: [...tr.querySelectorAll('td')].map(td =>
        [...td.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent).join('').trim()),
    })))
    assert.deepEqual(rendered.map(r => r.metric), rows.map(r => r.metric))
    rows.forEach((row, i) => {
      if (row.left === null || row.right === null) return assert.equal(row.delta, null)
      assert(row.delta !== null && Math.abs(row.right - row.left - row.delta) <= 1e-9)
      assert.deepEqual(rendered[i].values, [number.format(row.left), number.format(row.right),
        (row.delta > 0 ? '+' : '') + number.format(row.delta)])
    })
    if (!inspect) continue
    step = 'occurrences ' + platform
    const metric = rows.find(r => r.metric === 'logged_actions')
    const trigger = report.locator('[data-metric="logged_actions"] .cx-inspect')
    await trigger.press('Enter')
    const drawer = report.locator('.drawer')
    await drawer.waitFor()
    for (const [i, side] of ['left', 'right'].entries()) {
      const ids = metric[side + '_citations']
      const entries = drawer.locator('.operands > section').nth(i).locator('[data-citation]')
      assert.deepEqual(await entries.evaluateAll(items => items.map(el => el.dataset.citation)), ids)
      const index = ids.findIndex(id => data.citations[id].stream === 'recording')
      assert(index >= 0)
      const entry = entries.nth(index), event = data.citations[ids[index]]
      assert.equal(event.ordinal, data[side])
      assert.equal(event.platform, platform)
      assert.match(event.sha256, sha)
      await entry.locator('summary').press('Enter')
      assert.equal(await entry.locator('code').textContent(), data.roster[event.ordinal - 1].recording_revision)
      assert.deepEqual(JSON.parse(await entry.locator('pre').innerText()), event)
      checked++
    }
    await page.keyboard.press('Escape')
    await drawer.waitFor({ state: 'hidden' })
    assert(await trigger.evaluate(el => el === document.activeElement))
  }
  return checked
}

async function compare(plan) {
  step = 'comparison'
  await cx('left').selectOption('1')
  await cx('right').selectOption('1')
  assert(await cx('compare').isDisabled())
  await cx('right').selectOption('2')
  await cx('language').selectOption('en')
  const query = { action: 'report', experiment_id, revision: plan.revision, left: 1, right: 2,
    language: 'en', question: 'summary', parent_revision: null }
  const summary = await invoke(cx('compare'), query)
  assert.equal(summary.digest, digest)
  await displayed(summary, plan, 1, 2)
  step = 'swap'
  await cx('swap').press('Enter')
  assert.equal(await report.count(), 0)
  const swapped = await invoke(cx('compare'), { ...query, left: 2, right: 1 })
  await displayed(swapped, plan, 2, 1)
  assert.notEqual(swapped.digest, digest)
  await table(swapped, false)
  assert.deepEqual(swapped.metrics.map(r => [r.platform, r.metric, r.left, r.right, r.left_citations, r.right_citations]),
    summary.metrics.map(r => [r.platform, r.metric, r.right, r.left, r.right_citations, r.left_citations]))
  const links = { swap: swapped.digest }
  for (const question of ['followup', 'challenge']) {
    step = question
    assert.deepEqual(await reopen(), summary)
    const result = await invoke(cx(question), { ...query, question, parent_revision: digest })
    await displayed(result, plan, 1, 2, question)
    assert.deepEqual(result.metrics, summary.metrics)
    assert.deepEqual(result.citations, summary.citations)
    links[question] = result.digest
  }
  return { summary, links }
}

async function layout(summary) {
  const fits = () => panel.evaluate(el => [el, el.querySelector('.cx'), el.querySelector('.cx-report')]
    .every(part => part.clientWidth > 0 && part.scrollWidth <= part.clientWidth + 1))
  step = 'zoom'
  assert(await fits())
  await page.locator('body').evaluate(el => { el.style.zoom = '200%' })
  assert(await fits())
  await page.locator('body').evaluate(el => el.style.removeProperty('zoom'))
  for (const width of [390, 320]) {
    step = 'width ' + width
    await page.setViewportSize({ width, height: 844 })
    assert(await fits())
  }
  for (const locale of ['zh', 'ms', 'en']) {
    step = 'locale ' + locale
    await page.locator('#workbench-language').selectOption(locale)
    await panel.locator('.cx[lang="' + locale + '"]').waitFor()
    assert(await fits())
    assert.equal(await report.locator('.answer[lang=en]').textContent(), summary.answer)
  }
}

async function download(name, extension, summary) {
  step = 'download ' + extension
  const [file, fresh, binding] = await Promise.all([
    page.waitForEvent('download', { timeout: 120000 }), invoke(cx(name), readQuery),
    page.waitForResponse(r => r.url() === origin + '/api/projects/binding' && r.request().method() === 'GET'),
  ])
  try {
    assert.equal(binding.status(), 200)
    assert.match(binding.headers()['x-project-revision'], sha)
    assert.deepEqual(fresh, summary)
    assert.equal(file.suggestedFilename(), 'experiment-' + digest + '.' + extension)
    const chunks = []
    let size = 0
    for await (const chunk of await file.createReadStream()) {
      size += chunk.length
      assert(size <= limit)
      chunks.push(chunk)
    }
    return Buffer.concat(chunks)
  } finally { await file.delete() }
}

async function exportsAndOffline(summary) {
  const bytes = await download('json', 'json', summary)
  const md = await download('markdown', 'md', summary)
  assert.deepEqual(md, Buffer.from(summary.markdown))
  const json = bytes.toString('utf8')
  assert.deepEqual(JSON.parse(json), summary)
  // Hash the original canonical bytes with only the receipt removed. Parsing
  // and serializing the numbers in JS would silently change Python 1.0 to 1.
  const parts = json.split('"digest":"' + digest + '",')
  assert.equal(parts.length, 2)
  assert.equal(hash(parts.join('')), digest)
  step = 'offline'
  let traffic = 0
  context.on('request', () => traffic++)
  // Deny all traffic during local file checks. A browser offline event
  // separately conceals the protected workspace, including these controls.
  await context.route('**/*', route => route.abort())
  await cx('file > summary').press('Enter')
  await cx('trusted').fill(digest)
  const status = cx('file').getByRole('status')
  async function check(buffer, expectedText) {
    await cx('file input[type=file]').setInputFiles({ name: 'experiment.json', mimeType: 'application/json', buffer })
    assert.equal(await status.textContent(), '')
    await cx('verify').press('Enter')
    await status.filter({ hasText: expectedText }).waitFor()
  }
  await check(bytes, /^File matches the saved digest/)
  await check(Buffer.from(json.replace('"markdown":"', '"markdown":"Changed ')), /^File verification failed/)
  await check(bytes.subarray(0, -1), /^File verification failed/)
  assert.equal(traffic, 0)
  await context.setOffline(true)
  await panel.waitFor({ state: 'hidden' })
  return { json: hash(bytes), markdown: hash(md) }
}

try {
  await connect()
  let plan = await history()
  let created
  if (phase === 'compare') {
    created = await compare(plan)
    step = 'refresh history'
    plan = await invoke(cx('refresh'), { action: 'open', experiment_id })
  }
  step = 'saved summary'
  const saved = plan.reports.find(r => r.digest === digest)
  assert(saved && saved.left === 1 && saved.right === 2 && saved.question === 'summary' && saved.language === 'en')
  step = 'saved reverse comparison'
  const reverse = plan.reports.find(r => r.left === 2 && r.right === 1 && r.question === 'summary' && r.language === 'en')
  assert(reverse && reverse.digest !== digest)
  if (created) assert.equal(reverse.digest, created.links.swap)
  const swapped = await invoke(cx('read[data-digest="' + reverse.digest + '"]'),
    { action: 'read', experiment_id, digest: reverse.digest })
  assert.equal(swapped.digest, reverse.digest)
  await displayed(swapped, plan, 2, 1)
  await table(swapped, false)
  step = 'saved forward comparison'
  const summary = await reopen()
  assert.equal(summary.digest, digest)
  assert.deepEqual(swapped.metrics.map(r => [r.platform, r.metric, r.left, r.right, r.delta]),
    summary.metrics.map(r => [r.platform, r.metric, r.right, r.left, r.delta == null ? null : -r.delta || 0]))
  if (created) assert.deepEqual(summary, created.summary)
  await displayed(summary, plan, 1, 2)
  assert.equal(summary.counts.completed, 2)
  const citations = await table(summary, true)
  assert(citations > 0)
  await layout(summary)
  const files = await exportsAndOffline(summary)
  assert.deepEqual(faults, [])
  await context.close()
  await browser.close()
  assert(!browser.isConnected())
  process.stdout.write(JSON.stringify({ phase, closed: true, digest, swap: reverse.digest, ...files, ...created?.links, citations }))
} catch (error) {
  // Do not include bearer tokens, raw assertions or report contents in diagnostics.
  const frames = [...String(error.stack).matchAll(/research-browser-controlled\.mjs:(\d+:\d+)/g)].slice(0, 4).map(m => m[1])
  console.error(JSON.stringify({ phase, step, kind: error.name, frames, faults: faults.slice(0, 5), replies: replies.slice(-12) }))
  process.exitCode = 1
} finally { if (browser.isConnected()) await browser.close() }
