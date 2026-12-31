import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash, webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createRecentOperationsChannel, validateRecentOperations, allowsVisit } from '../src/api/recentOperations.js'
import { ingestionIdentities } from '../src/api/sourceIngestion.js'
import { operationsCopy } from '../src/i18n/recentOperations.js'

globalThis.crypto ||= webcrypto
const { window } = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = window[name]
const { createApp, h, reactive, nextTick } = await import('vue')
const file = new URL('../src/components/workbench/RecentOperations.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const script = compileScript(descriptor, { id: 'recent-operations', inlineTemplate: true, genDefaultAs: '__component' })
const code = script.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
  .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, quote, source) => 'from ' + JSON.stringify(new URL(source, file).href))
const component = (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
const uid = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
const account = { origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'example-workbench-token' }
const pin = 'a'.repeat(64)
const row = { schema_version: 2, kind: 'preparation', operation_id: uid(1), fingerprint: pin, updated_at: '2026-10-18T01:02:03Z',
  work: 'completed', delivery: 'reply_missing', charge: 'held', cleanup: 'pending', actions: ['check', 'retry_cleanup'] }
const source = { ...row, schema_version: 1, kind: 'source', operation_id: uid(2), updated_at: null, delivery: 'verified',
  charge: 'unreserved', cleanup: 'unknown', actions: ['check', 'open'] }
const page = (items, next_cursor = null) => ({ items, next_cursor })
const response = data => new Response(JSON.stringify({ success: true, data }), { headers: { 'Content-Type': 'application/json' } })
const error = code => e => e.code === code
const settle = async () => { await new Promise(resolve => setImmediate(resolve)); await nextTick() }

// Independent compact, sorted ASCII fixture. No planner or warm launch state.
function hashFixture(value) {
  const sorted = v => Array.isArray(v) ? v.map(sorted) : v && typeof v === 'object'
    ? Object.fromEntries(Object.keys(v).sort().map(key => [key, sorted(v[key])])) : v
  return createHash('sha256').update(JSON.stringify(sorted(value))).digest('hex')
}
function coldNative() {
  const scope = { schema_version: 1, workspace_id: uid(3), project_id: uid(4), graph_id: uid(5),
    run_id: null, branch_id: null, layer: 'source' }
  const options = { types: null, max_agents: 2, seed: 1, platforms: ['twitter', 'reddit'],
    max_rounds: 3, simulation_requirement: 'Fixture study', paired_checkpoint_round: 2 }
  const plan = { schema_version: 1, display_graph_id: account.graph, scope, project_revision: 2,
    operation_id: uid(6), source: { source_revision: uid(7), source_name: 'Memo', source_sha256: pin },
    options, actors: [8, 9].map(i => ({ source_entity_uuid: uid(i), name: 'Actor ' + i, labels: ['Person'] })),
    projection_sha256: pin }
  const files = ['state.json', 'simulation_config.json', 'source_grounding.json', 'twitter_profiles.csv',
    'reddit_profiles.json'].map(name => ({ name, sha256: pin, size: 100 }))
  const simulation_id = 'sim_' + uid(6).replaceAll('-', '')
  const artifact_sha256 = hashFixture({ schema_version: 1, files })
  const ready = { ...plan, plan_sha256: hashFixture(plan), state: 'ready', error_code: null,
    progress: { stage: 'ready', completed: 100, total: 100 }, receipt: { simulation_id, artifact_sha256, files },
    authorization: { model_calls_enabled: true, ceiling_microusd: '100' },
    graph_snapshot_atomic: false, model_calls_started: true, simulation_executed: false }
  const request = { schema_version: 1, principal: 'owner', project_id: scope.project_id, project_revision: 2,
    simulation_id, run_id: uid(10), artifact_sha256, runtime_sha256: pin, platforms: options.platforms, seed: 1, max_rounds: 3 }
  const identity = { schema_version: 5, display_graph_id: account.graph, scope, request,
    preparation: { operation_id: uid(6), plan_sha256: ready.plan_sha256, simulation_id, artifact_sha256 },
    limits: { max_calls: 40, max_input_bytes: 4096, max_output_tokens: 512, max_run_seconds: 120 },
    ceiling_microusd: '100', model_label: 'Fixture', checkpoint: { mode: 'capture' } }
  const launch = { ...identity, launch_sha256: hashFixture(identity), state: 'running', error_code: null,
    authorization: { model_calls_enabled: true }, receipt: null, cancel_requested: false,
    workflow: { workflow_id: 'mf-native-v1-' + uid(10).replaceAll('-', '') + '-' + hashFixture(request),
      temporal_run_id: uid(11), native_run_id: uid(10) },
    cleanup: { known: false, pending: null, owner_thread_alive: null } }
  const native = { ...row, kind: 'native', schema_version: 5, operation_id: uid(10),
    fingerprint: launch.launch_sha256, work: 'running', actions: ['check', 'cancel'] }
  const fixture = { native, launch, ready, calls: [] }
  const channel = createRecentOperationsChannel({ fetchImpl: async (url, init) => {
    const path = new URL(url).pathname
    fixture.calls.push([path, JSON.parse(init.body)])
    if (path === '/api/operations/graph_1/recent') return response(page([fixture.native]))
    if (path === '/api/native-launch/status/graph_1') return response(fixture.launch)
    if (path === '/api/preparation/graph_1/status') return response(fixture.ready)
    if (path === '/api/native-launch/cancel/graph_1') {
      fixture.native = { ...fixture.native, work: 'cancel_requested', actions: ['check'] }
      if (fixture.lost) throw new Error('lost response')
      return response({ ...fixture.launch, cancel_requested: true, ...fixture.reply })
    }
    throw new Error('unexpected operation')
  } })
  channel.bind(account, account.graph)
  return { fixture, channel }
}

test('cold native cancellation requires exact permission, launch, READY and fresh confirmation', async () => {
  for (const fault of ['preparation', 'launch', 'cancelled', 'revoked', 'repinned', 'workflow',
    'rebound', 'declined', 'lost', 'reply', 'unconfirmed']) {
    const { fixture: f, channel } = coldNative()
    let reviews = 0
    try {
      await assert.rejects(channel.cancelNative(f.native, undefined, () => true), error('invalid_request'))
      const verified = await channel.verify(f.native, 'cancel')
      if (fault === 'preparation') f.ready.receipt.files[0].size++
      if (fault === 'launch') f.launch.request.seed++
      if (fault === 'cancelled') f.launch.cancel_requested = true
      const request = channel.cancelNative(verified, undefined, review => {
        reviews++
        assert.equal(review.preparation_id, f.ready.operation_id)
        assert.equal(review.fingerprint, f.native.fingerprint)
        if (fault === 'revoked') f.native.actions = ['check']
        if (fault === 'repinned') f.native.fingerprint = pin
        if (fault === 'workflow') f.launch.workflow.temporal_run_id = uid(12)
        if (fault === 'rebound') channel.bind(account, account.graph)
        if (fault === 'lost') f.lost = true
        if (fault === 'reply') f.reply = { launch_sha256: pin }
        if (fault === 'unconfirmed') f.reply = { state: 'cancelled', cancel_requested: false }
        return fault !== 'declined'
      })
      const sent = ['lost', 'reply', 'unconfirmed'].includes(fault)
      if (fault === 'declined') assert.equal(await request, null)
      else await assert.rejects(request, error(sent ? 'cancel_unconfirmed' : fault === 'rebound' ? 'cancelled'
        : ['cancelled', 'revoked', 'repinned'].includes(fault) ? 'conflict' : 'invalid_reply'))
      assert.equal(reviews, ['preparation', 'launch', 'cancelled'].includes(fault) ? 0 : 1)
      assert.equal(f.calls.filter(([path]) => path.includes('/cancel/')).length, sent ? 1 : 0)
      assert.ok(f.calls.every(([path]) => !/start|plan|execute/.test(path)))
      await assert.rejects(channel.cancelNative(verified, undefined, () => true), error('invalid_request'))
    } finally { channel.clear() }
  }
})

test('mounted cold review confirms the exact native run, survives dismissal and invalidates on context reset', async () => {
  const { fixture: f, channel } = coldNative()
  const props = reactive({ graph: account.graph, locale: 'en', resetVersion: 0, active: true,
    methods: { ...channel, visit: () => assert.fail('cold cancellation must not visit cached launches') } })
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) })
  const find = selector => root.querySelector(selector)
  async function until(predicate) {
    const end = Date.now() + 3000
    while (!predicate() && Date.now() < end) await settle()
    assert.ok(predicate(), 'expected operation state')
  }
  try {
    app.mount(root)
    const dialog = find('dialog.native-cancel')
    dialog.showModal = () => dialog.setAttribute('open', '')
    dialog.close = () => dialog.removeAttribute('open')
    for (const locale of ['en', 'zh', 'ms']) {
      props.locale = locale
      await until(() => find('[data-action=cancel]:enabled'))
      find('[data-action=cancel]').click()
      await until(() => dialog.open)
      assert.ok(dialog.textContent.includes(operationsCopy[locale].cancelTitle))
      assert.ok(dialog.textContent.includes(uid(10)) && dialog.textContent.includes(uid(6)))
      assert.ok(dialog.textContent.includes(f.native.fingerprint))
      assert.equal(f.calls.filter(([path]) => path.includes('/cancel/')).length, 0)
      if (locale === 'en') {
        dialog.querySelector('[autofocus]').click()
        await until(() => !dialog.open && find('[data-action=cancel]:enabled'))
      } else if (locale === 'zh') {
        props.resetVersion++
        await nextTick()
        assert.ok(!dialog.open && !root.textContent.includes(uid(10)))
        find('.history-refresh').click()
      } else {
        dialog.querySelector('.primary').click()
        await until(() => find('#operation-feedback').textContent.includes(operationsCopy.ms.cancelSent))
      }
    }
    const body = { schema_version: 5, launch_id: uid(10), launch_sha256: f.native.fingerprint }
    assert.deepEqual(f.calls.slice(-5), [
      ['/api/operations/graph_1/recent', { operation_id: uid(10) }],
      ['/api/native-launch/status/graph_1', body],
      ['/api/preparation/graph_1/status', { schema_version: 1, operation_id: uid(6), plan_sha256: f.ready.plan_sha256 }],
      ['/api/native-launch/cancel/graph_1', body],
      ['/api/operations/graph_1/recent', { operation_id: uid(10) }],
    ])
    assert.equal(f.calls.filter(([path]) => path.includes('/cancel/')).length, 1)
    assert.ok(!find('[data-action=cancel]') && !root.innerHTML.includes(account.token))
    assert.ok(f.calls.every(([path]) => !/start|plan|execute/.test(path)))
  } finally { app.unmount(); root.remove(); channel.clear() }
})

