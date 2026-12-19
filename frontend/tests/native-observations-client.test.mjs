import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash, webcrypto } from 'node:crypto'
import { createWorkbenchClient } from '../src/api/workbench.js'
import { bridgeReport, compareBridgeReport, propagationReport, comparePropagationReport } from '../src/api/nativeObservations.js'

test('controlled quote and disabled run compare only with the same initial plan', () => {
  const fixture = enabled => {
    const sha = 'a'.repeat(64)
    const policy = { source: 'reddit', distribution: 'source_only', seed_index: 3, enabled,
      delay_rounds: 0, transform: 'quote' }
    const run = { run_id: '00000000-0000-0000-0000-00000000000' + (enabled ? '1' : '2'),
      project_id: 'project', project_revision: 5, runtime_sha256: sha, artifact_sha256: sha, max_rounds: 2 }
    const selection = { launch: { schema_version: 1, model_label: 'fixture', request: run, receipt: { evidence_sha256: sha } },
      preparation: { options: { information_bridge: policy, seed: 5 }, source: { source_sha256: sha },
        actors: [{ source_entity_uuid: 'actor' }], receipt: { files: [
          { name: 'twitter_profiles.csv', sha256: sha }, { name: 'reddit_profiles.json', sha256: sha }] } } }
    const evidence = {
      schema_version: 1, information_bridge: policy, destination_platform: 'twitter', agent_id: 0,
      initial_availability: { twitter: { available: false, post_id: null, record_index: null },
        reddit: { available: true, post_id: 4, record_index: 5 } }, initial_plan_sha256: sha,
      provenance: enabled ? { source_ordinal: 3, source_platform: 'reddit', destination_platform: 'twitter',
        transformation: 'quote', twitter_post_id: 7, reddit_post_id: 4, twitter_trace_id: 9, reddit_trace_id: 6 } : null,
      delivery: { scheduled_round: enabled ? 0 : null, delivered: enabled, round: enabled ? 0 : null,
        record_index: enabled ? 8 : null }, eligible_from_round: enabled ? 1 : null,
      observed_exposure: enabled ? { refreshes: 2, appearances: 1,
        first: { agent_id: 0, trace_id: 14, round: 1, record_index: 10 } } : null,
      subsequent_actions: enabled ? { count: 0, by_type: {}, first: null } : null
    }
    return [selection, { bridge_evidence: evidence }]
  }
  for (const enabled of [true, false]) {
    const current = fixture(enabled)
    const imported = bridgeReport(...fixture(!enabled))
    assert.deepEqual(compareBridgeReport(JSON.stringify(imported), ...current), imported)
    const forged = structuredClone(imported)
    forged.projection.observed_exposure = true
    assert.throws(() => compareBridgeReport(JSON.stringify(forged), ...current))
    const profiles = structuredClone(imported)
    profiles.match.profiles[0] = 'c'.repeat(64)
    assert.throws(() => compareBridgeReport(JSON.stringify(profiles), ...current))
    imported.match.inputs = 'b'.repeat(64)
    assert.throws(() => compareBridgeReport(JSON.stringify(imported), ...current))
  }
})
import { createNativeObservationsChannel, nativeObservationEventLocator, nativeObservationSelection, nativeObservationsPayload, parseObservationRecord, validateNativeObservationsResult } from '../src/api/nativeObservations.js'
globalThis.crypto ||= webcrypto
const uid = n => `00000000-0000-0000-0000-${String(n).padStart(12, '0')}`, hash = 'a'.repeat(64), clone = v => JSON.parse(JSON.stringify(v))
// Independent producer. No frontend canonicalization or digest helper is used.
function ascii(v) {
  if (Array.isArray(v)) return '[' + v.map(ascii).join(',') + ']'
  if (v && typeof v === 'object') return '{' + Object.keys(v).sort().map(k => ascii(k) + ':' + ascii(v[k])).join(',') + '}'
  const raw = JSON.stringify(v); let out = ''
  for (let i = 0; i < raw.length; i++) out += raw.charCodeAt(i) >= 127 ? '\\u' + raw.charCodeAt(i).toString(16).padStart(4, '0') : raw[i]
  return out
}
const digest = v => createHash('sha256').update(ascii(v), 'ascii').digest('hex')
const bytesHash = raw => createHash('sha256').update(raw, 'utf8').digest('hex')
const pick = (v, keys) => Object.fromEntries(keys.split(' ').map(k => [k, v[k]]))
const lines = ['{"event_type":"seed","n":1.0,"large":9007199254740993,"minus":-0,"exp":1e+2}', '{"action_type":"POST","success":true,"text":"中😀 <script>private</script>"}', '{"event_type":"action","action_type":"POST","success":false}', '{"unknown":[1,{"ok":true}]}']
function fixture(restored = false) {
  const files = ['state.json', 'simulation_config.json', 'source_grounding.json', 'twitter_profiles.csv', 'reddit_profiles.json'].map(name => ({ name, sha256: hash, size: 123 }))
  const preparation = { schema_version: 1, display_graph_id: 'graph_1', scope: { schema_version: 1, workspace_id: uid(1), project_id: uid(2), graph_id: uid(3), run_id: null, branch_id: null, layer: 'source' }, project_revision: 1, operation_id: uid(9), source: { source_revision: uid(5), source_name: '中😀 <script>source</script>', source_sha256: hash }, options: { types: null, max_agents: 10, seed: 0, platforms: ['twitter', 'reddit'], max_rounds: 24, simulation_requirement: 'Study 中😀' }, actors: [{ source_entity_uuid: uid(7), name: '中😀', labels: ['Person'] }], projection_sha256: hash, plan_sha256: null, state: 'ready', progress: { stage: 'ready', completed: 100, total: 100 }, error_code: null, authorization: { model_calls_enabled: true, ceiling_microusd: '12345' }, receipt: { simulation_id: 'sim_' + uid(9).replaceAll('-', ''), artifact_sha256: digest({ schema_version: 1, files }), files }, graph_snapshot_atomic: false, model_calls_started: true, simulation_executed: false }
  if (restored) {
    files.pop()
    Object.assign(preparation.options, { platforms: ['twitter'], max_rounds: 1 })
    preparation.actors.push({ source_entity_uuid: uid(8), name: 'Second actor', labels: ['Person'] })
    preparation.receipt.artifact_sha256 = digest({ schema_version: 1, files })
  }
  preparation.plan_sha256 = digest(pick(preparation, 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256'))
  const manifest = { schema_version: 1, files: ['twitter', 'reddit'].flatMap(p => [{ name: p + '_simulation.db', sha256: bytesHash('db-' + p), size: 9 }, { name: p + '/actions.jsonl', sha256: bytesHash(lines.join('\n') + '\n'), size: Buffer.byteLength(lines.join('\n') + '\n') }]) }
  if (restored) {
    manifest.files.splice(2)
    manifest.files[0].name = 'native.sqlite3'
    manifest.files[1].name = 'actions.jsonl'
  }
  const launch = { schema_version: 1, display_graph_id: 'graph_1', scope: clone(preparation.scope), preparation: { operation_id: preparation.operation_id, plan_sha256: preparation.plan_sha256, simulation_id: preparation.receipt.simulation_id, artifact_sha256: preparation.receipt.artifact_sha256 }, request: { schema_version: 1, principal: 'local-research', project_id: uid(2), project_revision: 1, simulation_id: preparation.receipt.simulation_id, run_id: uid(10), artifact_sha256: preparation.receipt.artifact_sha256, runtime_sha256: hash, platforms: ['twitter', 'reddit'], seed: 0, max_rounds: 24 }, limits: { max_calls: 20, max_input_bytes: 2097152, max_output_tokens: 4096, max_run_seconds: 600 }, ceiling_microusd: '12345', model_label: 'scripted 中😀', launch_sha256: null, state: 'completed', error_code: null, authorization: { model_calls_enabled: false }, workflow: null, receipt: null, cancel_requested: false, cleanup: { known: true, pending: false, owner_thread_alive: false } }
  if (restored) {
    launch.schema_version = 2
    const source_run_id = uid(20), checkpoint_sha256 = 'c'.repeat(64)
    launch.checkpoint = { mode: 'continue', source_run_id, checkpoint_sha256 }
    Object.assign(launch.request, { schema_version: 2, source_run_id, checkpoint_sha256, platforms: ['twitter'], max_rounds: 1 })
  }
  launch.launch_sha256 = digest(pick(launch, 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label' + (restored ? ' checkpoint' : '')))
  launch.workflow = { workflow_id: 'mf-native-v1-' + uid(10).replaceAll('-', '') + '-' + digest(launch.request), temporal_run_id: uid(11), native_run_id: uid(10) }
  launch.receipt = { run_id: uid(10), attempt_id: uid(12), instance_id: uid(13), request_fingerprint: digest(launch.request), outcome: 'completed', evidence_sha256: digest(manifest) }
  return { selection: { launch, preparation }, manifest }
}
const payload = (offset = 0, limit = 20, platform = 'twitter') => ({ schema_version: 1, launch_id: uid(10), launch_sha256: fixture().selection.launch.launch_sha256, platform, offset, limit })
function page(p = payload(), f = fixture()) {
  const records = lines.slice(p.offset, p.offset + p.limit).map((raw_json, i) => ({ index: p.offset + i, raw_json, record_sha256: bytesHash(raw_json) }))
  return { schema_version: f.selection.launch.schema_version, launch: clone(f.selection.launch), manifest: clone(f.manifest), platform: p.platform, offset: p.offset, limit: p.limit, total_records: 4, next_offset: p.offset + records.length < 4 ? p.offset + records.length : null, counts: { event_records: 2, action_records: 2, successful_action_records: 1, failed_action_records: 1 }, records }
}
const ctx = (p = payload(), f = fixture()) => ({ graph: 'graph_1', payload: p, selection: f.selection })
const code = c => e => e.code === c
const response = data => new Response(JSON.stringify({ success: true, data }), { headers: { 'Content-Type': 'application/json' } })
const credentials = { origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'private-token' }
const graph = { graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 }

test('dynamic observations require the frozen policy, ordered receipt links and a bounded matched comparison', async () => {
  function arm(enabled) {
    const f = fixture(), { preparation, launch } = f.selection
    const policy = { enabled, direction: 'both', events: ['CREATE_POST', 'CREATE_COMMENT'], actors: [0],
      delay_rounds: 1, max_hops: 2, max_per_round: 1, transform: 'summary' }
    preparation.options.dynamic_bridge = policy
    preparation.plan_sha256 = digest(pick(preparation, 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256'))
    launch.preparation.plan_sha256 = preparation.plan_sha256
    launch.request.run_id = enabled ? uid(10) : uid(11)
    launch.workflow = null
    launch.receipt.run_id = launch.request.run_id
    launch.receipt.request_fingerprint = digest(launch.request)
    launch.launch_sha256 = digest(pick(launch, 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label'))
    const request = { ...payload(), launch_id: launch.request.run_id, launch_sha256: launch.launch_sha256 }
    const first = { id: 'a', root: 'a', parent: null, source: 'twitter', source_trace_id: 8, source_object_id: 1,
      kind: 'CREATE_POST', actor_id: 0, source_round: 1, destination: 'reddit', due_round: 2, hop: 1,
      transform: 'summary', status: 'delivered', post_id: 5, trace_id: 10, delivery_round: 2,
      original: 'First. Second.', content: 'First.', appearances: 1, first_actor: 0, subsequent_actions: 1 }
    const reply = { ...first, id: 'b', parent: 'a', hop: 2, source: 'reddit', destination: 'twitter',
      source_trace_id: 11, kind: 'CREATE_COMMENT', source_round: 2, due_round: 3, delivery_round: 3,
      appearances: 0, first_actor: null, subsequent_actions: 0 }
    const records = enabled ? [first, reply] : []
    const value = { ...page(request, f), propagation: { schema_version: 1, initial_plan_sha256: 'e'.repeat(64), dynamic_bridge: clone(policy),
      records, total: records.length, omitted: 0 } }
    return { value, context: ctx(request, f) }
  }
  const { value, context } = arm(true), off = arm(false)
  const current = await validateNativeObservationsResult(value, context)
  const disabled = await validateNativeObservationsResult(off.value, off.context)
  const prefix = clone(value)
  const root = prefix.propagation.records[0]
  const excluded = Array.from({ length: 15 }, (_, i) => ({
    ...root, id: 'skip' + i, root: 'skip' + i, source_trace_id: 20 + i, source_object_id: 20 + i,
    status: 'quota', post_id: null, trace_id: null, delivery_round: null, appearances: null, first_actor: null,
    subsequent_actions: 0,
  }))
  Object.assign(prefix.propagation, { records: [root, ...excluded], total: 17, omitted: 1 })
  assert.deepEqual(await validateNativeObservationsResult(prefix, context), prefix)
  prefix.propagation.records.push({ ...excluded[0] })
  await assert.rejects(validateNativeObservationsResult(prefix, context), code('invalid_reply'))
  await assert.rejects(validateNativeObservationsResult({ ...page(), propagation: value.propagation }, ctx()), code('invalid_reply'))
  for (const mutate of [
    v => delete v.propagation,
    v => { v.propagation.dynamic_bridge.max_hops++ },
    v => { v.propagation.omitted++ },
    v => { v.propagation.records.reverse() },
    v => { v.propagation.records[0].actor_id = 1 },
    v => { v.propagation.records[0].delivery_round = 1 },
    v => { v.propagation.records[0].content = '😀'.repeat(257) },
    v => { v.propagation.records[1].first_actor = 0 },
    v => { v.propagation.records[1].parent = 'absent' },
    v => { v.propagation.records[1].source_trace_id = 10 },
    v => { v.propagation.records[1].status = 'queued' },
    v => { v.propagation.records[1].post_id = 1 },
  ]) {
    const invalid = clone(value)
    mutate(invalid)
    await assert.rejects(validateNativeObservationsResult(invalid, context), code('invalid_reply'))
  }
  const changed = clone(value)
  changed.propagation.records[0].appearances++
  await assert.rejects(validateNativeObservationsResult(changed, { ...context, knownPage: current }), code('invalid_reply'))
  const report = await propagationReport(context.selection, current)
  const raw = JSON.stringify(report)
  assert.equal(raw.includes(context.selection.preparation.options.simulation_requirement), false)
  assert.deepEqual(await comparePropagationReport(raw, off.context.selection, disabled), report)
  await assert.rejects(comparePropagationReport(raw, context.selection, current))
  await assert.rejects(comparePropagationReport(raw.replace('First.', 'Other.'), off.context.selection, disabled))
  const other = clone(off.context.selection)
  other.preparation.receipt.files.at(-1).sha256 = 'f'.repeat(64)
  await assert.rejects(comparePropagationReport(raw, other, disabled))
})

test('request contains only exact receipt identity and finite page coordinates', () => {
  assert.deepEqual(JSON.parse(nativeObservationsPayload(payload())), payload())
  for (const mutate of [v => v.path = 'private', v => v.principal = 'other', v => v.schema_version = true, v => v.offset = true, v => v.offset = -1, v => v.offset = 10001, v => v.offset = 0.5, v => v.limit = 0, v => v.limit = 21, v => v.limit = false, v => v.platform = 'both', v => v.launch_id = '../x', v => v.launch_sha256 = 'A'.repeat(64)]) { const p = payload(); mutate(p); assert.throws(() => nativeObservationsPayload(p), code('invalid_request')) }
})
test('protected v2 page follows the completed continuation receipt and rejects capture lineage', async () => {
  const f = fixture(true), launch = f.selection.launch
  const request = { ...payload(), schema_version: 2, launch_sha256: launch.launch_sha256 }
  const calls = []
  const client = createWorkbenchClient({ fetchImpl: async (url, options) => {
    if (url.includes('/data/')) return response(graph)
    calls.push({ url, options })
    return response(page(request, f))
  } })
  await client.connect(credentials)
  try {
    const read = await client.nativeObservationsPage(request, f.selection)
    assert.equal(read.schema_version, 2)
    assert.deepEqual(read.launch.receipt, launch.receipt)
    assert.deepEqual(read.records, page(request, f).records)
    assert.notEqual(launch.receipt.evidence_sha256, launch.checkpoint.checkpoint_sha256)
    assert.equal(calls[0].url, credentials.origin + '/api/native-observations/page/graph_1')
    assert.deepEqual(JSON.parse(calls[0].options.body), request)
    await assert.rejects(client.nativeObservationsPage({ ...request, schema_version: 1 }, f.selection), code('invalid_request'))
    const capture = clone(f.selection)
    const original = capture.launch, checkpoint = original.checkpoint
    original.request.run_id = checkpoint.source_run_id
    original.request.schema_version = 1
    delete original.request.source_run_id; delete original.request.checkpoint_sha256
    original.checkpoint = { mode: 'capture' }
    original.launch_sha256 = digest(pick(original, 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label checkpoint'))
    original.workflow = null
    Object.assign(original.receipt, { run_id: original.request.run_id, request_fingerprint: digest(original.request), evidence_sha256: checkpoint.checkpoint_sha256 })
    await assert.rejects(client.nativeObservationsPage({ ...request, launch_id: original.request.run_id, launch_sha256: original.launch_sha256 }, capture), code('invalid_reply'))
    const crossed = page(request, f)
    crossed.launch.receipt.evidence_sha256 = checkpoint.checkpoint_sha256
    await assert.rejects(validateNativeObservationsResult(crossed, ctx(request, f)), code('invalid_reply'))
    await assert.rejects(client.nativeObservationsPage(request, { ...f.selection, launch: crossed.launch }), code('invalid_reply'))
    assert.equal(calls.length, 1)
  } finally { client.disconnect() }
})
function redditTraceFixture() {
  const { launch, preparation } = fixture(true).selection
  const opening = 'Opening', reply = 'Continuation'
  preparation.schema_version = 2
  preparation.sources = [clone(preparation.source)]
  Object.assign(preparation.options, { platforms: ['reddit'], max_agents: 2, max_rounds: 1, seed: 7,
    reddit_checkpoint: { seed_post: { poster_agent_id: 0, content: opening }, comment: reply } })
  preparation.actors[1].name = 'Private participant profile'
  preparation.receipt.files.at(-1).name = 'reddit_profiles.json'
  preparation.receipt.artifact_sha256 = digest({ schema_version: 1, files: preparation.receipt.files })
  preparation.plan_sha256 = digest(pick(preparation, 'schema_version display_graph_id scope project_revision operation_id source sources options actors projection_sha256'))
  launch.schema_version = 4
  Object.assign(launch.preparation, { plan_sha256: preparation.plan_sha256, artifact_sha256: preparation.receipt.artifact_sha256 })
  Object.assign(launch.request, { schema_version: 4, platforms: ['reddit'], seed: 7, artifact_sha256: preparation.receipt.artifact_sha256 })
  launch.launch_sha256 = digest(pick(launch, 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label checkpoint'))
  const requestFingerprint = digest(launch.request)
  launch.workflow = { workflow_id: 'mf-native-v1-' + launch.request.run_id.replaceAll('-', '') + '-' + requestFingerprint,
    temporal_run_id: uid(11), native_run_id: launch.request.run_id }
  const file = { name: 'native.sqlite3', sha256: 'd'.repeat(64), size: 8192 }
  Object.assign(launch.receipt, { request_fingerprint: requestFingerprint, evidence_sha256: file.sha256 })
  const records = [
    { index: 0, trace_id: 1, actor_id: 0, action: 'sign_up', simulated_at: '2026-01-01 00:00:00', data: {} },
    { index: 1, trace_id: 2, actor_id: 1, action: 'sign_up', simulated_at: '2026-01-01 00:00:00', data: {} },
    { index: 2, trace_id: 3, actor_id: 0, action: 'create_post', simulated_at: '2026-01-01 00:01:00',
      data: { post_id: 1, content: opening } },
    { index: 3, trace_id: 4, actor_id: 1, action: 'create_comment', simulated_at: '2026-01-01 00:02:00',
      data: { comment_id: 1, content: reply } },
  ]
  const evidence = { kind: 'reddit_sqlite_trace_v1', file }
  return { selection: { launch, preparation }, page(offset, limit) {
    const end = Math.min(records.length, offset + limit)
    return { schema_version: 4, launch: clone(launch), evidence: clone(evidence), platform: 'reddit',
      offset, limit, total_records: records.length, next_offset: end < records.length ? end : null,
      records: clone(records.slice(offset, end)) }
  } }
}

test('protected Reddit V4 binds paged trace to the owned continuation and rejects altered wire', async () => {
  const fixture = redditTraceFixture(), { launch } = fixture.selection
  const request = { schema_version: 4, launch_id: launch.request.run_id, launch_sha256: launch.launch_sha256,
    platform: 'reddit', offset: 0, limit: 3 }
  const context = { graph: 'graph_1', payload: request, selection: fixture.selection }
  const first = await validateNativeObservationsResult(fixture.page(0, 3), context)
  const secondRequest = { ...request, offset: 3 }
  const secondContext = { ...context, payload: secondRequest, knownPage: first }
  const second = await validateNativeObservationsResult(fixture.page(3, 3), secondContext)
  assert.deepEqual(second.records.map(row => [row.trace_id, row.actor_id, row.action]), [[4, 1, 'create_comment']])
  const empty = await validateNativeObservationsResult(fixture.page(4, 3), { ...secondContext, payload: { ...request, offset: 4 } })
  assert.deepEqual(empty.records, [])
  assert.equal(empty.next_offset, null)
  for (const patch of [{ platform: 'twitter' }, { offset: 11 }, { limit: 21 }, { schema_version: 3 }, { schema_version: 6 }]) {
    assert.throws(() => nativeObservationsPayload({ ...request, ...patch }), code('invalid_request'))
  }
  for (const change of [{ workflow: null }, { cancel_requested: true }]) {
    const selection = { ...fixture.selection, launch: { ...launch, ...change } }
    await assert.rejects(nativeObservationSelection(selection, context.graph), code('invalid_reply'))
  }
  for (const mutate of [
    page => page.evidence.file.sha256 = launch.checkpoint.checkpoint_sha256,
    page => page.evidence.file.name = 'checkpoint.sqlite3',
    page => page.evidence.file.size = 511,
    page => page.evidence.file.size = 4 * 1024 * 1024 + 1,
    page => page.evidence.file.size++,
    page => page.records[0].trace_id--,
    page => page.records[0].actor_id = 0,
    page => page.records[0].action = 'create_post',
    page => page.records[0].simulated_at = '2026-02-30 00:02:00',
    page => page.records[0].data.content = 'Other continuation',
    page => page.records[0].data.bio = 'Private',
    page => page.total_records++,
    page => page.launch.preparation.artifact_sha256 = hash,
    page => page.launch.receipt.instance_id = uid(31),
    page => page.launch.request.principal = 'different-owner',
    page => page.launch.scope.graph_id = uid(32),
    page => page.launch.workflow.temporal_run_id = uid(33),
  ]) {
    const forged = fixture.page(3, 3); mutate(forged)
    await assert.rejects(validateNativeObservationsResult(forged, secondContext), code('invalid_reply'))
  }
  const changedOverlap = fixture.page(0, 3)
  changedOverlap.records[0].simulated_at = '2026-01-01 00:00:01'
  await assert.rejects(validateNativeObservationsResult(changedOverlap, { ...context, knownPage: first }), code('invalid_reply'))
  const signupLeak = fixture.page(0, 3)
  signupLeak.records[0].data = { bio: 'Private', username: 'private-name' }
  await assert.rejects(validateNativeObservationsResult(signupLeak, context), code('invalid_reply'))

  let calls = 0
  const client = createWorkbenchClient({ fetchImpl: async (url, options) => {
    if (url.includes('/data/')) return response(graph)
    calls++
    assert.equal(url, credentials.origin + '/api/native-observations/page/graph_1')
    assert.equal(options.headers.Authorization, 'Bearer ' + credentials.token)
    assert.deepEqual(JSON.parse(options.body), request)
    if (calls === 1) return response(fixture.page(0, 3))
    const raw = JSON.stringify({ success: true, data: fixture.page(0, 3) }).replace('"trace_id":1', '"trace_id":1e0')
    return new Response(raw, { headers: { 'Content-Type': 'application/json' } })
  } })
  await client.connect(credentials)
  try {
    assert.deepEqual(await client.nativeObservationsPage(request, fixture.selection), first)
    await assert.rejects(client.nativeObservationsPage(request, fixture.selection), code('invalid_reply'))
    await assert.rejects(client.nativeObservationsEventStatus({ schema_version: 3, launch_id: request.launch_id,
      launch_sha256: request.launch_sha256, platform: 'twitter', record_index: 2, record_sha256: hash },
    fixture.selection, first), code('invalid_request'))
    assert.equal(calls, 2)
  } finally { client.disconnect() }
})

test('protected paired V5 reads the selected platform under one exact settled continuation', async () => {
  const f = fixture(), { launch, preparation } = f.selection
  Object.assign(preparation.options, { max_agents: 2, max_rounds: 2, seed: 7 })
  preparation.actors.push({ source_entity_uuid: uid(8), name: 'Second actor', labels: ['Person'] })
  preparation.plan_sha256 = digest(pick(preparation, 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256'))
  launch.preparation.plan_sha256 = preparation.plan_sha256
  launch.schema_version = 5
  launch.checkpoint = { mode: 'continue', source_run_id: uid(20), checkpoint_sha256: 'c'.repeat(64) }
  const refreshIdentity = value => {
    value.launch_sha256 = digest(pick(value, 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label checkpoint'))
    const requestFingerprint = digest(value.request)
    value.workflow.workflow_id = 'mf-native-v1-' + value.request.run_id.replaceAll('-', '') + '-' + requestFingerprint
    value.receipt.request_fingerprint = requestFingerprint
  }
  Object.assign(launch.request, { schema_version: 5, max_rounds: 2, seed: 7,
    source_run_id: launch.checkpoint.source_run_id, checkpoint_sha256: launch.checkpoint.checkpoint_sha256 })
  refreshIdentity(launch)
  const redditRaw = JSON.stringify({ action_type: 'LIKE_COMMENT', success: true, action_args: { comment_id: 7 } })
  const redditLog = f.manifest.files.find(file => file.name === 'reddit/actions.jsonl')
  redditLog.size = Buffer.byteLength(redditRaw + '\n')
  redditLog.sha256 = bytesHash(redditRaw + '\n')
  launch.receipt.evidence_sha256 = digest(f.manifest)
  const twitter = { schema_version: 5, launch_id: launch.request.run_id, launch_sha256: launch.launch_sha256,
    platform: 'twitter', offset: 0, limit: 20 }
  const reddit = { ...twitter, platform: 'reddit' }
  const twitterPage = page(twitter, f)
  const redditPage = { ...page(reddit, f), total_records: 1, next_offset: null,
    counts: { event_records: 0, action_records: 1, successful_action_records: 1, failed_action_records: 0 },
    records: [{ index: 0, raw_json: redditRaw, record_sha256: bytesHash(redditRaw) }] }
  const context = { graph: 'graph_1', payload: twitter, selection: f.selection }
  const live = clone(f)
  live.selection.preparation.options.dynamic_bridge = { enabled: true, direction: 'reddit_to_twitter',
    events: ['CREATE_POST'], actors: null, delay_rounds: 1, max_per_round: 1, max_hops: 1, transform: 'verbatim' }
  live.selection.preparation.plan_sha256 = digest(pick(live.selection.preparation,
    'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256'))
  live.selection.launch.preparation.plan_sha256 = live.selection.preparation.plan_sha256
  refreshIdentity(live.selection.launch)
  const request = { ...twitter, launch_sha256: live.selection.launch.launch_sha256 }
  const continuation = { ...page(request, live), propagation: { schema_version: 1, initial_plan_sha256: 'e'.repeat(64),
    dynamic_bridge: live.selection.preparation.options.dynamic_bridge, total: 0, omitted: 0, records: [] } }
  assert.deepEqual(await validateNativeObservationsResult(continuation, ctx(request, live)), continuation)
  const alteredPage = [
    value => value.schema_version = 1, value => value.platform = 'reddit',
    value => value.launch.workflow.temporal_run_id = uid(19), value => value.launch.receipt.instance_id = uid(25),
    value => value.launch.preparation.artifact_sha256 = 'd'.repeat(64),
    value => value.manifest.files.reverse(), value => value.records[0].record_sha256 = hash,
  ]
  for (const mutate of alteredPage) {
    const altered = clone(twitterPage); mutate(altered)
    await assert.rejects(validateNativeObservationsResult(altered, context), code('invalid_reply'))
  }
  const staleWorkflow = clone(twitterPage)
  staleWorkflow.launch.workflow.temporal_run_id = uid(19)
  await assert.rejects(validateNativeObservationsResult(twitterPage, { ...context, knownPage: staleWorkflow }), code('invalid_reply'))
  await assert.rejects(validateNativeObservationsResult(twitterPage, { ...context, knownPage: redditPage }), code('invalid_reply'))
  const firstRequest = { ...twitter, limit: 2 }
  const firstPage = await validateNativeObservationsResult(page(firstRequest, f), { ...context, payload: firstRequest })
  const laterRequest = { ...firstRequest, offset: firstPage.next_offset }
  const laterPage = page(laterRequest, f)
  assert.deepEqual(await validateNativeObservationsResult(laterPage,
    { ...context, payload: laterRequest, knownPage: firstPage }), laterPage)
  const overlapRequest = { ...firstRequest, offset: 1 }
  const overlapPage = page(overlapRequest, f)
  const overlapContext = { ...context, payload: overlapRequest, knownPage: firstPage }
  assert.deepEqual(await validateNativeObservationsResult(overlapPage, overlapContext), overlapPage)
  const competingPage = clone(overlapPage)
  const record = competingPage.records[0]
  const previous = record.raw_json
  record.raw_json = previous.replace('"action_type":"POST"', '"action_type":"LIKE"')
  assert.equal(Buffer.byteLength(record.raw_json), Buffer.byteLength(previous))
  record.record_sha256 = bytesHash(record.raw_json)
  assert.notEqual(record.record_sha256, overlapPage.records[0].record_sha256)
  await assert.rejects(validateNativeObservationsResult(competingPage, overlapContext), code('invalid_reply'))
  const capture = clone(launch)
  capture.checkpoint = { mode: 'capture' }
  capture.request.schema_version = 1
  delete capture.request.source_run_id
  delete capture.request.checkpoint_sha256
  capture.receipt.evidence_sha256 = launch.checkpoint.checkpoint_sha256
  refreshIdentity(capture)
  for (const value of [
    capture, { ...launch, cancel_requested: true }, { ...launch, workflow: null },
    { ...launch, receipt: { ...launch.receipt, evidence_sha256: launch.checkpoint.checkpoint_sha256 } },
  ]) await assert.rejects(nativeObservationSelection({ launch: value, preparation }, context.graph), code('invalid_reply'))
  for (const version of [3, 4]) assert.equal(nativeObservationEventLocator(twitterPage, twitterPage.records[1], version), null)

  const requests = []
  let invalidNumber = false
  const client = createWorkbenchClient({ fetchImpl: async (url, options) => {
    if (url.includes('/data/')) return response(graph)
    assert.equal(url, credentials.origin + '/api/native-observations/page/graph_1')
    assert.equal(options.headers.Authorization, 'Bearer ' + credentials.token)
    const request = JSON.parse(options.body)
    requests.push(request)
    if (invalidNumber) {
      const raw = JSON.stringify({ success: true, data: twitterPage }).replace('"limit":20', '"limit":2e1')
      return new Response(raw, { headers: { 'Content-Type': 'application/json' } })
    }
    return response(request.platform === 'twitter' ? twitterPage : redditPage)
  } })
  await client.connect(credentials)
  try {
    assert.deepEqual(await client.nativeObservationsPage(twitter, f.selection), twitterPage)
    assert.deepEqual(await client.nativeObservationsPage(reddit, f.selection), redditPage)
    assert.deepEqual(requests, [twitter, reddit])
    await assert.rejects(client.nativeObservationsPage({ ...twitter, schema_version: 1 }, f.selection), code('invalid_request'))
    await assert.rejects(client.nativeObservationsPage({ ...twitter, launch_id: uid(25) }, f.selection), code('invalid_request'))
    await assert.rejects(client.nativeObservationsEventStatus({ schema_version: 4, launch_id: twitter.launch_id,
      launch_sha256: twitter.launch_sha256, platform: 'twitter', record_index: 1, record_sha256: twitterPage.records[1].record_sha256 },
    f.selection, twitterPage), code('invalid_request'))
    assert.equal(requests.length, 2)
    invalidNumber = true
    await assert.rejects(client.nativeObservationsPage(twitter, f.selection), code('invalid_reply'))
  } finally { client.disconnect() }
})

test('independent raw UTF8 hashes preserve float, exponent, large integer and Unicode lexemes', async () => {
  const result = await validateNativeObservationsResult(page(), ctx())
  assert.equal(result.records[0].raw_json, lines[0]); assert.equal(result.records[0].record_sha256, bytesHash(lines[0]))
  assert.notEqual(bytesHash(lines[0]), bytesHash(JSON.stringify(JSON.parse(lines[0]))))
  assert.equal(result.launch.authorization.model_calls_enabled, false)
  assert.deepEqual(result.counts, { event_records: 2, action_records: 2, successful_action_records: 1, failed_action_records: 1 })
  const selected = await nativeObservationSelection(fixture().selection, 'graph_1'); assert.equal(selected.launch.receipt.evidence_sha256, digest(fixture().manifest))
})
test('completed receipt, current source and manifest correspondence refuse rehashed forgeries', async () => {
  const cases = [
    { name: 'launch no longer completed', mutate: v => v.launch.state = 'running' },
    { name: 'completed receipt missing', mutate: v => v.launch.receipt = null },
    { name: 'receipt attempt differs from selected receipt', mutate: v => v.launch.receipt.attempt_id = uid(88) },
    { name: 'receipt instance differs from selected receipt', mutate: v => v.launch.receipt.instance_id = uid(88) },
    { name: 'receipt evidence digest explicitly corrupted', mutate: v => v.launch.receipt.evidence_sha256 = hash },
    { name: 'launch project scope differs', mutate: v => v.launch.scope.project_id = uid(88) },
    { name: 'native request project revision differs', mutate: v => v.launch.request.project_revision++ },
    { name: 'READY artifact binding differs', mutate: v => v.launch.preparation.artifact_sha256 = hash },
    { name: 'native selected platform order differs', mutate: v => v.launch.request.platforms.reverse() },
    { name: 'rehashed manifest file order reversed', rehashManifest: true, mutate: v => v.manifest.files.reverse() },
    { name: 'rehashed manifest file name escapes trusted names', rehashManifest: true, mutate: v => v.manifest.files[0].name = '../db' },
    { name: 'rehashed manifest native file exceeds 64MiB', rehashManifest: true, mutate: v => v.manifest.files[0].size = 67108865 },
    { name: 'rehashed manifest action log exceeds 8MiB', rehashManifest: true, mutate: v => v.manifest.files[1].size = 8388609 },
    { name: 'rehashed manifest file digest is uppercase', rehashManifest: true, mutate: v => v.manifest.files[0].sha256 = 'A'.repeat(64) },
    { name: 'rehashed manifest file has extra field', rehashManifest: true, mutate: v => v.manifest.files[0].extra = true },
    { name: 'rehashed manifest selected output file missing', rehashManifest: true, mutate: v => v.manifest.files.pop() },
    { name: 'observation page has extra field', mutate: v => v.extra = true }
  ]
  for (const { name, mutate, rehashManifest = false } of cases) {
    const f = fixture(), p = payload(), v = page(p, f), baseline = clone(v)
    mutate(v)
    assert.notDeepEqual(v, baseline, `${name}: mutation must alter the valid baseline`)
    if (rehashManifest) {
      // Bind both selected and returned receipts to the deliberately malformed
      // manifest so this case exercises its structure, not an incidental digest
      // mismatch. Non-manifest corruptions, especially receipt digest, stay exact.
      const evidence = digest(v.manifest)
      v.launch.receipt.evidence_sha256 = evidence
      f.selection.launch.receipt.evidence_sha256 = evidence
    }
    await assert.rejects(validateNativeObservationsResult(v, ctx(p, f)), code('invalid_reply'), name)
  }
  const f = fixture(); f.selection.preparation.source.source_revision = uid(88)
  await assert.rejects(validateNativeObservationsResult(page(), ctx(payload(), f)), code('invalid_reply'), 'selected retained source revision differs')
  for (const state of ['planned', 'queued', 'running', 'failed', 'cancelled', 'uncertain']) { const f = fixture(); f.selection.launch.state = state; await assert.rejects(nativeObservationSelection(f.selection, 'graph_1'), code('invalid_reply'), `selected launch state ${state} is not completed`) }
})
test('pagination and whole-log count correspondence admit offsets at total, refuse malformed pages', async () => {
  for (const p of [payload(0, 2), payload(2, 2), payload(4, 2), payload(0, 20, 'reddit')]) assert.equal((await validateNativeObservationsResult(page(p), ctx(p))).platform, p.platform)
  for (const mutate of [v => v.platform = 'reddit', v => v.offset++, v => v.limit = 19, v => v.total_records = true, v => v.total_records = 10001, v => v.next_offset = 4, v => v.records.pop(), v => v.records[0].index++, v => v.records[0].extra = true, v => v.records[0].record_sha256 = hash, v => v.counts.action_records = 1, v => v.counts.successful_action_records = 3, v => v.counts.event_records = 3, v => v.counts.extra = 0]) { const v = page(); mutate(v); await assert.rejects(validateNativeObservationsResult(v, ctx()), code('invalid_reply')) }
  await assert.rejects(validateNativeObservationsResult(page(payload(5)), ctx(payload(5))), code('invalid_reply'))
  const first = page(payload(0, 2)), second = page(payload(2, 2)); second.counts.event_records++
  await assert.rejects(validateNativeObservationsResult(second, { ...ctx(payload(2, 2)), knownPage: first }), code('invalid_reply'))
})
test('record parser denies malformed syntax, duplicate decoded keys, depth and UTF8 limits even when rehashed', async () => {
  const nested = depth => '{"x":'.repeat(depth) + '0' + '}'.repeat(depth)
  assert.equal(parseObservationRecord(nested(8)).x.x.x.x.x.x.x.x, 0)
  for (const raw of ['[]', 'null', '{}\n', '{}\r', '{\r"event_type":"seed"}', '{"n":NaN}', '{"n":1e999}', '{"n":' + '1' + '0'.repeat(309) + '}', '{"n":' + '9'.repeat(4000) + '}', '{"x":1,"\\u0078":2}', '{"x":{"a":1,"a":2}}', '{"x":"\\ud800"}', nested(9), '{"x":"' + '😀'.repeat(2048) + '"}', '{broken']) {
    assert.throws(() => parseObservationRecord(raw), code('invalid_reply'))
    const v = page(); v.records[0].raw_json = raw; v.records[0].record_sha256 = bytesHash(raw)
    await assert.rejects(validateNativeObservationsResult(v, ctx()), code('invalid_reply'))
  }
  assert.deepEqual(parseObservationRecord('{"n":9007199254740993}'), { n: null }) // unsafe convenience value is never rendered as evidence
  assert.deepEqual(parseObservationRecord('{"n":' + '1' + '0'.repeat(308) + '}'), { n: null })
  assert.deepEqual(parseObservationRecord('{"text":"escaped\\r\\n"}'), { text: 'escaped\r\n' })
})
test('all integer tokens use finite-double admission while original finite and escaped line evidence remains exact', async () => {
  for (const raw of ['{"event_type":"seed","n":' + '1' + '0'.repeat(308) + '}', '{"event_type":"seed","text":"escaped\\r\\n"}']) {
    const f = fixture(), p = payload(), v = page(p, f), physical = [raw, ...lines.slice(1)].join('\n')
    v.records[0] = { index: 0, raw_json: raw, record_sha256: bytesHash(raw) }
    const log = v.manifest.files.find(file => file.name === 'twitter/actions.jsonl'); log.size = Buffer.byteLength(physical); log.sha256 = bytesHash(physical)
    f.selection.launch.receipt.evidence_sha256 = digest(v.manifest); v.launch = clone(f.selection.launch)
    const result = await validateNativeObservationsResult(v, ctx(p, f))
    assert.equal(result.records[0].raw_json, raw); assert.equal(result.records[0].record_sha256, bytesHash(raw))
  }
  for (const raw of ['{"event_type":"seed","n":' + '1' + '0'.repeat(309) + '}', '{\r"event_type":"seed"}', '{"event_type":"seed"}\r', '{"event_type":"seed"}\n']) {
    const f = fixture(), p = payload(), v = page(p, f), physical = [raw, ...lines.slice(1)].join('\n')
    v.records[0] = { index: 0, raw_json: raw, record_sha256: bytesHash(raw) }
    const log = v.manifest.files.find(file => file.name === 'twitter/actions.jsonl'); log.size = Buffer.byteLength(physical); log.sha256 = bytesHash(physical)
    f.selection.launch.receipt.evidence_sha256 = digest(v.manifest); v.launch = clone(f.selection.launch)
    await assert.rejects(validateNativeObservationsResult(v, ctx(p, f)), code('invalid_reply'))
  }
})
test('selected physical log length accounts for all object bytes and separators even on partial or empty pages', async () => {
  for (const p of [payload(0, 20), payload(0, 2), payload(4, 2)]) {
    const f = fixture(), v = page(p, f)
    const minimum = 3 * v.total_records - 1 + v.records.reduce((n, r) => n + Buffer.byteLength(r.raw_json) - 2, 0)
    const log = v.manifest.files.find(file => file.name === 'twitter/actions.jsonl')
    const minimalLines = Array.from({ length: v.total_records }, (_, i) => v.records.find(r => r.index === i)?.raw_json || '{}')
    const physical = minimalLines.join('\n')
    v.counts = minimalLines.reduce((counts, raw) => { const record = JSON.parse(raw); if (typeof record.event_type === 'string') counts.event_records++; if (typeof record.action_type === 'string') { counts.action_records++; if (record.success === true) counts.successful_action_records++; if (record.success === false) counts.failed_action_records++ } return counts }, { event_records: 0, action_records: 0, successful_action_records: 0, failed_action_records: 0 })
    assert.equal(Buffer.byteLength(physical), minimum)
    log.size = minimum; log.sha256 = bytesHash(physical)
    f.selection.launch.receipt.evidence_sha256 = digest(v.manifest); v.launch = clone(f.selection.launch)
    assert.equal((await validateNativeObservationsResult(v, ctx(p, f))).manifest.files[1].size, minimum)
    log.size = minimum - 1; log.sha256 = bytesHash(physical.slice(0, -1)); f.selection.launch.receipt.evidence_sha256 = digest(v.manifest); v.launch = clone(f.selection.launch)
    await assert.rejects(validateNativeObservationsResult(v, ctx(p, f)), code('invalid_reply'))
  }
})
test('all caller-owned values detach before asynchronous cryptographic validation', async () => {
  const v = page(), context = ctx(), expected = clone(v)
  const pending = validateNativeObservationsResult(v, context)
  v.records[0].raw_json = '{}'; context.selection.launch.receipt.attempt_id = uid(88); context.payload.platform = 'reddit'
  assert.deepEqual(await pending, expected)
})
test('empty platform log produces zero counts and no synthetic record or cursor', async () => {
  const f = fixture(), p = payload()
  const log = f.manifest.files.find(v => v.name === 'twitter/actions.jsonl'); log.size = 0; log.sha256 = bytesHash('')
  f.selection.launch.receipt.evidence_sha256 = digest(f.manifest)
  const v = page(p, f); v.total_records = 0; v.next_offset = null; v.records = []; v.counts = { event_records: 0, action_records: 0, successful_action_records: 0, failed_action_records: 0 }
  assert.deepEqual((await validateNativeObservationsResult(v, ctx(p, f))).records, [])
  v.counts.event_records = 1; await assert.rejects(validateNativeObservationsResult(v, ctx(p, f)), code('invalid_reply'))
})
test('observation deadline aborts its owned fetch and does not silently retry', async () => {
  let calls = 0, signal
  const channel = createNativeObservationsChannel({ deadlineMs: 1000, connection: () => credentials, denied: () => {}, fetchImpl: (_url, options) => { calls++; signal = options.signal; return new Promise(() => {}) } })
  await assert.rejects(channel.page(payload(), fixture().selection), code('deadline'))
  assert.equal(calls, 1); assert.equal(signal.aborted, true)
})
test('workbench uses protected explicit POST and observations clear leaves pending source channel alive', async () => {
  let finishSource, sourceSignal, observationsSignal, calls = []
  const client = createWorkbenchClient({ fetchImpl: (url, options) => {
    calls.push({ url, options })
    if (url.includes('/data/')) return Promise.resolve(response(graph))
    if (url.includes('/source/')) { sourceSignal = options.signal; return new Promise(resolve => { finishSource = resolve }) }
    observationsSignal = options.signal; return Promise.resolve(response(page(JSON.parse(options.body))))
  } })
  await client.connect(credentials)
  const source = client.sourceList(); const result = await client.nativeObservationsPage(payload(), fixture().selection)
  client.clearNativeObservations(); assert.equal(sourceSignal.aborted, false); assert.equal(result.total_records, 4)
  assert.equal(calls.length, 3); const request = calls[2]
  assert.equal(request.url, 'http://127.0.0.1:5001/api/native-observations/page/graph_1'); assert.equal(request.options.method, 'POST'); assert.equal(request.options.headers.Authorization, 'Bearer private-token'); assert.equal(request.options.redirect, 'error'); assert.equal(request.options.credentials, 'omit'); assert.equal(request.options.cache, 'no-store'); assert.equal(request.options.referrerPolicy, 'no-referrer'); assert.equal(observationsSignal.aborted, true)
  finishSource(response({ schema_version: 1, binary_retained: false, graph_ingestion_executed: false, sources: [], has_more: false, window_limit: 20 })); await source; client.disconnect()
})
test('clear and disconnect reject late observation replies without aborting other workflows', async () => {
  for (const action of ['clearNativeObservations', 'clearNativeLaunch', 'disconnect']) {
    let finish, signal, invoked
    const started = new Promise(resolve => { invoked = resolve })
    const client = createWorkbenchClient({ fetchImpl: (url, options) => {
      if (url.includes('/data/')) return Promise.resolve(response(graph))
      signal = options.signal; invoked(); return new Promise(resolve => { finish = resolve })
    } })
    await client.connect(credentials); const pending = client.nativeObservationsPage(payload(), fixture().selection)
    const rejection = assert.rejects(pending, code('cancelled')); await started
    client[action](); assert.equal(signal.aborted, true); finish(response(page())); await rejection; client.disconnect()
  }
})
test('strict envelope codes, wire bounds and authentication failures fail closed without retry', async () => {
  const cases = [
    [() => new Response(JSON.stringify({ success: false, error: { code: 'busy' } }), { status: 503, headers: { 'Content-Type': 'application/json' } }), 'busy'],
    [() => new Response(JSON.stringify({ success: false, error: { code: 'busy', private: 'path' } }), { status: 503, headers: { 'Content-Type': 'application/json' } }), 'invalid_reply'],
    [() => new Response(JSON.stringify({ success: false, error: { code: 'busy' } }), { status: 400, headers: { 'Content-Type': 'application/json' } }), 'invalid_reply'],
    [() => new Response('{"success":true,"success":true,"data":{}}', { headers: { 'Content-Type': 'application/json' } }), 'invalid_reply'],
    [() => new Response('unavailable', { status: 503 }), 'observations_unavailable'],
    [() => new Response('{}', { headers: { 'Content-Type': 'application/json', 'Content-Length': '262273' } }), 'result_too_large'],
    [() => new Response(' '.repeat(262273), { headers: { 'Content-Type': 'application/json' } }), 'result_too_large'],
    [() => new Response(new Uint8Array([0xff]), { headers: { 'Content-Type': 'application/json' } }), 'invalid_reply'],
    [() => new Response('', { status: 401 }), 'unauthorized'], [() => new Response('', { status: 403 }), 'origin_denied']
  ]
  for (const [reply, expected] of cases) {
    let calls = 0, denied = 0
    const channel = createNativeObservationsChannel({ fetchImpl: async () => { calls++; return reply() }, deadlineMs: 1000, connection: () => credentials, denied: () => { denied++ } })
    await assert.rejects(channel.page(payload(), fixture().selection), code(expected)); assert.equal(calls, 1); assert.equal(denied, ['unauthorized', 'origin_denied'].includes(expected) ? 1 : 0)
  }
})
