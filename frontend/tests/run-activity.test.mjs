import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash, webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { createActivityLedger, createRunActivityChannel, validateActivityPage } from '../src/api/runActivity.js'
import { activityCopyFor } from '../src/i18n/runActivity.js'

globalThis.crypto ||= webcrypto
const id = n => '00000000-0000-4000-b000-' + String(n).padStart(12, '0')
const credentials = { origin: 'http://127.0.0.1:5001', graph: 'demo', token: 'example' }
const launch = {
  display_graph_id: 'demo', launch_sha256: 'b'.repeat(64), schema_version: 5, state: 'completed',
  request: { platforms: ['twitter', 'reddit'], run_id: id(9), simulation_id: id(10), project_revision: 5, max_rounds: 2 },
  receipt: { outcome: 'completed' },
}
const query = { launch_id: id(9), launch_sha256: launch.launch_sha256, schema_version: 5, after: 0, limit: 50 }
const payload = '<img src=x onerror="alert(1)"> 多语种'
const recorded_at = '2026-12-01T17:02:00.000010+00:00'
function event(seq) {
  const platform = seq === 2 ? 'reddit' : 'twitter'
  // Independent UTF-8 fixture in producer's key order.
  const row = {
    action: seq === 2 ? 'CREATE_COMMENT' : 'CREATE_POST', actor_id: 0,
    data: { actor_name: 'Sam', ...(seq === 2 ? { comment_id: 0 } : {}), content: payload, post_id: 0 },
    kind: 'action', native_id: seq, outcome: 'committed', platform, round: 1, simulated_minutes: 0,
  }
  const sha256 = createHash('sha256').update(JSON.stringify(row)).digest('hex')
  return { ...row, seq, graph_state: 'verified', event_id: id(seq), recorded_at, platform_index: seq === 3 ? 1 : 0, sha256 }
}
const outcomes = 'committed abstained empty failed rejected uncertain selected ineligible unselected observed started completed'.split(' ')
const counts = count => ({ ...Object.fromEntries(outcomes.map(key => [key, 0])), committed: count })
function page(after = 0, next = 3) {
  return {
    ...query, after, next, state: 'completed', latest: 3, platforms: ['twitter', 'reddit'],
    counts: { twitter: counts(2), reddit: counts(1) },
    events: [1, 2, 3].slice(after, next).map(event),
    coverage: { eligible: 3, verified: 3, blocked: 0, pending: 0, excluded: 0, through: 3, oldest_pending_at: null },
  }
}
const admit = value => validateActivityPage(value, { ...query, after: value.after }, launch.request.platforms)

test('short pages advance by received rows, preserving legitimate identical actions and account zero', async () => {
  const ledger = createActivityLedger()
  const first = await admit(page(0, 1))
  assert.equal(ledger(first).through, 1)
  const totals = ledger(await admit(page(first.next)))
  assert.equal(totals.twitter.accounts, 1)
  assert.equal(totals.reddit.accounts, 1)
  assert.equal(totals.twitter.mutations, 2)
  assert.equal(totals.reddit.decisions, 1)
  assert.deepEqual(ledger(first), totals)
  const wrong = page()
  wrong.events[0].event_id = id(100)
  assert.throws(() => ledger(wrong), { code: 'invalid_reply' })
  assert.throws(() => createActivityLedger()(page(1)), { code: 'invalid_reply' })
  const gap = page()
  gap.events[2].platform_index++
  assert.throws(() => createActivityLedger()(gap), { code: 'invalid_reply' })
})

test('cursor, binding, totals, digests, graph gaps and cross-platform catalog are checked before display', async () => {
  for (const change of [
    p => { p.launch_sha256 = 'f'.repeat(64) },
    p => { p.launch_id = id(12) },
    p => { p.events[1].event_id = p.events[0].event_id },
    p => { p.events[1].seq++ },
    p => { p.events[1].data.content += '!' },
    p => { p.events[1].action = 'REPOST' },
    p => { p.counts.reddit.failed++ },
    p => { p.coverage.through = 1 },
    p => { p.events[2].graph_state = 'pending' },
    p => { p.next++ },
    p => { p.next = 0; p.events = [] },
    p => { p.platforms.reverse() },
  ]) {
    const bad = page()
    change(bad)
    await assert.rejects(admit(bad), { code: 'invalid_reply' })
  }
})

