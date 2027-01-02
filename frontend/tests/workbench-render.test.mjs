// Compile and mount the actual SFC templates with the locked Vue/jsdom tooling.
// No filename/CSS snapshot is treated as browser qualification.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createWorkbenchClient } from '../src/api/workbench.js'
import { sha256 } from '../src/api/sourceLibrary.js'
import { ingestionFingerprint, ingestionIdentities } from '../src/api/sourceIngestion.js'
import { copyFor, safeError, workbenchCopy } from '../src/i18n/workbench.js'
import { registerTemporalClaimsTest } from './workbench-temporal-claims.mjs'
import { bindingReply, revision as projectRevision } from './workbench-reader-fixture.mjs'
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://127.0.0.1:5173/research', pretendToBeVisual: true })
Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = name === 'window' ? dom.window : dom.window[name]
globalThis.localStorage = dom.window.localStorage
const { createApp, nextTick, h } = await import('vue')
const localeFiles = Object.fromEntries(['en', 'zh', 'ms'].map(key => [`../../../locales/${key}.json`, { default: JSON.parse(readFileSync(new URL(`../../locales/${key}.json`, import.meta.url), 'utf8')) }]))
let localeSource = readFileSync(new URL('../src/i18n/index.js', import.meta.url), 'utf8')
localeSource = localeSource.replace(/import languages from [^\n]+/, `const languages = ${readFileSync(new URL('../../locales/languages.json', import.meta.url), 'utf8')}`)
localeSource = localeSource.replace(/import\.meta\.glob\([^\n]+\)/, JSON.stringify(localeFiles)).replace(/from (['"])(vue|vue-i18n)\1/g, (_m, _q, name) => `from ${JSON.stringify(import.meta.resolve(name))}`)
const localeUrl = `data:text/javascript;base64,${Buffer.from(localeSource).toString('base64')}`, sharedLocale = await import(localeUrl)
async function compile(path, replacements = {}) {
  if (path.endsWith('/ResearchWorkbench.vue')) replacements['../components/workbench/AllowanceReview.js'] =
    new URL('./allowance-render-fixture.mjs', import.meta.url).href
  const file = new URL(path, import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: path, inlineTemplate: true, genDefaultAs: '__component' })
  let code = compiled.content.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`)
  code = code.replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_match, _quote, relative) => `from ${JSON.stringify(replacements[relative] || new URL(relative, file).href)}`)
  const url = `data:text/javascript;base64,${Buffer.from(`${code}\nexport default __component`).toString('base64')}`
  return { component: (await import(url)).default, url }
}
const dossierExport = await compile('../src/components/workbench/DossierExport.vue')
const evidence = await compile('../src/components/workbench/EvidenceResults.vue', { './DossierExport.vue': dossierExport.url })
const sources = await compile('../src/components/workbench/SourceLibrary.vue')
const ingestion = await compile('../src/components/workbench/SourceIngestion.vue')
const experiments = await compile('../src/components/workbench/ExperimentComparison.vue')
const population = await compile('../src/components/workbench/PopulationWorkbench.vue')
const preparation = await compile('../src/components/workbench/SimulationPreparation.vue')
const nativeLaunch = await compile('../src/components/workbench/NativeLaunch.vue')
const nativeObservations = await compile('../src/components/workbench/NativeObservations.vue')
const connectedReports = await compile('../src/components/workbench/ConnectedReports.vue')
const connectedFollowup = await compile('../src/components/workbench/ConnectedFollowup.vue')
const investigation = await compile('../src/components/workbench/InvestigationPanel.vue')
const twoHop = await compile('../src/components/workbench/TwoHopResearch.vue')
const workbench = await compile('../src/views/ResearchWorkbench.vue', { '../components/workbench/InvestigationPanel.vue': investigation.url, '../components/workbench/TwoHopResearch.vue': twoHop.url, '../i18n/index.js': localeUrl, '../components/workbench/EvidenceResults.vue': evidence.url, '../components/workbench/SourceLibrary.vue': sources.url, '../components/workbench/SourceIngestion.vue': ingestion.url, '../components/workbench/ExperimentComparison.vue': experiments.url, '../components/workbench/PopulationWorkbench.vue': population.url, '../components/workbench/SimulationPreparation.vue': preparation.url, '../components/workbench/NativeLaunch.vue': nativeLaunch.url, '../components/workbench/NativeObservations.vue': nativeObservations.url, '../components/workbench/ConnectedReports.vue': connectedReports.url, '../components/workbench/ConnectedFollowup.vue': connectedFollowup.url })
function mount(component, props) {
  if (component === workbench.component) sharedLocale.setUiLocale('en')
  const root = document.createElement('div'); document.body.append(root)
  const app = createApp(component, props)
  app.use(sharedLocale.default)
  app.component('RouterLink', { props: ['to'], setup: (p, { slots }) => () => h('a', { href: p.to }, slots.default?.()) })
  app.mount(root)
  return { root, app, cleanup() { app.unmount(); root.remove() } }
}
async function settle() { for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick() } }
function input(root, selector, value) {
  const element = root.querySelector(selector); element.value = value
  element.dispatchEvent(new dom.window.Event(element.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
}
const uuid = '11111111-1111-1111-1111-111111111111'
const scope = { schema_version: 1, workspace_id: uuid, project_id: uuid, graph_id: uuid, run_id: null, branch_id: null, layer: 'source' }
const malicious = '<img src=x onerror=alert(1)> 中😀 https://evil.test'
test('real connected ingestion component is initially read-only and manual recovery is disabled until connection', async () => {
  const mounted = mount(workbench.component)
  try {
    assert.ok(mounted.root.textContent.includes(copyFor('en').ingestion.title))
    assert.ok(mounted.root.querySelector('.source-ingestion fieldset').disabled)
    assert.ok(mounted.root.querySelector('#ingestion-operation').disabled)
    assert.equal(mounted.root.querySelector('.plan-review'), null)
    assert.equal(mounted.root.querySelector('.attempt'), null)
  } finally { mounted.cleanup() }
})
function researchResult() {
  const citation = { evidence_id: uuid, project_id: uuid, source_revision: uuid, source_name: '<script>name</script>', source_sha256: 'a'.repeat(64), source_byte_length: 1000, source_codepoint_length: 200, source_recorded_at: '2026-10-01T00:00:00Z', start: 3, end: 3 + [...malicious].length, offset_unit: 'unicode_codepoint', excerpt: malicious, excerpt_sha256: 'b'.repeat(64), declared_page: 2 }
  return { schema_version: 1, source_claims: [{ provider_id: 'edge', kind: 'edge', scope, claim_class: 'source', name: 'predicate', fact: malicious, source_node_id: 'a', target_node_id: 'b', episode_ids: [], evidence_ids: [uuid], created_at: null, valid_at: null, invalid_at: null, expired_at: null, rank_basis: 'lexical_token_overlap', overlap_tokens: 1, query_tokens: 2, citations: [citation], unavailable_evidence_ids: [] }], simulation_observations: [], other_claims: [], scopes: [{ display_graph_id: 'graph_1', scope, pages: 1, scanned: 1, eligible: 1, excluded: 0, unknown: 0, returned: 1, truncated: false }], passage_coverage: [], competing_claim_candidates: [], linked_citations: 1, resolved_citations: 1, unavailable_citations: 0, historical: false, historical_semantics: 'retained_edges_not_bitemporal_reconstruction', rank_basis: 'lexical_token_overlap' }
}
const graphResult = { graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 }
const response = data => new Response(JSON.stringify({ success: true, data }), { headers: { 'Content-Type': 'application/json' } })
test('real request-derived result is text; keyboard-operable citation selection and focus return', async () => {
  let calls = 0
  const client = createWorkbenchClient({ fetchImpl: async () => response(++calls === 1 ? graphResult : researchResult()) })
  await client.connect({ origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'secret' })
  const result = await client.research({ display_graph_ids: ['graph_1'], text: '中😀' })
  const mounted = mount(evidence.component, { result, locale: 'en' })
  try {
    assert.ok(mounted.root.textContent.includes(malicious))
    assert.equal(mounted.root.querySelector('img,script,a'), null)
    const button = mounted.root.querySelector('.references button'); button.focus()
    // Native button activation is the browser's keyboard contract; dispatch its
    // resulting click here and check the actual Vue handler/focus behavior.
    button.click(); await settle()
    assert.equal(button.getAttribute('aria-expanded'), 'true')
    const inspector = mounted.root.querySelector('#passage-inspector')
    assert.equal(document.activeElement, inspector)
    assert.equal(inspector.querySelector('.excerpt').textContent, malicious)
    assert.ok(inspector.textContent.includes('unicode_codepoint'))
    assert.ok(inspector.textContent.includes('Source revision'))
    assert.equal(inspector.querySelector('img,script,a'), null)
    inspector.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await settle()
    assert.equal(document.activeElement, button); assert.equal(button.getAttribute('aria-expanded'), 'false')
  } finally { mounted.cleanup(); client.disconnect() }
})
test('switching from directed to common clears the old result and shows both original arrows', async () => {
  const graphData = { graph_id: 'graph_1', nodes: [
    { uuid: 'first', name: 'Mira' }, { uuid: 'other', name: 'Yan' }, { uuid: 'middle', name: 'Riverside' },
  ] }
  const calls = []
  async function readPath(query) {
    calls.push(query)
    const scope_coverage = { scanned: 2, truncated: false }
    if (!query.path_mode) return { path_status: 'no_path_in_scan', path: null, scope_coverage }
    const hops = ['first', 'other'].map(id => ({
      provider_id: id, source_node_id: id, target_node_id: 'middle', name: 'WORKS_FOR',
      fact: id, citations: [{ evidence_id: id, source_name: 'Staff list', excerpt: id, declared_page: 1 }],
    }))
    return { path_status: 'found', scope_coverage, rank_basis: 'shared_neighbor_edge_id_order',
      path: { intermediate_node_id: 'middle', hops } }
  }
  const mounted = mount({ render: () => h(twoHop.component, { graphData, readPath, resetVersion: 0, locale: 'en' }, {
    nodes: ({ choose }) => h('button', { id: 'pick', onClick() { choose('source', 'first'); choose('target', 'other') } }),
  }) })
  const find = selector => mounted.root.querySelector(selector)
  try {
    find('#pick').click(); await settle()
    find('button[type=submit]').click(); await settle()
    assert.match(find('.feedback').textContent, /No two-hop path/)
    find('input[value=shared_neighbor]').click(); await settle()
    assert.equal(find('.feedback').textContent.trim(), '')
    find('button[type=submit]').click(); await settle()
    assert.equal(calls[0].path_mode, undefined)
    assert.equal(calls[1].path_mode, 'shared_neighbor')
    assert.deepEqual([...mounted.root.querySelectorAll('.hops h4')].map(el => el.textContent),
      ['Mira → Riverside', 'Yan → Riverside'])
    assert.equal(mounted.root.querySelectorAll('.hops .citations blockquote').length, 2)
    assert.match(find('.feedback').textContent, /does not establish a directed path/)
  } finally { mounted.cleanup() }
})
test('an unsupported question has a visible decision and collapsed, inspectable candidates', async () => {
  for (const locale of ['en', 'ms', 'zh']) {
    const result = { ...researchResult(), query: 'Renovation budget?', matching_source_indices: [] }
    const mounted = mount(evidence.component, { result, locale })
    try {
      const decision = mounted.root.querySelector('.relevance')
      assert.ok(decision.textContent.includes(result.query))
      if (locale === 'en') assert.match(decision.textContent, /Insufficient support/)
      const details = mounted.root.querySelector('.claim').closest('details')
      assert.equal(details.open, false)
      details.querySelector('summary').click()
      assert.equal(details.open, true)
      details.querySelector('.references button').click()
      await settle()
      assert.equal(mounted.root.querySelector('.excerpt').textContent, malicious)
    } finally { mounted.cleanup() }
  }
})
test('localized unavailable passage has no fabricated excerpt', async () => {
  const result = researchResult(); result.source_claims[0].citations = []; result.source_claims[0].unavailable_evidence_ids = [uuid]; result.resolved_citations = 0; result.unavailable_citations = 1
  for (const locale of ['zh', 'ms']) {
    const mounted = mount(evidence.component, { result, locale })
    try {
      mounted.root.querySelector('.references button').click(); await settle()
      assert.ok(mounted.root.querySelector('#passage-inspector').textContent.includes(copyFor(locale).unavailable))
      assert.equal(mounted.root.querySelector('.excerpt'), null)
      assert.ok(mounted.root.textContent.includes(copyFor(locale).limitations))
    } finally { mounted.cleanup() }
  }
})
test('all route copy keys are present in English, Chinese and Malay; unknown errors are fixed', () => {
  const keys = object => Object.keys(object).sort()
  for (const locale of ['zh', 'ms']) {
    assert.deepEqual(keys(workbenchCopy[locale]), keys(workbenchCopy.en))
    assert.deepEqual(keys(workbenchCopy[locale].status), keys(workbenchCopy.en.status))
    assert.deepEqual(keys(workbenchCopy[locale].errors), keys(workbenchCopy.en.errors))
    assert.deepEqual(keys(workbenchCopy[locale].ingestionBanner), keys(workbenchCopy.en.ingestionBanner))
    assert.equal(safeError(copyFor(locale), 'private traceback secret'), copyFor(locale).errors.unavailable)
  }
})
test('actual route connects, renders fetched facts, changes local language and clears protected state on disconnect', async () => {
  const previousFetch = globalThis.fetch, calls = []
  globalThis.fetch = async (url, options) => { calls.push({ url, options }); return response(calls.length === 1 ? graphResult : researchResult()) }
  const mounted = mount(workbench.component)
  try {
    assert.equal(mounted.root.querySelectorAll('.connection [role="status"]').length, 1)
    assert.equal(mounted.root.querySelectorAll('.source-ingestion [role="status"]').length, 1)
    assert.ok(mounted.root.textContent.includes(copyFor('en').status.disconnected))
    assert.ok(mounted.root.querySelector('.query-section fieldset').disabled)
    input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
    mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    assert.equal(calls[0].url, 'http://127.0.0.1:5001/api/graph/data/graph_1')
    assert.equal(mounted.root.querySelector('#bearer-token').value, '')
    assert.equal(mounted.root.querySelector('.query-section fieldset').disabled, false)
    input(mounted.root, '#question', '中😀')
    mounted.root.querySelector('.query-section form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    assert.equal(JSON.parse(calls[1].options.body).text, '中😀')
    assert.ok(mounted.root.querySelector('.claim-text').textContent.includes(malicious))
    input(mounted.root, '#workbench-language', 'ms'); await settle()
    assert.ok(mounted.root.textContent.includes(copyFor('ms').status.success))
    const disconnect = [...mounted.root.querySelectorAll('button')].find(b => b.textContent === copyFor('ms').disconnect)
    disconnect.click(); await settle()
    assert.equal(mounted.root.querySelector('.claim-text'), null)
    assert.equal(mounted.root.querySelector('.graph-overview'), null)
    assert.equal(mounted.root.querySelector('#bearer-token').value, '')
    assert.ok(mounted.root.querySelector('.query-section fieldset').disabled)
    assert.equal(mounted.root.querySelector('img,script'), null)
  } finally { mounted.cleanup(); globalThis.fetch = previousFetch }
})
registerTemporalClaimsTest({ dom, workbench, mount, settle, input, researchResult, graphResult, response })
test('route unmount cancels the owned request and its eventual result cannot replace disconnected state', async () => {
  const previousFetch = globalThis.fetch; let signal, resolve
  globalThis.fetch = async (_url, options) => { signal = options.signal; return new Promise(r => { resolve = r }) }
  const mounted = mount(workbench.component)
  try {
    input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
    mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    mounted.cleanup(); assert.equal(signal.aborted, true)
    resolve(response(graphResult)); await settle()
  } finally { globalThis.fetch = previousFetch }
})
test('actual route clears protected results on authorization failure and keeps error text localized', async () => {
  const previousFetch = globalThis.fetch; let count = 0
  globalThis.fetch = async () => ++count === 1 ? response(graphResult) : new Response('private stack token', { status: 401 })
  const mounted = mount(workbench.component)
  try {
    input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
    mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    input(mounted.root, '#question', 'question')
    mounted.root.querySelector('.query-section form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    assert.equal(mounted.root.querySelector('.graph-overview'), null)
    assert.equal(mounted.root.querySelector('#bearer-token').value, '')
    assert.ok(mounted.root.querySelector('.query-section fieldset').disabled)
    input(mounted.root, '#workbench-language', 'zh'); await settle()
    assert.ok(mounted.root.querySelector('[role="status"]').textContent.includes(copyFor('zh').errors.unauthorized))
    assert.ok(!mounted.root.textContent.includes('private stack token'))
  } finally { mounted.cleanup(); globalThis.fetch = previousFetch }
})
test('dossier sections and traces remain in declared order, including empty sections', async () => {
  const requestSections = [{ heading: 'First 中文', query: 'Q1' }, { heading: 'Second Melayu', query: 'Q2' }]
  const result = { mode: 'model_free_evidence_dossier', sections: requestSections.map((s, i) => ({ ordinal: i + 1, heading: s.heading, source_claim_keys: [], simulation_observation_keys: [], other_claim_keys: [] })), claims: [], references: [], summary: { reference_links: 0, resolved_references: 0, unavailable_references: 0, passage_coverage: [] }, research_trace: requestSections.map((s, i) => ({ ordinal: i + 1, query: s.query, request_sha256: 'a'.repeat(64), response_sha256: 'b'.repeat(64), valid_at: null, recorded_before: null, scopes: [], competing_claim_candidates: [] })) }
  const mounted = mount(evidence.component, { result, locale: 'en' })
  try {
    assert.deepEqual([...mounted.root.querySelectorAll('.result-main > ol h3')].map(e => e.textContent), ['First 中文', 'Second Melayu'])
    assert.deepEqual([...mounted.root.querySelectorAll('.trace > .claim-text')].map(e => e.textContent), ['Q1', 'Q2'])
    assert.ok(mounted.root.textContent.includes(copyFor('en').empty))
  } finally { mounted.cleanup() }
})
async function waitForRoute(predicate) {
  for (let i = 0; i < 100; i++) { await settle(); if (predicate()) return; await new Promise(resolve => setTimeout(resolve, 5)) }
  assert.fail('Expected route state did not arrive')
}
const clickText = (root, text) => [...root.querySelectorAll('button')].find(button => button.textContent === text)?.click()
const rejectResponse = (code, status) => new Response(JSON.stringify({ success: false, error: { code } }), { status, headers: { 'Content-Type': 'application/json' } })
test('shared route ingestion banners never encourage resubmission after denial or uncertain execution; safe status and auth clearing remain', async () => {
  for (const [executeCode, executeStatus] of [['model_calls_disabled', 403], ['outcome_unknown', 503]]) {
    const previousFetch = globalThis.fetch, calls = [], text = 'Exact 中😀 source\r\n', bytes = new TextEncoder().encode(text)
    const source = { project_id: uuid, source_revision: uuid, source_name: 'Synthetic source', text_sha256: await sha256(bytes), byte_length: bytes.length, codepoint_length: Array.from(text).length, recorded_at: '2026-10-03T00:00:00.123456+00:00' }
    const sourceDTO = { schema_version: 1, binary_retained: false, graph_ingestion_executed: false, source, text, offset_unit: 'unicode_codepoint', passages: [{ evidence_id: uuid, start: 0, end: source.codepoint_length, page: null, excerpt_sha256: source.text_sha256 }] }
    let planned, statusMode = 'missing', planFailure = true
    globalThis.fetch = async (url, options) => {
      calls.push({ url, method: options.method })
      if (url.includes('/api/graph/data/')) return response(graphResult)
      if (url.includes('/api/source/library/')) return response({ schema_version: 1, binary_retained: false, graph_ingestion_executed: false, sources: [source], has_more: false, window_limit: 20 })
      if (url.includes('/api/source/item/')) return response(sourceDTO)
      if (url.includes('/ingestion/plan/')) {
        if (planFailure) return rejectResponse('source_unavailable', 503)
        const payload = JSON.parse(options.body), ids = await ingestionIdentities(scope, payload.operation_id)
        planned = { schema_version: 1, scope, operation_id: payload.operation_id, episode_id: ids.episode_id, fingerprint: await ingestionFingerprint(scope, sourceDTO, payload), evidence_ids: [uuid], graph_ingestion_executed: false, model_calls_made: false, actual_usage_microusd: null, source_revision: uuid, source_sha256: source.text_sha256, source_byte_length: source.byte_length, source_codepoint_length: source.codepoint_length, ontology_revision: payload.ontology.revision, eligibility_codepoint_limit: 32768, spending_authorized: false }
        return response(planned)
      }
      if (url.includes('/ingestion/execute/')) return rejectResponse(executeCode, executeStatus)
      if (url.includes('/ingestion/operation/')) {
        if (statusMode === 'missing') return rejectResponse('not_found', 404)
        if (statusMode === 'denied') return new Response('private server token', { status: 401 })
        return response({ schema_version: 1, scope, operation_id: planned.operation_id, episode_id: planned.episode_id, fingerprint: planned.fingerprint, evidence_ids: planned.evidence_ids, graph_ingestion_executed: false, model_calls_made: null, actual_usage_microusd: null, state: 'uncertain', budget_state: 'uncertain', ceiling_microusd: 100, receipt: null })
      }
      if (url.includes('/api/graph/research/')) return rejectResponse('busy', 503)
      assert.fail('Unexpected route request: ' + url)
    }
    const mounted = mount(workbench.component)
    const banner = () => mounted.root.querySelector('.connection [role="status"]').textContent
    const postCount = route => calls.filter(call => call.method === 'POST' && call.url.includes(route)).length
    try {
      input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
      mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
      clickText(mounted.root, copyFor('en').sources.load); await settle()
      mounted.root.querySelector('.source-list button').click(); await waitForRoute(() => !!mounted.root.querySelector('.selected-source'))
      const planForm = mounted.root.querySelector('.source-ingestion > form')
      planForm.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await waitForRoute(() => banner().includes(copyFor('en').ingestionBanner.plan))
      assert.equal(postCount('/execute/'), 0); assert.ok(!banner().includes(copyFor('en').errors.unavailable))
      planFailure = false
      planForm.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await waitForRoute(() => !!mounted.root.querySelector('.plan-review'))
      const acknowledgement = mounted.root.querySelector('.acknowledgement input'); acknowledgement.checked = true; acknowledgement.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
      clickText(mounted.root, copyFor('en').ingestion.execute); await waitForRoute(() => banner().includes(copyFor('en').ingestionBanner.execute))
      assert.equal(postCount('/execute/'), 1)
      assert.ok(!banner().includes(copyFor('en').errors.unavailable)); assert.ok(!banner().includes('Submit again when ready'))
      assert.ok([...mounted.root.querySelectorAll('button')].find(button => button.textContent === copyFor('en').ingestion.execute).disabled)
      assert.equal([...mounted.root.querySelectorAll('button')].find(button => button.textContent === copyFor('en').ingestion.checkStatus).disabled, false)
      clickText(mounted.root, copyFor('en').ingestion.execute); await settle(); assert.equal(postCount('/execute/'), 1)
      for (const locale of ['zh', 'ms', 'en']) {
        const before = calls.length
        input(mounted.root, '#workbench-language', locale); await settle()
        assert.ok(banner().includes(copyFor(locale).ingestionBanner.execute)); assert.ok(!banner().includes(copyFor(locale).errors.unavailable)); assert.equal(calls.length, before)
      }
      clickText(mounted.root, copyFor('en').ingestion.checkStatus); await waitForRoute(() => banner().includes(copyFor('en').ingestionBanner.status))
      assert.equal(postCount('/execute/'), 1); assert.ok(!banner().includes(copyFor('en').errors.unavailable)); assert.ok(mounted.root.textContent.includes(copyFor('en').ingestion.notFound))
      statusMode = 'uncertain'; clickText(mounted.root, copyFor('en').ingestion.checkStatus); await waitForRoute(() => !!mounted.root.querySelector('.outcome'))
      assert.ok(mounted.root.querySelector('.outcome').textContent.includes(copyFor('en').ingestion.graphStates.uncertain)); assert.equal(postCount('/execute/'), 1)
      // Shared read failures retain their existing read retry guidance.
      input(mounted.root, '#question', 'question'); mounted.root.querySelector('.query-section form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
      assert.ok(banner().includes(copyFor('en').errors.unavailable)); assert.equal(postCount('/execute/'), 1)
      statusMode = 'denied'; clickText(mounted.root, copyFor('en').ingestion.checkStatus); await settle()
      assert.ok(banner().includes(copyFor('en').errors.unauthorized)); assert.ok(!banner().includes(copyFor('en').ingestionBanner.status))
      assert.equal(mounted.root.querySelector('.graph-overview'), null); assert.equal(mounted.root.querySelector('.attempt'), null); assert.equal(mounted.root.querySelector('#bearer-token').value, '')
      assert.ok(!mounted.root.textContent.includes('private server token')); assert.equal(postCount('/execute/'), 1)
    } finally { mounted.cleanup(); globalThis.fetch = previousFetch }
  }
})

test('P06 inspected page evidence preserves graph eligibility32768 and never automatically plans', async () => {
  for (const length of [32768, 32769]) {
    const inspected = { source: { source_revision: uuid, source_name: 'Extracted PDF', text_sha256: 'a'.repeat(64), byte_length: length, codepoint_length: length }, text: 'x'.repeat(length), passages: [{ evidence_id: uuid, start: 0, end: 1, page: 2, excerpt_sha256: 'b'.repeat(64) }] }
    let plans = 0, executions = 0
    const mounted = mount(ingestion.component, { connected: true, inspected, locale: 'en', methods: { plan: async () => { plans++; throw { code: 'source_unavailable' } }, execute: async () => { executions++ } } })
    try {
      await settle(); assert.equal(plans, 0); assert.equal(executions, 0)
      assert.equal(mounted.root.querySelector('.source-ingestion fieldset').disabled, length > 32768)
      if (length > 32768) assert.ok(mounted.root.textContent.includes(copyFor('en').ingestion.ineligible))
    } finally { mounted.cleanup() }
  }
})

function experimentCatalog() {
  return { version: 1, project_id: uuid, project_revision: 1, cohort_manifest_digest: 'a'.repeat(64), public_projection_digest: 'b'.repeat(64), members: [{ member_id: 'member:1', member_label: malicious, case_label: 'Case', run_id: uuid, state: 'failed', cancel_requested: true, seed: '9223372036854775807', max_rounds: 2, platforms: ['twitter'] }] }
}
test('actual nested experiment section uses manual catalog only and clears on 401/403, disconnect and reload', async () => {
  for (const action of ['401', '403', 'disconnect', 'reload']) {
    const previousFetch = globalThis.fetch, calls = []
    let mounted
    globalThis.fetch = async (url, options) => {
      if (url.endsWith('/api/experiments/status')) return response({ configured: true })
      calls.push({ url, options })
      if (url.includes('/api/graph/data/')) return response(graphResult)
      assert.equal(url, 'http://127.0.0.1:5001/api/experiments/catalog'); assert.equal(options.method, 'GET'); assert.equal(options.body, undefined)
      if (calls.length === 3 && ['401', '403'].includes(action)) return new Response('private server secret', { status: Number(action) })
      return response(experimentCatalog())
    }
    try {
      mounted = mount(workbench.component); await settle(); assert.equal(calls.length, 0)
      assert.equal(mounted.root.querySelector('.experiment-comparison .catalog-check').disabled, true)
      input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'secret')
      mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle(); assert.equal(calls.length, 1)
      input(mounted.root, '#workbench-language', 'zh'); await settle(); assert.equal(calls.length, 1)
      mounted.root.querySelector('.catalog-check').click(); await settle()
      mounted.root.querySelector('.catalog-load').click(); await settle(); assert.equal(calls.length, 2)
      assert.ok(mounted.root.querySelector('.catalog-member').textContent.includes('9223372036854775807'))
      assert.ok(mounted.root.querySelector('.catalog-member').textContent.includes(malicious)); assert.equal(mounted.root.querySelector('.experiment-comparison img, .experiment-comparison script, .experiment-comparison a'), null)
      if (['401', '403'].includes(action)) { mounted.root.querySelector('.catalog-load').click(); await settle(); assert.equal(calls.length, 3); assert.equal(mounted.root.querySelector('.graph-overview'), null) }
      else if (action === 'disconnect') { clickText(mounted.root, copyFor('zh').disconnect); await settle() }
      else { mounted.cleanup(); mounted = mount(workbench.component); await settle() }
      assert.equal(mounted.root.querySelector('.catalog-member'), null); assert.equal(mounted.root.querySelector('.comparison-result'), null)
      assert.equal(mounted.root.querySelector('#bearer-token').value, ''); assert.equal(mounted.root.querySelector('.catalog-check').disabled, true)
      assert.ok(!mounted.root.textContent.includes('private server secret'))
      assert.equal(calls.filter(c => c.options.method === 'POST').length, 0)
    } finally { mounted?.cleanup(); globalThis.fetch = previousFetch }
  }
})
test('shared parent cancellation aborts the pending experiment read and late catalog cannot populate UI', async () => {
  const previousFetch = globalThis.fetch; let resolve, signal, calls = 0
  globalThis.fetch = async (url, options) => url.endsWith('/api/experiments/status') ? response({ configured: true })
    : ++calls === 1 ? response(graphResult) : new Promise(r => { resolve = r; signal = options.signal })
  const mounted = mount(workbench.component)
  try {
    input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'secret')
    mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    mounted.root.querySelector('.catalog-check').click(); await settle()
    mounted.root.querySelector('.catalog-load').click(); await settle()
    assert.equal(mounted.root.querySelector('.query-section fieldset').disabled, true)
    clickText(mounted.root, copyFor('en').cancel); await settle(); assert.equal(signal.aborted, true)
    resolve(response(experimentCatalog())); await settle(); assert.equal(mounted.root.querySelector('.catalog-member'), null); assert.equal(calls, 2)
    assert.ok(mounted.root.querySelector('.experiment-comparison .feedback').textContent.includes(copyFor('en').experiments.cancelled))
    assert.equal(mounted.root.querySelector('.query-section fieldset').disabled, false)
  } finally { mounted.cleanup(); globalThis.fetch = previousFetch }
})

function retainedExportDossier(request) {
  const normalized = { ...request, valid_at: request.valid_at ?? null, recorded_before: request.recorded_before ?? null }
  return { schema_version: 1, mode: 'model_free_evidence_dossier', request: normalized, sections: request.sections.map((s, i) => ({ ordinal: i + 1, heading: s.heading, source_claim_keys: [], simulation_observation_keys: [], other_claim_keys: [] })), claims: [], references: [], research_trace: request.sections.map((s, i) => ({ ordinal: i + 1, request_sha256: 'a'.repeat(64), response_sha256: 'b'.repeat(64), query: s.query, top_k: s.top_k, display_graph_ids: request.display_graph_ids, valid_at: null, recorded_before: null, scopes: [{ display_graph_id: 'graph_1', scope, pages: 1, scanned: 0, eligible: 0, excluded: 0, unknown: 0, returned: 0, truncated: false }], passage_coverage: [], competing_claim_candidates: [], linked_citations: 0, resolved_citations: 0, unavailable_citations: 0, historical: false, historical_semantics: 'retained_edges_not_bitemporal_reconstruction', rank_basis: 'lexical_token_overlap' })), summary: { section_count: request.sections.length, query_count: request.sections.length, distinct_scoped_facts: 0, reference_links: 0, resolved_references: 0, unavailable_references: 0, query_reference_links: 0, query_resolved_references: 0, query_unavailable_references: 0, scanned_per_query_sum: 0, unknown_per_query_sum: 0, truncated_query_scopes: 0, passage_coverage: [], coverage_label: 'retrieved_passage_union_per_retained_revision' }, input_sha256: 'a'.repeat(64), trace_sha256: 'b'.repeat(64), records_sha256: 'c'.repeat(64), model_generated: false, semantic_judge_used: false, claim_support_status: 'not_reviewed', consistency: 'individually_guarded_queries_not_atomic_snapshot', limitations: ['Lexical only'], markdown: '\uFEFF# 中😀\r\n<script>inert</script> &#60;img&#62;' }
}

test('actual nested experiment comparison downloads one bounded current protected JSON attachment', async () => {
  const media = 'application/vnd.nexaweave.comparison-report+json'
  const citedMedia = media + '; version=2'
  const filename = 'nexaweave-comparison-report.json'
  const selection = { version: 1, title: malicious, member_ids: ['member:1', 'member:2', 'member:3'] }
  const base = experimentCatalog()
  const platforms = ['twitter', 'reddit']
  const left = { ...base.members[0], state: 'completed', platforms }
  const cat = { ...base, members: [left, {
    ...left, member_id: 'member:2', member_label: 'Unavailable <script>猫</script>',
    run_id: '22222222-2222-2222-2222-222222222222', state: 'running', seed: '0', cancel_requested: false
  }, {
    ...left, member_id: 'member:3', member_label: 'Third recording',
    run_id: '33333333-3333-3333-3333-333333333333', seed: '1', cancel_requested: false
  }] }
  const hash = 'c'.repeat(64)
  const tables = 'post follow like dislike comment comment_like comment_dislike mute trace'.split(' ')
  const memberMetrics = (index, platform) => {
    const total = platform === 'twitter' ? index === 0 ? 0 : 3 : index === 0 ? 3 : 1
    return { logged_action_total: total, logged_action_by_type: total ? { create_post: total } : {},
      final_table_counts: Object.fromEntries(tables.map(table => [table, table === 'post' ? 0 : null])) }
  }
  const members = cat.members.map((member, i) => ({
    ...member, disposition: i === 1 ? 'pending' : 'successful', project_revision: 1,
    runtime_sha256: hash, prepared_artifact_sha256: hash, request_fingerprint: hash, record_digest: hash,
    recording: i === 1 ? null : { version: 1, recording_revision: i === 0 ? hash : '9'.repeat(64), platforms, runtime_sha256: hash,
      anchors: { graph_id: 'recorded.graph', simulation_id: 'simulation', branch_id: 'branch',
        run_id: member.run_id, project_id: uuid, project_revision: 1 },
      runtime_versions: { python: '3.11', sqlite: '3', oasis: '0.2', camel: '0.2' },
      artifact_sha256: { 'simulation_config.json': hash, 'source_grounding.json': hash,
        'twitter_profiles.csv': hash, 'reddit_profiles.json': hash } },
    metrics: i === 1 ? null : Object.fromEntries(platforms.map(platform => [platform, memberMetrics(i, platform)]))
  }))
  const equalCell = value => ({ left: value, right: value, equal: true })
  const pair = (a, b) => ({ left_member_id: a.member_id, right_member_id: b.member_id, fields: {
    seed: { left: a.seed, right: b.seed, equal: false }, max_rounds: equalCell(2),
    runtime_sha256: equalCell(hash), platforms: equalCell(platforms), project_revision: equalCell(1),
    prepared_artifact_sha256: equalCell(hash),
    ...Object.fromEntries(['artifact_sha256', 'runtime_versions'].map(field => [field, {
      left: a.recording?.[field] ?? null, right: b.recording?.[field] ?? null,
      equal: a.recording && b.recording ? true : null
    }]))
  } })
  const pairs = [pair(members[0], members[1]), pair(members[0], members[2]), pair(members[1], members[2])]
  const coverage = { atomic_cohort_snapshot: false, statistics: 'descriptive_completed_available_observations_only',
    labels_prove_controlled_intervention: false, hashes_prove_semantic_equivalence: false, digests_are_signatures: false,
    possible_initial_log_duplicates: true, post_log_interviews_may_exist_in_trace: true, exact_event_row_links: false,
    historical_or_causal_truth: false, missing_metrics_are_zero: false }
  const dist = values => {
    const min = values.length ? Math.min(...values) : null
    const max = values.length ? Math.max(...values) : null
    const median = values.length ? (min + max) / 2 : null
    return { sample_count: values.length, missing_count: 3 - values.length, min, max, arithmetic_mean: median,
      median, population_standard_deviation: values.length ? (max - min) / 2 : null }
  }
  const comparison = { version: 1, title: selection.title, project_id: uuid, project_revision: 1,
    cohort_manifest_digest: cat.cohort_manifest_digest, public_projection_digest: 'd'.repeat(64),
    native_result_digest: 'e'.repeat(64), coverage, members, comparability_matrix: pairs,
    accounting: { successful: 2, failed: 0, cancelled: 0, pending: 1, uncertain: 0 },
    cancellation_intent: { cancel_requested_count: 1, overlaps_disposition_accounting: true },
    distinct_declared_seed_count: 3, distinct_successful_seed_count: 2, causal_attribution_supported: false,
    provider_quality_assessed: false, shared_budget_enforcement_supported: false, actual_provider_spend: null,
    ensemble_launch_supported: false, distributions: platforms.map(platform => {
      const totals = [members[0], members[2]].map(member => member.metrics[platform].logged_action_total)
      return { case_label: 'Case', platform, member_count: 3, successful_count: 2, non_successful_count: 1,
        distinct_declared_seed_count: 3, distinct_successful_seed_count: 2,
        metrics: { logged_action_total: dist(totals), logged_action_by_type: { create_post: dist(totals) },
          final_table_counts: Object.fromEntries(tables.map(table => [table, dist(table === 'post' ? [0, 0] : [])])) } }
    }) }
  const platformRow = (platform, leftTotal, rightTotal, delta) => ({
    platform, left_logged_action_total: leftTotal, right_logged_action_total: rightTotal, right_minus_left: delta
  })
  const projection = { version: 1, title: selection.title, project_id: uuid, project_revision: 1,
    cohort_manifest_digest: 'a'.repeat(64), public_projection_digest: 'd'.repeat(64), native_result_digest: 'e'.repeat(64),
    coverage, members: members.map(member => ({
      member_id: member.member_id, member_label: member.member_label, case_label: 'Case', run_id: member.run_id,
      disposition: member.disposition, project_revision: 1, request_fingerprint: hash, record_digest: hash,
      recording_revision: member.recording?.recording_revision ?? null
    })),
    pairs: [
      { ...pairs[0], platform_differences: [platformRow('twitter', 0, null, null), platformRow('reddit', 3, null, null)] },
      { ...pairs[1], platform_differences: [platformRow('twitter', 0, 3, 3), platformRow('reddit', 3, 1, -2)] },
      { ...pairs[2], platform_differences: [platformRow('twitter', null, 3, null), platformRow('reddit', null, 1, null)] }
    ] }
  const citation = (member, platform, value) => ({ run_id: member.run_id, recording_revision: member.recording.recording_revision,
    platform, metric: 'logged_action_total', value })
  const citations = [citation(members[0], 'twitter', 0), citation(members[2], 'twitter', 3),
    citation(members[0], 'reddit', 3), citation(members[2], 'reddit', 1)]
  const unavailable = { direction: 'unavailable', citations: [] }
  const citedProjection = { ...projection, version: 2, pairs: [
    { ...projection.pairs[0], conclusion: unavailable },
    { ...projection.pairs[1], conclusion: { direction: 'mixed_direction', citations } },
    { ...projection.pairs[2], conclusion: unavailable }
  ] }
  const canonical = value => JSON.stringify(value, (_key, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item
  ).replace(/[\u007f-\uffff]/g, unit => '\\u' + unit.charCodeAt(0).toString(16).padStart(4, '0'))
  const attachment = (value, digest = createHash('sha256').update(canonical(value)).digest('hex')) =>
    Buffer.from(canonical({ ...value, report_digest: digest }), 'ascii')
  const original = attachment(projection)
  const replyReport = (body = original, type = media, extra = {}) =>
    new Response(body, { headers: { 'Content-Type': type, 'X-Project-Revision': projectRevision, ...extra } })
  const previousFetch = globalThis.fetch, priorCreate = URL.createObjectURL, priorRevoke = URL.revokeObjectURL
  const priorClick = dom.window.HTMLAnchorElement.prototype.click
  const calls = [], checks = [], blobs = [], clicks = [], revoked = []
  let nextAttachment = () => replyReport()
  let nextCited = () => replyReport(attachment(citedProjection), citedMedia)
  globalThis.fetch = async (url, options) => {
    if (url.endsWith('/api/projects/binding')) {
      checks.push(calls.length)
      return bindingReply(url, options, 'secret', uuid)
    }
    if (url.endsWith('/api/experiments/status')) return response({ configured: true })
    const headers = new Headers(options.headers)
    calls.push({ url, options, headers })
    if (url.endsWith('/api/graph/data/graph_1')) return response(graphResult)
    if (url.endsWith('/api/experiments/catalog')) return response(cat)
    if (checks.length) assert.equal(headers.get('X-Project-Revision'), projectRevision)
    assert.equal(url, 'http://127.0.0.1:5001/api/experiments/compare')
    assert.equal(options.method, 'POST')
    assert.deepEqual(JSON.parse(options.body), selection)
    assert.equal(headers.get('Authorization'), 'Bearer secret')
    assert.equal(headers.get('Content-Type'), 'application/json')
    assert.equal(options.redirect, 'error'); assert.equal(options.credentials, 'omit')
    assert.equal(options.cache, 'no-store'); assert.equal(options.referrerPolicy, 'no-referrer')
    if (!headers.has('Accept')) return response(comparison)
    if (headers.get('Accept') === citedMedia) return nextCited()
    assert.equal(headers.get('Accept'), media)
    return nextAttachment()
  }
  URL.createObjectURL = blob => { blobs.push(blob); return 'blob:comparison-fixture' }
  URL.revokeObjectURL = url => revoked.push(url)
  dom.window.HTMLAnchorElement.prototype.click = function () {
    assert.ok(document.body.contains(this))
    clicks.push({ href: this.href, filename: this.download })
  }
  const mounted = mount(workbench.component)
  const { root } = mounted
  const button = () => root.querySelector('.comparison-download button')
  const citationButton = () => root.querySelector('.citation-request')
  const citedDownloadButton = () => root.querySelector('.cited-download')
  const citationRows = () => [...root.querySelectorAll('.recording-citation')]
  const citationDirection = () => root.querySelector('.citation-direction')?.textContent
  const feedback = () => root.querySelector('.comparison-download [role="status"]')?.textContent
  const waitFor = async condition => {
    for (let i = 0; i < 150; i++) {
      await settle()
      if (condition()) return
      await new Promise(resolve => setTimeout(resolve, 5))
    }
    assert.fail('Timed out awaiting the protected comparison control')
  }
  try {
    assert.equal(calls.length, 0)
    input(root, '#graph-id', 'graph_1'); input(root, '#bearer-token', 'secret')
    root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
    await waitFor(() => !root.querySelector('.catalog-check').disabled)
    root.querySelector('.catalog-check').click()
    await waitFor(() => root.querySelector('.catalog-load:enabled'))
    root.querySelector('.catalog-load').click()
    await waitFor(() => root.querySelector('#experiment-member-1'))
    root.querySelector('#experiment-member-1').click()
    await settle()
    root.querySelector('#experiment-member-0').click()
    await settle()
    root.querySelector('#experiment-member-2').click()
    await settle()
    assert.equal(root.querySelectorAll('.member-choice input:checked').length, selection.member_ids.length)
    input(root, '#experiment-comparison-title', selection.title)
    assert.equal(calls.length, 2)
    await waitFor(() => !root.querySelector('.compare-submit').disabled)
    root.querySelector('.compare-submit').click()
    await waitFor(() => button() && !button().disabled)
    assert.equal(document.activeElement, root.querySelector('.comparison-result'))
    assert.equal(root.querySelector('.logged-total').textContent, '0')
    assert.ok(root.querySelector('.unavailable-metrics'))
    for (const [locale, citedLabel] of [
      ['zh', '下载带引证的 JSON'], ['ms', 'Muat turun JSON dengan rujukan'], ['en', 'Download cited JSON']
    ]) {
      input(root, '#workbench-language', locale); await settle()
      assert.equal(button().textContent, copyFor(locale).exports.json)
      assert.equal(citedDownloadButton().textContent, citedLabel)
    }
    assert.equal(calls.length, 3); assert.equal(blobs.length, 0)
    assert.equal(root.querySelector('.experiment-comparison img, .experiment-comparison script, .experiment-comparison a'), null)
    const sectionsBefore = document.querySelectorAll('a').length
    button().focus(); button().click(); button().click()
    await waitFor(() => feedback() === copyFor('en').exports.requested && !button().disabled)
    assert.equal(calls.length, 4); assert.deepEqual(checks, [4])
    assert.equal(calls[3].headers.get('Accept'), media)
    assert.equal(calls[3].url, calls[2].url)
    assert.equal(calls[3].options.body, calls[2].options.body)
    assert.deepEqual(clicks, [{ href: 'blob:comparison-fixture', filename }])
    assert.equal(blobs.length, 1); assert.equal(blobs[0].type, media)
    assert.deepEqual(Buffer.from(await blobs[0].arrayBuffer()), original)
    assert.equal(document.querySelectorAll('a').length, sectionsBefore)
    assert.equal(document.activeElement, button())
    assert.equal(root.querySelector('#bearer-token').value, '')
    assert.ok(!root.textContent.includes('Bearer secret'))

    const altered = structuredClone(projection)
    altered.pairs[0].platform_differences[0].left_logged_action_total = null
    const originalWire = original.toString('ascii')
    const decimalWire = originalWire.replace('"left_logged_action_total":0,', '"left_logged_action_total":0.0,')
    assert.notEqual(decimalWire, originalWire)
    assert.deepEqual(JSON.parse(decimalWire), JSON.parse(originalWire))
    for (const refusal of [
      () => replyReport(original, 'application/json'),
      () => replyReport(attachment(projection, '0'.repeat(64))),
      () => replyReport(attachment({ ...projection, project_revision: 2 })),
      () => replyReport(attachment(altered)),
      () => replyReport(Buffer.from(decimalWire, 'ascii')),
      () => replyReport(original, media, { 'Content-Length': '524289' }),
      () => replyReport(new Uint8Array(524289)),
      () => replyReport(Buffer.from('{"version":1,"version":1}')),
      () => replyReport(new Uint8Array([0xff]))
    ]) {
      nextAttachment = refusal
      const count = calls.length
      button().click()
      await waitFor(() => calls.length === count + 1 && !button().disabled &&
        feedback() === copyFor('en').experiments.invalidReply)
      assert.equal(blobs.length, 1); assert.equal(clicks.length, 1)
    }
    assert.deepEqual(revoked, ['blob:comparison-fixture'])
    assert.equal(root.querySelector('.cited-conclusion'), null)
    const beforeCitations = calls.length
    citationButton().click(); citationButton().click()
    await waitFor(() => citationDirection() === 'Comparison unavailable' && !citationButton().disabled)
    assert.equal(calls.length, beforeCitations + 1)
    assert.equal(calls.at(-1).headers.get('Accept'), citedMedia)
    assert.equal(calls.at(-1).options.body, calls[2].options.body)
    assert.deepEqual(citationRows(), [])

    input(root, '#experiment-pairwise-choice', '1'); await settle()
    assert.equal(citationDirection(), 'Changes in both directions')
    assert.deepEqual(citationRows().map(row => ({
      heading: row.querySelector('strong').textContent,
      run_id: row.querySelector('.citation-run').textContent,
      recording_revision: row.querySelector('.citation-revision').textContent,
      value: row.querySelector('.citation-value').textContent
    })), citations.map(citation => ({
      heading: citation.platform + ' · ' + copyFor('en').experiments.loggedTotal,
      run_id: citation.run_id, recording_revision: citation.recording_revision, value: String(citation.value)
    })))
    assert.equal(calls.length, beforeCitations + 1)

    const substituted = structuredClone(citedProjection)
    substituted.pairs[1].conclusion.citations[0].recording_revision = members[2].recording.recording_revision
    for (const refusal of [
      () => replyReport(attachment(substituted), citedMedia),
      () => replyReport(original, citedMedia)
    ]) {
      nextCited = refusal
      const before = calls.length
      citationButton().click()
      await waitFor(() => calls.length === before + 1 && !citationButton().disabled &&
        root.querySelector('.citation-feedback')?.textContent === copyFor('en').experiments.invalidReply)
      assert.equal(root.querySelector('.cited-conclusion'), null)
      assert.equal(blobs.length, 1); assert.equal(clicks.length, 1)
    }

    let releaseCited
    nextCited = () => new Promise(resolve => { releaseCited = resolve })
    const beforeCancel = calls.length
    citationButton().click(); await waitFor(() => releaseCited)
    clickText(root, copyFor('en').cancel)
    await waitFor(() => calls.at(-1).options.signal.aborted)
    releaseCited(replyReport(attachment(citedProjection), citedMedia))
    await waitFor(() => !citationButton().disabled &&
      root.querySelector('.citation-feedback')?.textContent === copyFor('en').experiments.cancelled)
    assert.equal(calls.length, beforeCancel + 1)
    assert.equal(root.querySelector('.cited-conclusion'), null)
    assert.equal(blobs.length, 1); assert.equal(clicks.length, 1)

    const citedBytes = attachment(citedProjection)
    nextCited = () => replyReport(citedBytes, citedMedia)
    const beforeCitedDownload = calls.length
    citedDownloadButton().focus(); citedDownloadButton().click(); citedDownloadButton().click()
    await waitFor(() => feedback() === copyFor('en').exports.requested && !citedDownloadButton().disabled)
    assert.equal(calls.length, beforeCitedDownload + 1)
    assert.deepEqual(checks, [4, calls.length])
    assert.equal(calls.at(-1).headers.get('Accept'), citedMedia)
    assert.equal(calls.at(-1).options.body, calls[2].options.body)
    assert.deepEqual(clicks.at(-1), { href: 'blob:comparison-fixture', filename: 'nexaweave-cited-comparison-report.json' })
    assert.equal(blobs.length, 2); assert.equal(clicks.length, 2)
    assert.equal(blobs[1].type, citedMedia)
    assert.deepEqual(Buffer.from(await blobs[1].arrayBuffer()), citedBytes)
    assert.equal(document.activeElement, citedDownloadButton())

    nextCited = () => replyReport(attachment(substituted), citedMedia)
    citedDownloadButton().click()
    await waitFor(() => feedback() === copyFor('en').experiments.invalidReply && !citedDownloadButton().disabled)
    assert.equal(blobs.length, 2); assert.equal(clicks.length, 2)

    let releaseCitedDownload
    nextCited = () => new Promise(resolve => { releaseCitedDownload = resolve })
    citedDownloadButton().click()
    await waitFor(() => releaseCitedDownload)
    clickText(root, copyFor('en').cancel)
    await waitFor(() => calls.at(-1).options.signal.aborted)
    releaseCitedDownload(replyReport(citedBytes, citedMedia))
    await waitFor(() => feedback() === copyFor('en').experiments.cancelled && !citedDownloadButton().disabled)
    assert.equal(blobs.length, 2); assert.equal(clicks.length, 2)

    for (const action of ['cancel', 'disconnect']) {
      let release
      nextAttachment = () => new Promise(resolve => { release = resolve })
      const count = calls.length
      button().click()
      await waitFor(() => release)
      clickText(root, copyFor('en')[action])
      await waitFor(() => calls.at(-1).options.signal.aborted)
      release(replyReport())
      await settle()
      assert.equal(calls.length, count + 1)
      assert.equal(blobs.length, 2); assert.equal(clicks.length, 2)
      if (action === 'cancel') await waitFor(() => feedback() === copyFor('en').experiments.cancelled && !button().disabled)
      else assert.equal(button(), null)
    }
  } finally {
    mounted.cleanup()
    globalThis.fetch = previousFetch
    URL.createObjectURL = priorCreate; URL.revokeObjectURL = priorRevoke
    dom.window.HTMLAnchorElement.prototype.click = priorClick
  }
})
test('actual route checks reader access before each dossier export and cleans URL on request, disconnect, denial and unmount', async () => {
  for (const lifecycle of ['request', 'disconnect', 'authorization', 'unmount']) {
    const previousFetch = globalThis.fetch, priorCreate = URL.createObjectURL, priorRevoke = URL.revokeObjectURL, priorClick = dom.window.HTMLAnchorElement.prototype.click
    const calls = [], checks = [], blobs = [], clicks = [], revoked = []; let pending, pendingSignal
    globalThis.fetch = async (url, options) => {
      if (url.endsWith('/api/projects/binding')) {
        checks.push(clicks.length)
        return bindingReply(url, options, 'test-token', uuid)
      }
      calls.push({ url, options })
      if (calls.length === 1) return response(graphResult)
      if (calls.length === 2) return response(retainedExportDossier(JSON.parse(options.body)))
      if (lifecycle === 'authorization') return new Response('private secret', { status: 401 })
      pendingSignal = options.signal
      return new Promise(resolve => { pending = resolve })
    }
    URL.createObjectURL = blob => { blobs.push(blob); return `blob:route-${blobs.length}` }
    URL.revokeObjectURL = url => revoked.push(url)
    dom.window.HTMLAnchorElement.prototype.click = function () { clicks.push({ href: this.href, filename: this.download }) }
    const mounted = mount(workbench.component); let closed = false
    try {
      input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
      mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
      const radio = mounted.root.querySelector('input[value="dossier"]'); radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
      input(mounted.root, '#dossier-title', 'Retained evidence'); input(mounted.root, '#heading-0', 'Evidence'); input(mounted.root, '#query-0', '中')
      mounted.root.querySelector('.query-section form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
      assert.equal(calls.length, 2); assert.ok(calls[1].url.endsWith('/api/graph/dossier/graph_1'))
      assert.equal(blobs.length, 0); assert.equal(clicks.length, 0)
      const exports = mounted.root.querySelector('.dossier-export'); assert.ok(exports)
      exports.querySelector('button').click(); await waitForRoute(() => clicks.length === 1)
      assert.equal(clicks[0].filename, 'nexaweave-evidence-dossier.md'); assert.equal(calls.length, 2)
      assert.deepEqual(checks, [0])
      const mdBytes = new Uint8Array(await blobs[0].arrayBuffer())
      input(mounted.root, '#workbench-language', 'zh'); await settle()
      assert.equal(exports.querySelector('button').textContent, copyFor('zh').exports.markdown)
      assert.equal(clicks.length, 1); assert.equal(calls.length, 2); assert.deepEqual(checks, [0])
      exports.querySelectorAll('button')[1].click(); await settle()
      assert.equal(clicks.length, 1)
      assert.deepEqual(checks, [0])
      assert.equal(exports.querySelector('.queue-send').disabled, true)
      await new Promise(resolve => setTimeout(resolve, 1050))
      await settle()
      assert.equal(clicks.length, 1)
      assert.deepEqual(checks, [0])
      assert.deepEqual(revoked, ['blob:route-1'])
      exports.querySelector('.queue-send').click()
      await waitForRoute(() => clicks.length === 2)
      assert.equal(clicks[1].filename, 'nexaweave-evidence-dossier.json'); assert.equal(calls.length, 2)
      assert.deepEqual(checks, [0, 1])
      const dto = JSON.parse(await blobs[1].text()); assert.deepEqual(mdBytes, new TextEncoder().encode(dto.markdown))
      assert.deepEqual(revoked, ['blob:route-1'])
      if (lifecycle === 'disconnect') [...mounted.root.querySelectorAll('button')].find(b => b.textContent === copyFor('zh').disconnect).click()
      else if (lifecycle === 'unmount') { mounted.cleanup(); closed = true }
      else mounted.root.querySelector('.query-section form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
      await settle()
      assert.deepEqual(revoked, ['blob:route-1', 'blob:route-2'])
      assert.equal(mounted.root.querySelector('.dossier-export'), null)
      assert.equal(mounted.root.textContent.includes(copyFor('zh').exports.requested), false)
      assert.equal(clicks.length, 2)
      if (lifecycle === 'request') {
        assert.equal(calls.length, 3); mounted.cleanup(); closed = true; assert.equal(pendingSignal.aborted, true)
        pending(response(retainedExportDossier(JSON.parse(calls[2].options.body)))); await settle(); assert.equal(clicks.length, 2)
      } else if (lifecycle === 'authorization') {
        assert.equal(calls.length, 3); assert.equal(mounted.root.querySelector('.graph-overview'), null)
        assert.ok(!mounted.root.textContent.includes('private secret'))
      } else assert.equal(calls.length, 2)
    } finally {
      if (!closed) mounted.cleanup()
      globalThis.fetch = previousFetch; URL.createObjectURL = priorCreate; URL.revokeObjectURL = priorRevoke; dom.window.HTMLAnchorElement.prototype.click = priorClick
    }
  }
})
