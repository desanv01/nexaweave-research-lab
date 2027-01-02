// Actual Vue SFC compilation/mount regression sources, not browser acceptance.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { copyFor, workbenchCopy } from '../src/i18n/workbench.js'
import { sourceRevisionRecoveryCopyFor } from '../src/i18n/sourceRevisionRecovery.js'
import { sha256 } from '../src/api/sourceLibrary.js'
Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true })
// Track actual WebCrypto work; a fixed sleep cannot prove async admission ended.
const pendingDigests = new Set(), actualDigest = webcrypto.subtle.digest.bind(webcrypto.subtle)
webcrypto.subtle.digest = (...args) => {
  const work = actualDigest(...args); pendingDigests.add(work)
  return work.finally(() => pendingDigests.delete(work))
}
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = name === 'window' ? dom.window : dom.window[name]
globalThis.localStorage = dom.window.localStorage
const { createApp, nextTick, h, reactive } = await import('vue')
const localeFiles = Object.fromEntries(['en', 'zh', 'ms'].map(key => [`../../../locales/${key}.json`, { default: JSON.parse(readFileSync(new URL(`../../locales/${key}.json`, import.meta.url), 'utf8')) }]))
let localeSource = readFileSync(new URL('../src/i18n/index.js', import.meta.url), 'utf8')
localeSource = localeSource.replace(/import languages from [^\n]+/, `const languages = ${readFileSync(new URL('../../locales/languages.json', import.meta.url), 'utf8')}`)
localeSource = localeSource.replace(/import\.meta\.glob\([^\n]+\)/, JSON.stringify(localeFiles)).replace(/from (['"])(vue|vue-i18n)\1/g, (_m, _q, name) => `from ${JSON.stringify(import.meta.resolve(name))}`)
const localeUrl = `data:text/javascript;base64,${Buffer.from(localeSource).toString('base64')}`, sharedLocale = await import(localeUrl)
async function compile(path, replacements = {}) {
  if (path.endsWith('/ResearchWorkbench.vue')) replacements['../components/workbench/AllowanceReview.js'] =
    new URL('./allowance-render-fixture.mjs', import.meta.url).href
  const file = new URL(path, import.meta.url), { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: path, inlineTemplate: true, genDefaultAs: '__component' })
  let code = compiled.content.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`)
  code = code.replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_match, _quote, relative) => `from ${JSON.stringify(replacements[relative] || new URL(relative, file).href)}`)
  const url = `data:text/javascript;base64,${Buffer.from(`${code}\nexport default __component`).toString('base64')}`
  return { component: (await import(url)).default, url }
}
const sources = await compile('../src/components/workbench/SourceLibrary.vue')
const dossierExport = await compile('../src/components/workbench/DossierExport.vue')
const evidence = await compile('../src/components/workbench/EvidenceResults.vue', { './DossierExport.vue': dossierExport.url })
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
const route = await compile('../src/views/ResearchWorkbench.vue', { '../components/workbench/InvestigationPanel.vue': investigation.url, '../components/workbench/TwoHopResearch.vue': twoHop.url, '../i18n/index.js': localeUrl, '../components/workbench/SourceLibrary.vue': sources.url, '../components/workbench/EvidenceResults.vue': evidence.url, '../components/workbench/SourceIngestion.vue': ingestion.url, '../components/workbench/ExperimentComparison.vue': experiments.url, '../components/workbench/PopulationWorkbench.vue': population.url, '../components/workbench/SimulationPreparation.vue': preparation.url, '../components/workbench/NativeLaunch.vue': nativeLaunch.url, '../components/workbench/NativeObservations.vue': nativeObservations.url, '../components/workbench/ConnectedReports.vue': connectedReports.url, '../components/workbench/ConnectedFollowup.vue': connectedFollowup.url })
function mount(component, initial = {}) {
  if (component === route.component) sharedLocale.setUiLocale('en')
  const props = reactive(initial), root = document.createElement('div'); document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) })
  app.use(sharedLocale.default)
  app.component('RouterLink', { props: ['to'], setup: (p, { slots }) => () => h('a', { href: p.to }, slots.default?.()) })
  app.mount(root)
  return { root, props, cleanup() { app.unmount(); root.remove() } }
}
async function settle() { for (let i = 0; i < 16; i++) { await Promise.resolve(); await nextTick() } }
async function cryptoSettle() {
  const deadline = Date.now() + 2000
  await settle()
  while (pendingDigests.size) {
    const left = deadline - Date.now()
    assert.ok(left > 0, 'bounded WebCrypto admission did not complete')
    let timer
    try {
      await Promise.race([Promise.all([...pendingDigests]), new Promise((_resolve, reject) => {
        timer = setTimeout(() => reject(new Error('bounded WebCrypto admission did not complete')), left)
      })])
    } finally { clearTimeout(timer) }
    await settle()
  }
}
function input(root, selector, value) { const el = root.querySelector(selector); el.value = value; el.dispatchEvent(new dom.window.Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })) }
function button(root, text) { return [...root.querySelectorAll('button')].find(b => b.textContent === text) }
const cp = copyFor('en').sources, enc = new TextEncoder(), revision = '11111111-1111-4111-8111-111111111111', project = '22222222-2222-4222-8222-222222222222'
const malicious = '<img src=x onerror=alert(1)> 中😀 https://evil.test'
test('source selection emits only explicit successful inspection and clears on close and reset', async () => {
  const seen = [], data = await item()
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', onInspected: value => seen.push(value), methods: { list: async () => library([data.source]), get: async () => data } })
  try {
    assert.equal(seen.length, 0)
    button(mounted.root, cp.load).click(); await settle(); assert.equal(seen.length, 0)
    mounted.root.querySelector('.source-list button').click(); await settle(); assert.equal(seen.at(-1).source.source_revision, revision)
    mounted.root.querySelector('#source-inspector > button').click(); await settle(); assert.equal(seen.at(-1), null)
    mounted.root.querySelector('.source-list button').click(); await settle(); assert.equal(seen.at(-1).source.source_revision, revision)
    mounted.props.resetVersion++; await settle(); assert.equal(seen.at(-1), null)
  } finally { mounted.cleanup() }
})
const flags = { schema_version: 1, binary_retained: false, graph_ingestion_executed: false }
function library(sources = [], has_more = false) { return { ...flags, sources, has_more, window_limit: 20 } }
async function item() {
  const text = '\uFEFF' + malicious, points = Array.from(text)
  return { ...flags, source: { project_id: project, source_revision: revision, source_name: '<script>source</script>', text_sha256: await sha256(enc.encode(text)), byte_length: enc.encode(text).length, codepoint_length: points.length, recorded_at: '2026-10-02T00:00:00Z' }, text, offset_unit: 'unicode_codepoint', passages: await Promise.all([[2, 12], [0, 8]].map(async ([start, end], i) => ({ evidence_id: `33333333-3333-5333-8333-${String(i).padStart(12, '0')}`, start, end, page: null, excerpt_sha256: await sha256(enc.encode(points.slice(start, end).join(''))) }))) }
}
test('EN/ZH/MS source keys are complete; initial empty/loading/window states are truthful', async () => {
  for (const locale of ['zh', 'ms']) assert.deepEqual(Object.keys(workbenchCopy[locale].sources).sort(), Object.keys(cp).sort())
  let loads = 0
  const mounted = mount(sources.component, { connected: true, busy: false, resetVersion: 0, locale: 'en', methods: { list: async () => { loads++; return library() } } })
  try {
    assert.equal(loads, 0); assert.ok(!mounted.root.textContent.includes(cp.empty))
    button(mounted.root, cp.load).click(); await settle()
    assert.equal(loads, 1); assert.ok(mounted.root.textContent.includes(cp.empty)); assert.ok(mounted.root.textContent.includes(cp.stale))
    mounted.props.locale = 'ms'; await settle(); assert.ok(mounted.root.textContent.includes(copyFor('ms').sources.empty))
    mounted.props.connected = false; await settle(); assert.equal(mounted.root.querySelector('.source-window'), null)
    assert.ok(button(mounted.root, copyFor('ms').sources.load).disabled)
  } finally { mounted.cleanup() }
})

test('original-PDF controls are explicit and localized without replacing V1 retain', async () => {
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: {} })
  try {
    assert.ok(mounted.root.textContent.includes(cp.originalTitle))
    assert.ok(button(mounted.root, cp.originalLookup).disabled)
    for (const locale of ['zh', 'ms']) {
      mounted.props.locale = locale; await settle()
      assert.ok(mounted.root.textContent.includes(copyFor(locale).sources.originalNotice))
    }
    assert.ok(mounted.root.querySelector('.source-form button[type="submit"]'))
  } finally { mounted.cleanup() }
})
test('edition selection stays in the reader and moves to the original field without dispatching a request', async () => {
  const data = await item()
  const later = { ...data.source, source_revision: 'aaaa1111-1111-4111-8111-111111111111', recorded_at: '2030-01-01T00:00:00Z' }
  const calls = []
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: {
    list: async () => library([later, data.source]), get: async () => data,
    originalMetadata: request => calls.push(request),
  } })
  const find = selector => mounted.root.querySelector(selector)
  try {
    button(mounted.root, cp.load).click(); await settle()
    const trigger = find('.source-list li:last-child button')
    trigger.click(); await settle()
    const reader = find('.source-reader')
    assert.equal(reader.querySelector('.source-window + #source-inspector'), find('#source-inspector'))
    assert.ok(reader.contains(trigger))
    assert.equal(trigger.getAttribute('aria-current'), 'true')
    assert.equal(reader.querySelector('.source-form,.prepared'), null)
    const original = find('#source-original-revision')
    assert.equal(original.closest('.source-form').parentElement, reader.parentElement)
    assert.equal(reader.nextElementSibling, original.closest('.original-file'))
    assert.equal(find('.edition-line time').dateTime, data.source.recorded_at)
    assert.equal(find('.edition-details').open, false)
    assert.ok(find('.edition-details').textContent.includes(data.source.text_sha256))
    for (const locale of ['en', 'zh', 'ms']) {
      mounted.props.locale = locale
      await settle()
      const shortcut = find('.edition-actions button')
      assert.equal(find('.edition-warning').textContent, sourceRevisionRecoveryCopyFor(locale).newerName)
      assert.ok(shortcut.textContent.trim())
      shortcut.click()
      await settle()
      assert.equal(document.activeElement, original)
      assert.equal(original.value, revision)
      assert.equal(find('.original-file button').disabled, false)
    }
    assert.deepEqual(calls, [])
    find('#source-inspector > button').click(); await settle()
    assert.equal(document.activeElement, trigger)
    assert.equal(trigger.getAttribute('aria-current'), null)
    assert.equal(original.value, revision)
  } finally { mounted.cleanup() }
})

test('actual source inspection uses literal text, stored declaration order and codepoint excerpts with focus return', async () => {
  const data = await item(); let requests = []
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: { list: async () => library([data.source]), get: async p => { requests.push(p); return data } } })
  try {
    button(mounted.root, cp.load).click(); await settle()
    mounted.root.querySelector('.source-list button').click(); await settle()
    assert.deepEqual(requests, [{ source_revision: revision, project_id: project }])
    assert.equal(document.activeElement.id, 'source-inspector')
    assert.ok(mounted.root.querySelector('.source-inspector .notice').textContent.includes(cp.v1ViewNotice))
    assert.ok(!mounted.root.querySelector('.source-inspector .notice').textContent.includes(cp.flags))
    assert.equal(mounted.root.querySelector('.exact-text').textContent, data.text)
    const passageButtons = [...mounted.root.querySelectorAll('.source-inspector ol button')]
    assert.ok(passageButtons[0].textContent.startsWith('2–12')); assert.ok(passageButtons[1].textContent.startsWith('0–8'))
    passageButtons[1].click(); await settle()
    assert.equal(document.activeElement.id, 'source-excerpt')
    assert.equal(mounted.root.querySelector('.excerpt-text').textContent, Array.from(data.text).slice(0, 8).join(''))
    mounted.root.querySelector('#source-excerpt').dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await settle()
    assert.equal(document.activeElement, passageButtons[1])
    assert.equal(mounted.root.querySelector('img,script,a'), null)
  } finally { mounted.cleanup() }
})
test('prepared UUID is reviewed once; uncertain retention is never retried and explicit GET reconciles exact attempt', async () => {
  let posted, posts = 0, gets = 0
  const methods = { retain: async p => { posted = p; posts++; throw { code: 'outcome_unknown' } }, get: async p => {
    gets++; assert.equal(p.source_revision, posted.source_revision)
    return { ...flags, source: { project_id: project, source_revision: posted.source_revision, source_name: posted.source_name, text_sha256: posted.input_sha256, byte_length: enc.encode(posted.content).length, codepoint_length: Array.from(posted.content).length, recorded_at: '2026-10-02T00:00:00Z' }, text: posted.content, offset_unit: 'unicode_codepoint', passages: [] }
  } }
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods })
  try {
    input(mounted.root, '#source-name', 'Exact 中'); input(mounted.root, '#source-text', '\uFEFF中😀'); await settle()
    mounted.root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await cryptoSettle()
    assert.equal(posts, 0)
    const reviewed = mounted.root.querySelector('.prepared').textContent
    button(mounted.root, cp.retain).click(); await cryptoSettle()
    assert.equal(posts, 1); assert.ok(reviewed.includes(posted.source_revision)); assert.ok(reviewed.includes(posted.input_sha256))
    assert.equal(mounted.root.querySelector('.prepared'), null); assert.ok(mounted.root.textContent.includes(cp.unknown))
    assert.equal(mounted.root.querySelector('#source-text').value, '')
    await settle(); assert.equal(posts, 1); assert.equal(gets, 0)
    button(mounted.root, cp.inspectAttempt).click(); await settle()
    assert.equal(gets, 1); assert.equal(posts, 1)
    assert.ok(mounted.root.textContent.includes(cp.noPassages)); assert.equal(mounted.root.querySelector('.source-form fieldset').disabled, false)
  } finally { mounted.cleanup() }
})
for (const mode of ['matching', 'empty', 'denied', 'late', 'offline', 'foreign']) {
  test('a confirmed write stays independent of the next source window: ' + mode, async () => {
    let resolve, source, posts = 0, reads = 0
    const catalogs = []
    const methods = {
      retain: async payload => {
        posts++
        source = { project_id: project, source_revision: payload.source_revision, source_name: payload.source_name,
          text_sha256: payload.input_sha256, byte_length: 5, codepoint_length: 5, recorded_at: '2026-10-02T00:00:00Z' }
        return { ...flags, source, offset_unit: 'unicode_codepoint', passages: [], extraction: { format: 'text', input_sha256: payload.input_sha256 } }
      },
      list: () => ++reads === 1 ? library() : new Promise((yes, no) => {
        resolve = () => {
          if (mode === 'offline' || mode === 'denied') return no({ code: mode === 'offline' ? 'source_unavailable' : 'source_denied' })
          yes(library(mode === 'empty' ? [] : [mode === 'foreign' ? { ...source, project_id: revision } : source]))
        }
      })
    }
    const host = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods, onCatalog: rows => catalogs.push(rows) })
    const root = host.root
    try {
      button(root, cp.load).click(); await settle()
      assert.ok(root.textContent.includes(cp.empty))
      input(root, '#source-name', 'Corrected'); input(root, '#source-text', 'exact'); await settle()
      root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await cryptoSettle()
      button(root, cp.retain).click(); await settle()
      assert.ok(root.querySelector('.saved-edition').textContent.includes('Corrected'))
      assert.ok(!root.textContent.includes(cp.empty))
      if (mode === 'late') { host.props.resetVersion++; await settle() }
      resolve(); await settle()
      assert.equal(posts, 1); assert.equal(reads, 2)
      assert.equal(Boolean(root.querySelector('.receipt')), !['denied', 'late'].includes(mode))
      assert.equal(Boolean(root.querySelector('.source-list [aria-current="true"]')), mode === 'matching')
      assert.equal(catalogs.at(-1)?.length || 0, mode === 'matching' ? 1 : 0)
      assert.ok(!root.textContent.includes(cp.empty))
    } finally { host.cleanup() }
  })
}
test('successful receipt is distinct from graph evidence and never starts any extra request', async () => {
  let posts = 0
  const methods = { retain: async p => { posts++; return { ...flags, source: { project_id: project, source_revision: p.source_revision, source_name: p.source_name, text_sha256: p.input_sha256, byte_length: 5, codepoint_length: 5, recorded_at: '2026-10-02T00:00:00Z' }, offset_unit: 'unicode_codepoint', passages: [], extraction: { format: 'text', input_sha256: p.input_sha256 } } } }
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods })
  try {
    input(mounted.root, '#source-name', 'Name'); input(mounted.root, '#source-text', 'exact'); await settle()
    mounted.root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await cryptoSettle()
    button(mounted.root, cp.retain).click(); await settle()
    assert.equal(posts, 1); assert.ok(mounted.root.querySelector('.receipt').textContent.includes(cp.flags)); assert.ok(mounted.root.textContent.includes(cp.noGraph))
    assert.ok(mounted.root.textContent.includes(cp.textExtraction)); assert.equal(mounted.root.querySelector('.source-inspector'), null)
  } finally { mounted.cleanup() }
})
test('disconnect/reset and unmount prevent late completion from repopulating source drafts or results', async () => {
  let resolve
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: { list: () => new Promise(r => { resolve = r }) } })
  input(mounted.root, '#source-name', 'Private'); input(mounted.root, '#source-text', 'Private body'); await settle()
  button(mounted.root, cp.load).click(); await settle()
  mounted.props.connected = false; mounted.props.resetVersion++; await settle()
  resolve(library([(await item()).source])); await settle()
  assert.equal(mounted.root.querySelector('.source-window'), null); assert.equal(mounted.root.querySelector('#source-name').value, ''); assert.equal(mounted.root.querySelector('#source-text').value, '')
  mounted.cleanup()
})
test('real shared route: source404 leaves research usable; nonJSON401 clears source and graph private state', async () => {
  const previousFetch = globalThis.fetch; let count = 0
  const graph = { graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 }
  globalThis.fetch = async () => {
    count++
    if (count === 1) return new Response(JSON.stringify({ success: true, data: graph }), { headers: { 'Content-Type': 'application/json' } })
    if (count === 2) return new Response('<html>private unavailable</html>', { status: 404 })
    return new Response('secret token traceback', { status: 401 })
  }
  const mounted = mount(route.component)
  try {
    input(mounted.root, '#graph-id', 'graph_1'); input(mounted.root, '#bearer-token', 'test-token')
    mounted.root.querySelector('.connection-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    button(mounted.root, cp.load).click(); await settle()
    assert.ok(mounted.root.textContent.includes(cp.unavailable)); assert.equal(mounted.root.querySelector('.query-section fieldset').disabled, false)
    input(mounted.root, '#source-name', 'Private'); input(mounted.root, '#source-text', 'Private body'); await settle()
    button(mounted.root, cp.load).click(); await settle()
    assert.equal(mounted.root.querySelector('.graph-overview'), null); assert.equal(mounted.root.querySelector('#source-name').value, ''); assert.equal(mounted.root.querySelector('#source-text').value, '')
    assert.equal(mounted.root.querySelector('.query-section fieldset').disabled, true)
    assert.ok(!mounted.root.textContent.includes('secret token traceback')); assert.equal(mounted.root.querySelector('#bearer-token').value, '')
  } finally { mounted.cleanup(); globalThis.fetch = previousFetch }
})
test('native controls have visible labels and source layout rules remain bounded; browser measurements belong to Main', async () => {
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: {} })
  try {
    for (const id of ['source-name', 'source-text']) assert.ok(mounted.root.querySelector(`label[for="${id}"]`))
    for (const b of mounted.root.querySelectorAll('button')) assert.ok(['button', 'submit'].includes(b.getAttribute('type')))
  } finally { mounted.cleanup() }
  const source = readFileSync(new URL('../src/components/workbench/SourceLibrary.vue', import.meta.url), 'utf8')
  assert.ok(source.includes('min-height:44px')); assert.ok(source.includes(':focus-visible')); assert.ok(source.includes('minmax(0,1fr)')); assert.ok(source.includes('prefers-reduced-motion'))
  assert.ok(!source.includes('v-html')); assert.ok(!source.includes('localStorage')); assert.ok(!source.includes('sessionStorage'))
})
test('source_denied renders fixed localized copy without server-provided text', async () => {
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: { list: async () => { throw { code: 'source_denied', message: 'private token traceback' } } } })
  try {
    button(mounted.root, cp.load).click(); await settle()
    assert.equal(mounted.root.querySelector('.source-feedback').textContent, cp.denied)
    assert.ok(!mounted.root.textContent.includes('private token traceback'))
    for (const locale of ['zh', 'ms']) {
      mounted.props.locale = locale; await settle()
      assert.equal(mounted.root.querySelector('.source-feedback').textContent, copyFor(locale).sources.denied)
    }
  } finally { mounted.cleanup() }
})

test('P04 real SFC PDF chooser prepares locally, retains once, then explicitly inspects page evidence', async () => {
  let posted, posts = 0, gets = 0; const seen = [], text = '中😀\n\n\n\n\uFEFF'
  const methods = { retain: async p => {
    posted = p; posts++
    return { ...flags, source: { project_id: project, source_revision: p.source_revision, source_name: p.source_name, text_sha256: await sha256(enc.encode(text)), byte_length: enc.encode(text).length, codepoint_length: Array.from(text).length, recorded_at: '2026-10-03T00:00:00Z' }, passages: [{ evidence_id: revision, start: 0, end: 2, page: 1, excerpt_sha256: await sha256(enc.encode('中😀')) }], extraction: { format: 'pdf', input_sha256: p.input_sha256, page_count: 3, empty_page_count: 1, declared_passage_count: 2, pages: [{ page: 1, start: 0, end: 2, empty: false }, { page: 2, start: 4, end: 4, empty: true }, { page: 3, start: 6, end: 7, empty: false }] } }
  }, get: async () => { gets++; return { ...flags, source: { project_id: project, source_revision: posted.source_revision, source_name: posted.source_name, text_sha256: await sha256(enc.encode(text)), codepoint_length: Array.from(text).length }, text, passages: [{ evidence_id: revision, start: 0, end: 2, page: 1, excerpt_sha256: await sha256(enc.encode('中😀')) }] } } }
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods, onInspected: value => seen.push(value) })
  try {
    input(mounted.root, '#source-name', '<script>PDF 中😀</script>')
    const radio = mounted.root.querySelector('input[value="file"]'); radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    const chooser = mounted.root.querySelector('#source-file'), bytes = enc.encode('%PDF-1.7\n%%EOF\n')
    assert.equal(chooser.accept, '.txt,.md,.docx,.pdf')
    Object.defineProperty(chooser, 'files', { configurable: true, value: [{ name: '<img src=x>.pdf', size: bytes.length, arrayBuffer: async () => bytes.buffer }] })
    chooser.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    mounted.root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await cryptoSettle()
    assert.equal(posts, 0); assert.equal(gets, 0); assert.equal(seen.length, 0)
    assert.ok(mounted.root.querySelector('.prepared').textContent.includes(cp.pdfPrepare)); assert.ok(mounted.root.querySelector('.prepared').textContent.includes('<img src=x>.pdf'))
    button(mounted.root, cp.retain).click(); await cryptoSettle()
    assert.equal(posts, 1); assert.equal(gets, 0); assert.equal(mounted.root.querySelector('.source-inspector'), null)
    assert.ok(mounted.root.querySelector('.pdf-summary').textContent.includes(cp.emptyPages)); assert.ok(mounted.root.textContent.includes(cp.pdfExtraction))
    assert.equal(mounted.root.querySelector('img,script'), null); assert.equal(chooser.value, '')
    button(mounted.root, cp.inspectAttempt).click(); await cryptoSettle()
    assert.equal(gets, 1); assert.equal(posts, 1); assert.equal(seen.at(-1).text, text)
    const passage = mounted.root.querySelector('.source-inspector ol button'); assert.ok(passage.textContent.includes(cp.page + ' 1'))
    passage.click(); await settle(); assert.equal(mounted.root.querySelector('.excerpt-text').textContent, '中😀')
    for (const locale of ['zh', 'ms']) { mounted.props.locale = locale; await settle(); assert.ok(mounted.root.textContent.includes(copyFor(locale).sources.pdfExtraction)); assert.equal(posts, 1) }
    mounted.props.resetVersion++; await settle(); assert.equal(mounted.root.querySelector('.receipt'), null); assert.equal(mounted.root.querySelector('.attempt'), null); assert.equal(seen.at(-1), null)
  } finally { mounted.cleanup() }
})
test('P05 late PDF preparation after auth-reset cannot restore private selection or POST', async () => {
  let resolve, posts = 0
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: { retain: async () => { posts++ } } })
  try {
    input(mounted.root, '#source-name', 'private PDF')
    const radio = mounted.root.querySelector('input[value="file"]'); radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    const chooser = mounted.root.querySelector('#source-file'), bytes = enc.encode('%PDF-1.7\n%%EOF')
    Object.defineProperty(chooser, 'files', { configurable: true, value: [{ name: 'private.pdf', size: bytes.length, arrayBuffer: () => new Promise(r => { resolve = r }) }] })
    chooser.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    mounted.root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })); await settle()
    mounted.props.connected = false; await settle(); resolve(bytes.buffer); await cryptoSettle()
    assert.equal(mounted.root.querySelector('.prepared'), null); assert.equal(mounted.root.querySelector('#source-name').value, ''); assert.equal(posts, 0)
  } finally { mounted.cleanup() }
})

test('P08 PDF prepared review is invalidated by edits and discard before submission', async () => {
  let posts = 0
  const mounted = mount(sources.component, { connected: true, resetVersion: 0, locale: 'en', methods: { retain: async () => { posts++ } } })
  try {
    input(mounted.root, '#source-name', 'PDF')
    const radio = mounted.root.querySelector('input[value="file"]'); radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    const chooser = mounted.root.querySelector('#source-file'), bytes = enc.encode('%PDF-1.7\n%%EOF')
    Object.defineProperty(chooser, 'files', { configurable: true, value: [{ name: 'x.pdf', size: bytes.length, arrayBuffer: async () => bytes.buffer }] })
    chooser.dispatchEvent(new dom.window.Event('change', { bubbles: true })); await settle()
    const prepareForm = () => mounted.root.querySelector('form.source-form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
    prepareForm(); await cryptoSettle(); assert.ok(mounted.root.querySelector('.prepared'))
    input(mounted.root, '#source-name', 'Edited'); await settle(); assert.equal(mounted.root.querySelector('.prepared'), null)
    prepareForm(); await cryptoSettle(); assert.ok(mounted.root.querySelector('.prepared'))
    button(mounted.root, cp.discard).click(); await settle(); assert.equal(mounted.root.querySelector('.prepared'), null); assert.equal(mounted.root.querySelector('#source-name').value, ''); assert.equal(posts, 0)
  } finally { mounted.cleanup() }
})
