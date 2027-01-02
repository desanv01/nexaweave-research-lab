import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { createWorkbenchClient, localOrigin, awareTimestamp, validateResult } from '../src/api/workbench.js'
const credentials = { origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'secret-token' }
const scope = { schema_version: 1, workspace_id: '11111111-1111-1111-1111-111111111111', project_id: '22222222-2222-2222-2222-222222222222', graph_id: '33333333-3333-3333-3333-333333333333', run_id: null, branch_id: null, layer: 'source' }
const graph = () => ({ graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 })
const coverage = () => ({ display_graph_id: 'graph_1', scope, pages: 0, scanned: 0, eligible: 0, excluded: 0, unknown: 0, returned: 0, truncated: false })
const research = () => ({ schema_version: 1, source_claims: [], simulation_observations: [], other_claims: [], scopes: [coverage()], passage_coverage: [], competing_claim_candidates: [], linked_citations: 0, resolved_citations: 0, unavailable_citations: 0, historical: false, historical_semantics: 'retained_edges_not_bitemporal_reconstruction', rank_basis: 'lexical_token_overlap' })
const payload = () => ({ schema_version: 1, display_graph_ids: ['graph_1'], text: '人口 😀 Melayu 中文', top_k: 10 })
const reply = data => new Response(JSON.stringify({ success: true, data }), { headers: { 'Content-Type': 'application/json' } })
const code = expected => error => error.code === expected && error.message === expected && !String(error.stack).includes('secret-token')
async function fixture(handler) {
  const calls = []; const client = createWorkbenchClient({ fetchImpl: async (url, options) => { calls.push({ url, options }); return calls.length === 1 ? reply(graph()) : handler(url, options) } })
  await client.connect(credentials); return { client, calls }
}
test('protected two-hop preserves the legacy wire and accepts lexical rank only for a cited question result', async () => {
  const base = { schema_version: 2, operation: 'two_hop', display_graph_id: credentials.graph,
    source_node_id: '55555555-5555-5555-5555-555555555555', target_node_id: '77777777-7777-7777-7777-777777777777' }
  const middle = '66666666-6666-6666-6666-666666666666'
  const edgeOrder = 'directed_path_edge_id_order', lexical = 'directed_path_lexical_token_overlap'
  const nodeIds = [base.source_node_id, middle, base.target_node_id]
  const hops = ['First retained excerpt 雪', 'Second retained excerpt 😀'].map((excerpt, index) => {
    const id = (index ? 'b' : 'a').repeat(8)
    const evidence_id = id + '-1111-1111-1111-111111111111'
    const citation = { evidence_id, project_id: scope.project_id, source_revision: scope.workspace_id,
      source_name: 'Retained source', source_sha256: 'c'.repeat(64), source_byte_length: 64, source_codepoint_length: 64,
      source_recorded_at: '2026-11-22T00:00:00Z', start: 0, end: [...excerpt].length,
      offset_unit: 'unicode_codepoint', excerpt, excerpt_sha256: createHash('sha256').update(excerpt).digest('hex'), declared_page: 1 }
    return { provider_id: 'edge-' + index, name: 'retained relation', fact: excerpt,
      source_node_id: nodeIds[index], target_node_id: nodeIds[index + 1],
      episode_ids: ['episode'], evidence_ids: [evidence_id], citations: [citation],
      valid_at: null, invalid_at: null, expired_at: null, created_at: null }
  })
  const result = { schema_version: 2, operation: 'two_hop', source_node_id: base.source_node_id,
    target_node_id: base.target_node_id, path: { intermediate_node_id: middle, hops }, path_status: 'found',
    scope_coverage: { ...coverage(), pages: 1, scanned: 2, eligible: 2, returned: 2 }, passage_coverage: [],
    historical: false, historical_semantics: 'retained_edges_not_bitemporal_reconstruction', rank_basis: edgeOrder }
  let next = result
  const { client, calls } = await fixture(() => reply(next))
  try {
    assert.deepEqual(await client.twoHop(base), result)
    assert.equal(calls[1].options.body, JSON.stringify(base))
    assert.equal(calls[1].url, credentials.origin + '/api/graph/two-hop/' + credentials.graph)
    assert.equal(calls[1].options.headers.Authorization, 'Bearer ' + credentials.token)
    const withQuestion = { ...base, question: '  哪条路径提到 retained？😀  ' }
    next = { ...result, rank_basis: lexical }
    const ranked = await client.twoHop(withQuestion)
    assert.deepEqual(JSON.parse(calls[2].options.body), withQuestion)
    assert.equal(ranked.rank_basis, lexical)
    assert.deepEqual(ranked.path.hops.map(hop => hop.citations[0].excerpt),
      ['First retained excerpt 雪', 'Second retained excerpt 😀'])
    await assert.rejects(client.twoHop(base), code('invalid_reply'))
    next = { ...result, path: null, path_status: 'no_path_in_scan', rank_basis: lexical,
      scope_coverage: { ...result.scope_coverage, returned: 0 } }
    await assert.rejects(client.twoHop(withQuestion), code('invalid_reply'))
    next = { ...next, rank_basis: edgeOrder }
    assert.equal((await client.twoHop(withQuestion)).path_status, 'no_path_in_scan')
    next = result
    assert.equal((await client.twoHop({ ...base, question: '😀'.repeat(2000) })).rank_basis, edgeOrder)
    const before = calls.length
    for (const question of [null, '', '\u0085\u3000', '\ud800', '😀'.repeat(2001)]) {
      await assert.rejects(client.twoHop({ ...base, question }), code('invalid_request'))
    }
    assert.equal(calls.length, before)
    const invalidCitation = JSON.parse(JSON.stringify(result))
    invalidCitation.path.hops[1].citations[0].excerpt_sha256 = 'd'.repeat(64)
    next = invalidCitation
    await assert.rejects(client.twoHop(withQuestion), code('invalid_reply'))
    const common = { ...base, path_mode: 'shared_neighbor' }
    next = { ...result, rank_basis: 'shared_neighbor_edge_id_order' }
    await assert.rejects(client.twoHop(common), code('invalid_reply'))
    next = { ...next, path: { ...result.path, hops: [hops[0], { ...hops[1],
      source_node_id: base.target_node_id, target_node_id: middle }] } }
    assert.deepEqual(await client.twoHop(common), next)
    assert.equal(JSON.parse(calls.at(-1).options.body).path_mode, 'shared_neighbor')
    await assert.rejects(client.twoHop(base), code('invalid_reply'))
    next.path.hops[0].name = 'WORKS_FOR'
    next.path.hops[1].name = 'SUPPLIES'
    await assert.rejects(client.twoHop(common), code('invalid_reply'))
    for (const name of ['EMPLOYED_BY', 'HIRED_BY', 'DIGAJI_OLEH', 'DIUPAH_OLEH', '就职于']) {
      next.path.hops[1].name = name
      assert.deepEqual(await client.twoHop(common), next)
    }
    next.path.hops[1].citations[0].project_id = scope.graph_id
    await assert.rejects(client.twoHop(common), code('invalid_reply'))
    await assert.rejects(client.twoHop({ ...base, path_mode: 'reverse' }), code('invalid_request'))
  } finally { client.disconnect() }
})

