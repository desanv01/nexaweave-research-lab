import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { webcrypto, createHash } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { preparationCopy } from '../src/i18n/simulationPreparation.js'
import { createWorkbenchClient } from '../src/api/workbench.js'
import { preparationIdentity, validatePreparationResult } from '../src/api/simulationPreparation.js'
globalThis.crypto ||= webcrypto
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = name === 'window' ? dom.window : dom.window[name]
const { createApp, nextTick, h, reactive } = await import('vue')
const file = new URL('../src/components/workbench/SimulationPreparation.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const compiled = compileScript(descriptor, { id: 'preparation', inlineTemplate: true, genDefaultAs: '__component' })
let moduleSource = compiled.content.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`)
moduleSource = moduleSource.replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_m, _q, relative) => `from ${JSON.stringify(new URL(relative, file).href)}`)
const component = (await import(`data:text/javascript;base64,${Buffer.from(moduleSource + '\nexport default __component').toString('base64')}`)).default
const uid = n => `00000000-0000-0000-0000-${String(n).padStart(12, '0')}`, hash = 'a'.repeat(64)
const hostile = '<img src=x onerror=alert(1)> <script>secret</script> 中😀 https://evil.invalid/'
const source = { project_id: uid(2), source_revision: uid(5), source_name: hostile, text_sha256: hash, byte_length: 8, codepoint_length: 4, recorded_at: '2026-10-05T00:00:00Z' }
const clone = v => JSON.parse(JSON.stringify(v))
function producerAscii(value) {
  if (Array.isArray(value)) return '[' + value.map(producerAscii).join(',') + ']'
  if (value && typeof value === 'object') return '{' + Object.keys(value).sort().map(key => producerAscii(key) + ':' + producerAscii(value[key])).join(',') + '}'
  const raw = JSON.stringify(value); let result = ''
  for (let i = 0; i < raw.length; i++) { const unit = raw.charCodeAt(i); result += unit >= 127 ? '\\u' + unit.toString(16).padStart(4, '0') : raw[i] }
  return result
}
function producerPlanSha(value) {
  const identity = { schema_version: value.schema_version, display_graph_id: value.display_graph_id, scope: value.scope, project_revision: value.project_revision, operation_id: value.operation_id, source: value.source, options: value.options, actors: value.actors, projection_sha256: value.projection_sha256 }
  if (value.schema_version === 2) identity.sources = value.sources
  return createHash('sha256').update(producerAscii(identity), 'ascii').digest('hex')
}
function planned(payload) {
  const value = { schema_version: 1, display_graph_id: 'graph_1', scope: { schema_version: 1, workspace_id: uid(1), project_id: uid(2), graph_id: uid(3), run_id: null, branch_id: null, layer: 'source' }, project_revision: 1, operation_id: payload.operation_id, source: { source_revision: source.source_revision, source_name: source.source_name, source_sha256: hash }, options: clone(payload.options), actors: [{ source_entity_uuid: uid(7), name: hostile, labels: ['Person'] }], projection_sha256: hash, plan_sha256: null, state: 'planned', progress: { stage: 'planned', completed: 0, total: 100 }, error_code: null, authorization: { model_calls_enabled: true, ceiling_microusd: '12345' }, receipt: null, graph_snapshot_atomic: false, model_calls_started: false, simulation_executed: false }
  value.plan_sha256 = producerPlanSha(value); return value
}
function ready(known) {
  const v = clone(known), files = ['state.json', 'simulation_config.json', 'source_grounding.json', ...(v.options.platforms.includes('twitter') ? ['twitter_profiles.csv'] : []), ...(v.options.platforms.includes('reddit') ? ['reddit_profiles.json'] : [])].map(name => ({ name, sha256: hash, size: 123 }))
  v.state = 'ready'; v.progress = { stage: 'ready', completed: 100, total: 100 }; v.model_calls_started = true
  v.receipt = { simulation_id: 'sim_' + v.operation_id.replaceAll('-', ''), artifact_sha256: createHash('sha256').update(JSON.stringify({ files, schema_version: 1 })).digest('hex'), files }; return v
}
function mount(initial = {}) {
  const props = reactive({ methods: { plan: async p => planned(p) }, connected: true, source: clone(source), displayGraphId: 'graph_1', typeLabels: ['Entity', 'Node', 'Person', 'Person', '<script>'], locale: 'en', ...initial })
  const root = document.createElement('div'); document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) }); app.mount(root)
  return { props, root, cleanup() { app.unmount(); root.remove() } }
}
async function settle() { for (let i = 0; i < 20; i++) { await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() } }
function input(root, selector, value) { const node = root.querySelector(selector); node.value = value; node.dispatchEvent(new dom.window.Event('input', { bubbles: true })) }

const code = expected => e => e.code === expected
const graph = { graph_id:'graph_1', nodes:[], edges:[], node_count:0, edge_count:0 }
const credentials = { origin:'http://127.0.0.1:5001', graph:'graph_1', token:'private-token' }
const envelope = data => Response.json({ success:true, data })
function preparedReceipt() {
  return ready(planned({ operation_id: uid(9), options: { types: null, max_agents: 10, seed: 0,
    platforms: ['twitter'], max_rounds: 10, simulation_requirement: 'Study responses' } }))
}

test('cold restored READY Status binds independent pins and never admits Start or native launch', async () => {
  const text = 'PDF evidence 😀'
  const textSha256 = createHash('sha256').update(text).digest('hex')
  const ready = preparedReceipt()
  ready.schema_version = 2
  ready.sources = []
  ready.source = { ...ready.source, source_sha256: textSha256 }
  ready.sources[0] = clone(ready.source)
  ready.options.source_context = { schema_version: 1, kind: 'selected_passages',
    sources: ready.sources.map((row, index) => ({ source_revision: row.source_revision, evidence_ids: [uid(80 + index)] })) }
  // Restored actor IDs preserve the frozen artifact order, which can be remapped.
  ready.actors.unshift({ ...ready.actors[0], source_entity_uuid: uid(70) })
  ready.authorization = { model_calls_enabled: false, ceiling_microusd: null }
  ready.model_calls_started = false
  ready.ready_origin = { kind: 'portable_restore', provenance_sha256: 'b'.repeat(64) }
  ready.plan_sha256 = producerPlanSha(ready)
  const identity = preparationIdentity(ready)
  const inspected = { schema_version: 1, binary_retained: false, graph_ingestion_executed: false,
    source: { ...source, text_sha256: textSha256, byte_length: Buffer.byteLength(text), codepoint_length: Array.from(text).length },
    offset_unit: 'unicode_codepoint', text,
    passages: [{ evidence_id: uid(80), start: 0, end: Array.from(text).length, page: 2, excerpt_sha256: textSha256 }] }
  const pins = { artifact_sha256: ready.receipt.artifact_sha256, provenance_sha256: ready.ready_origin.provenance_sha256,
    source_revision: inspected.source.source_revision, source_sha256: textSha256, scope: clone(ready.scope) }
  const calls = []
  let response = ready
  const client = createWorkbenchClient({ fetchImpl: async (url, options) => {
    calls.push({ url, options })
    return envelope(url.includes('/data/') ? graph : response)
  } })
  try {
    await client.connect(credentials)
    const read = await client.preparationColdStatus(identity, pins, inspected)
    assert.deepEqual(read, ready)
    await assert.rejects(validatePreparationResult(ready, { graph:'graph_1', payload:identity, known:ready }), code('invalid_reply'))
    const { url, options } = calls[1]
    assert.equal(url, credentials.origin + '/api/preparation/graph_1/status')
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), identity)
    assert.equal(options.headers.Authorization, 'Bearer private-token')
    assert.equal(options.credentials, 'omit')
    assert.equal(options.redirect, 'error')
    assert.equal(options.cache, 'no-store')

    await assert.rejects(client.preparationColdStatus(identity, { ...pins, provenance_sha256: 'c'.repeat(64) }, inspected), code('invalid_reply'))
    response = clone(ready)
    response.receipt.files[0].sha256 = 'd'.repeat(64)
    response.receipt.artifact_sha256 = createHash('sha256')
      .update(producerAscii({ schema_version: 1, files: response.receipt.files }), 'ascii').digest('hex')
    await assert.rejects(client.preparationColdStatus(identity, pins, inspected), code('invalid_reply'))
    await assert.rejects(client.preparationColdStatus(identity, { ...pins, source_revision: uid(99) }, inspected), code('invalid_request'))
    await assert.rejects(client.preparationStart(identity), code('invalid_request'))
    await assert.rejects(client.preparationStatus(identity), code('invalid_request'))
    const launch = { schema_version: 1, launch_id: uid(90),
      preparation: { operation_id: identity.operation_id, plan_sha256: identity.plan_sha256 } }
    await assert.rejects(client.nativeLaunchPlan(launch, read), code('invalid_request'))
    assert.equal(calls.length, 4)
  } finally { client.disconnect() }
})

test('cold restore reads only an inspected source and drops superseded replies without admitting Start', async () => {
  const pdf = { ...source, source_name: 'Restored paper.pdf' }
  const result = ready(planned({ operation_id: uid(77), options: {
    types: null, max_agents: 10, seed: 0, platforms: ['twitter'], max_rounds: 10, simulation_requirement: 'Study responses',
  } }))
  result.source.source_name = pdf.source_name
  result.schema_version = 2
  result.sources = [clone(result.source)]
  result.authorization = { model_calls_enabled: false, ceiling_microusd: null }
  result.model_calls_started = false
  result.ready_origin = { kind: 'portable_restore', provenance_sha256: hash }
  result.plan_sha256 = producerPlanSha(result)
  const pins = { operation_id: result.operation_id, plan_sha256: result.plan_sha256, artifact_sha256: result.receipt.artifact_sha256 }
  const handoff = { schema_version: 1, scope: result.scope, provenance_sha256: hash, source_revision: pdf.source_revision, source_sha256: pdf.text_sha256 }
  const locator = { ...pins, workbench_handoff: handoff }
  const envelope = JSON.stringify({ ok: true, result: locator })
  const calls = [], handoffs = []
  const m = mount({ source: pdf, onReady: value => handoffs.push(value), methods: {
    reopenRestored: (pins, snapshot) => new Promise(resolve => calls.push({ pins, snapshot, resolve })),
  } })
  try {
    const region = m.root.querySelector('.restore-preparation')
    const field = region.querySelector('textarea'), button = region.querySelector('button')
    const feedback = region.querySelector('[role="status"]')
    const send = value => { input(region, 'textarea', value); button.click() }
    assert.equal(field.labels[0].textContent, 'Restore receipt')
    assert.equal(button.textContent, 'Reopen restored preparation')
    assert.equal(button.disabled, true)
    m.props.inspected = { source: clone(pdf), text: 'text', passages: [] }
    await nextTick()
    assert.equal(button.disabled, false)
    for (const raw of [JSON.stringify(pins), JSON.stringify({ ...locator, extra: 'private' }),
      JSON.stringify({ ...locator, workbench_handoff: { ...handoff, provenance_sha256: null } }),
      JSON.stringify({ ...locator, workbench_handoff: { ...handoff, scope: { ...result.scope, branch_id: uid(7) } } }),
      JSON.stringify({ ...locator, plan_sha256: hash + '\n' }),
      JSON.stringify({ ...locator, operation_id: 'invalid' }), envelope.padEnd(2049)]) {
      send(raw)
      await nextTick()
      assert.equal(calls.length, 0)
      assert.equal(field.value, '')
      assert.equal(field.getAttribute('aria-invalid'), 'true')
      assert.equal(feedback.textContent, preparationCopy.en.restore.invalid)
    }
    send(JSON.stringify({ ...locator, workbench_handoff: { ...handoff, source_revision: uid(8) } }))
    await nextTick()
    assert.equal(calls.length, 0)
    assert.equal(feedback.textContent, preparationCopy.en.restore.sourceMismatch)
    send(envelope)
    await nextTick()
    assert.deepEqual(calls[0].pins, locator)
    assert.deepEqual(calls[0].snapshot, pdf)
    assert.notEqual(calls[0].snapshot, m.props.inspected.source)
    assert.equal(feedback.textContent, preparationCopy.en.restore.pending)
    input(region, 'textarea', JSON.stringify(locator))
    await nextTick()
    button.click()
    await nextTick()
    calls[0].resolve(result)
    await nextTick()
    assert.equal(region.querySelector('.restored-receipt'), null)
    assert.equal(feedback.textContent, preparationCopy.en.restore.pending)
    calls[1].resolve(result)
    await settle()
    assert.equal(feedback.textContent, preparationCopy.en.restore.opened)
    const displayed = region.querySelector('.restored-receipt').textContent
    for (const item of [pdf.source_name, locator.artifact_sha256, 'source_grounding.json']) assert.ok(displayed.includes(item))
    assert.equal(m.root.querySelector('.start, .refresh, .inspect-configuration, .inspect-profile'), null)
    assert.equal(handoffs.filter(Boolean).length, 0)
    send(envelope)
    m.props.inspected = null
    await nextTick()
    calls[2].resolve(result)
    await settle()
    assert.equal(region.querySelector('.restored-receipt'), null)
    assert.equal(feedback.textContent, '')
    assert.equal(button.disabled, true)
  } finally { m.cleanup() }
})
