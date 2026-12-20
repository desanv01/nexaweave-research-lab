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
  t.after(() => app.unmount())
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
})