test('standalone relevance stays bound to the submitted question and actual source rows', async () => {
  const next = { ...research(), query: payload().text, matching_source_indices: [] }
  const { client } = await fixture(() => reply(next))
  try {
    assert.deepEqual(await client.research(payload()), next)
    await assert.rejects(client.research({ ...payload(), text: 'another query' }), code('invalid_reply'))
    next.matching_source_indices = [0]
    await assert.rejects(client.research(payload()), code('invalid_reply'))
  } finally { client.disconnect() }
})

test('graph refresh requires completed authentication and never opens a second pending connection', async () => {
  let finish, calls = 0
  const client = createWorkbenchClient({ fetchImpl: () => { calls++; return new Promise(resolve => { finish = () => resolve(reply(graph())) }) } })
  await assert.rejects(client.refreshGraph(), code('disconnected')); assert.equal(calls, 0)
  const connecting = client.connect(credentials)
  await assert.rejects(client.refreshGraph(), code('disconnected')); assert.equal(calls, 1)
  finish(); await connecting; client.disconnect()
  await assert.rejects(client.refreshGraph(), code('disconnected')); assert.equal(calls, 1)
})

test('connected native monitor preserves follow-up ownership and fences cancelled status', async () => {
  const hash = 'a'.repeat(64)
  const canonical = value => JSON.stringify(value, (_key, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item)
  const digest = value => createHash('sha256').update(canonical(value)).digest('hex')
  const files = ['state.json', 'simulation_config.json', 'source_grounding.json', 'twitter_profiles.csv']
    .map(name => ({ name, size: 2, sha256: hash }))
  const operation_id = '44444444-4444-4444-4444-444444444444'
  const source_revision = '55555555-5555-5555-5555-555555555555'
  const launch_id = '66666666-6666-6666-6666-666666666666'
  const options = { types: null, max_agents: 2, seed: 7, platforms: ['twitter'], max_rounds: 1,
    simulation_requirement: 'Fixture research' }
  const source = { project_id: scope.project_id, source_revision, source_name: 'Retained source',
    text_sha256: hash, byte_length: 10, codepoint_length: 10, recorded_at: '2026-01-01T00:00:00Z' }
  const prepIdentity = { schema_version: 1, display_graph_id: 'graph_1', scope, project_revision: 1,
    operation_id, source: { source_revision, source_name: source.source_name, source_sha256: hash },
    options, actors: [{ source_entity_uuid: scope.graph_id, name: 'Fixture actor', labels: ['Person'] }],
    projection_sha256: hash }
  const prep = { ...prepIdentity, plan_sha256: digest(prepIdentity), state: 'planned',
    progress: { stage: 'planned', completed: 0, total: 100 }, error_code: null,
    authorization: { model_calls_enabled: true, ceiling_microusd: '2' },
    receipt: null, graph_snapshot_atomic: false, model_calls_started: false, simulation_executed: false }
  const artifact_sha256 = digest({ schema_version: 1, files })
  const simulation_id = 'sim_' + operation_id.replaceAll('-', '')
  const ready = { ...prep, state: 'ready', progress: { stage: 'ready', completed: 100, total: 100 },
    receipt: { simulation_id, artifact_sha256, files }, model_calls_started: true }
  const prepSelector = { schema_version: 1, operation_id, plan_sha256: ready.plan_sha256 }
  const preparation = { operation_id, plan_sha256: ready.plan_sha256 }
  const request = { schema_version: 1, principal: 'owner', project_id: scope.project_id, project_revision: 1,
    simulation_id, run_id: launch_id, artifact_sha256, runtime_sha256: hash, platforms: ['twitter'], seed: 7, max_rounds: 1 }
  const launchIdentity = { schema_version: 1, display_graph_id: 'graph_1', scope,
    preparation: { ...preparation, simulation_id, artifact_sha256 }, request,
    limits: { max_calls: 20, max_input_bytes: 2097152, max_output_tokens: 4096, max_run_seconds: 600 },
    ceiling_microusd: '2', model_label: 'Fixture model' }
  const launch_sha256 = digest(launchIdentity)
  const selector = { schema_version: 1, launch_id, launch_sha256 }
  const plan = { ...launchIdentity, launch_sha256, state: 'planned', error_code: null, receipt: null,
    authorization: { model_calls_enabled: true }, workflow: null, cancel_requested: false,
    cleanup: { known: false, pending: null, owner_thread_alive: null } }
  const running = { ...plan, state: 'running', workflow: {
    workflow_id: 'mf-native-v1-' + launch_id.replaceAll('-', '') + '-' + digest(request),
    temporal_run_id: scope.graph_id, native_run_id: launch_id,
  } }
  const denial = (status, error) => new Response(JSON.stringify({ success: false, error: { code: error } }),
    { status, headers: { 'Content-Type': 'application/json' } })
  let history, status
  const { client, calls } = await fixture((url, opts) => {
    if (url.endsWith('/api/graph/data/graph_1')) return reply(graph())
    if (url.endsWith('/api/preparation/graph_1/plan')) return reply(prep)
    if (url.endsWith('/api/preparation/graph_1/start')) return reply(ready)
    if (url.endsWith('/api/native-launch/plan/graph_1')) return reply(plan)
    if (url.endsWith('/api/native-launch/start/graph_1')) return reply(running)
    if (url.endsWith('/api/connected-followup/history/graph_1')) {
      return new Promise(resolve => { history = { resolve, signal: opts.signal } })
    }
    if (url.endsWith('/api/experiments/catalog')) return denial(409, 'experiment_not_configured')
    assert.equal(url, credentials.origin + '/api/native-launch/status/graph_1')
    assert.equal(opts.headers.Authorization, 'Bearer ' + credentials.token)
    assert.equal(opts.method, 'POST')
    assert.deepEqual(JSON.parse(opts.body), selector)
    return new Promise(resolve => { status = { resolve, signal: opts.signal } })
  })
  try {
    await client.preparationPlan({ schema_version: 1, operation_id, source_revision, options }, source)
    await client.preparationStart(prepSelector)
    await client.nativeLaunchPlan({ schema_version: 1, launch_id, preparation }, ready)
    const beforeStart = calls.length
    await assert.rejects(client.nativeLaunchMonitorStatus(selector), code('invalid_request'))
    assert.equal(calls.length, beforeStart)
    await client.nativeLaunchStart(selector)

    const followup = assert.rejects(client.connectedFollowupHistory({ schema_version: 1,
      report_id: scope.workspace_id, report_plan_sha256: hash, before_ordinal: null }), code('not_found'))
    await assert.rejects(client.experimentCatalog(), code('experiment_not_configured'))
    assert.equal(history.signal.aborted, false)
    const controller = new AbortController()
    const read = assert.rejects(client.nativeLaunchMonitorStatus(selector, { signal: controller.signal }), code('cancelled'))
    const beforeBusy = calls.length
    await assert.rejects(client.nativeLaunchMonitorStatus(selector), code('busy'))
    assert.equal(calls.length, beforeBusy)
    controller.abort()
    await read
    assert.equal(status.signal.aborted, true)
    assert.equal(history.signal.aborted, false)
    status.resolve(reply(running))

    const current = client.nativeLaunchMonitorStatus(selector)
    status.resolve(reply(running))
    assert.equal((await current).state, 'running')
    assert.equal(history.signal.aborted, false)
    history.resolve(denial(404, 'not_found'))
    await followup

    const late = assert.rejects(client.nativeLaunchMonitorStatus(selector), code('cancelled'))
    const old = status
    client.disconnect()
    await client.connect(credentials)
    old.resolve(denial(401, 'unauthorized'))
    await late
    assert.equal(old.signal.aborted, true)
    assert.deepEqual(await client.refreshGraph(), graph())
  } finally {
    client.disconnect()
  }
})

test('explicit graph refresh uses the existing validated bounded authenticated GET without a body', async () => {
  const current = graph(); current.nodes = [{ uuid: '44444444-4444-4444-4444-444444444444', name: 'New actor 雨', labels: ['Entity', 'Person'],
    summary: 'Retained after ingestion', fact: null, attributes: {}, created_at: null, valid_at: null,
    invalid_at: null, expired_at: null, episodes: [], evidence_ids: [], score: null }]; current.node_count = 1
  const { client, calls } = await fixture(() => reply(current))
  try {
    assert.equal(calls.length, 1)
    assert.deepEqual(await client.refreshGraph(), current)
    assert.equal(calls.length, 2)
    const { url, options } = calls[1]
    assert.equal(url, calls[0].url); assert.equal(url, 'http://127.0.0.1:5001/api/graph/data/graph_1')
    assert.equal(options.method, 'GET'); assert.equal(options.body, undefined)
    assert.equal(options.headers.Authorization, 'Bearer secret-token')
    assert.equal(options.credentials, 'omit'); assert.equal(options.redirect, 'error'); assert.equal(options.cache, 'no-store')
    assert.equal(options.referrerPolicy, 'no-referrer'); assert.equal(options.signal.aborted, true)
    assert.ok(!url.includes('secret-token'))
  } finally { client.disconnect() }
})

test('graph refresh refuses malformed or oversized projections and leaves ordinary failures recoverable', async () => {
  for (const badReply of [() => reply({ ...graph(), graph_id: 'other' }), () => reply({ ...graph(), node_count: 1 }),
    () => reply({ ...graph(), extra: 'private' }),
    () => new Response('{}', { headers: { 'Content-Type': 'application/json', 'Content-Length': '2098177' } })]) {
    let invalid = true
    const { client, calls } = await fixture(() => invalid ? badReply() : reply(graph()))
    try {
      await assert.rejects(client.refreshGraph(), e => ['invalid_reply', 'result_too_large'].includes(e.code))
      assert.equal(calls.length, 2)
      invalid = false; assert.deepEqual(await client.refreshGraph(), graph()); assert.equal(calls.length, 3)
    } finally { client.disconnect() }
  }
  let cancelled = false
  const streamed = await fixture(() => new Response(new ReadableStream({
    pull(controller) { controller.enqueue(new Uint8Array(2098177)) }, cancel() { cancelled = true }
  }), { headers: { 'Content-Type': 'application/json' } }))
  try { await assert.rejects(streamed.client.refreshGraph(), code('result_too_large')); assert.equal(cancelled, true) }
  finally { streamed.client.disconnect() }
})

for (const status of [401, 403]) {
  test(`graph refresh HTTP${status} revokes authentication before parsing any private body`, async () => {
    const { client, calls } = await fixture(() => new Response('private traceback secret-token', { status }))
    await assert.rejects(client.refreshGraph(), code(status === 401 ? 'unauthorized' : 'origin_denied'))
    await assert.rejects(client.refreshGraph(), code('disconnected'))
    await assert.rejects(client.research(payload()), code('disconnected')); assert.equal(calls.length, 2)
  })
}

for (const action of ['cancel', 'disconnect', 'replacement']) {
  test(`${action} fences a late graph refresh without publishing it or revoking a newer connection`, async () => {
    let finish
    const { client, calls } = await fixture(() => calls.length === 2 ? new Promise(resolve => { finish = resolve }) : reply(graph()))
    try {
      const pending = client.refreshGraph(), rejected = assert.rejects(pending, code('cancelled'))
      if (action === 'cancel') client.cancel()
      else if (action === 'disconnect') client.disconnect()
      else await client.connect(credentials)
      finish(reply({ ...graph(), node_count: 99 })); await rejected
      if (action === 'disconnect') await assert.rejects(client.refreshGraph(), code('disconnected'))
      else assert.deepEqual(await client.refreshGraph(), graph())
      assert.equal(calls[1].options.signal.aborted, true)
    } finally { client.disconnect() }
  })
}

test('graph refresh deadline covers the body and releases the shared reader', async () => {
  let calls = 0, cancelled = false, body
  const client = createWorkbenchClient({ deadlineMs: 20, fetchImpl: async () => ++calls === 1 ? reply(graph())
    : new Response(body = new ReadableStream({ cancel() { cancelled = true } }), { headers: { 'Content-Type': 'application/json' } }) })
  try {
    await client.connect(credentials); await assert.rejects(client.refreshGraph(), code('deadline'))
    assert.equal(cancelled, true); assert.equal(body.locked, false); assert.equal(calls, 2)
  } finally { client.disconnect() }
})

test('literal canonical origins only; no URL normalization creates an escape', () => {
  for (const origin of ['http://127.0.0.1:1', 'https://[::1]:65535', 'http://127.0.0.1:80']) assert.equal(localOrigin(origin), origin)
  for (const origin of ['http://localhost:5001', 'http://127.1:5001', 'http://127.0.0.1:0', 'http://127.0.0.1:65536', 'http://127.0.0.1:05001', 'http://127.0.0.1:5001/', 'http://user@127.0.0.1:5001', 'https://example.com:443', 'http://[::ffff:127.0.0.1]:5001', 'http://127.0.0.1:5001?x', 'http://127.0.0.1:5001#x']) assert.throws(() => localOrigin(origin), code('invalid_connection'))
})
test('connection validates before fetch and cannot read protected evidence until graph read succeeds', async () => {
  let calls = 0
  const client = createWorkbenchClient({ fetchImpl: () => { calls++; return new Promise(() => {}) }, deadlineMs: 20 })
  await assert.rejects(client.connect({ ...credentials, graph: '../escape' }), code('invalid_connection'))
  await assert.rejects(client.connect({ ...credentials, token: 'bad\nheader' }), code('invalid_connection'))
  assert.equal(calls, 0)
  const connecting = client.connect(credentials)
  await assert.rejects(client.research(payload()), code('disconnected'))
  await assert.rejects(connecting, code('deadline'))
  await assert.rejects(client.research(payload()), code('disconnected'))
})
test('owned routes, exact auth and fetch security options; Unicode body survives', async () => {
  const { client, calls } = await fixture(() => reply(research()))
  await client.research(payload())
  assert.equal(calls[0].url, 'http://127.0.0.1:5001/api/graph/data/graph_1')
  assert.equal(calls[1].url, 'http://127.0.0.1:5001/api/graph/research/graph_1')
  assert.equal(calls[1].options.headers.Authorization, 'Bearer secret-token')
  assert.equal(JSON.parse(calls[1].options.body).text, payload().text)
  for (const call of calls) {
    assert.equal(call.options.redirect, 'error'); assert.equal(call.options.credentials, 'omit'); assert.equal(call.options.cache, 'no-store'); assert.equal(call.options.referrerPolicy, 'no-referrer')
    assert.ok(call.options.signal instanceof AbortSignal)
  }
  client.disconnect()
  await assert.rejects(client.research(payload()), code('disconnected')); assert.equal(calls.length, 2)
})
test('scope, unknown fields, DTO lengths and aware timestamps rejected before network', async () => {
  const { client, calls } = await fixture(() => reply(research()))
  for (const value of [{ ...payload(), display_graph_ids: ['other'] }, { ...payload(), endpoint: 'https://evil.test' }, { ...payload(), top_k: 1.1 }, { ...payload(), top_k: 101 }, { ...payload(), text: '😀'.repeat(2001) }, { ...payload(), text: ' ' }, { ...payload(), valid_at: '2026-10-01T00:00:00' }, { ...payload(), valid_at: '2026-02-30T00:00:00Z' }, { ...payload(), recorded_before: '2026-10-01T24:00:00Z' }]) await assert.rejects(client.research(value), code('invalid_request'))
  assert.equal(calls.length, 1)
  assert.equal(awareTimestamp('2024-02-29T00:00:00Z'), '2024-02-29T00:00:00Z')
})
test('fixed server error; no retry; authorization failure clears client connection even with nonJSON body', async () => {
  const { client, calls } = await fixture(() => new Response('secret raw traceback', { status: 401 }))
  await assert.rejects(client.research(payload()), code('unauthorized'))
  await assert.rejects(client.research(payload()), code('disconnected')); assert.equal(calls.length, 2)
})
test('unknown envelopes and server error text never escape as errors', async () => {
  for (const body of [{ success: true, data: research(), extra: 'raw' }, { success: false, error: { code: 'raw-secret' } }, { success: false, error: { code: 'busy', detail: 'raw-secret' } }, { success: true, data: { ...research(), rank_basis: 'semantic_similarity' } }]) {
    const { client, calls } = await fixture(() => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } }))
    await assert.rejects(client.research(payload()), code('invalid_reply')); assert.equal(calls.length, 2)
  }
})
test('duplicate decoded JSON keys are refused rather than silently overwritten', async () => {
  const { client } = await fixture(() => new Response('{"success":false,"error":{"code":"busy","co\\u0064e":"research_busy"}}', { status: 409, headers: { 'Content-Type': 'application/json' } }))
  await assert.rejects(client.research(payload()), code('invalid_reply'))
})
test('known unavailable error stays fixed and never retries', async () => {
  const { client, calls } = await fixture(() => new Response(JSON.stringify({ success: false, error: { code: 'research_busy' } }), { status: 409, headers: { 'Content-Type': 'application/json' } }))
  await assert.rejects(client.research(payload()), code('research_busy')); assert.equal(calls.length, 2)
})
test('disconnect and replacement cancel old responses without affecting a new connection', async () => {
  let resolveOld, calls = 0
  const client = createWorkbenchClient({ fetchImpl: async () => { calls++; if (calls === 2) return new Promise(resolve => { resolveOld = resolve }); return reply(graph()) } })
  await client.connect(credentials)
  const old = client.research(payload()); const cancelled = assert.rejects(old, code('cancelled'))
  client.disconnect(); await client.connect({ ...credentials, token: 'replacement' })
  resolveOld(reply(research())); await cancelled
  assert.equal(calls, 3)
})
test('replacement workbench request owns its response; cancel leaves an authenticated connection reusable', async () => {
  let pending, count = 0
  const { client } = await fixture(() => ++count === 1 ? new Promise(resolve => { pending = resolve }) : reply(research()))
  const first = client.research(payload()), rejected = assert.rejects(first, code('cancelled'))
  const second = await client.research({ ...payload(), text: 'replacement' })
  pending(reply(research())); await rejected; assert.equal(second.rank_basis, 'lexical_token_overlap')
  client.cancel(); await client.research(payload())
})
test('stream size cap cancels the body; advertised cap is refused', async () => {
  let cancelled = false
  const { client } = await fixture(() => new Response(new ReadableStream({ pull(controller) { controller.enqueue(new Uint8Array(2097152 + 1025)) }, cancel() { cancelled = true } }), { headers: { 'Content-Type': 'application/json' } }))
  await assert.rejects(client.research(payload()), code('result_too_large')); assert.equal(cancelled, true)
  const large = await fixture(() => new Response('{}', { headers: { 'Content-Type': 'application/json', 'Content-Length': '2098177' } }))
  await assert.rejects(large.client.research(payload()), code('result_too_large'))
})
test('deadline covers a stalled response body and releases its reader', async () => {
  let count = 0, cancelled = false, body
  const client = createWorkbenchClient({ deadlineMs: 20, fetchImpl: async () => ++count === 1 ? reply(graph()) : new Response(body = new ReadableStream({ cancel() { cancelled = true } }), { headers: { 'Content-Type': 'application/json' } }) })
  await client.connect(credentials); await assert.rejects(client.research(payload()), code('deadline'))
  assert.equal(cancelled, true); assert.equal(body.locked, false)
})
test('redirects and malformed UTF8 are refused', async () => {
  const redirected = await fixture(() => ({ redirected: true, headers: new Headers({ 'Content-Type': 'application/json' }) }))
  await assert.rejects(redirected.client.research(payload()), code('invalid_reply'))
  const malformed = await fixture(() => new Response(new Uint8Array([0xff]), { headers: { 'Content-Type': 'application/json' } }))
  await assert.rejects(malformed.client.research(payload()), code('invalid_reply'))
})
test('citation Unicode offsets and missing links are validated', () => {
  const result = research()
  const evidenceId = '44444444-4444-4444-4444-444444444444'
  const citation = { evidence_id: evidenceId, project_id: scope.project_id, source_revision: '55555555-5555-5555-5555-555555555555', source_name: '中文 😀', source_sha256: 'a'.repeat(64), source_byte_length: 100, source_codepoint_length: 10, source_recorded_at: '2026-10-01T00:00:00Z', start: 0, end: 2, offset_unit: 'unicode_codepoint', excerpt: '中😀', excerpt_sha256: 'b'.repeat(64), declared_page: null }
  result.source_claims = [{ provider_id: 'edge-1', kind: 'edge', scope, claim_class: 'source', name: null, fact: '<script>hostile</script>', source_node_id: 'a', target_node_id: 'b', episode_ids: [], evidence_ids: [evidenceId], valid_at: null, invalid_at: null, expired_at: null, created_at: null, rank_basis: 'lexical_token_overlap', overlap_tokens: 1, query_tokens: 2, citations: [citation], unavailable_evidence_ids: [] }]
  result.linked_citations = result.resolved_citations = 1; result.scopes[0].returned = 1
  assert.equal(validateResult('research', result, 'graph_1').source_claims[0].citations[0].excerpt, '中😀')
  citation.end = 3; assert.throws(() => validateResult('research', result, 'graph_1'), code('invalid_reply'))
})
test('dossier route and request byte bound are fixed', async () => {
  const { client, calls } = await fixture(() => new Response(JSON.stringify({ success: false, error: { code: 'dossier_busy' } }), { status: 409, headers: { 'Content-Type': 'application/json' } }))
  const value = { schema_version: 1, display_graph_ids: ['graph_1'], title: 'Dossier', sections: [{ heading: '中文', query: '😀' }] }
  await assert.rejects(client.dossier(value), code('dossier_busy'))
  assert.equal(calls[1].url, 'http://127.0.0.1:5001/api/graph/dossier/graph_1')
  assert.equal(JSON.parse(calls[1].options.body).sections[0].query, '😀')
  await assert.rejects(client.dossier({ ...value, sections: Array.from({ length: 6 }, () => ({ heading: '😀'.repeat(256), query: '😀'.repeat(2000) })) }), code('invalid_request'))
  assert.equal(calls.length, 2)
})
function dossierResult(request) {
  const meta = research()
  const trace = request.sections.map((section, i) => ({ ordinal: i + 1, request_sha256: 'a'.repeat(64), response_sha256: 'b'.repeat(64), query: section.query, top_k: section.top_k ?? 10, display_graph_ids: ['graph_1'], valid_at: request.valid_at?.replace('Z', '+00:00') ?? null, recorded_before: null, scopes: meta.scopes, passage_coverage: [], competing_claim_candidates: [], linked_citations: 0, resolved_citations: 0, unavailable_citations: 0, historical: Boolean(request.valid_at), historical_semantics: meta.historical_semantics, rank_basis: meta.rank_basis }))
  return { schema_version: 1, mode: 'model_free_evidence_dossier', request: { ...request, sections: request.sections.map(s => ({ ...s, top_k: s.top_k ?? 10 })), valid_at: request.valid_at?.replace('Z', '+00:00') ?? null, recorded_before: null }, sections: request.sections.map((s, i) => ({ ordinal: i + 1, heading: s.heading, source_claim_keys: [], simulation_observation_keys: [], other_claim_keys: [] })), claims: [], references: [], research_trace: trace, summary: { section_count: request.sections.length, query_count: request.sections.length, distinct_scoped_facts: 0, reference_links: 0, resolved_references: 0, unavailable_references: 0, query_reference_links: 0, query_resolved_references: 0, query_unavailable_references: 0, scanned_per_query_sum: 0, unknown_per_query_sum: 0, truncated_query_scopes: 0, passage_coverage: [], coverage_label: 'retrieved_passage_union_per_retained_revision' }, input_sha256: 'a'.repeat(64), trace_sha256: 'b'.repeat(64), records_sha256: 'c'.repeat(64), model_generated: false, semantic_judge_used: false, claim_support_status: 'not_reviewed', consistency: 'individually_guarded_queries_not_atomic_snapshot', limitations: ['Lexical only'], markdown: 'Unused retained markdown' }
}
test('dossier accepts aware UTC serialization, preserves ordered queries and rejects substituted requests', async () => {
  const request = { schema_version: 1, display_graph_ids: ['graph_1'], title: '中文 dosier', valid_at: '2026-10-01T00:00:00Z', sections: [{ heading: 'First', query: '中😀' }, { heading: 'Second', query: 'Melayu', top_k: 5 }] }
  const { client } = await fixture(() => reply(dossierResult(request)))
  const result = await client.dossier(request)
  assert.deepEqual(result.research_trace.map(t => t.query), ['中😀', 'Melayu'])
  assert.equal(result.request.valid_at, '2026-10-01T00:00:00+00:00')
  const substituted = await fixture(() => reply(dossierResult({ ...request, title: 'substituted' })))
  await assert.rejects(substituted.client.dossier(request), code('invalid_reply'))
  const changed = dossierResult(request); changed.sections.reverse()
  assert.throws(() => validateResult('dossier', changed, 'graph_1'), code('invalid_reply'))
})
test('JSON parse failure cancels and releases the reader; malformed graph never authenticates', async () => {
  let body
  const { client } = await fixture(() => new Response(body = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode('{bad')); c.close() } }), { headers: { 'Content-Type': 'application/json' } }))
  await assert.rejects(client.research(payload()), code('invalid_reply')); assert.equal(body.locked, false)
  const invalid = createWorkbenchClient({ fetchImpl: async () => reply({ ...graph(), node_count: 1 }) })
  await assert.rejects(invalid.connect(credentials), code('invalid_reply'))
  await assert.rejects(invalid.research(payload()), code('disconnected'))
})
