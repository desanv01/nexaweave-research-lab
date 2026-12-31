import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash, randomUUID, webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { investigationCopy } from '../src/i18n/investigation.js'
import { investigationPayload, investigationReply, investigationAnswer, verifyInvestigationCitations } from '../src/api/investigation.js'

const graph = 'investigation-main'
const base = { schema_version: 4, display_graph_id: graph }
const project = { project_id: randomUUID(), project_revision: 3 }
const day = '2026-02-01T00:00:00.000001Z', later = '2026-02-02T01:01:01Z'
const request = {
  ...base, operation: 'investigate', operation_id: randomUUID(), text: 'Which edition?', project_revision: 3,
  displays: [graph], method: 'lexical', top_k: 10, valid_at: day, recorded_before: day,
  round_number: null, platform: null, source_node_id: null, target_node_id: null, evidence_ids: null,
}
const digest = s => createHash('sha256').update(s).digest('hex')
const excerpt = 'First edition.'
const ref = {
  evidence_id: randomUUID(), project_id: project.project_id, source_revision: randomUUID(), source_name: 'Register',
  source_sha256: digest(excerpt), source_byte_length: excerpt.length, source_codepoint_length: excerpt.length,
  source_recorded_at: day, offset_unit: 'unicode_codepoint', start: 0, end: excerpt.length, excerpt,
  excerpt_sha256: digest(excerpt), declared_page: 1,
}
const catalogue = {
  ...base, ...project, operation: 'catalogue', methods: ['graph', 'lexical'], saved: [],
  layers: [{ display_graph_id: graph, layer: 'source', run_id: null, branch_id: null }],
}
function reply(query = request) {
  return {
    ...base, ...project, operation: 'investigate', operation_id: query.operation_id,
    request: Object.fromEntries(Object.entries(query).filter(([,value]) => value !== null)),
    effective: query.valid_at || later, known: query.recorded_before || later, created_at: later,
    model: null, digest: digest(JSON.stringify(query)), status: 'evidence',
    hits: [{ rank: 1, score: 7, ranks: { lexical: 1 }, scores: { lexical: 7 }, citation: { ...ref }, evidence_id: ref.evidence_id }],
    edges: [], citations: [{ ...ref }], events: [], conflicts: [], history: [],
    coverage: [{ display_graph_id: graph, layer: 'source', pages: 1, scanned: 1, eligible: 1,
      excluded: 0, unknown: 0, truncated: false, pending: 0 }],
    routes: { status: 'not_requested', paths: [] }, usage: { local_embedding_inputs: 0, local_reranking_inputs: 0 },
  }
}
test('shows a selection without inventing an action, refuses unnamed actions and foreign rounds', () => {
  const q = { ...request, platform: 'twitter', round_number: 1 }
  const v = reply(q)
  v.coverage[0].layer = 'simulation'
  v.hits = []
  v.citations = []
  const event = {
    display_graph_id: graph, layer: 'simulation', id: randomUUID(), action: '', actor: '0', actor_id: 0,
    platform: 'twitter', round: 1, evidence: randomUUID(), episode_id: randomUUID(), run_id: randomUUID(),
    branch_id: null, source_run_id: null, checkpoint_sha256: null, seq: 1, native_id: null,
    sha256: digest('event'), graph_sha256: digest('receipt'), kind: 'selection', outcome: 'selected',
    recorded_at: day, completed_at: day, content: null,
  }
  v.events.push(event)
  assert.equal(investigationReply(v, q).events[0].kind, 'selection')
  for (const change of [{ kind: 'action' }, { kind: 'other' }, { round: 2 }, { platform: 'reddit' }]) {
    assert.throws(() => investigationReply({ ...v, events: [{ ...event, ...change }] }, q))
  }
})
test('all eight investigation locales provide the complete operator vocabulary', () => {
  const titles = new Set()
  for (const key of ['en','zh','ms','es','fr','pt','ru','de']) {
    const messages = investigationCopy(key)
    assert.deepEqual(Object.keys(messages), Object.keys(investigationCopy('en')))
    assert.ok(Object.values(messages).every(v => v.trim()))
    titles.add(messages.title)
  }
  assert.equal(titles.size, 8)
})
test('refuses widening, malformed UTC, unknown fields, duplicate identifiers and invalid bounds', () => {
  assert.deepEqual(JSON.parse(investigationPayload(request, graph)), request)
  for (const bad of [
    { display_graph_id: 'foreign' }, { token: 'private' }, { text: '  ' }, { top_k: 21 }, { method: 'fallback' },
    { displays: [] }, { displays: [graph,graph] }, { displays: [...'abcdef'] }, { evidence_ids: [] },
    { round_number: -1 }, { evidence_ids: [ref.evidence_id,ref.evidence_id] }, { valid_at: '2026-02-29T00:00:00Z' },
    { recorded_before: '2026-01-01T00:00:00+02:00' }, { source_node_id: randomUUID() },
  ]) assert.throws(() => investigationPayload({ ...request, ...bad }, graph), { code: 'invalid_request' })
  assert.throws(() => investigationPayload({ ...base, operation: 'reopen', operation_id: randomUUID(), text: 'change' }, graph))
})
test('accepts a canonical echo but fails closed on changed scopes, missing proof, future references and invalid scores', async () => {
  const data = reply()
  assert.equal(investigationReply(data, request), data)
  assert.equal(investigationReply(data, { ...base, operation: 'reopen', operation_id: data.operation_id }), data)
  await verifyInvestigationCitations(data)
  for (const change of [
    v => v.operation_id = randomUUID(), v => v.request.text = 'other',
    v => v.request.valid_at = day.replace('001Z','002Z'), v => v.coverage[0].display_graph_id = 'foreign',
    v => v.coverage[0].pending++, v => v.citations[0].project_id = randomUUID(),
    v => { v.citations[0].source_recorded_at = v.hits[0].citation.source_recorded_at = day.replace('001Z','002Z') },
    v => v.hits[0].score = Infinity, v => v.hits[0].citation.source_name = 'swapped',
    v => v.hits[0].ranks.lexical = 2, v => v.routes.status = 'candidate',
  ]) {
    const copy = reply()
    change(copy)
    assert.throws(() => investigationReply(copy, request), { code: 'invalid_reply' })
  }
  data.citations[0].excerpt_sha256 = digest('forged')
  await assert.rejects(verifyInvestigationCitations(data), { code: 'invalid_reply' })
})
test('two directed links must join on the cited middle and stay in scope', () => {
  const start = randomUUID(), middle = randomUUID(), end = randomUUID()
  const query = { ...request, source_node_id: start, target_node_id: end }
  const data = reply(query)
  data.edges = [start,middle].map((id,i) => ({
    display_graph_id: graph, layer: 'source', provider_id: 'relation' + i, name: 'links', fact: 'A link',
    source_node_id: id, target_node_id: [middle,end][i], evidence_ids: [ref.evidence_id], episode_ids: ['episode'],
    valid_at: day, invalid_at: null, created_at: day, expired_at: null,
  }))
  data.routes = { status: 'candidate', paths: [{ middle, edge_ids: ['relation0','relation1'], score: 1, reason: 'both_hops_match' }] }
  assert.equal(investigationReply(data, query), data)
  data.edges[1].target_node_id = start
  assert.throws(() => investigationReply(data, query))
  Object.assign(data.edges[1], { source_node_id: end, target_node_id: middle })
  assert.throws(() => investigationReply(data, query))
  data.routes.paths[0].reason = 'shared_neighbor'
  assert.equal(investigationReply(data, query), data)
  data.edges[1].evidence_ids = []
  assert.throws(() => investigationReply(data, query))
})
test('original text respects cutoff, selection and hash without qualifying as a graph hit', async () => {
  const q = { ...request, evidence_ids: [ref.evidence_id] }
  const data = { ...reply(q), citations: [], hits: [], source_history: [{ ...ref }], status: 'insufficient_evidence' }
  assert.equal(investigationReply(data, q), data)
  await verifyInvestigationCitations(data)
  for (const patch of [{ evidence_id: randomUUID() }, { source_recorded_at: later }]) {
    assert.throws(() => investigationReply({ ...data, source_history: [{ ...ref, ...patch }] }, q))
  }
  assert.throws(() => investigationReply({ ...data, hits: reply(q).hits }, q))
  data.source_history[0].excerpt_sha256 = digest('wrong')
  await assert.rejects(verifyInvestigationCitations(data), { code: 'invalid_reply' })
})
test('answers preserve the question, parent and exact citation membership', () => {
  const item = reply()
  const payload = { operation_id: randomUUID(), parent_id: randomUUID(), question: 'Explain', investigation_id: item.operation_id }
  const turn = { operation_id: payload.operation_id, parent_id: payload.parent_id, question: payload.question,
    references: [ref.evidence_id], answer: 'First edition.', cost: { held_microusd: 30, estimated_microusd: 7 } }
  assert.equal(investigationAnswer(turn, payload, item), turn)
  for (const bad of [{ parent_id: null }, { references: [randomUUID()] }, { question: 'Other' }]) {
    assert.throws(() => investigationAnswer({ ...turn, ...bad }, payload, item))
  }
})