test('recent operations verifies exact pins and limits graph recovery to the original receipt', async () => {
  const graph = { ...row, schema_version: 1, kind: 'ingestion', work: 'unknown', actions: ['check', 'verify_graph'] }
  const scope = { schema_version: 1, workspace_id: uid(4), project_id: uid(5), graph_id: uid(6), layer: 'source', run_id: null, branch_id: null }
  const ids = await ingestionIdentities(scope, row.operation_id)
  const proof = { schema_version: 1, scope, operation_id: row.operation_id, episode_id: ids.episode_id,
    fingerprint: pin, evidence_ids: [uid(7)], graph_ingestion_executed: true, model_calls_made: null,
    actual_usage_microusd: null, state: 'completed', budget_state: 'uncertain', ceiling_microusd: 100,
    receipt: { ...ids, fingerprint: pin, evidence_ids: [uid(7)] } }
  let listed = graph, answer = proof, denied = false
  const calls = []
  const channel = createRecentOperationsChannel({ denied: () => { denied = true }, fetchImpl: async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) })
    if (listed === null) return new Response('sensitive error', { status: 403 })
    return response(url.endsWith('/recent') ? page([listed]) : answer)
  } })
  channel.bind(account, account.graph)
  try {
    for (const bad of [{ schema_version: 3 }, { fingerprint: 'secret' }, { actions: ['start'] }, { owner: 'secret' },
      { delivery: 'finished' }, { charge: 'charged' }, { work: 'success' }, { cleanup: 'finished' }]) {
      assert.throws(() => validateRecentOperations(page([{ ...row, ...bad }])), error('invalid_reply'))
    }
    assert.equal(allowsVisit({ ...row, kind: 'native' }, 'retry_cleanup'), false)
    await assert.rejects(channel.cleanup(row), error('invalid_request'))
    await assert.rejects(channel.verifyGraph(graph), error('invalid_request'))
    await assert.rejects(channel.recent({ operation_id: 'not an ID' }), error('invalid_request'))
    assert.equal(calls.length, 0)
    const check = () => channel.verify(graph, 'verify_graph')
    assert.deepEqual(await channel.verifyGraph(await check(), undefined, null, scope.project_id), proof)
    assert.deepEqual(calls[1], { url: account.origin + '/api/source/ingestion/verify-graph/graph_1',
      body: { operation_id: row.operation_id, fingerprint: pin } })
    for (const change of [{ budget_state: 'released' }, { operation_id: uid(2) }, { fingerprint: 'b'.repeat(64) }, { receipt: null }]) {
      answer = { ...proof, ...change }
      await assert.rejects(channel.verifyGraph(await check()), error('invalid_reply'))
    }
    listed = { ...graph, actions: ['check'] }
    await assert.rejects(check(), error('conflict'))
    listed = { ...graph, fingerprint: 'b'.repeat(64) }
    await assert.rejects(check(), error('conflict'))
    listed = null
    await assert.rejects(channel.recent(), error('origin_denied'))
    assert.equal(denied, true)
    await assert.rejects(channel.recent(), error('disconnected'))
    assert.ok(calls.every(call => !/start|execute|plan/.test(call.url)))
  } finally { channel.clear() }
})

