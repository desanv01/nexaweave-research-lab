import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { setImmediate } from 'node:timers/promises'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { audience, createActorChannel, validateResult, validateSummary } from '../src/api/actorInteractions.js'
import { nativeLaunchPayload } from '../src/api/nativeLaunch.js'
import { surveyResultSnapshot } from '../src/utils/surveyResults.js'
import { actorCopyFor } from '../src/i18n/actorInteractions.js'

const uuid = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0')
const sha = 'a'.repeat(64), at = '2026-12-20T12:00:00+00:00'
const source = { schema_version: 5, launch_id: uuid(7), launch_sha256: sha }
const account = (platform, agent_id) => ({ platform, agent_id, entity_id: uuid(agent_id+1), name: '同名' })
const recipients = [account('reddit', 1), account('twitter', 0), account('reddit', 0)]
const questions = ['What did you see?', 'What changed?']
const plan = { operation_id: uuid(8), source, kind: 'survey', mode: 'restored', language: 'en',
  context_sha256: sha, recipients, questions, predecessor_sha256: null }
const summary = { ...plan, plan_sha256: sha, state: 'partial', round: 2, checkpoint_sha256: sha,
  cancel_requested: false, requested: 3, answered: 2, model: 'test', created_at: at,
  ceiling_microusd: 6, held_microusd: 2, artifact_sha256: sha }
const result = { ...summary, schema_version: 1, billing_reference: plan.operation_id,
  audience: { requested: 3, unique_actors: 2, possible_items: 6, answered: 2, declined: 0, missing: 1, cancelled: 0, uncertain: 0, unavailable: 0 },
  slots: recipients.map((row, i) => i === 1 ? { ...row, state: 'missing', at: null, answer: null, trace_sha256: null, coverage: null } :
    { ...row, state: 'answered', answer: '<b>答</b>', at, trace_sha256: sha, coverage: [true, false] }) }

test('survey keeps paired accounts in order and excludes gaps from answer counts', () => {
  assert.deepEqual(audience(recipients), { unique: 2, twitter: 1, reddit: 2 })
  assert.equal(validateSummary(summary, plan), summary)
  assert.equal(validateResult(result, summary), result)
  assert.throws(() => validateResult({ ...result, slots: [...result.slots].reverse() }, summary))
  assert.throws(() => validateResult({ ...result, questions: [...questions].reverse() }, summary))
  assert.throws(() => validateResult({ ...result, audience: { ...result.audience, answered: 3 } }, summary))
  assert.throws(() => validateSummary({ ...summary, recipients: [...recipients].reverse() }, plan))
  assert.throws(() => validateSummary({ ...summary, recipients: [recipients[0], ...recipients] }))
  const legacy = surveyResultSnapshot({ actors: [{ agent_id: 0 }] }, { results: [
    { agent_id: 0, platform: 'reddit', response: 'foreign' },
    { agent_id: 0, platform: 'twitter', response: 'ambiguous' },
    { agent_id: 0, platform: 'twitter', response: 'second' },
  ] }, ['twitter'])
  assert.equal(legacy.replies.length, 1)
  assert.equal(legacy.replies[0].status, 'missing')
})

test('live retention is explicit and restricted to ordinary launches', () => {
  const launch = { schema_version: 1, launch_id: uuid(3), preparation: { operation_id: uuid(4), plan_sha256: sha } }
  assert.equal(nativeLaunchPayload(launch, true), JSON.stringify(launch))
  assert.equal(JSON.parse(nativeLaunchPayload({ ...launch, retain_actors: true }, true)).retain_actors, true)
  assert.throws(() => nativeLaunchPayload({ ...launch, retain_actors: false }, true))
  assert.throws(() => nativeLaunchPayload({ ...launch, retain_actors: true, schema_version: 5, checkpoint: { mode: 'capture' } }, true))
})

const creds = { graph: 'demo', origin: 'http://127.0.0.1:5001', token: 'private' }
const response = data => new Response(JSON.stringify({ success: true, data }), {
  headers: { 'content-type': 'application/json' },
})
const livePlan = { ...summary, kind: 'batch', questions, recipients: recipients.slice(0, 2), requested: 2,
  source: { ...source, schema_version: 1 }, state: 'planned', mode: 'live', artifact_sha256: null, answered: 0,
  timing: { server_time: at, expires_at: at, session_id: sha, slot_ms: 15000, finalize_ms: 5000,
    required_ms: 35000, remaining_ms: 5810, admissible: false, available: true } }

test('a stale, malformed or foreign live clock cannot enable Start', () => {
  assert.equal(validateSummary(livePlan).timing.admissible, false)
  for (const change of [{ session_id: 'b'.repeat(64) }, { required_ms: 20000 }, { admissible: true }, { remaining_ms: -1 }]) {
    assert.throws(() => validateSummary({ ...livePlan, timing: { ...livePlan.timing, ...change } }))
  }
  assert.throws(() => validateSummary({ ...livePlan, timing: null }))
})

test('another tab may recover the same review, never a changed question or a different Start ID', async () => {
  const channel = createActorChannel({ fetchImpl: async () => response(livePlan) })
  channel.bind(creds, 'demo')
  const draft = { ...livePlan, operation_id: uuid(99), plan_sha256: undefined }
  assert.equal((await channel.request('plan', draft)).operation_id, livePlan.operation_id)
  await assert.rejects(channel.request('plan', { ...draft, questions: [...questions].reverse() }))
  await assert.rejects(channel.request('status', { ...livePlan, operation_id: uuid(99) }))
})

