// The Python fixture supplies only local origins, a one-session token and durable references.
// All scheduling actions go through the built /research application.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { chromium } from 'playwright-core'

const input = []
for await (const chunk of process.stdin) input.push(chunk)
const { phase, origin, site, token, graph, runs } = JSON.parse(Buffer.concat(input).toString('utf8'))
const writing = phase === 'control' || phase === 'fork'
assert(writing || ['compare', 'restart'].includes(phase))
for (const url of [origin, site]) assert.match(url, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/)
const launch = op => origin + '/api/native-launch/' + op + '/' + graph
const observe = op => origin + '/api/native-observations/' + op + '/' + graph
const identity = row => ({ schema_version: row.schema_version, launch_id: row.request.run_id, launch_sha256: row.launch_sha256 })
const lanes = ['twitter', 'reddit']
const hash = bytes => createHash('sha256').update(bytes).digest('hex')
const transcript = [], requests = [], faults = []
const browser = await chromium.launch({
  headless: true, executablePath: process.env.NEXAWEAVE_EXPERIMENT_CHROMIUM || undefined,
  args: ['--disable-background-networking', '--disable-component-update'],
})
const context = await browser.newContext({
  viewport: { width: 1280, height: 900 }, reducedMotion: 'reduce', acceptDownloads: true, serviceWorkers: 'block',
})
const page = await context.newPage()
page.setDefaultTimeout(30000)
const lab = page.locator('.experiment-lab')
const button = name => lab.getByRole('button', { name, exact: true })
const player = lab.getByRole('group', { name: /^Position · / })
const arm = name => player.locator('[data-arm="' + name + '"]')
const range = lab.locator('input[type=range]')
const filters = lab.locator('.filters select')
const issues = () => faults.slice(0, 5)
let step = 'connect'

async function protect() {
  page.on('pageerror', error => faults.push(error.name))
  const routes = [launch('history'), launch('reopen'), observe('recording')]
  if (writing) routes.push(launch('plan'), launch('start'))
  else routes.push(observe('compare'), observe('experiment-report'))
  if (phase === 'fork') routes.push(launch('fork-preview'))
  await context.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (url.origin === site && request.method() === 'GET') return route.continue()
    if (url.origin === origin && url.pathname.startsWith('/api/') && !url.search) {
      if (['GET', 'OPTIONS'].includes(request.method())) return route.continue()
      if (request.method() === 'POST' && routes.includes(url.href)) {
        requests.push(url.href)
        if (![launch('plan'), launch('start')].includes(url.href) ||
            requests.indexOf(url.href) === requests.length - 1) return route.continue()
      }
    }
    // The base application declares external fonts. Keep the profile offline.
    if (url.origin === 'https://fonts.googleapis.com' && url.pathname === '/css2' &&
        request.method() === 'GET' && request.resourceType() === 'stylesheet') return route.abort()
    faults.push('unexpected ' + request.resourceType())
    return route.abort()
  })
  page.on('response', response => {
    if (response.request().method() !== 'POST' || !routes.includes(response.url())) return
    transcript.push(response)
  })
}

async function read(response) {
  assert.equal(response.status(), 200)
  assert.equal(response.headers()['cache-control'], 'no-store')
  const raw = await response.body()
  assert(raw.length <= 2 * 1024 * 1024)
  const { success, data } = JSON.parse(raw.toString('utf8'))
  assert.equal(success, true)
  return { query: response.request().postDataJSON(), data }
}

async function invoke(url, action) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === url && r.request().method() === 'POST', { timeout: 90000 }),
    action.press('Enter'),
  ])
  return read(response)
}

