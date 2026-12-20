import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createRecentOperationsChannel } from '../src/api/recentOperations.js'
import { validateAllowance, displayUSD, parseUSD } from '../src/api/allowance.js'
import { allowanceCopy } from '../src/i18n/allowance.js'

const operation = '11111111-1111-4111-8111-111111111111'
const call = '22222222-2222-4222-8222-222222222222'
const account = { origin: 'http://127.0.0.1:5001', graph: 'g1', token: 'test-token' }
const example = () => ({
  schema_version: 1, currency: 'USD', cap: '100', available: '7', accounted: '11', reserved: '32',
  uncertain: '50', confirmed: null, calculated: '7', routing: { destination: 'hosted', model: 'test/model' },
  operations: [{ operation_id: operation, state: 'uncertain', ceiling: '50', confirmed: null, calculated: '7',
    requests: [{ call_id: call, role: 'generation', state: 'possible', model: 'test/model', maximum: '50', confirmed: null, calculated: '7' }] }],
})
const response = data => new Response(JSON.stringify({ success: true, data }), { headers: { 'Content-Type': 'application/json' } })

test('exact USD input and display through the signed 64-bit boundary', () => {
  assert.equal(parseUSD('9223372036854.775807'), '9223372036854775807')
  assert.equal(parseUSD('0.000001'), '1')
  assert.equal(parseUSD('0.1'), '100000')
  for (const v of ['', '1e3', '+1', '-1', '01', '.000001', '0.0000001', '9223372036854.775808', ' 5', '5.', '2,000', 2]) {
    assert.equal(parseUSD(v), null)
  }
  for (const locale of ['en', 'zh', 'ms']) {
    assert.equal(displayUSD(null, locale), null)
    assert.equal(displayUSD(9007199254740992, locale), null)
    assert.match(displayUSD('0', locale), /0\.000000/)
    assert.match(displayUSD(9223372036854775807n, locale), /775807/)
    assert.match(displayUSD('1', locale), /USD/)
    assert.deepEqual(Object.keys(allowanceCopy(locale)).sort(), Object.keys(allowanceCopy('en')).sort())
  }
})

test('refuse misbound, imprecise, duplicate or over-disclosing records', () => {
  assert.equal(validateAllowance(example(), operation).confirmed, null)
  assert.throws(() => validateAllowance(example(), call))
  for (const edit of [
    x => { x.available = '14' }, x => { x.accounted = 11 }, x => { x.confirmed = '00' },
    x => { x.currency = 'EUR' }, x => { x.routing.destination = 'remote' }, x => { x.prompt = 'private' },
    x => { x.operations[0].requests[0].token = 'private' }, x => { x.operations[0].state = 'paid' },
    x => { x.operations[0].requests.push(x.operations[0].requests[0]) }, x => x.operations.push(x.operations[0]),
  ]) {
    const data = example()
    edit(data)
    assert.throws(() => validateAllowance(data), { code: 'invalid_reply' })
  }
})

test('only explicit reads use the protected route and rebind discards a late response', async () => {
  const sent = []
  let finish
  const channel = createRecentOperationsChannel({ fetchImpl: async (url, options) => {
    sent.push({ url, options })
    if (sent.length === 3) return await new Promise(resolve => { finish = resolve })
    return response(example())
  } })
  channel.bind(account, 'g1')
  assert.equal(sent.length, 0)
  assert.equal((await channel.allowance()).available, '7')
  await channel.allowance(operation)
  assert.deepEqual(sent.map(r => JSON.parse(r.options.body)), [{}, { operation_id: operation }])
  for (const { url, options } of sent) {
    assert.equal(url, account.origin + '/api/operations/g1/allowance')
    assert.equal(options.headers.Authorization, 'Bearer ' + account.token)
    assert.equal(options.redirect, 'error')
    assert.equal(options.cache, 'no-store')
  }
  const late = channel.allowance()
  channel.bind({ ...account, graph: 'g2' }, 'g2')
  finish(response(example()))
  await assert.rejects(late, { code: 'cancelled' })
  channel.clear()
})

test('mounted breakdown separates held money, unknown charges and a local comparison', async () => {
  const { window } = new JSDOM('<!doctype html><body></body>')
  for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = window[name]
  const { createApp, nextTick } = await import('vue')
  const file = new URL('../src/components/workbench/AllowanceBreakdown.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: 'allowance', inlineTemplate: true, genDefaultAs: '__component' })
  const code = compiled.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, q, p) => 'from ' + JSON.stringify(new URL(p, file).href))
  const component = (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
  const root = document.createElement('div'), data = example()
  const app = createApp(component, { locale: 'en', snapshot: { data, time: Date.now(), operationId: null } })
  app.mount(root)
  try {
    assert.equal(root.querySelector('[data-cost-field=confirmed]').textContent, 'Unknown')
    assert.match(root.querySelector('[data-cost-field=uncertain]').textContent, /0\.000050/)
    const input = root.querySelector('input')
    input.value = '0.000008'
    input.dispatchEvent(new window.Event('input', { bubbles: true }))
    await nextTick()
    assert.match(root.querySelector('output').textContent, /Shortfall.*0\.000001/)
    assert.deepEqual(data, example())
    assert.ok(root.querySelector('.allowance-export'))
  } finally { app.unmount() }
})