const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1:5173/' })
for (const name of ['window','document','Document','Node','Element','HTMLElement','SVGElement','ShadowRoot']) globalThis[name] = dom.window[name]
Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true })
const { createApp, nextTick, h, reactive } = await import('vue')
const file = new URL('../src/components/workbench/InvestigationPanel.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const code = compileScript(descriptor, { id: 'investigation', inlineTemplate: true }).content
  .replace(/from (['"])vue\1/g, () => 'from ' + JSON.stringify(import.meta.resolve('vue')))
  .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, quote, relative) => 'from ' + JSON.stringify(new URL(relative, file).href))
const Panel = (await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))).default
async function waitUntil(fn) {
  const deadline = Date.now() + 3000
  while (!fn()) {
    assert.ok(Date.now() < deadline, 'panel did not reach the expected state')
    await new Promise(resolve => setImmediate(resolve))
  }
}
async function mount(t, requestFn) {
  const root = document.createElement('div')
  document.body.append(root)
  const props = reactive({ request: requestFn, locale: 'en', graphId: graph, graphData: { nodes: [] } })
  const app = createApp({ render: () => h(Panel, props) })
  app.mount(root)
  t.after(() => { app.unmount(); root.remove() })
  const field = name => root.querySelector('#investigation-' + name)
  function edit(name, value) {
    field(name).value = value
    field(name).dispatchEvent(new window.Event('input', { bubbles: true }))
  }
  field('load').click()
  await waitUntil(() => field('question'))
  edit('question', 'Which edition?')
  await nextTick()
  return { field, props, edit }
}
test('mounted panel ignores late replies after edits and does not reload on locale change', async t => {
  let finish
  const calls = []
  const { field, edit, props } = await mount(t, payload => {
    calls.push(payload)
    if (payload.operation === 'catalogue') return catalogue
    return new Promise(resolve => { finish = () => resolve(reply(payload)) })
  })
  assert.equal(calls.length, 1)
  assert.equal(field('method').querySelector('[value="embedding"]').disabled, true)
  field('submit').click()
  assert.equal(calls.length, 2)
  edit('question', 'New question')
  finish()
  props.locale = 'de'
  await nextTick()
  await verifyInvestigationCitations(reply())
  await nextTick()
  assert.equal(field('question').value, 'New question')
  assert.equal(field('submit').textContent.trim(), investigationCopy('de').investigate)
  assert.equal(field('result'), null)
  assert.equal(calls.length, 2)
})
test('a saved decision keeps its original date and method and never becomes a current result', async t => {
  const past = reply({ ...request, text: 'Renovation budget?' })
  const { field, props } = await mount(t, async q => {
    if (q.operation === 'catalogue') return { ...catalogue, saved: [{ operation_id: past.operation_id, created_at: later }] }
    assert.equal(q.operation, 'reopen')
    return past
  })
  field('saved').value = past.operation_id
  field('saved').dispatchEvent(new dom.window.Event('change', { bubbles: true }))
  await nextTick()
  field('reopen').click()
  await waitUntil(() => field('result'))
  for (const locale of ['en', 'ms', 'zh']) {
    props.locale = locale
    await nextTick()
    const copy = investigationCopy(locale)
    assert.ok(!field('result').textContent.includes(copy.current))
    assert.ok(field('result').textContent.includes(copy.lexical))
    assert.ok(field('result').textContent.includes(later))
    assert.ok(field('result').textContent.includes('Renovation budget?'))
    assert.ok(field('result').querySelector('.archive-notice'))
  }
  assert.equal(past.status, 'evidence')
})
test('lost acknowledgement retains the operation ID and export checks permissions again', async t => {
  const calls = []
  const { field } = await mount(t, async payload => {
    calls.push(payload)
    if (payload.operation === 'catalogue') return catalogue
    if (payload.operation === 'reopen') throw { code: 'unauthorized' }
    if (calls.length === 2) throw { code: 'timeout' }
    return reply(payload)
  })
  field('submit').click()
  await waitUntil(() => field('status').textContent.includes(investigationCopy('en').failed))
  field('submit').click()
  await waitUntil(() => field('result'))
  assert.equal(calls[1].operation_id, calls[2].operation_id)
  field('json').click()
  await waitUntil(() => field('status').textContent.includes(investigationCopy('en').denied))
  assert.equal(calls.at(-1).operation, 'reopen')
  assert.equal(field('result'), null)
})