async function openParent() {
  await page.goto(site + '/research')
  await page.locator('#workbench-language').selectOption('en')
  await page.locator('#api-origin').fill(origin)
  await page.locator('#graph-id').fill(graph)
  await page.locator('#bearer-token').fill(token)
  await page.locator('#bearer-token').press('Enter')
  await page.locator('.checkpoint-history').waitFor()
  assert.equal(await page.locator('#bearer-token').inputValue(), '')
  step = 'history'
  const { query, data } = await invoke(launch('history'), page.locator('.checkpoint-refresh'))
  assert.deepEqual(query, { schema_version: 1, offset: 0 })
  assert.equal(data.items.length, 1)
  const item = data.items[0]
  assert.equal(item.launch_id, runs.capture.launch_id)
  assert.equal(item.launch_sha256, runs.capture.launch_sha256)
  assert.equal(item.actors, 3)
  assert.equal(item.rounds, 3)
  step = 'reopen'
  const opened = await invoke(launch('reopen'), page.locator('[data-checkpoint-id="' + item.launch_id + '"]'))
  assert.deepEqual(opened.query, runs.capture)
  const { capture, checkpoint_info: cut, continuation, fork } = opened.data
  assert.equal(cut.completed_round, 2)
  assert.equal(cut.checkpoint_sha256, capture.receipt.evidence_sha256)
  for (const [key, row] of Object.entries({ capture, control: continuation, fork })) {
    if (!runs[key]) { assert(row == null); continue }
    assert.deepEqual(identity(row), runs[key])
    assert.equal(row.state, 'completed')
    if (phase === 'restart') assert.equal(row.authorization.model_calls_enabled, false)
    if (key !== 'capture') {
      assert.equal(row.request.source_run_id, capture.request.run_id)
      assert.equal(row.request.checkpoint_sha256, cut.checkpoint_sha256)
    }
  }
  await lab.getByRole('heading', { name: 'Experiment Lab' }).waitFor()
  await lab.locator('strong').filter({ hasText: /^2 \/ 3$/ }).waitFor()
  assert.equal(await lab.locator('.compare').isDisabled(), writing)
  return cut
}

async function recording(ref) {
  const events = []
  let first
  for (const response of transcript.filter(r => r.url() === observe('recording'))) {
    const { query, data } = await read(response)
    if (query.launch_id !== ref.launch_id) continue
    assert.deepEqual(query, { ...ref, offset: events.length, limit: 20 })
    first ??= data
    assert.equal(data.launch_id, ref.launch_id)
    assert.equal(data.revision, first.revision)
    assert.equal(data.events.length, Math.min(20, first.total - events.length))
    events.push(...data.events)
    assert.equal(data.next, events.length === first.total ? null : events.length)
  }
  assert(first && first.graph.state === 'verified' && first.graph.total > 0)
  assert.equal(events.length, first.total)
  const digests = {}
  for (const p of lanes) {
    const rows = events.filter(e => e.platform === p)
    assert(rows.length && rows.every((e, i) => e.index === i && /^[0-9a-f]{64}$/.test(e.sha256)))
    digests[p] = hash(Buffer.concat(rows.map(e => Buffer.from(e.sha256, 'hex'))))
  }
  return { events, digests }
}

async function evidence(trigger, id, event) {
  await trigger.press('Enter')
  const dialog = lab.getByRole('dialog', { name: 'Evidence' })
  await dialog.waitFor()
  assert.equal(await dialog.locator('code').textContent(), id + ' · SHA-256 ' + event.sha256)
  assert.deepEqual(JSON.parse(await dialog.locator('pre').textContent()), event.record)
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  assert(await trigger.evaluate(el => document.activeElement === el))
}

