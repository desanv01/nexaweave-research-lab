import test from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import { createAccessGuard, discoverProject, initializeProject, mayDeliver } from '../src/api/access14.js'

const connection = { origin: 'http://127.0.0.1:5001', token: 'synthetic-browser-token', graph: 'library' }
const grant = { graph_id: connection.graph, project_id: '550e8400-e29b-41d4-a716-446655440000',
  revision: 'a'.repeat(64), can_initialize: false, mode: 'research_local' }
const response = (data = grant) => new Response(JSON.stringify({ success: true, data }), {
  headers: { 'Content-Type': 'application/json', 'X-Project-Revision': data.revision }
})
const options = { headers: { Authorization: 'Bearer ' + connection.token } }

test('cold project allowance rechecks access once while concealed and never repeats a start', async t => {
  const dom = new JSDOM('<input>', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = window.document
  const calls = [], lost = []
  const guard = createAccessGuard({ denied: code => lost.push(code) })
  t.after(() => { guard.clear(); dom.window.close() })
  const binding = { ...connection, revision: grant.revision }
  const route = connection.origin + '/api/operations/library/allowance'
  const body = { ...options, body: '{}', method: 'POST' }
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push([url, init.method])
    if (calls.length === 2) {
      assert.equal(guard.hidden.value, true)
      return response()
    }
    if (calls.length === 3) {
      assert.equal(init.headers.get('X-Project-Revision'), grant.revision)
      return response()
    }
    return new Response(null, { status: 503 })
  })
  guard.bind(binding)
  assert.equal((await guard.fetch(route, body)).status, 200)
  assert.deepEqual(calls, [[route, 'POST'], [connection.origin + '/api/projects/binding', 'GET'], [route, 'POST']])
  assert.equal(guard.hidden.value, false)
  window.dispatchEvent(new window.Event('offline'))
  assert.equal(guard.hidden.value, true)
  guard.bind(binding)
  await assert.rejects(guard.fetch(connection.origin + '/api/native-launch/start/library', body))
  assert.equal(calls.length, 4)
  assert.deepEqual(lost, ['source_denied'])
})

test('a changed grant during a cold read cannot expose previous totals or repeat the read', async t => {
  const dom = new JSDOM('<input>', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = window.document
  const lost = [], calls = []
  const guard = createAccessGuard({ denied: code => lost.push(code) })
  t.after(() => { guard.clear(); dom.window.close() })
  t.mock.method(globalThis, 'fetch', async url => {
    calls.push(url)
    return calls.length === 1 ? new Response(null, { status: 503 }) : response({ ...grant, revision: 'c'.repeat(64) })
  })
  guard.bind({ ...connection, revision: grant.revision })
  await assert.rejects(guard.fetch(connection.origin + '/api/operations/library/allowance', { ...options, method: 'POST', body: '{}' }))
  assert.equal(calls.length, 2)
  assert.deepEqual(lost, ['source_denied'])
  assert.equal(await mayDeliver(), false)
})

test('only authenticated loopback discovery can identify or initialize an owned slot', async t => {
  const seen = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    seen.push(url)
    assert.equal(init.credentials, 'omit')
    assert.equal(init.redirect, 'error')
    assert.equal(init.cache, 'no-store')
    assert.equal(init.headers.Authorization, options.headers.Authorization)
    if (init.method === 'POST') assert.deepEqual(JSON.parse(init.body), { revision: grant.revision })
    return response({ ...grant, can_initialize: init.method === 'GET' })
  })
  await assert.rejects(discoverProject({ ...connection, origin: 'http://untrusted.invalid' }))
  await assert.rejects(initializeProject({ ...connection, revision: 'stale' }))
  assert.deepEqual(seen, [])
  const choice = await discoverProject(connection)
  assert(choice.can_initialize)
  assert.deepEqual(await initializeProject({ ...connection, revision: choice.revision }), grant)
  assert.deepEqual(seen, ['binding', 'initialize'].map(p => connection.origin + '/api/projects/' + p))
})

