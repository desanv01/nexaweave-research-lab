import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { webcrypto, createHash } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { preparationCopy, preparationCopyFor } from '../src/i18n/simulationPreparation.js'
import { createWorkbenchClient } from '../src/api/workbench.js'
globalThis.crypto ||= webcrypto
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = name === 'window' ? dom.window : dom.window[name]
const { createApp, nextTick, h, reactive } = await import('vue')
const { allowanceGate } = await import('../src/components/workbench/AllowanceReview.js')
const { mockSpendingGate } = await import('./allowance-render-fixture.mjs')
const file = new URL('../src/components/workbench/SimulationPreparation.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const compiled = compileScript(descriptor, { id: 'preparation', inlineTemplate: true, genDefaultAs: '__component' })
let code = compiled.content.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`)
code = code.replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_m, _q, relative) => `from ${JSON.stringify(new URL(relative, file).href)}`)
const component = (await import(`data:text/javascript;base64,${Buffer.from(code + '\nexport default __component').toString('base64')}`)).default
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
  const app = createApp({ setup: () => () => h(component, props) }); app.provide(allowanceGate, mockSpendingGate)
  app.mount(root)
  return { props, root, cleanup() { app.unmount(); root.remove() } }
}
async function settle() { for (let i = 0; i < 20; i++) { await new Promise(resolve => setTimeout(resolve, 0)); await nextTick() } }
function input(root, selector, value) { const node = root.querySelector(selector); node.value = value; node.dispatchEvent(new dom.window.Event('input', { bubbles: true })) }
function submit(root) { root.querySelector('form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })) }
function begin(root) { input(root, '#preparation-requirement', 'Study responses 中😀'); submit(root) }

test('a lost plan reply reuses one review identity until the inputs change', async () => {
  const ids = []
  const { root, cleanup } = mount({ methods: { plan: async p => {
    ids.push(p.operation_id)
    if (ids.length <= 2) throw { code: 'timeout' }
    return planned(p)
  } } })
  try {
    begin(root); await settle()
    submit(root); await settle()
    input(root, '#preparation-requirement', 'Review revised evidence')
    submit(root); await settle()
    assert.equal(ids.length, 3)
    assert.equal(ids[0], ids[1])
    assert.notEqual(ids[1], ids[2])
    assert.ok(root.querySelector('.start'))
  } finally { cleanup() }
})

const catalog = () => [source, ...[31, 32].map(n => ({ ...source, source_revision: uid(n), source_name: `Document ${n} <literal> 中😀` }))].map(clone)
function checked(root, revision) {
  const field = [...root.querySelectorAll('.preparation-source-checkbox')].find(node => node.value === revision)
  assert.ok(field); field.checked = !field.checked; field.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
}
function multiplePlan(payload, sources) {
  const value = planned(payload); value.schema_version = 2
  value.sources = sources.map(s => ({ source_revision: s.source_revision, source_name: s.source_name, source_sha256: s.text_sha256 }))
  value.plan_sha256 = producerPlanSha(value); return value
}

test('preparation explicitly selects same-project documents in catalog order and retains V1 default', async () => {
  const calls = [], selectedCatalog = [...catalog(), clone(catalog()[1]), { ...source, source_revision: uid(99), project_id: uid(99) }]
  const m = mount({ sourceCatalog: selectedCatalog, methods: { plan: async (p, s) => {
    calls.push({ payload: clone(p), sources: clone(s) }); return p.schema_version === 2 ? multiplePlan(p, s) : planned(p)
  } } })
  try {
    assert.deepEqual([...m.root.querySelectorAll('.preparation-source-checkbox')].map(n => n.value), [uid(31), uid(32)])
    assert.ok([...m.root.querySelectorAll('.preparation-source-checkbox')].every(n => !n.checked && n.closest('label')))
    assert.equal(calls.length, 0); begin(m.root); await settle()
    assert.equal(calls[0].payload.schema_version, 1); assert.equal(Array.isArray(calls[0].sources), false)
    // Separate user events let Vue refresh each checkbox's array-model binding.
    checked(m.root, uid(32)); await nextTick()
    assert.deepEqual([...m.root.querySelectorAll('.preparation-source-checkbox')].filter(n => n.checked).map(n => n.value), [uid(32)])
    checked(m.root, uid(31)); await nextTick()
    assert.deepEqual([...m.root.querySelectorAll('.preparation-source-checkbox')].filter(n => n.checked).map(n => n.value), [uid(31), uid(32)])
    await settle(); assert.equal(m.root.querySelector('.start'), null); assert.equal(calls.length, 1)
    begin(m.root); await settle()
    assert.deepEqual(calls[1].payload.source_revisions, [uid(5), uid(31), uid(32)])
    assert.deepEqual(calls[1].sources, catalog())
    assert.deepEqual([...m.root.querySelectorAll('.frozen-sources li strong')].map(n => n.textContent), catalog().map(s => s.source_name))
    assert.equal(m.root.querySelector('img,script'), null)
    for (const locale of ['en', 'zh', 'ms']) { m.props.locale = locale; await settle(); assert.ok(m.root.textContent.includes(preparationCopyFor(locale).sourcesHint)) }
  } finally { m.cleanup() }
})

test('selected preparation passages invalidate only changed plans', async () => {
  const text = 'a😀雪b', byte_length = Buffer.byteLength(text)
  const sources = catalog().slice(0, 2).map(item => ({ ...item, byte_length }))
  const [anchor, extra] = sources
  const inspected = (source, id, page) => ({ source, text, passages: [{ evidence_id: id, start: 1, end: 3, page }] })
  const loads = [], reviews = [], starts = [], statuses = [], handoffs = []
  let known
  const m = mount({ source: anchor, inspected: inspected(anchor, uid(80), 2), sourceCatalog: sources,
    onReady: value => handoffs.push(value), methods: {
      sourceGet: async payload => { loads.push(payload); return inspected(extra, uid(81), null) },
      plan: async (payload, context) => {
        reviews.push({ payload, context })
        return known = payload.schema_version === 2 ? multiplePlan(payload, context) : planned(payload)
      },
      start: async identity => { starts.push(identity); return ready(known) },
      status: async identity => { statuses.push(identity); return ready(known) },
    },
  })
  try {
    const disclosure = m.root.querySelector('.preparation-passage-context')
    const start = () => m.root.querySelector('.start')
    const groups = () => [...m.root.querySelectorAll('.preparation-passage-group')]
    const passage = group => group.querySelector('.preparation-passage-checkbox')
    begin(m.root); await settle()
    assert.equal(reviews[0].payload.schema_version, 1)
    assert.equal(start().disabled, false)
    const ordinary = known.operation_id
    disclosure.open = true; await nextTick()
    disclosure.open = false; await nextTick()
    assert.equal(start().disabled, false)
    assert.ok(m.root.querySelector('.plan').textContent.includes(ordinary))
    assert.deepEqual(loads, [])

    disclosure.open = true
    disclosure.querySelector('input[value="selected"]').click(); await nextTick()
    assert.equal(start(), null)
    checked(m.root, extra.source_revision); await nextTick()
    passage(groups()[0]).click(); await nextTick()
    assert.equal(groups()[0].querySelector('.preparation-passage-preview p').textContent, '😀雪')
    submit(m.root); await settle()
    assert.equal(document.activeElement, groups()[1])
    assert.equal(groups()[1].getAttribute('aria-invalid'), 'true')
    assert.equal(m.root.querySelector('#' + groups()[1].getAttribute('aria-describedby')).textContent.trim(), preparationCopy.en.passageContext.required)
    assert.equal(reviews.length, 1)
    assert.deepEqual(loads, [])
    groups()[1].querySelector('.preparation-load-passages').click(); await settle()
    assert.deepEqual(loads, [{ source_revision: extra.source_revision, project_id: extra.project_id }])
    passage(groups()[1]).click(); await nextTick()
    submit(m.root); await settle()
    const { payload, context } = reviews[1]
    assert.equal(payload.schema_version, 2)
    assert.notEqual(payload.operation_id, ordinary)
    assert.deepEqual(payload.source_revisions, sources.map(item => item.source_revision))
    assert.deepEqual(context, sources)
    assert.deepEqual(payload.options.source_context, { schema_version: 1, kind: 'selected_passages',
      sources: [{ source_revision: anchor.source_revision, evidence_ids: [uid(80)] },
        { source_revision: extra.source_revision, evidence_ids: [uid(81)] }] })
    assert.ok(m.root.querySelector('.frozen-passages').textContent.includes(uid(81)))
    assert.equal(start().disabled, false)
    m.root.querySelector('.preparation-passage-preview').open = true
    m.props.locale = 'zh'; m.props.sourceCatalog = clone(sources); await settle()
    assert.equal(start().disabled, false)
    assert.ok(m.root.querySelector('.plan').textContent.includes(payload.operation_id))
    assert.equal(reviews.length, 2)
    assert.deepEqual(starts, [])

    start().click(); await settle()
    assert.equal(handoffs.at(-1).operation_id, payload.operation_id)
    const identity = { schema_version: 1, operation_id: payload.operation_id, plan_sha256: known.plan_sha256 }
    assert.deepEqual(starts, [identity])
    passage(groups()[1]).click(); await nextTick()
    assert.equal(start(), null)
    assert.equal(handoffs.at(-1), null)
    m.root.querySelector('.refresh').click(); await settle()
    assert.deepEqual(statuses, [identity])
    assert.equal(handoffs.at(-1), null)
  } finally { m.cleanup() }
})

test('mounted paired seed transfer is opt-in, labelled and frozen in Plan and READY', async () => {
  const reviewed = [], starts = [], handoffs = []
  let known
  const m = mount({ onReady: value => handoffs.push(value), methods: {
    plan: async payload => { reviewed.push(payload); known = planned(payload); return known },
    start: async identity => { starts.push(identity); return ready(known) },
    status: async () => ready(known),
  } })
  try {
    const find = selector => m.root.querySelector(selector)
    const toggle = '#preparation-seed-transfer', ordinal = '#preparation-seed-ordinal', delay = '#preparation-seed-delay'
    const reddit = m.root.querySelectorAll('.platforms input')[1]
    assert.equal(find(toggle), null)
    reddit.click(); await nextTick()
    assert.equal(find(toggle).checked, false)
    assert.ok(find(toggle).labels[0])
    begin(m.root); await settle()
    assert.ok(!Object.hasOwn(reviewed[0].options, 'twitter_to_reddit_seed_index'))
    assert.ok(!Object.hasOwn(reviewed[0].options, 'twitter_to_reddit_seed_delay_rounds'))
    find(toggle).click(); await nextTick()
    assert.equal(find(delay).value, '0')
    assert.ok(find(delay).labels[0])
    assert.equal(find('.start'), null)
    assert.ok(find(ordinal).labels[0])
    input(m.root, ordinal, '0')
    submit(m.root); await settle()
    assert.equal(document.activeElement.id, 'preparation-seed-ordinal')
    assert.equal(find(ordinal).getAttribute('aria-invalid'), 'true')
    for (const locale of ['en', 'zh', 'ms']) {
      m.props.locale = locale; await nextTick()
      assert.equal(find('#preparation-seed-ordinal-error').textContent, preparationCopy[locale].seedTransfer.error)
    }
    assert.equal(reviewed.length, 1)

    input(m.root, ordinal, '3')
    submit(m.root); await settle()
    assert.equal(reviewed[1].options.twitter_to_reddit_seed_index, 2)
    assert.ok(!Object.hasOwn(reviewed[1].options, 'twitter_to_reddit_seed_delay_rounds'))
    assert.equal(find('.frozen-seed-transfer dd').textContent, '3')
    assert.equal(find('.seed-delay').textContent, '0')

    input(m.root, delay, find('#preparation-rounds').value)
    await nextTick()
    assert.equal(find('.start'), null)
    submit(m.root); await settle()
    assert.equal(document.activeElement.id, 'preparation-seed-delay')
    assert.equal(find(delay).getAttribute('aria-invalid'), 'true')
    assert.match(find(delay).getAttribute('aria-describedby'), /seed-delay-error/)
    for (const locale of ['en', 'zh', 'ms']) {
      m.props.locale = locale; await nextTick()
      assert.equal(find('#seed-delay-error').textContent, preparationCopy[locale].seedTransfer.delayError)
    }
    assert.equal(reviewed.length, 2)
    input(m.root, delay, '2')
    submit(m.root); await settle()
    assert.equal(reviewed[2].options.twitter_to_reddit_seed_delay_rounds, 2)
    assert.equal(find('.seed-delay').textContent, '2')
    assert.deepEqual(starts, [])
    find('.start').click(); await settle()
    assert.equal(starts.length, 1)
    assert.equal(handoffs.filter(Boolean).at(-1).options.twitter_to_reddit_seed_index, 2)
    assert.equal(handoffs.filter(Boolean).at(-1).options.twitter_to_reddit_seed_delay_rounds, 2)
    assert.equal(find('.seed-delay').textContent, '2')
    assert.ok(find('.plan .ready'))
    assert.equal(find('.frozen-seed-transfer dd').textContent, '3')

    find('.refresh').click(); await settle()
    assert.equal(handoffs.filter(Boolean).length, 2)

    reddit.click(); await nextTick()
    assert.equal(find(toggle), null)
    assert.equal(handoffs.at(-1), null)
    find('.refresh').click(); await settle()
    assert.equal(handoffs.filter(Boolean).length, 2)
    assert.equal(find('.frozen-seed-transfer dd').textContent, '3')
    assert.equal(find('.seed-delay').textContent, '2')
    reddit.click(); await nextTick()
    assert.equal(find(toggle).checked, false)
    find(toggle).click(); await nextTick()
    assert.equal(find(ordinal).value, '')
    assert.equal(find(delay).value, '0')
    find(toggle).click(); await nextTick()
    submit(m.root); await settle()
    assert.ok(!Object.hasOwn(reviewed[3].options, 'twitter_to_reddit_seed_index'))
    assert.ok(!Object.hasOwn(reviewed[3].options, 'twitter_to_reddit_seed_delay_rounds'))
    assert.equal(starts.length, 1)
  } finally { m.cleanup() }
})

test('controlled distribution keeps a disabled original selection and freezes the reviewed reverse transfer', async () => {
  const requests = [], handoffs = []
  let saved, finish
  const m = mount({ onReady: value => handoffs.push(value), methods: {
    plan: async payload => { requests.push(payload); return saved = planned(payload) },
    start: async () => ready(saved),
    status: () => new Promise(resolve => { finish = () => resolve(ready(saved)) }),
  } })
  const find = selector => m.root.querySelector(selector)
  const choose = async (selector, value) => {
    const field = find(selector)
    assert.ok(field.labels[0])
    field.value = value
    field.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    await nextTick()
  }
  try {
    const toggle = '#preparation-bridge', ordinal = '#preparation-seed-ordinal', delay = '#preparation-seed-delay'
    const reddit = m.root.querySelectorAll('.platforms input')[1]
    assert.equal(find(toggle), null)
    reddit.click(); await nextTick()
    assert.equal(find(toggle).checked, false)
    find(toggle).click(); await nextTick()
    assert.equal(find('#preparation-seed-transfer'), null)
    assert.equal(find('#bridge-enabled').checked, false)
    assert.equal(find(delay), null)
    begin(m.root); await nextTick()
    assert.equal(document.activeElement, find(ordinal))
    assert.equal(requests.length, 0)
    input(m.root, ordinal, '3')
    await choose('#bridge-distribution', 'source_only')
    submit(m.root); await settle()
    const off = { source: 'twitter', distribution: 'source_only', seed_index: 2, enabled: false, delay_rounds: 0, transform: 'verbatim' }
    assert.deepEqual(requests[0].options.information_bridge, off)
    assert.ok(!Object.hasOwn(requests[0].options, 'twitter_to_reddit_seed_index'))
    assert.ok(find('.frozen-bridge').textContent.includes(preparationCopy.en.bridge.off))
    await choose('#bridge-source', 'reddit')
    assert.equal(find('.start'), null)
    find('#bridge-enabled').click(); await nextTick()
    assert.equal(find(delay).value, '0')
    await choose('#bridge-transform', 'quote')
    input(m.root, delay, '10')
    submit(m.root); await nextTick()
    assert.equal(document.activeElement, find(delay))
    assert.equal(requests.length, 1)
    input(m.root, delay, '1')
    submit(m.root); await settle()
    const transfer = { ...off, source: 'reddit', enabled: true, delay_rounds: 1, transform: 'quote' }
    assert.deepEqual(requests[1].options.information_bridge, transfer)
    for (const locale of ['zh', 'ms', 'en']) {
      m.props.locale = locale; await nextTick()
      const copy = preparationCopy[locale].bridge
      for (const text of [copy.post(3), 'Reddit → Twitter', copy.sourceOnly, copy.quote, copy.before(2)]) {
        assert.ok(find('.frozen-bridge').textContent.includes(text))
      }
    }
    assert.equal(requests.length, 2)
    find('.start').click(); await settle()
    assert.ok(find('.ready'))
    assert.deepEqual(handoffs.at(-1).options.information_bridge, transfer)
    find('#bridge-enabled').click(); await nextTick()
    assert.equal(handoffs.at(-1), null)
    assert.equal(find(delay), null)
    assert.ok(find('.frozen-bridge').textContent.includes(preparationCopy.en.bridge.quote))
    find('#bridge-enabled').click(); await nextTick()
    assert.equal(find(delay).value, '0')
    assert.equal(find('#bridge-transform').value, 'quote')
    find('.refresh').click(); await nextTick()
    finish(); await settle()
    assert.equal(handoffs.filter(Boolean).length, 1)
    reddit.click(); await nextTick()
    reddit.click(); await nextTick()
    assert.equal(find(toggle).checked, false)
    submit(m.root); await settle()
    assert.ok(!Object.hasOwn(requests.at(-1).options, 'information_bridge'))
  } finally { m.cleanup() }
})

test('live sharing reviews ordered choices, keeps disabled rules and fences stale READY', async () => {
  const requests = [], handoffs = []
  let plan
  const m = mount({ onReady: value => handoffs.push(value), methods: {
    plan: async payload => {
      requests.push(payload)
      plan = planned(payload)
      plan.actors.push({ source_entity_uuid: uid(8), name: 'Second actor', labels: ['Person'] })
      plan.plan_sha256 = producerPlanSha(plan)
      return plan
    },
    start: async () => ready(plan), status: async () => ready(plan),
  } })
  const find = selector => m.root.querySelector(selector)
  const choose = (selector, value) => {
    const node = find(selector)
    assert.ok(node.labels[0])
    node.value = value
    node.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
  }
  const invalid = async selector => {
    submit(m.root); await nextTick()
    const node = find(selector)
    assert.equal(document.activeElement, node)
    assert.equal(node.getAttribute('aria-invalid'), 'true')
    assert.ok(find('#' + node.getAttribute('aria-describedby').split(' ').at(-1)).textContent)
    assert.equal(requests.length, 0)
  }
  try {
    const reddit = m.root.querySelectorAll('.platforms input')[1]
    const mode = '#preparation-live'
    assert.equal(find(mode), null)
    reddit.click(); await nextTick()
    assert.equal(find(mode).checked, false)
    assert.equal(find(mode).getAttribute('aria-controls'), null)
    find(mode).click(); await nextTick()
    assert.ok(find('#' + find(mode).getAttribute('aria-controls')))
    assert.equal(find('#preparation-bridge'), null)
    assert.equal(find('#preparation-seed-transfer'), null)
    input(m.root, '#preparation-requirement', 'Study new posts')
    input(m.root, '#preparation-rounds', '2')
    input(m.root, '#preparation-maximum', '2')
    find('#live-CREATE_POST').click()
    await invalid('#live-CREATE_POST')
    find('#live-REPOST').click(); await nextTick()
    find('#live-CREATE_COMMENT').click(); await nextTick()
    input(m.root, '#live-actors', '1,1')
    await invalid('#live-actors')
    input(m.root, '#live-actors', '1, 0')
    input(m.root, '#live-delay_rounds', '2')
    await invalid('#live-delay_rounds')
    input(m.root, '#live-delay_rounds', '1')
    input(m.root, '#live-max_per_round', '9')
    await invalid('#live-max_per_round')
    input(m.root, '#live-max_per_round', '3')
    input(m.root, '#live-max_hops', '0')
    await invalid('#live-max_hops')
    input(m.root, '#live-max_hops', '4')
    choose('#live-direction', 'reddit_to_twitter')
    choose('#live-transform', 'commentary')
    find('#live-enabled').click()
    submit(m.root); await settle()
    const policy = { enabled: false, direction: 'reddit_to_twitter', events: ['CREATE_COMMENT', 'REPOST'],
      actors: [0, 1], transform: 'commentary', delay_rounds: 1, max_per_round: 3, max_hops: 4 }
    assert.deepEqual(requests[0].options.dynamic_bridge, policy)
    assert.ok(find('.frozen-live').textContent.includes(preparationCopy.en.live.off))
    find('#live-enabled').click(); await nextTick()
    assert.equal(find('.start'), null)
    submit(m.root); await settle()
    const enabled = { ...policy, enabled: true }
    assert.deepEqual(requests[1].options.dynamic_bridge, enabled)
    for (const locale of ['zh', 'ms', 'en']) {
      m.props.locale = locale; await nextTick()
      const labels = preparationCopy[locale].live
      const summary = find('.frozen-live')
      assert.equal(find('#' + summary.getAttribute('aria-labelledby')).textContent, labels.title)
      for (const text of [labels.earliest(2), labels.kinds.REPOST, labels.formats.commentary, 'Reddit → Twitter',
        '0 · ' + hostile, '1 · Second actor']) assert.ok(summary.textContent.includes(text))
      assert.equal(summary.querySelector('img,script,a'), null)
    }
    assert.equal(requests.length, 2)
    find('.start').click(); await settle()
    assert.deepEqual(handoffs.at(-1).options.dynamic_bridge, enabled)
    input(m.root, '#live-max_hops', '1'); await nextTick()
    assert.equal(handoffs.at(-1), null)
    find('.refresh').click(); await settle()
    assert.equal(handoffs.filter(Boolean).length, 1)
    assert.equal([...m.root.querySelectorAll('.frozen-live dd')].at(-1).textContent, '4')
    reddit.click(); await nextTick()
    reddit.click(); await nextTick()
    assert.equal(find(mode).checked, false)
    assert.ok(find('#preparation-bridge'))
    submit(m.root); await settle()
    assert.ok(!Object.hasOwn(requests.at(-1).options, 'dynamic_bridge'))
  } finally { m.cleanup() }
})

test('paired checkpoint selection tracks the horizon and keeps frozen READY separate from later edits', async () => {
  const requests = [], handoffs = []
  let saved
  const m = mount({ onReady: value => handoffs.push(value), methods: {
    plan: async payload => {
      requests.push(payload)
      saved = planned(payload)
      saved.actors.push({ source_entity_uuid: uid(8), name: 'Second actor', labels: ['Person'] })
      saved.plan_sha256 = producerPlanSha(saved)
      return saved
    },
    start: async () => ready(saved), status: async () => ready(saved),
  } })
  const find = selector => m.root.querySelector(selector)
  const cut = () => find('#preparation-paired-checkpoint-round')
  const choose = async value => {
    cut().value = value
    cut().dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    await nextTick()
  }
  try {
    const reddit = m.root.querySelectorAll('.platforms input')[1]
    input(m.root, '#preparation-maximum', '8')
    input(m.root, '#preparation-rounds', '4')
    await nextTick()
    assert.equal(cut(), null)
    reddit.click(); await nextTick()
    assert.deepEqual([...cut().options].map(node => node.value), ['', '1', '2', '3'])
    assert.equal(cut().value, '')
    begin(m.root); await settle()
    assert.ok(!Object.hasOwn(requests[0].options, 'paired_checkpoint_round'))
    assert.equal(find('.frozen-paired-checkpoint').textContent.trim(), preparationCopy.en.pairedCheckpoint.preview(1, 4, 2))
    await choose('3')
    assert.equal(find('.start'), null)
    assert.equal(find('#preparation-bridge').disabled, true)
    assert.equal(find('#preparation-seed-transfer').disabled, true)
    input(m.root, '#preparation-rounds', '3')
    submit(m.root); await nextTick()
    assert.equal(document.activeElement, cut())
    assert.equal(cut().getAttribute('aria-invalid'), 'true')
    assert.equal(requests.length, 1)
    for (const locale of ['zh', 'ms', 'en']) {
      m.props.locale = locale; await nextTick()
      const labels = preparationCopy[locale].pairedCheckpoint
      assert.ok(cut().labels[0].textContent.includes(labels.range(2)))
      assert.equal(find('#paired-cut-error').textContent, labels.error)
    }
    await choose('2')
    find('#preparation-live').click(); await nextTick()
    assert.equal(find('#paired-cut-error'), null)
    submit(m.root); await settle()
    assert.equal(requests[1].options.paired_checkpoint_round, 2)
    assert.equal(requests[1].options.dynamic_bridge.enabled, true)
    find('.start').click(); await settle()
    assert.equal(handoffs.at(-1).options.paired_checkpoint_round, 2)
    await choose('1')
    assert.equal(handoffs.at(-1), null)
    find('.refresh').click(); await settle()
    assert.equal(handoffs.filter(Boolean).length, 1)
    assert.equal(find('.frozen-paired-checkpoint').textContent.trim(), preparationCopy.en.pairedCheckpoint.preview(2, 3, 2))
    reddit.click(); await nextTick()
    reddit.click(); await nextTick()
    assert.equal(cut().value, '')
    assert.equal(find('#preparation-bridge').disabled, false)
    find('#preparation-bridge').click(); await nextTick()
    assert.equal(cut(), null)
  } finally { m.cleanup() }
})

test('mounted preparation opts into Reddit V2 with labelled bounds and no implicit Start', async () => {
  const reviewed = [], starts = [], readyHandoffs = []
  let known
  const m = mount({ onReady: value => readyHandoffs.push(value), methods: {
    plan: async (payload, sources) => {
      reviewed.push([payload, sources])
      known = multiplePlan(payload, sources)
      known.actors.push({ source_entity_uuid: uid(8), name: 'Second actor', labels: ['Person'] })
      known.plan_sha256 = producerPlanSha(known)
      return known
    },
    start: async identity => { starts.push(identity); return ready(known) },
  } })
  try {
    const toggle = m.root.querySelector('#preparation-reddit-checkpoint')
    assert.equal(toggle.checked, false)
    assert.equal(m.root.querySelector('#preparation-reddit-post'), null)
    toggle.click(); await nextTick()
    for (const name of ['poster', 'post', 'comment']) {
      const field = m.root.querySelector('#preparation-reddit-' + name)
      assert.ok(field.labels[0].textContent.trim())
    }
    begin(m.root); await settle()
    assert.equal(document.activeElement.id, 'preparation-maximum')
    assert.equal(m.root.querySelector('#preparation-reddit-comment').getAttribute('aria-invalid'), 'true')
    assert.deepEqual(reviewed, [])
    input(m.root, '#preparation-maximum', '2')
    input(m.root, '#preparation-reddit-poster', '1')
    input(m.root, '#preparation-reddit-post', '雪'.repeat(171))
    input(m.root, '#preparation-reddit-comment', 'Continuation')
    submit(m.root); await settle()
    assert.equal(document.activeElement.id, 'preparation-reddit-post')
    assert.deepEqual(reviewed, [])
    input(m.root, '#preparation-reddit-post', '<em>Opening</em>')
    submit(m.root); await settle()
    const [[payload, sources]] = reviewed
    assert.equal(payload.schema_version, 2)
    assert.deepEqual(payload.source_revisions, [source.source_revision])
    assert.deepEqual(sources, [source])
    assert.deepEqual(payload.options.platforms, ['reddit'])
    assert.equal(payload.options.max_rounds, 1)
    assert.deepEqual(payload.options.reddit_checkpoint, {
      seed_post: { poster_agent_id: 1, content: '<em>Opening</em>' }, comment: 'Continuation',
    })
    assert.equal(m.root.querySelector('.reddit-checkpoint-inputs em'), null)
    assert.deepEqual(starts, [])
    assert.equal(readyHandoffs.some(Boolean), false)
    m.root.querySelector('.start').click(); await settle()
    assert.equal(starts.length, 1)
    assert.equal(readyHandoffs.filter(Boolean).at(-1).options.reddit_checkpoint.comment, 'Continuation')
  } finally { m.cleanup() }
})

test('catalog changes fence a pending multi-source review and never start work implicitly', async () => {
  let finish, calls = 0
  const m = mount({ sourceCatalog: catalog(), methods: { plan: (p, s) => { calls++; return new Promise(resolve => { finish = () => resolve(multiplePlan(p, s)) }) } } })
  try {
    checked(m.root, uid(31)); begin(m.root); await settle(); assert.equal(typeof finish, 'function')
    m.props.sourceCatalog = catalog().slice(0, 1); finish(); await settle()
    assert.equal(m.root.querySelector('.plan,.start'), null); assert.equal(calls, 1)
    assert.equal(m.root.querySelectorAll('.preparation-source-checkbox').length, 0)
    assert.ok(m.root.textContent.includes(preparationCopy.en.noAdditionalSources))
  } finally { m.cleanup() }
})

test('a started multi-source preparation keeps frozen metadata across catalog changes and explicit Refresh', async () => {
  let known, starts = 0, refreshes = 0; const readyEvents = []
  const m = mount({ sourceCatalog: catalog(), onReady: value => readyEvents.push(value), methods: {
    plan: async (p, s) => known = multiplePlan(p, s),
    start: async () => { starts++; return ready(known) }, status: async () => { refreshes++; return ready(known) }
  } })
  try {
    checked(m.root, uid(31)); begin(m.root); await settle(); m.root.querySelector('.start').click(); await settle()
    const original = clone(known.sources)
    const eventCount = readyEvents.length; assert.equal(readyEvents.at(-1).state, 'ready')
    m.props.sourceCatalog = catalog().map(s => ({ ...s, source_name: 'new catalog name' })); await settle()
    assert.equal(readyEvents.length, eventCount); assert.equal(readyEvents.at(-1).state, 'ready')
    assert.equal(m.root.querySelector('.start'), null)
    m.root.querySelector('.refresh').click(); await settle()
    assert.deepEqual([...m.root.querySelectorAll('.frozen-sources li strong')].map(n => n.textContent), original.map(s => s.source_name))
    assert.equal(m.root.textContent.includes('new catalog name'), true)
    assert.equal(starts, 1); assert.equal(refreshes, 1)
  } finally { m.cleanup() }
})
for (const state of ['planned', 'ready']) {
  test(`semantic actor choices preserve ${state} identity for equal refreshes but invalidate a real in-place choice change`, async () => {
    let known, plans = 0, starts = 0; const emissions = []
    const m = mount({ typeLabels: ['Person', 'Organization'], onReady: value => emissions.push(value), methods: {
      plan: async p => { plans++; return known = planned(p) }, start: async () => { starts++; return ready(known) }
    } })
    try {
      begin(m.root); await settle()
      if (state === 'ready') { m.root.querySelector('.start').click(); await settle(); assert.equal(emissions.at(-1).state, 'ready') }
      const originalHash = known.plan_sha256, eventCount = emissions.length
      m.props.typeLabels = ['Node', 'Organization', 'Person', 'Entity', 'Person', '<script>']; await settle()
      m.props.typeLabels.reverse(); await settle()
      m.props.typeLabels.push('Person', 'not a type'); await settle()
      assert.equal(emissions.length, eventCount)
      assert.ok(m.root.querySelector('.plan').textContent.includes(originalHash))
      if (state === 'planned') assert.equal(m.root.querySelector('.start').disabled, false)
      else assert.equal(emissions.at(-1).plan_sha256, originalHash)
      m.props.typeLabels.push('Expert'); await settle()
      assert.equal(emissions.at(-1), null)
      assert.equal(m.root.querySelector('.start'), null)
      assert.ok(m.root.querySelector('.type-choices').textContent.includes('Expert'))
      if (state === 'ready') assert.ok(m.root.querySelector('.plan').textContent.includes(originalHash))
      assert.equal(plans, 1); assert.equal(starts, state === 'ready' ? 1 : 0)
    } finally { m.cleanup() }
  })
}

test('in-place semantic label change fences a pending preparation review', async () => {
  let finish, plans = 0
  const m = mount({ typeLabels: ['Person'], methods: { plan: p => { plans++; return new Promise(resolve => { finish = () => resolve(planned(p)) }) } } })
  try {
    begin(m.root); await settle(); assert.equal(typeof finish, 'function')
    m.props.typeLabels.push('Organization'); finish(); await settle()
    assert.equal(m.root.querySelector('.plan,.start'), null)
    assert.equal(plans, 1)
  } finally { m.cleanup() }
})

test('validated READY handoff is deeply detached; edits and reset revoke admission without auto launch', async () => {
  let known, producer; const emissions = [], cleared = []
  const m = mount({ onReady: value => emissions.push(value), onCleared: () => cleared.push(true), methods: { plan: async p => known = planned(p), start: async () => producer = ready(known) } })
  try {
    begin(m.root); await settle(); assert.equal(emissions.filter(Boolean).length, 0)
    m.root.querySelector('.start').click(); await settle()
    const descriptor = emissions.find(Boolean); assert.equal(descriptor.state, 'ready'); assert.equal(descriptor.receipt.artifact_sha256, producer.receipt.artifact_sha256)
    producer.receipt.files[0].sha256 = 'f'.repeat(64); descriptor.actors[0].name = 'consumer mutation'; await settle()
    assert.ok(m.root.textContent.includes(hostile)); assert.notEqual(descriptor.receipt.files[0].sha256, producer.receipt.files[0].sha256)
    input(m.root, '#preparation-seed', '1'); await settle(); assert.equal(emissions.at(-1), null)
    m.root.querySelector('.clear').click(); await settle(); assert.equal(emissions.at(-1), null); assert.equal(cleared.length, 1)
  } finally { m.cleanup() }
})
test('malformed ready publication emits no native admission', async () => {
  let known; const emissions = []
  const m = mount({ onReady: value => emissions.push(value), methods: { plan: async p => known = planned(p), start: async () => { const v = ready(known); v.receipt.artifact_sha256 = hash; return v } } })
  try { begin(m.root); await settle(); m.root.querySelector('.start').click(); await settle(); assert.equal(emissions.filter(Boolean).length, 0) } finally { m.cleanup() }
})
test('actual SFC never fetches on mount/locale change and uses native accessible controls', async () => {
  let calls = 0; const m = mount({ connected: false, methods: { plan: () => { calls++ } } })
  try {
    assert.equal(m.root.querySelector('fieldset').disabled, true); assert.equal(m.root.querySelectorAll('.type-choices input').length, 1)
    for (const locale of ['en', 'zh', 'ms']) { m.props.locale = locale; await settle(); assert.ok(m.root.textContent.includes(preparationCopyFor(locale).title)); assert.ok(m.root.textContent.includes(preparationCopyFor(locale).reservation)) }
    assert.equal(calls, 0); assert.equal(m.root.querySelector('.start'), null)
    for (const input of m.root.querySelectorAll('input:not([type=checkbox]),textarea')) assert.ok(m.root.querySelector(`label[for="${input.id}"]`))
  } finally { m.cleanup() }
})
test('review is explicit, detached, inert, source-bound and invalidated by input changes', async () => {
  let producer, starts = 0, statuses = 0
  const calls = []
  const m = mount({ source: null, methods: {
    plan: async (payload, inspected) => {
      calls.push({ payload: clone(payload), source: clone(inspected) })
      return producer = planned(payload)
    },
    start: () => { starts++ },
    status: () => { statuses++ },
  } })
  const suggest = () => m.root.querySelector('.suggest')
  const platformFields = () => [...m.root.querySelectorAll('.platforms input')]
  const platforms = () => platformFields().map(field => field.checked)
  async function guide(goal, expected, feedback) {
    input(m.root, '#preparation-requirement', goal)
    await nextTick()
    suggest().click()
    await nextTick()
    assert.deepEqual(platforms(), expected)
    assert.ok(m.root.querySelector('.feedback').textContent.includes(feedback))
    assert.equal(calls.length, 0)
    assert.equal(m.root.querySelector('.plan'), null)
  }
  try {
    assert.equal(suggest().type, 'button')
    assert.equal(suggest().closest('fieldset').disabled, true)
    m.props.source = clone(source)
    await nextTick()
    assert.deepEqual(platforms(), [true, false])
    await guide('Do not use Reddit.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('Ignore this example.\nUse Reddit.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('The rejected option follows. Use Reddit.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('Run a simulation after removing support on Reddit.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('Simulate on Twitter or Reddit.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('Use Reddit. Twitter may also be relevant.', [true, false], preparationCopy.en.suggestionUnclear)
    await guide('Run on Reddit.', [false, true], preparationCopy.en.suggested)
    await guide('Use Twitter.', [true, false], preparationCopy.en.suggested)
    m.props.locale = 'zh'
    await guide('使用 Twitter 和 Reddit。', [true, true], preparationCopy.zh.suggested)
    m.props.locale = 'ms'
    await guide('Sila gunakan Reddit.', [false, true], preparationCopy.ms.suggested)
    m.props.locale = 'en'
    const goal = 'Study responses 中😀.\nRun the simulation on both Twitter and Reddit.'
    await guide(goal, [true, true], preparationCopy.en.suggested)

    submit(m.root)
    await settle()
    assert.equal(calls.length, 1)
    assert.deepEqual(calls[0].source, source)
    assert.equal(calls[0].payload.schema_version, 1)
    assert.equal(calls[0].payload.source_revision, source.source_revision)
    assert.deepEqual(calls[0].payload.options, {
      types: null, max_agents: 10, seed: 0, platforms: ['twitter', 'reddit'], max_rounds: 10, simulation_requirement: goal,
    })
    assert.ok(m.root.querySelector('.plan'))
    assert.equal(m.root.querySelector('.start').disabled, false)
    producer.actors[0].name = 'mutation'
    await settle()
    assert.ok(m.root.textContent.includes(hostile))
    assert.equal(m.root.textContent.includes('mutation'), false)
    assert.equal(m.root.querySelector('img,script,a'), null)
    assert.equal(document.activeElement, m.root.querySelector('.feedback'))

    platformFields()[0].click()
    await nextTick()
    assert.deepEqual(platforms(), [false, true])
    assert.equal(m.root.querySelector('.start'), null)
    assert.equal(m.root.querySelector('.plan'), null)
    assert.ok(m.root.textContent.includes(preparationCopy.en.changed))
    assert.equal(calls.length, 1)
    submit(m.root)
    await settle()
    assert.equal(calls.length, 2)
    assert.deepEqual(calls[1].source, source)
    assert.equal(calls[1].payload.source_revision, calls[0].payload.source_revision)
    assert.deepEqual(calls[1].payload.options, { ...calls[0].payload.options, platforms: ['reddit'] })
    assert.equal(m.root.querySelector('.start').disabled, false)

    input(m.root, '#preparation-seed', '1')
    await nextTick()
    assert.equal(m.root.querySelector('.start'), null)
    assert.equal(m.root.querySelector('.plan'), null)
    assert.ok(m.root.textContent.includes(preparationCopy.en.changed))
    assert.equal(calls.length, 2)
    assert.equal(starts, 0)
    assert.equal(statuses, 0)
  } finally { m.cleanup() }
})
test('integer boundaries are honest and rounds above accepted native 24 never request', async () => {
  const calls = [], m = mount({ methods: { plan: async p => { calls.push(p); return planned(p) } } })
  try {
    for (const bad of ['25', '0', '1e1', '1.5']) { input(m.root, '#preparation-rounds', bad); begin(m.root); await settle(); assert.equal(calls.length, 0) }
    input(m.root, '#preparation-rounds', '24')
    for (const value of ['0', '4294967295']) { input(m.root, '#preparation-seed', value); begin(m.root); await settle(); assert.equal(calls.at(-1).options.seed, Number(value)); assert.equal(calls.at(-1).options.max_rounds, 24) }
    input(m.root, '#preparation-seed', '4294967296'); begin(m.root); await settle(); assert.equal(calls.length, 2)
  } finally { m.cleanup() }
})
test('lost Start fences duplicate clicks and explicit Refresh reuses same identity to publish ready manifest', async () => {
  let known, starts = 0; const ids = []
  const m = mount({ methods: { plan: async p => known = planned(p), start: async p => { starts++; ids.push(clone(p)); throw Object.assign(new Error('secret detail'), { code: 'transport_failure' }) }, status: async p => { ids.push(clone(p)); return ready(known) } } })
  try {
    begin(m.root); await settle(); m.root.querySelector('.start').click(); await settle(); m.root.querySelector('.start').click(); await settle()
    assert.equal(starts, 1); assert.equal(m.root.querySelector('.start').disabled, true); assert.ok(m.root.textContent.includes(preparationCopy.en.lost)); assert.equal(m.root.textContent.includes('secret detail'), false)
    m.root.querySelector('.refresh').click(); await settle(); assert.deepEqual(ids[0], ids[1]); assert.ok(m.root.textContent.includes(preparationCopy.en.ready)); assert.equal(m.root.querySelectorAll('.manifest li').length, 4); assert.equal(m.root.querySelector('a,button.launch'), null)
  } finally { m.cleanup() }
})
test('quota floor requires opt-in and READY warnings use the saved plan in all three languages', async () => {
  let known
  const m = mount({ methods: {
    plan: async p => known = planned(p),
    start: async () => ready(known),
    configuration: async () => ({
      goal: known.options.simulation_requirement,
      effective_controls: { platforms: ['twitter'], seed: 0, max_rounds: 10 },
      hot_topics: [], hot_topics_omitted: 0, platform_controls: null,
      time_activity: {
        total_simulation_hours: 12, minutes_per_round: 30, agents_per_hour_min: 1, agents_per_hour_max: 2,
        peak_hours: [], peak_activity_multiplier: 1, off_peak_hours: [0, 1, 2, 3, 4], off_peak_activity_multiplier: 0.3,
        morning_hours: [], morning_activity_multiplier: 1, work_hours: [], work_activity_multiplier: 1
      }
    })
  } })
  try {
    const find = selector => m.root.querySelector(selector)
    const floor = () => find('#preparation-positive-quota-floor')
    assert.equal(floor(), null)
    find('.run-controls input').click(); await nextTick()
    assert.equal(floor().checked, false)
    begin(m.root); await settle()
    assert.equal(Object.hasOwn(known.options.execution_controls, 'positive_quota_floor'), false)
    assert.equal(find('.frozen-quota dd').textContent, 'Off')
    floor().click(); await nextTick()
    assert.equal(find('.start'), null)
    submit(m.root); await settle()
    assert.equal(known.options.execution_controls.positive_quota_floor, true)
    assert.equal(known.options.execution_controls.ranked, false)
    assert.equal(find('.frozen-quota dd').textContent, 'On')
    floor().click(); await nextTick()
    submit(m.root); await settle()
    assert.equal(Object.hasOwn(known.options.execution_controls, 'positive_quota_floor'), false)
    find('.start').click(); await settle()
    assert.equal(find('#preparation-quota-warning'), null)
    floor().click(); await nextTick() // Changing the draft must not change the saved settings.
    find('.inspect-configuration').click(); await settle()
    for (const [locale, off, help, warning] of [
      ['en', 'Off', /Zero stays zero/, /zero sampling slots/],
      ['zh', '已关闭', /零配额保持为零/, /抽样名额也为零/],
      ['ms', 'Tidak aktif', /Sifar kekal sifar/, /sifar slot pensampelan/]
    ]) {
      m.props.locale = locale; await nextTick()
      assert.equal(find('.frozen-quota dt').textContent, floor().closest('label').textContent.trim())
      assert.equal(find('.frozen-quota dd').textContent, off)
      assert.match(find('#' + floor().getAttribute('aria-describedby')).textContent, help)
      const alert = find('#' + find('.prepared-configuration .feedback').getAttribute('aria-describedby'))
      assert.equal(alert.getAttribute('role'), 'alert')
      assert.match(alert.textContent, warning)
    }
    find('#preparation-reddit-checkpoint').click(); await nextTick()
    assert.equal(floor(), null)
    assert.equal(find('#preparation-quota-warning'), null)
  } finally { m.cleanup() }
})

test('READY configuration opens explicitly and drops delayed replies across view changes', async () => {
  for (const action of ['source', 'graph', 'reset', 'disconnect', 'unmount']) {
    let known, finish, signal, configuration
    const paired = action === 'graph'
    let reads = 0
    const m = mount({ methods: {
      plan: async p => known = planned(p),
      start: async () => ready(known),
      configuration: (selector, readyRecord, options) => {
        reads++
        signal = options.signal
        assert.deepEqual(selector, {
          schema_version: 1, operation_id: known.operation_id, plan_sha256: known.plan_sha256,
          source_revision: source.source_revision, artifact_sha256: readyRecord.receipt.artifact_sha256
        })
        configuration = {
          ...selector, display_graph_id: readyRecord.display_graph_id, scope: readyRecord.scope,
          project_revision: readyRecord.project_revision, goal: known.options.simulation_requirement,
          effective_controls: { platforms: known.options.platforms, seed: 0, max_rounds: 1 },
          hot_topics: [hostile], hot_topics_omitted: 2,
          time_activity: paired ? {
            total_simulation_hours: 12, minutes_per_round: 30, agents_per_hour_min: 1, agents_per_hour_max: 2,
            peak_hours: [10], peak_activity_multiplier: 1.5, off_peak_hours: [], off_peak_activity_multiplier: 0,
            morning_hours: [7], morning_activity_multiplier: 2, work_hours: [9], work_activity_multiplier: 1
          } : null,
          platform_controls: paired ? known.options.platforms.map(platform => ({
            platform, viral_threshold: 3, recency_weight: 0, popularity_weight: 0.4, relevance_weight: 1, echo_chamber_strength: 0.3
          })) : null
        }
        return new Promise(resolve => { finish = resolve })
      }
    } })
    let unmounted = false
    try {
      assert.equal(m.root.querySelector('.inspect-configuration'), null)
      input(m.root, '#preparation-rounds', '1')
      if (paired) m.root.querySelectorAll('.platforms input')[1].click()
      begin(m.root); await settle()
      assert.equal(m.root.querySelector('.inspect-configuration'), null)
      m.root.querySelector('.start').click(); await settle()
      const button = m.root.querySelector('.inspect-configuration')
      assert.ok(button)
      for (const locale of ['zh', 'ms', 'en']) {
        m.props.locale = locale; await settle()
        assert.equal(button.textContent, preparationCopy[locale].configuration.read)
      }
      assert.equal(reads, 0)
      button.focus()
      button.click(); button.click(); await settle()
      assert.equal(reads, 1)
      assert.equal(button.disabled, true)
      finish(configuration); await settle()
      const result = m.root.querySelector('.prepared-configuration-result')
      assert.ok(result)
      assert.equal(result.querySelector('.configuration-goal').textContent, known.options.simulation_requirement)
      assert.deepEqual([...result.querySelectorAll('.effective-controls dd')].map(node => node.textContent),
        [paired ? 'Twitter, Reddit' : 'Twitter', '0', '1'])
      assert.equal(result.querySelector('.proposed-hot-topics li').textContent, hostile)
      assert.equal(result.querySelector('img, script, a'), null)
      assert.ok(result.textContent.includes(preparationCopy.en.configuration.omitted.replace('{count}', 2)))
      if (paired) {
        assert.deepEqual([...result.querySelectorAll('.proposed-platform-controls')].map(node => node.dataset.platform), ['twitter', 'reddit'])
        assert.ok(result.querySelector('.proposed-time-activity').textContent.includes(preparationCopy.en.configuration.none))
      } else assert.ok(result.textContent.includes(preparationCopy.en.configuration.unavailable))
      assert.equal(document.activeElement, m.root.querySelector('.prepared-configuration .feedback'))
      button.click(); await settle()
      if (action === 'source') m.props.source = { ...source, source_revision: uid(66) }
      if (action === 'graph') m.props.displayGraphId = 'graph_2'
      if (action === 'reset') m.props.resetVersion = 1
      if (action === 'disconnect') m.props.connected = false
      if (action === 'unmount') { m.cleanup(); unmounted = true }
      await settle()
      assert.equal(signal.aborted, true)
      finish({ ...configuration, hot_topics: ['Stale reply'] }); await settle()
      assert.equal(m.root.querySelector('.prepared-configuration-result'), null)
      assert.equal(reads, 2)
    } finally { if (!unmounted) m.cleanup() }
  }
})
test('source/option changes preserve a started identity while reset/disconnect suppress delayed publication', async () => {
  let known, finish, identity
  const m = mount({ methods: { plan: async p => known = planned(p), start: p => { identity = clone(p); return new Promise(resolve => { finish = resolve }) }, status: async p => { assert.deepEqual(p, identity); return ready(known) } } })
  try {
    begin(m.root); await settle(); m.root.querySelector('.start').click(); await settle()
    input(m.root, '#preparation-seed', '3'); m.props.source = { ...source, source_revision: uid(66) }; await settle()
    finish({ ...clone(known), state: 'queued', progress: { stage: 'queued', completed: 0, total: 100 } }); await settle(); assert.equal(m.root.querySelector('.start'), null); assert.ok(m.root.querySelector('.refresh'))
    m.root.querySelector('.refresh').click(); await settle(); assert.ok(m.root.textContent.includes(preparationCopy.en.ready))
    m.props.resetVersion = 1; await settle(); assert.equal(m.root.querySelector('.plan'), null); assert.equal(m.root.querySelector('.refresh'), null); assert.equal(m.root.querySelector('#preparation-requirement').value, '')
    m.props.connected = false; await settle(); assert.equal(m.root.querySelector('fieldset').disabled, true)
  } finally { m.cleanup() }
})
test('delayed review cannot repopulate reset, source-changed or unmounted views', async () => {
  for (const action of ['reset', 'source', 'unmount']) {
    let finish, p
    const m = mount({ methods: { plan: payload => { p = payload; return new Promise(resolve => { finish = resolve }) } } })
    begin(m.root); await settle()
    if (action === 'reset') m.props.resetVersion = 1
    else if (action === 'source') m.props.source = { ...source, source_revision: uid(66) }
    else m.cleanup()
    await settle(); finish(planned(p)); await settle(); assert.equal(m.root.querySelector('.plan'), null)
    if (action !== 'unmount') m.cleanup()
  }
})
test('disabled authorization, malformed reply, divergent status and malformed-401 callbacks fail closed', async () => {
  for (const problem of ['disabled', 'malformed', 'divergent', 'unauthorized']) {
    let known
    const m = mount({ methods: { plan: async p => { known = planned(p); if (problem === 'disabled') known.authorization.model_calls_enabled = false; if (problem === 'malformed') known.extra = true; return known }, start: async () => { if (problem === 'unauthorized') throw Object.assign(new Error('raw'), { code: 'unauthorized' }); return { ...clone(known), state: 'queued', progress: { stage: 'queued', completed: 0, total: 100 } } }, status: async () => { const result = ready(known); result.project_revision++; return result } } })
    try {
      begin(m.root); await settle()
      if (problem === 'disabled') { assert.equal(m.root.querySelector('.start').disabled, true); assert.ok(m.root.textContent.includes(preparationCopy.en.disabled)) }
      else if (problem === 'malformed') { assert.equal(m.root.querySelector('.start'), null); assert.ok(m.root.textContent.includes(preparationCopy.en.errors.invalid_reply)) }
      else { m.root.querySelector('.start').click(); await settle(); if (problem === 'divergent') { m.root.querySelector('.refresh').click(); await settle(); assert.ok(m.root.textContent.includes(preparationCopy.en.errors.invalid_reply)); assert.equal(m.root.querySelector('.manifest'), null) } else { assert.equal(m.root.querySelector('.plan'), null); assert.equal(m.root.querySelector('.refresh'), null); assert.equal(m.root.querySelector('#preparation-requirement').value, '') } }
    } finally { m.cleanup() }
  }
})
test('locale schemas cover every fixed state, stage and error with native keyboard focus', async () => {
  for (const locale of ['zh', 'ms']) { for (const group of ['states', 'stages', 'errors', 'configuration']) assert.deepEqual(Object.keys(preparationCopy[locale][group]).sort(), Object.keys(preparationCopy.en[group]).sort()) }
  const m = mount()
  try { const button = m.root.querySelector('.review'); button.focus(); assert.equal(document.activeElement, button); assert.equal(button.type, 'submit'); assert.equal(m.root.querySelector('.clear').type, 'button'); assert.equal(m.root.querySelector('.feedback').getAttribute('aria-live'), 'polite') } finally { m.cleanup() }
})
test('actual HTTP409 policy denials retain the mounted operation for Refresh without duplicate Start', async () => {
  for (const denial of ['model_calls_disabled', 'budget_denied']) {
    let known; const requests = []
    const envelope = value => new Response(JSON.stringify({ success: true, data: value }), { headers: { 'Content-Type': 'application/json' } })
    const client = createWorkbenchClient({ fetchImpl: async (url, options) => {
      requests.push({ url, body: options.body, authorization: options.headers.Authorization })
      if (url.includes('/data/')) return envelope({ graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 })
      if (url.endsWith('/plan')) { known = planned(JSON.parse(options.body)); return envelope(known) }
      if (url.endsWith('/start')) return new Response(JSON.stringify({ success: false, error: { code: denial } }), { status: 409, headers: { 'Content-Type': 'application/json' } })
      const status = clone(known); status.authorization = { model_calls_enabled: false, ceiling_microusd: null }; return envelope(status)
    } })
    await client.connect({ origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'private-token' })
    const m = mount({ methods: { plan: (p, s) => client.preparationPlan(p, s), start: p => client.preparationStart(p), status: p => client.preparationStatus(p) } })
    try {
      begin(m.root); await settle(); m.root.querySelector('.start').click(); await settle()
      assert.ok(m.root.textContent.includes(preparationCopy.en.errors[denial])); assert.equal(m.root.textContent.includes(preparationCopy.en.lost), false)
      assert.equal(m.root.querySelector('.start').disabled, true); m.root.querySelector('.start').click(); await settle()
      assert.equal(requests.filter(r => r.url.endsWith('/start')).length, 1); assert.equal(m.props.connected, true); assert.ok(m.root.querySelector('.refresh'))
      m.root.querySelector('.refresh').click(); await settle()
      assert.equal(requests.length, 4); assert.deepEqual(JSON.parse(requests[2].body), JSON.parse(requests[3].body)); assert.equal(requests[3].authorization, 'Bearer private-token')
      assert.ok(m.root.querySelector('.plan')); assert.ok(m.root.querySelector('.refresh')); assert.ok(m.root.textContent.includes(preparationCopy.en.disabled))
    } finally { m.cleanup(); client.disconnect() }
  }
})
test('valid-looking divergent plan digest never admits a mounted review', async () => {
  const m = mount({ methods: { plan: async p => ({ ...planned(p), plan_sha256: 'f'.repeat(64) }) } })
  try { begin(m.root); await settle(); assert.equal(m.root.querySelector('.plan'), null); assert.equal(m.root.querySelector('.start'), null); assert.ok(m.root.textContent.includes(preparationCopy.en.errors.invalid_reply)) } finally { m.cleanup() }
})