async function replay() {
  step = 'replay'
  await lab.locator('.replay').press('Enter')
  await player.waitFor({ timeout: 90000 })
  const { events } = await recording(runs.capture)
  assert(events.every(e => e.round === null || e.round <= 2))
  assert.equal(Number(await range.getAttribute('max')), events.length - 1)
  assert.equal(await range.inputValue(), '0')
  await range.press('Tab')
  assert(await player.evaluate(el => el === document.activeElement && el.matches(':focus-visible') &&
    parseFloat(getComputedStyle(el).outlineWidth) >= 2))
  await player.press('ArrowRight')
  assert.equal(await range.inputValue(), '1')
  await player.press('ArrowLeft')
  await evidence(player, runs.capture.launch_id, events[0])
  step = 'transport'
  await lab.locator('.transport select').selectOption('4')
  await button('Play').press('Enter')
  await page.waitForFunction(() => Number(document.querySelector('.experiment-lab input[type=range]').value) > 0)
  await button('Pause').press('Enter')
  await button('Play').waitFor()
  await filters.nth(2).selectOption('0')
  assert.equal(events[Number(await range.inputValue())].round, 0)
  for (const lane of lanes) {
    await filters.nth(0).selectOption(lane)
    await filters.nth(2).selectOption('2')
    const event = events.find(e => e.platform === lane && e.round === 2)
    await evidence(arm('recording').locator('.evidence'), runs.capture.launch_id, event)
  }
  step = 'select event'
  await filters.nth(0).selectOption('twitter')
  await filters.nth(1).selectOption('0')
  await filters.nth(2).selectOption('2')
  const filtered = events.filter(e => e.platform === 'twitter' && e.actor_id === 0)
  const target = filtered.findIndex(e => e.round === 2 && e.kind === 'CREATE_POST' && e.success)
  assert(target >= 0)
  const event = filtered[target]
  for (let i = Number(await range.inputValue()); i < target; i++) await player.press('ArrowRight')
  assert.equal(Number(await range.inputValue()), target)
  const table = lab.locator('.player > details')
  await table.locator('summary').press('Enter')
  await evidence(table.locator('tr[aria-current=true] button'), runs.capture.launch_id, event)
  return { platform: event.platform, index: event.index, sha256: event.sha256 }
}

async function startChild(cut) {
  const selected = await replay()
  let plan, checkpoint = { mode: 'continue', source_run_id: runs.capture.launch_id, checkpoint_sha256: cut.checkpoint_sha256 }
  if (phase === 'control') {
    step = 'plan control'
    plan = await invoke(launch('plan'), button('Continue unchanged'))
  } else {
    step = 'preview fork'
    await button('Use this event for review').press('Enter')
    const target = lab.locator('fieldset select')
    await target.nth(0).selectOption('twitter')
    await target.nth(1).selectOption('0')
    const intervention = { kind: 'withhold_turn_v1', actor_id: 0, round: 3, platform: 'twitter', selected_event: selected }
    checkpoint = { ...checkpoint, mode: 'fork', intervention }
    const preview = await invoke(launch('fork-preview'), lab.locator('.preview-fork'))
    assert.deepEqual(preview.query, { ...runs.capture, fork_launch_id: preview.data.launch_id, intervention })
    assert.deepEqual(preview.data.checkpoint, checkpoint)
    assert(!requests.includes(launch('plan')))
    step = 'confirm fork'
    plan = await invoke(launch('plan'), lab.locator('.confirm-fork'))
    const previews = transcript.filter(r => r.url() === launch('fork-preview'))
    assert.equal(previews.length, 2)
    assert.deepEqual(await read(previews[1]), preview)
    assert.deepEqual(plan.query, preview.data)
  }
  assert.deepEqual(plan.query.checkpoint, checkpoint)
  assert.equal(plan.data.state, 'planned')
  assert.equal(plan.data.receipt, null)
  assert.equal(plan.data.workflow, null)
  assert(!requests.includes(launch('start')))
  step = 'start ' + phase
  const ref = identity(plan.data)
  const article = page.locator('.native-launch article[data-record=plan]')
  await article.locator('.mono').filter({ hasText: ref.launch_sha256 }).waitFor()
  const start = await invoke(launch('start'), article.locator('.start'))
  assert.deepEqual(start.query, ref)
  assert.deepEqual(identity(start.data), ref)
  assert.deepEqual(start.data.request, plan.data.request)
  assert(start.data.workflow && !start.data.cancel_requested)
  await article.locator('.mono').filter({ hasText: start.data.workflow.temporal_run_id }).waitFor()
  return { started: ref }
}

