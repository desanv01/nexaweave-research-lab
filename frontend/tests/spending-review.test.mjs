import test from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import { reviewState, validateAllowance } from '../src/api/allowance.js'
import { createRecentOperationsChannel } from '../src/api/recentOperations.js'
import { allowanceCopy } from '../src/i18n/allowance.js'

const revision = 'a'.repeat(64)
const project = '11111111-1111-4111-8111-111111111111'
const operation = '22222222-2222-4222-8222-222222222222'
const call = '33333333-3333-4333-8333-333333333333'
const credentials = { origin: 'http://127.0.0.1:5001', graph: 'g1', token: 'test-token', revision }
const fixture = () => {
  const capabilities = Object.fromEntries(['ingestion', 'preparation', 'native', 'actor', 'report', 'followup']
    .map(k => [k, { state: 'disabled', routes: [] }]))
  return { schema_version: 2, project_id: project, grant_revision: revision, project_revision: 9,
    observed_at: new Date().toISOString(), currency: 'USD', cap: null, available: null,
    reserved: '0', accounted: '0', uncertain: '100', confirmed: null, calculated: '5', operation_count: 1,
    embedding: null, ingestion_initial: null, capabilities, operations: [{
      operation_id: operation, state: 'uncertain', closed: false, kind: 'report', request_count: 1,
      initial: '100', initial_source: 'fixed', changes: [], ceiling: '100', reserved: '0', accounted: '0',
      uncertain: '100', released: '0', confirmed: null, calculated: '5', sent_maximum: '20', requests: [
        { call_id: call, role: 'generation', state: 'sent', maximum: '20', calculated: '5', confirmed: null,
          provider: 'deepseek', model: 'deepseek-flash', destination: 'hosted' }
      ]
    }] }
}
const active = () => {
  const data = fixture()
  data.capabilities.report = { state: 'verified', routes: [
    { role: 'generation', destination: 'hosted', provider: 'deepseek', model: 'deepseek-flash',
      categories: ['instructions', 'source', 'simulation'] }
  ] }
  return data
}
const reply = data => new Response(JSON.stringify({ success: true, data }), {
  headers: { 'Content-Type': 'application/json', 'X-Project-Revision': revision }
})

test('history preserves a hosted send while current access is confined', () => {
  const data = validateAllowance(fixture())
  assert.equal(data.operations[0].requests[0].destination, 'hosted')
  assert.equal(reviewState(data, 'report', 'deepseek-flash'), 'disabled')
  assert.equal(reviewState(active(), 'report', 'other'), 'conflict')
  assert.equal(reviewState(active(), 'report', 'deepseek-flash'), 'verified')
  for (const change of [
    d => { d.operations[0].released = '20' },
    d => { d.operations[0].requests[0].provider = 'other' },
    d => { d.operations[0].requests[0].calculated = '6' },
    d => { d.operations[0].initial = '90' },
    d => { d.capabilities.report.routes[0].model = 'other' },
    d => { d.uncertain = '120' },
  ]) {
    const d = active()
    change(d)
    assert.throws(() => validateAllowance(d), { code: 'invalid_reply' })
  }
})

test('reject a body from a different project grant', async () => {
  const channel = createRecentOperationsChannel({ fetchImpl: async () => reply({ ...active(), grant_revision: 'b'.repeat(64) }) })
  channel.bind(credentials, 'g1')
  await assert.rejects(channel.allowance(), { code: 'invalid_reply' })
  channel.clear()
})

test('review refresh is read-only, gated on live routing and clears after access loss', async () => {
  const { window } = new JSDOM('<!doctype html><body><div id="app"></div></body>', { pretendToBeVisual: true })
  for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[key] = window[key]
  const { createApp, ref, h } = await import('vue')
  const { provideAllowance, useAllowanceGate } = await import('../src/components/workbench/AllowanceReview.js')
  let gate, owner, respond = active, count = 0
  const child = { setup() {
    gate = useAllowanceGate('report', () => 'deepseek-flash')
    return () => h('span', String(gate.ready.value))
  } }
  const app = createApp({ setup() {
    owner = provideAllowance(ref('en'), () => owner.clear(), async (url, options) => {
      assert.ok(url.endsWith('/allowance'))
      assert.deepEqual(JSON.parse(options.body), {})
      count++
      return reply(respond())
    })
    return () => h(child)
  } })
  app.mount('#app')
  try {
    owner.bind(credentials, credentials.graph)
    assert.equal(gate.ready.value, false)
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.equal(gate.ready.value, true)
    respond = fixture
    assert.equal(await gate.verify(), false)
    assert.equal(count, 2)
    assert.equal(gate.ready.value, false)
    assert.equal(owner.notice.value, allowanceCopy('en').disabled)
    respond = () => ({ ...fixture(), observed_at: '2000-01-01T00:00:00Z' })
    await gate.refresh()
    assert.equal(owner.notice.value, allowanceCopy('en').lastDisabled)
    assert.equal(await gate.verify(), false)
    assert.equal(count, 3)
    respond = () => ({ ...active(), observed_at: '2000-01-01T00:00:00Z' })
    await gate.refresh()
    assert.equal(owner.notice.value, allowanceCopy('en').stale)
    assert.equal(gate.ready.value, false)
    respond = active
    await gate.refresh()
    assert.equal(gate.ready.value, true)
    owner.clear()
    assert.equal(gate.ready.value, false)
  } finally { app.unmount() }
})