test('identical per-account batch wording can match a shared draft without rewriting frozen receipts', () => {
  const shared = { ...livePlan, questions: ['Q'] }
  const expanded = { ...livePlan, questions: ['Q', 'Q'] }
  for (const [receipt, draft] of [[shared, expanded], [expanded, shared]]) {
    assert.equal(validateSummary(receipt, { ...draft, plan_sha256: undefined }), receipt)
    assert.throws(() => validateSummary(receipt, draft))
    assert.throws(() => validateSummary(receipt, { ...draft, plan_sha256: undefined, questions: ['Q', 'R'] }))
  }
})

test('concurrent status and cancel preserve Start and recover with opaque references only', async t => {
  const storage = new Map()
  const saved = globalThis.sessionStorage
  globalThis.sessionStorage = {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key),
  }
  t.after(() => { globalThis.sessionStorage = saved })
  const planned = { ...summary, state: 'planned', answered: 0, artifact_sha256: null }
  const ref = { operation_id: planned.operation_id, plan_sha256: sha }
  const actions = []
  let complete, signal
  const channel = createActorChannel({ fetchImpl: async (url, init) => {
    const action = url.split('/').at(-2)
    actions.push(action)
    assert.deepEqual(JSON.parse(init.body), ref)
    if (action === 'start') {
      signal = init.signal
      assert.deepEqual(JSON.parse([...storage.values()][0]), ref)
      return new Promise(resolve => { complete = resolve })
    }
    return response({ ...planned, state: 'running', cancel_requested: action === 'cancel' })
  } })
  channel.bind(creds, 'demo')
  const start = channel.request('start', planned)
  await assert.rejects(channel.request('start', planned))
  assert.equal((await channel.request('status', channel.recovery())).state, 'running')
  assert.equal((await channel.request('cancel', planned)).cancel_requested, true)
  assert.equal(signal.aborted, false)
  complete(response({ ...summary, state: 'cancelled', cancel_requested: true }))
  assert.equal((await start).state, 'cancelled')
  assert.equal(channel.recovery(), null)
  assert.deepEqual(actions, ['start', 'status', 'cancel'])
})

test('authenticated client sends identities only on reads and rejects altered downloads', async () => {
  const seen = []
  const channel = createActorChannel({ fetchImpl: async (url, init) => {
    assert.equal(init.headers.Authorization, 'Bearer private')
    assert.equal(init.credentials, 'omit')
    assert.equal(init.redirect, 'error')
    assert.equal(url.includes('private'), false)
    seen.push(JSON.parse(init.body))
    const attachment = url.includes('/download/')
    return new Response(JSON.stringify(attachment ? result : { success: true, data: result }), {
      headers: { 'content-type': 'application/json', 'content-disposition': 'attachment' } })
  } })
  const credentials = { graph: 'demo', origin: 'http://127.0.0.1:5001', token: 'private' }
  assert.throws(() => channel.bind(credentials, 'other'))
  channel.bind(credentials, 'demo')
  assert.deepEqual(await channel.request('read', summary), result)
  await assert.rejects(channel.request('download', summary))
  assert.deepEqual(seen, Array(2).fill({ operation_id: plan.operation_id, plan_sha256: sha }))
  channel.clear()
  await assert.rejects(channel.request('read', summary))
})

test('mounted actor panel recovers a saved survey without generation and renders gaps as text', async t => {
  const dom = new JSDOM('<div id="app"></div>')
  for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[key] = dom.window[key]
  t.after(() => dom.window.close())
  const { createApp, h } = await import('vue')
  const file = new URL('../src/components/workbench/ActorInteractions.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const code = compileScript(descriptor, { id: 'actors', inlineTemplate: true }).content
    .replace(/from (['"])([^'"]+)\1/g, (_, q, path) => 'from ' + JSON.stringify(path === 'vue' ? import.meta.resolve('vue') : new URL(path, file).href))
  const component = (await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))).default
  const calls = []
  const channel = { cancel() {}, async request(action) {
    calls.push(action)
    return { history: { items: [summary], more: false }, status: summary, read: result }[action]
  } }
  const app = createApp({ render: () => h(component, { channel, selection: { history: true }, locale: 'ms' }) })
  app.mount('#app')
  let mounted = true
  t.after(() => { if (mounted) app.unmount() })
  await setImmediate()
  document.querySelector('.actor-reopen').click()
  await setImmediate()
  document.querySelector('.actor-read').click()
  await setImmediate()
  const rows = document.querySelectorAll('tbody tr')
  assert.equal(rows.length, 3)
  assert.ok(rows[1].textContent.includes(actorCopyFor('ms').missing))
  assert.ok(rows[2].textContent.includes('<b>答</b>'))
  assert.equal(document.querySelector('tbody b'), null)
  assert.deepEqual(calls, ['history', 'status', 'read'])
  app.unmount()
  mounted = false
  const seen = []
  const actor = { cancel() {}, async request(action) {
    seen.push(action)
    return action === 'history' ? { items: [livePlan], more: false } : livePlan
  } }
  const live = createApp({ render: () => h(component, { channel: actor, selection: { history: true } }) })
  live.mount('#app')
  t.after(() => live.unmount())
  await setImmediate()
  document.querySelector('.actor-reopen').click()
  await setImmediate()
  assert.equal(document.querySelector('.actor-start').disabled, true)
  assert.match(document.querySelector('[role="timer"]').textContent, /35 s/)
  assert.ok(document.body.textContent.includes(actorCopyFor('en').short_window))
  assert.deepEqual(seen, ['history', 'status'])
})