async function download(title, extension, result) {
  step = 'export ' + extension
  const [file, fresh] = await Promise.all([
    page.waitForEvent('download', { timeout: 90000 }),
    invoke(observe('compare'), button('Export ' + title).first()),
  ])
  try {
    assert.deepEqual(fresh.query, { control: runs.control, fork: runs.fork })
    assert.deepEqual(fresh.data, result)
    assert.equal(file.suggestedFilename(), 'comparison-' + result.digest + '.' + extension)
    const chunks = []
    let length = 0
    for await (const chunk of await file.createReadStream()) {
      length += chunk.length
      assert(length <= 2 * 1024 * 1024)
      chunks.push(chunk)
    }
    return Buffer.concat(chunks)
  } finally { await file.delete() }
}

async function offline(result) {
  const bytes = await download('JSON', 'json', result)
  const md = await download('Markdown', 'md', result)
  assert.deepEqual(JSON.parse(bytes.toString('utf8')), result)
  assert.equal(md.toString('utf8'), result.markdown)
  step = 'verify download offline'
  let traffic = 0
  context.on('request', () => traffic++)
  await context.setOffline(true)
  const check = lab.locator('.offline')
  await check.locator('summary').press('Enter')
  await check.locator('input[maxlength="64"]').fill(result.digest)
  const picker = check.locator('input[type=file]')
  const select = buffer => picker.setInputFiles({ name: 'comparison.json', mimeType: 'application/json', buffer })
  await select(bytes)
  await check.getByRole('status').filter({ hasText: /^Verified$/ }).waitFor()
  assert.equal(await check.locator('pre').textContent(), result.markdown)
  const corrupt = JSON.parse(bytes.toString())
  corrupt.markdown += 'Changed'
  await select(Buffer.from(JSON.stringify(corrupt)))
  await check.getByRole('status').filter({ hasText: /digest mismatch/ }).waitFor()
  assert.equal(await check.locator('pre').count(), 0)
  assert.equal(traffic, 0)
  return { digest: result.digest, json: hash(bytes), markdown: hash(md) }
}

async function checkLayout() {
  step = 'contrast and zoom'
  const contrast = await lab.evaluate(el => {
    function light(color) {
      const [r, g, b] = color.match(/[\d.]+/g).slice(0, 3).map(n => {
        const v = Number(n) / 255
        return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
      })
      return r * .2126 + g * .7152 + b * .0722
    }
    return [el, el.querySelector('.replay'), el.querySelector('.compare')].map(element => {
      const style = getComputedStyle(element)
      const fg = light(style.color), bg = light(style.backgroundColor)
      return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05)
    })
  })
  assert(contrast.every(ratio => ratio >= 4.5))
  const fits = () => lab.evaluate(el => el.scrollWidth <= el.clientWidth + 1)
  assert(await fits())
  // CSS zoom exercises doubled type and controls. Also test the corresponding
  // reduced layout viewport and the narrow phone width independently.
  const body = page.locator('body')
  await body.evaluate(el => { el.style.zoom = '200%' })
  assert(await fits())
  await body.evaluate(el => el.style.removeProperty('zoom'))
  for (const width of [640, 390]) {
    await page.setViewportSize({ width, height: 844 })
    assert(await fits())
  }
  const left = await arm('control').boundingBox(), right = await arm('fork').boundingBox()
  assert(right.y >= left.y + left.height - 1)
  step = 'translated comparison'
  for (const [value, title] of [['zh', '实验室'], ['ms', 'Makmal eksperimen'], ['en', 'Experiment Lab']]) {
    await page.locator('#workbench-language').selectOption(value)
    await lab.getByRole('heading', { name: title, exact: true }).waitFor()
    assert(await fits())
    assert.equal(await filters.first().inputValue(), 'reddit')
  }
}