test('native reconciliation uses the original version and refuses a substituted launch before any other lookup', async () => {
  const native = { ...row, kind: 'native', schema_version: 3, work: 'unknown', actions: ['check', 'reconcile'] }
  const calls = []
  const channel = createRecentOperationsChannel({ fetchImpl: async (url, init) => {
    calls.push([url, JSON.parse(init.body)])
    if (url.endsWith('/recent')) return response(page([native]))
    return response({ schema_version: 3, request: { run_id: uid(8) }, display_graph_id: account.graph, launch_sha256: pin })
  } })
  channel.bind(account, account.graph)
  try {
    await assert.rejects(channel.status(native, 'reconcile'), error('invalid_request'))
    const current = await channel.verify(native, 'reconcile')
    await assert.rejects(channel.status(current, 'reconcile'), error('invalid_reply'))
    assert.deepEqual(calls, [
      [account.origin + '/api/operations/graph_1/recent', { operation_id: native.operation_id }],
      [account.origin + '/api/native-launch/status/graph_1', { schema_version: 3, launch_id: native.operation_id, launch_sha256: pin }],
    ])
  } finally { channel.clear() }
})

test('mounted recent operations checks one identity, pages empty scans and confirms cleanup without replay', async () => {
  const calls = [], visits = []
  let delayed = false, resolve
  const channel = createRecentOperationsChannel({ fetchImpl: async (url, init) => {
    const body = JSON.parse(init.body)
    calls.push({ url, body, init })
    if (delayed) return new Promise(done => { resolve = done })
    if (url.endsWith('/retry-cleanup')) return response(page([{ ...row, cleanup: 'closed', actions: ['check'] }]))
    if (body.operation_id) return response(page([body.operation_id === source.operation_id ? source : row]))
    if (body.filter === 'attention') return response(body.cursor ? page([row]) : page([], 'next.scan'))
    return response(page([row, source]))
  } })
  channel.bind(account, account.graph)
  const props = reactive({ graph: account.graph, locale: 'en', resetVersion: 0,
    methods: { ...channel, visit: async (record, action) => { visits.push([record.operation_id, action]); return true } } })
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) })
  const find = selector => root.querySelector(selector)
  const click = async selector => { find(selector).click(); await settle() }
  const input = async (selector, value) => {
    const node = find(selector)
    node.value = value
    node.dispatchEvent(new window.Event(node.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
    await nextTick()
  }
  try {
    app.mount(root)
    await settle()
    const dialog = find('dialog')
    dialog.showModal = () => dialog.setAttribute('open', '')
    dialog.close = () => dialog.removeAttribute('open')
    assert.equal(calls.length, 1)
    assert.deepEqual(calls[0].body, { filter: 'all', limit: 20 })
    assert.equal(root.querySelectorAll('.operation-row').length, 2)
    for (const locale of ['zh', 'ms', 'en']) {
      props.locale = locale; await nextTick()
      for (const field of ['work', 'charge', 'delivery', 'cleanup']) {
        assert.ok(find('[data-field=' + field + ']').textContent.includes(operationsCopy[locale].states[row[field]]))
      }
    }
    await click('.operation-row')
    assert.equal(document.activeElement, find('#operation-detail-title'))
    assert.equal(calls.length, 1)
    await click('[data-action=check]')
    assert.deepEqual(calls.at(-1).body, { operation_id: row.operation_id })
    await click('[data-action=retry_cleanup]')
    assert.equal(dialog.open, true)
    await click('dialog button[autofocus]')
    assert.equal(calls.length, 2)
    await click('[data-action=retry_cleanup]')
    await click('dialog button.primary')
    assert.deepEqual(calls.at(-1).body, { operation_id: row.operation_id, fingerprint: pin })
    assert.equal(calls.filter(call => call.url.endsWith('/retry-cleanup')).length, 1)
    assert.equal(find('[data-action=retry_cleanup]'), null)
    const afterCleanup = calls.length
    props.active = false; await settle()
    props.active = true; await settle()
    assert.equal(calls.length, afterCleanup, 'returning to a completed action never replays it')
    assert.ok(find('[data-field=charge]').textContent.includes(operationsCopy.en.states.held))
    await click('.op-back')
    await input('#operation-filter', 'attention'); await settle()
    assert.equal(find('.operation-row'), null)
    await click('.next')
    assert.equal(calls.at(-1).body.cursor, 'next.scan')
    await click('.find-toggle')
    await input('#operation-id', source.operation_id)
    await click('#operation-lookup button')
    assert.equal(calls.at(-1).body.operation_id, source.operation_id)
    assert.deepEqual(visits, [])
    await click('[data-action=open]')
    assert.deepEqual(visits, [[source.operation_id, 'open']])
    assert.ok(calls.every(({ url, init }) => url.startsWith(account.origin + '/api/operations/graph_1/') &&
      init.method === 'POST' && init.headers.Authorization === 'Bearer ' + account.token && init.cache === 'no-store' &&
      init.credentials === 'omit' && init.redirect === 'error' && init.referrerPolicy === 'no-referrer'))
    delayed = true
    find('[data-action=check]').click(); await nextTick()
    const priorReply = resolve, beforeReturn = calls.length
    props.active = false
    props.resetVersion++; await nextTick()
    priorReply(response(page([source]))); await settle()
    assert.equal(find('.operation-row'), null)
    assert.ok(!root.textContent.includes(source.operation_id))
    assert.ok(!root.innerHTML.includes(account.token))
    assert.equal(calls.length, beforeReturn)
    delayed = false
    props.active = true; await settle()
    assert.equal(calls.length, beforeReturn + 1)
    assert.equal(root.querySelectorAll('.operation-row').length, 2)
    props.active = false; await settle()
    props.active = true; await settle()
    assert.equal(calls.length, beforeReturn + 1)
    props.resetVersion++; await settle()
    assert.equal(calls.length, beforeReturn + 2)
    assert.equal(root.querySelectorAll('.operation-row').length, 2)
  } finally { app.unmount(); root.remove(); channel.clear() }
})