test('channel binds authenticated graph, fences superseded replies, rejects duplicate keys and drops access', async () => {
  const calls = [], denied = []
  let release
  const pending = new Promise(resolve => { release = resolve })
  const reply = () => Response.json({ success: true, data: page() })
  const channel = createRunActivityChannel({
    denied: code => denied.push(code),
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      if (calls.length === 1) return pending
      if (calls.length === 2) return reply()
      if (calls.length === 3) return new Response('{"success":false,"success":true,"data":' + JSON.stringify(page()) + '}',
        { headers: { 'content-type': 'application/json' } })
      return new Response('', { status: 403 })
    },
  })
  assert.throws(() => channel.bind(credentials, 'other'), { code: 'invalid_connection' })
  channel.bind(credentials, 'demo')
  await assert.rejects(channel.page({ ...launch, display_graph_id: 'other' }, 0), { code: 'invalid_request' })
  const late = assert.rejects(channel.page(launch, 0), { code: 'cancelled' })
  assert.equal((await channel.page(launch, 0)).next, 3)
  release(reply())
  await late
  const { url, options } = calls[0]
  assert.equal(url, credentials.origin + '/api/native-observations/activity/demo')
  assert.equal(options.method, 'POST')
  assert.equal(options.credentials, 'omit')
  assert.equal(options.redirect, 'error')
  assert.equal(options.cache, 'no-store')
  assert.equal(options.headers.Authorization, 'Bearer example')
  assert.deepEqual(JSON.parse(options.body), query)
  await assert.rejects(channel.page(launch, 0), { code: 'invalid_reply' })
  await assert.rejects(channel.page(launch, 0), { code: 'origin_denied' })
  await assert.rejects(channel.page(launch, 0), { code: 'disconnected' })
  assert.deepEqual(denied, ['origin_denied'])
  assert.equal(calls.length, 4)
})

test('mounted monitor preserves selection through locale and reconnect, gates reports and clears revoked data', async () => {
  const dom = new JSDOM('<!doctype html><div id="app"></div>', { pretendToBeVisual: true })
  for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[key] = dom.window[key]
  dom.window.HTMLDialogElement.prototype.showModal = function () { this.open = true }
  dom.window.HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new dom.window.Event('close')) }
  const { createApp, h, nextTick, ref } = await import('vue')
  const file = new URL('../src/components/workbench/RunActivity.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: 'activity', inlineTemplate: true, genDefaultAs: '__component' })
  const code = compiled.content
    .replace(/from (['"])vue\1/g, () => 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_m, _q, relative) => 'from ' + JSON.stringify(new URL(relative, file).href))
  const component = (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
  const locale = ref('en'), selections = []
  const delayed = page()
  delayed.events[1].graph_state = 'pending'
  Object.assign(delayed.coverage, { through: 1, pending: 1, verified: 2, oldest_pending_at: recorded_at })
  const initial = await admit(delayed), caughtUp = await admit(page())
  let problem = null, lag = true
  const read = async () => {
    if (problem) throw { code: problem }
    return lag ? initial : caughtUp
  }
  const app = createApp({ render: () => h(component, { launch, locale: locale.value, reportable: true, read, onReport: value => selections.push(value) }) })
  const settle = async () => { await new Promise(resolve => setImmediate(resolve)); await nextTick() }
  const find = selector => document.querySelector(selector)
  try {
    app.mount('#app')
    await settle()
    assert.equal(document.querySelectorAll('[data-activity-seq]').length, 3)
    assert.ok(find('.graph-cursor').textContent.includes('#2'))
    const strip = [...document.querySelectorAll('.run-strip dd')].map(node => node.textContent.trim())
    assert.equal(strip[0], activityCopyFor('en').current)
    assert.deepEqual(strip.slice(2), ['3 / 3', '1 / 3'])
    const roundPicker = find('.round-picker select')
    roundPicker.selectedIndex = 1
    roundPicker.dispatchEvent(new window.Event('change', { bubbles: true }))
    await nextTick()
    assert.equal(document.querySelectorAll('.feeds caption').length, 2)
    assert.ok([...document.querySelectorAll('.feeds caption')].every(node => node.textContent.includes('Round 1')))
    assert.equal(find('img'), null)
    find('[data-activity-seq="2"]').click()
    await settle()
    for (const key of ['zh', 'ms', 'en']) {
      locale.value = key
      await nextTick()
      assert.ok(find('dialog[open]').textContent.includes(activityCopyFor(key).CREATE_COMMENT))
      assert.ok(find('dialog').textContent.includes('Sam #0'))
      assert.ok(find('dialog').textContent.includes(activityCopyFor(key).limited))
      assert.ok(find('.activity-report').disabled)
    }
    problem = 'transport_failure'
    find('.activity-refresh').click()
    await settle()
    assert.ok(find('.activity-report').disabled)
    assert.ok(find('dialog').textContent.includes(activityCopyFor('en').stale))
    problem = null
    lag = false
    find('.activity-refresh').click()
    await settle()
    assert.equal(document.querySelectorAll('[data-activity-seq]').length, 3)
    assert.ok(find('.graph-cursor').textContent.includes(activityCopyFor('en').caughtUp))
    find('.activity-report').click()
    await nextTick()
    const { seq, event_id, sha256, platform, platform_index, round } = event(2)
    assert.deepEqual(selections, [{ seq, event_id, sha256, platform, platform_index, round }])
    problem = 'conflict'
    find('.activity-refresh').click()
    await settle()
    assert.equal(find('[data-activity-seq]'), null)
    assert.equal(document.body.textContent.includes(payload), false)
  } finally { app.unmount(); dom.window.close() }
})