async function compare(cut) {
  step = 'compare'
  const { query, data } = await invoke(observe('compare'), lab.locator('.compare'))
  assert.deepEqual(query, { control: runs.control, fork: runs.fork })
  assert.deepEqual(data.prefix_records, cut.prefix_records)
  assert.equal(data.application, 'applied')
  await lab.locator('.metrics').waitFor()
  const recordings = {}, hashes = {}
  for (const [key, ref] of Object.entries(runs)) {
    const saved = await recording(ref)
    recordings[key] = saved.events
    hashes[key] = saved.digests
  }
  step = 'shared history and first difference'
  await button('Shared history').press('Enter')
  assert.equal(Number(await range.getAttribute('max')) + 1, recordings.capture.length)
  await lab.locator('.first-difference').press('Enter')
  const first = data.first_difference
  assert(first && first.control)
  await evidence(player, runs.control.launch_id, first.control)
  const metrics = await lab.locator('.metrics tbody tr').evaluateAll(rows =>
    rows.map(r => [...r.querySelectorAll('td')].map(el => el.textContent.trim())))
  const number = new Intl.NumberFormat('en', { signDisplay: 'exceptZero', maximumFractionDigits: 8 })
  assert.deepEqual(metrics, data.metrics.map(m => [
    String(m.control ?? 'Unknown'), String(m.fork ?? 'Unknown'), m.delta === null ? 'Unknown' : number.format(m.delta),
  ]))
  step = 'both branches'
  for (const platform of lanes) {
    await filters.first().selectOption(platform)
    await filters.nth(2).selectOption('3')
    for (const key of ['control', 'fork']) {
      const event = recordings[key].find(e => e.round === 3 && e.platform === platform)
      assert.equal(await arm(key).locator(':scope > code').textContent(), runs[key].launch_id)
      await evidence(arm(key).locator('.evidence'), runs[key].launch_id, event)
    }
  }
  await checkLayout()
  step = 'cited comparison and causal challenge'
  let summary
  for (const question of ['summary', 'challenge', 'followup']) {
    const { query, data: report } = await invoke(observe('experiment-report'),
      lab.locator('[data-question="' + question + '"]'))
    assert.equal(query.digest, data.digest)
    assert.equal(report.parent_digest, data.digest)
    assert.equal(report.parent_revision, summary?.revision ?? null)
    assert.equal(report.question, question)
    await lab.locator('.lab-report pre').waitFor()
    assert.equal(await lab.locator('.lab-report pre').textContent(), report.markdown)
    if (question === 'summary') {
      summary = report
      const position = report.evidence.findIndex(e => e.stream === 'journal')
      assert(position >= 0)
      const item = report.evidence[position]
      await lab.locator('.report-citation').nth(position).press('Enter')
      const dialog = lab.getByRole('dialog', { name: 'Evidence' })
      await dialog.waitFor()
      assert.equal(await dialog.locator('code').textContent(), item.run_id + ' · SHA-256 ' + item.sha256)
      await page.keyboard.press('Escape')
      await dialog.waitFor({ state: 'hidden' })
    }
  }
  return { lanes: hashes, ...await offline(data) }
}

try {
  await protect()
  const cut = await openParent()
  const proof = writing ? await startChild(cut) : await compare(cut)
  assert.deepEqual(requests, transcript.map(r => r.url()))
  assert.deepEqual(issues(), [])
  await context.close()
  await browser.close()
  assert(!browser.isConnected())
  process.stdout.write(JSON.stringify({ phase, ...proof, closed: true }))
} catch (error) {
  // Keep credentials and original evidence out of failure logs.
  const frames = String(error.stack).split('\n').filter(line => line.includes('research-browser-experiment11.mjs:'))
  console.error(JSON.stringify({ phase, step, kind: error.name, faults: issues(), frames: frames.slice(0, 4),
    replies: transcript.map(r => [new URL(r.url()).pathname.split('/')[3], r.status()]) }))
  process.exitCode = 1
} finally { if (browser.isConnected()) await browser.close() }