test('a late successful read cannot release a cached export after focus revalidation or a switch', async t => {
  const dom = new JSDOM('<input>', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = window.document
  const calls = [], denials = []
  t.mock.method(globalThis, 'fetch', () => new Promise(resolve => calls.push(resolve)))
  const guard = createAccessGuard({ denied: code => denials.push(code) })
  t.after(() => { guard.clear(); dom.window.close() })
  guard.bind({ ...connection, revision: grant.revision })
  const pending = mayDeliver()
  window.dispatchEvent(new window.Event('focus'))
  assert.equal(guard.hidden.value, true)
  assert.equal(calls.length, 2)
  calls[0](response())
  assert.equal(await pending, false)
  assert.equal(guard.hidden.value, true)
  const after = mayDeliver()
  calls[1](response({ ...grant, revision: 'b'.repeat(64) }))
  assert.equal(await after, false)
  assert.deepEqual(denials, ['source_denied'])
  assert.equal(await mayDeliver(), false)
  guard.bind({ ...connection, revision: grant.revision })
  const switched = mayDeliver()
  guard.clear()
  calls[2](response())
  assert.equal(await switched, false)
})

test('a scheduled renewal requires a fresh matching grant before delivery', async t => {
  const dom = new JSDOM('', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = window.document
  const calls = [], denied = []
  const realTimer = globalThis.setTimeout
  let tick
  t.mock.method(globalThis, 'setTimeout', (fn, delay, ...args) => {
    if (delay === 60000) { tick = fn; return }
    return realTimer(fn, delay, ...args)
  })
  t.mock.method(globalThis, 'fetch', () => new Promise(resolve => calls.push(resolve)))
  const guard = createAccessGuard({ denied: code => denied.push(code) })
  t.after(() => { guard.clear(); dom.window.close() })
  for (const outcome of ['same', 'changed', 'switch', 'focus', 'revoked']) {
    guard.bind({ ...connection, revision: grant.revision })
    const pending = mayDeliver()
    tick()
    assert.equal(guard.hidden.value, true)
    assert.equal(calls.length, 2)
    calls.shift()(response())
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(guard.hidden.value, true)
    if (outcome === 'switch') guard.clear()
    if (outcome === 'focus') window.dispatchEvent(new window.Event('focus'))
    calls.shift()(outcome === 'revoked' ? new Response(null, { status: 403 }) :
      response(outcome === 'changed' ? { ...grant, revision: 'b'.repeat(64) } : grant))
    if (outcome === 'focus') calls.shift()(response())
    assert.equal(await pending, outcome === 'same')
  }
  assert.equal(denied.length, 2)
})

test('disconnected inspection remains inert and a disabled model does not destroy the recovery session', async t => {
  const dom = new JSDOM('', { pretendToBeVisual: true })
  globalThis.window = dom.window
  globalThis.document = window.document
  const seen = [], denials = []
  const guard = createAccessGuard({ denied: code => denials.push(code) })
  t.after(() => { guard.clear(); dom.window.close() })
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    seen.push(url)
    if (url.endsWith('/binding')) return response()
    if (url.includes('/inspect/')) return new Response('{}')
    assert.equal(init.headers.get('X-Project-Revision'), grant.revision)
    return new Response('{"success":false,"error":{"code":"model_calls_disabled"}}', {
      status: 403, headers: { 'X-Project-Revision': grant.revision } })
  })
  guard.bind({ ...connection, inspectOnly: true })
  window.dispatchEvent(new window.Event('focus'))
  await guard.fetch(connection.origin + '/api/transfer/inspect/library', options)
  assert.equal(seen.length, 1)
  const refused = await guard.fetch(connection.origin + '/api/source/ingestion/execute/library', options)
  assert.equal(refused.status, 403)
  assert.equal((await refused.json()).error.code, 'model_calls_disabled')
  assert.equal(denials.length, 0)
  assert.equal(await mayDeliver(), true)
})
