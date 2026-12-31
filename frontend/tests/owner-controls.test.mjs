// NW-08. Mounted forms use synthetic saved records only. No provider or transport.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { authorizedComponentImport } from './workbench-reader-fixture.mjs'

globalThis.crypto ||= webcrypto
const { window } = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = window[name]
const { createApp, nextTick, reactive, h } = await import('vue')
const { allowanceGate } = await import('../src/components/workbench/AllowanceReview.js')
const { mockSpendingGate } = await import('./allowance-render-fixture.mjs')

async function component(name) {
  const file = new URL('../src/components/workbench/' + name + '.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const script = compileScript(descriptor, { id: name, inlineTemplate: true, genDefaultAs: '__component' })
  const code = script.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, q, path) => 'from ' + JSON.stringify(authorizedComponentImport(path, file)))
  return (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
}
const preparationForm = await component('SimulationPreparation')
const reportForm = await component('ConnectedReports')
const followupForm = await component('ConnectedFollowup')

function mount(t, form, methods, initial = {}) {
  const props = reactive({ connected: true, displayGraphId: 'graph_1', locale: 'en', methods, ...initial })
  const root = document.body.appendChild(document.createElement('div'))
  const app = createApp({ render: () => h(form, props) })
  app.provide(allowanceGate, mockSpendingGate)
  app.mount(root)
  const close = () => { if (root.isConnected) { app.unmount(); root.remove() } }
  t.after(close)
  const one = selector => {
    const nodes = root.querySelectorAll(selector)
    assert.equal(nodes.length, 1, selector)
    return nodes[0]
  }
  async function change(selector, value) {
    const node = one(selector)
    assert.ok(!node.matches(':disabled'), selector)
    if (value === undefined) node.click()
    else {
      node.value = value
      node.dispatchEvent(new window.Event(node.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
      assert.equal(node.value, value)
    }
    await nextTick()
  }
  async function wait(selector) {
    const until = Date.now() + 3000
    while (!root.querySelector(selector) && Date.now() < until) await new Promise(resolve => setImmediate(resolve))
    return one(selector)
  }
  return { root, props, close, one, change, wait }
}

function blocked(m, ...selectors) {
  for (const selector of selectors) {
    const node = m.one(selector)
    assert.ok(node.matches(':disabled'), selector)
    node.click()
  }
}
function announced(m) {
  const status = m.one('.feedback[role="status"]')
  assert.equal(status.getAttribute('aria-live'), 'polite')
  assert.equal(status.getAttribute('aria-atomic'), 'true')
  assert.ok(status.textContent.trim())
  assert.equal(document.activeElement, status)
}

// All strings in these fixture identities are ASCII, including the language codes.
const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
const pin = 'a'.repeat(64)
const hash = value => createHash('sha256').update(value).digest('hex')
const digest = value => hash(JSON.stringify(value, (_, v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v))
const scope = { schema_version: 1, workspace_id: id(1), project_id: id(2), graph_id: id(3), run_id: null, branch_id: null, layer: 'source' }
const source = { source_revision: id(4), source_name: 'Memo', source_sha256: pin }
const limits = { max_calls: 8, max_input_bytes: 50000, max_output_tokens: 4096, max_run_seconds: 300 }
const cleanup = { known: true, pending: false, owner_thread_alive: false }
function preparation({ operation_id, options }) {
  const identity = { schema_version: 1, display_graph_id: 'graph_1', scope, project_revision: 1, operation_id, source, options,
    actors: [{ source_entity_uuid: id(5), name: 'Reader', labels: ['Person'] }], projection_sha256: pin }
  return { ...identity, plan_sha256: digest(identity), state: 'planned', progress: { stage: 'planned', completed: 0, total: 100 },
    error_code: null, authorization: { model_calls_enabled: false, ceiling_microusd: null }, receipt: null,
    graph_snapshot_atomic: false, model_calls_started: false, simulation_executed: false }
}

test('Prepare en — source, platform and passage gates precede a customized whole-document readiness check', async t => {
  const plans = [], starts = []
  const m = mount(t, preparationForm, {
    plan: async payload => { plans.push(payload); return preparation(payload) },
    start: async payload => starts.push(payload),
  }, { journey: true })
  const twitter = '.platforms label:first-of-type input', reddit = '.platforms label:last-of-type input'
  const customize = '.run-controls > .check:first-of-type input'
  blocked(m, '#preparation-reddit-checkpoint', twitter, reddit, '#preparation-source-mode-selected',
    '#preparation-source-mode-whole', customize, '.review')
  assert.equal(plans.length, 0)
  m.props.source = { project_id: id(2), source_revision: source.source_revision, source_name: source.source_name,
    text_sha256: pin, byte_length: 4, codepoint_length: 4, recorded_at: '2026-10-06T00:00:00Z' }
  await nextTick()
  assert.deepEqual([twitter, reddit].map(s => m.one(s).labels[0].textContent.trim()), ['Twitter', 'Reddit'])
  await m.change('#preparation-requirement', 'Compare responses')
  await m.change('#preparation-reddit-checkpoint')
  assert.ok(m.one('#preparation-reddit-comment'))
  assert.equal(m.root.querySelector('.run-controls'), null)
  await m.change('#preparation-reddit-checkpoint')
  await m.change(twitter)
  await m.change('.review')
  await nextTick()
  announced(m)
  assert.deepEqual(plans, [])
  await m.change(reddit)
  await m.change('.preparation-passage-context > summary')
  await m.change('#preparation-source-mode-selected')
  await m.change('.review')
  assert.equal(m.one('.preparation-passage-group').getAttribute('aria-invalid'), 'true')
  assert.deepEqual(plans, [])
  await m.change('#preparation-source-mode-whole')
  await m.change(customize)
  await m.change('.run-controls .fields select', 'compact_popularity')
  await m.change('.review')
  await m.wait('.start')
  assert.equal(plans.length, 1)
  assert.deepEqual(plans[0].options.platforms, ['reddit'])
  assert.equal(plans[0].source_revision, source.source_revision)
  assert.equal(plans[0].options.source_context, undefined)
  assert.deepEqual(plans[0].options.execution_controls.recommendation_presets, { reddit: 'compact_popularity' })
  assert.ok(m.one('.plan').textContent.includes(plans[0].operation_id))
  announced(m)
  blocked(m, '.start')
  assert.deepEqual(starts, [])
  await m.change(customize)
  assert.equal(m.root.querySelector('.plan'), null)
  assert.equal(plans.length, 1)
})

function savedRun() {
  const plan = preparation({ operation_id: id(6), options: { types: null, max_agents: 10, seed: 0,
    platforms: ['twitter'], max_rounds: 10, simulation_requirement: 'Observe reactions' } })
  const files = ['state.json', 'simulation_config.json', 'source_grounding.json', 'twitter_profiles.csv']
    .map(name => ({ name, size: 123, sha256: pin }))
  const simulation_id = 'sim_' + plan.operation_id.replaceAll('-', '')
  const artifact_sha256 = digest({ schema_version: 1, files })
  const ready = { ...plan, state: 'ready', model_calls_started: true, progress: { stage: 'ready', completed: 100, total: 100 },
    receipt: { simulation_id, artifact_sha256, files } }
  const request = { schema_version: 1, principal: 'local-research', project_id: scope.project_id, project_revision: 1,
    simulation_id, run_id: id(7), artifact_sha256, runtime_sha256: pin, platforms: ['twitter'], seed: 0, max_rounds: 10 }
  const identity = { schema_version: 1, display_graph_id: 'graph_1', scope,
    preparation: { operation_id: plan.operation_id, plan_sha256: plan.plan_sha256, simulation_id, artifact_sha256 },
    request, limits, ceiling_microusd: '12345', model_label: 'scripted' }
  return { preparation: ready, launch: { ...identity, launch_sha256: digest(identity), state: 'completed',
    authorization: { model_calls_enabled: false }, workflow: null, cancel_requested: false, error_code: null, cleanup,
    receipt: { run_id: request.run_id, attempt_id: id(8), instance_id: id(9), request_fingerprint: digest(request),
      outcome: 'completed', evidence_sha256: pin } } }
}

const citation = 'native:twitter:1:' + pin
const narrative = 'Reaction [[' + citation + ']]'
function reviewed(fields) {
  const identity = { schema_version: 1, ...fields, context_sha256: pin, source_projection_sha256: pin,
    model_label: 'scripted', limits, ceiling_microusd: 12345 }
  return { ...identity, plan_sha256: digest(identity), authorization: { model_calls_enabled: false, budget_configured: true },
    state: 'planned', progress: { stage: 'planned', percent: 0, completed_sections: 0, total_sections: 0 },
    workflow: null, receipt: null, receipt_sha256: null, manifest: null, cleanup, cancel_requested: false, error_code: null }
}
function reportPlan({ report_id, requirement, output_language, native_windows }, { launch }) {
  const binding = { display_graph_id: 'graph_1', principal: launch.request.principal, scope, project_revision: 1,
    source, preparation: launch.preparation, native: { run_id: launch.request.run_id, launch_sha256: launch.launch_sha256,
      request_fingerprint: launch.receipt.request_fingerprint, evidence_sha256: pin, platforms: ['twitter'] },
    coverage: [{ platform: 'twitter', total_records: 2, selected_records: 1, complete: false, windows: [{ offset: 1, count: 1 }] }],
    reference_keys: [citation] }
  return reviewed({ report_id, binding, options: { requirement, output_language, native_windows } })
}
function turnPlan({ turn_id, question, output_language, expected_history_sha256 }, parent) {
  const { report_id, plan_sha256, receipt_sha256 } = parent
  const report = { report_id, plan_sha256, receipt_sha256, manifest_sha256: parent.receipt.manifest_sha256, full_report_sha256: hash(narrative) }
  const identity = { turn_id, binding: { display_graph_id: 'graph_1', principal: parent.binding.principal, scope, report,
    native_binding: parent.binding }, options: { question, output_language, expected_history_sha256 },
    history: { head_sha256: digest({ schema_version: 1, report_id, report_plan_sha256: plan_sha256, turns: [] }),
      total_completed: 0, window_start: 1, pairs: [] },
    report_context: { file_sha256: hash(narrative), prefix_sha256: hash(narrative),
      prefix_characters: narrative.length, total_characters: narrative.length, truncated: false } }
  return { ...reviewed(identity), published_history_head_sha256: null }
}

// Saved responses are independent status fixtures. The disabled Start buttons never produce them.
function saved(plan) {
  const turn = plan.turn_id !== undefined
  const names = turn ? ['turn.json', 'answer.md', 'conversation.json', 'retrieval_evidence.json', 'native_evidence.json', 'tool_trace.json']
    : ['meta.json', 'outline.json', 'full_report.md', 'retrieval_evidence.json', 'native_evidence.json', 'section_01.md']
  const manifest = { schema_version: 1, files: names.map(name => {
    const bytes = name.endsWith('.md') ? narrative : '{}'
    return { name, size: Buffer.byteLength(bytes), sha256: hash(bytes) }
  }) }
  const parent = plan.binding.report
  const receipt = { schema_version: 1, plan_sha256: plan.plan_sha256, context_sha256: plan.context_sha256,
    manifest_sha256: digest(manifest), output_language: plan.options.output_language, reference_integrity: 'validated',
    semantic_support_status: 'not_reviewed', ...(turn ? { turn_id: plan.turn_id, parent_report_id: parent.report_id,
      parent_report_plan_sha256: parent.plan_sha256, parent_report_receipt_sha256: parent.receipt_sha256,
      history_head_sha256: plan.history.head_sha256, ordinal: 1 } : { report_id: plan.report_id }) }
  const value = { ...plan, state: 'completed', progress: { stage: 'completed', percent: 100, completed_sections: 1, total_sections: 1 },
    manifest, receipt, receipt_sha256: digest(receipt) }
  if (turn) value.published_history_head_sha256 = digest({ schema_version: 1, report_id: parent.report_id,
    report_plan_sha256: parent.plan_sha256, predecessor_head_sha256: plan.history.head_sha256, ordinal: 1,
    turn_id: plan.turn_id, plan_sha256: plan.plan_sha256, question_sha256: hash(plan.options.question),
    answer_sha256: hash(narrative), receipt_sha256: value.receipt_sha256 })
  return value
}

async function reopen(t, m, panel, record) {
  const field = panel === 'report' ? 'report_id' : 'turn_id'
  const key = '#' + panel + '-recovery-'
  const identity = { schema_version: 1, [field]: m.one(key + 'id').value, plan_sha256: m.one(key + 'hash').value }
  assert.equal(identity[field], record[field])
  assert.equal(identity.plan_sha256, record.plan_sha256)
  announced(m)
  blocked(m, '.' + panel + '-start')
  m.close()
  const requests = []
  const fresh = mount(t, panel === 'report' ? reportForm : followupForm, {
    status: async payload => { requests.push(payload); return record },
  })
  await fresh.change(key + 'id', identity[field])
  await fresh.change(key + 'hash', identity.plan_sha256)
  await fresh.change('.recovery button[type=submit]')
  await fresh.wait('.' + panel + '-read')
  assert.deepEqual(requests, [identity])
  assert.equal(fresh.root.querySelector('.' + panel + '-start'), null)
  assert.ok(fresh.one('article').textContent.includes(record.receipt_sha256))
  announced(fresh)
  return fresh
}

test('Report en — only a completed run enables review, a valid window and output language survive recovery', async t => {
  const requests = [], starts = []
  let plan
  const m = mount(t, reportForm, {
    plan: async (payload, selection) => { requests.push(payload); return plan = reportPlan(payload, selection) },
    start: async payload => starts.push(payload),
  })
  blocked(m, '#report-output-language', '#report-coverage', '.report-review')
  const run = savedRun()
  m.props.selection = run
  await m.wait('.report-anchor')
  await m.change('#report-requirement', 'Review the second reaction')
  await m.change('#report-output-language', 'ms')
  await m.change('#report-coverage', 'selected')
  await m.change('#report-offset-twitter', '1')
  await m.change('#report-count-twitter', '0')
  await m.change('.report-review')
  announced(m)
  assert.deepEqual(requests, [])
  await m.change('#report-count-twitter', '1')
  await m.change('.report-review')
  await m.wait('.report-start')
  assert.equal(requests.length, 1)
  assert.equal(requests[0].launch_id, run.launch.request.run_id)
  assert.equal(requests[0].output_language, 'ms')
  assert.deepEqual(requests[0].native_windows, [{ platform: 'twitter', offset: 1, count: 1 }])
  const fresh = await reopen(t, m, 'report', saved(plan))
  assert.match(fresh.one('.coverage').textContent, /1 \/ 2/)
  const summary = fresh.one('.report-record > .record-inspector > summary')
  assert.ok(summary.textContent.includes(plan.report_id.slice(0, 8) + ' · Malay · ' + plan.model_label))
  assert.deepEqual(starts, [])
})

test('Follow-up en — a verified report and a pinned citation enable the localized challenge and a read-only reopen', async t => {
  const parent = saved(reportPlan({ report_id: id(10), requirement: 'Review reactions', output_language: 'en',
    native_windows: [{ platform: 'twitter', offset: 1, count: 1 }] }, savedRun()))
  const requests = [], reads = [], starts = []
  let plan
  const m = mount(t, followupForm, {
    readParent: async payload => { reads.push(payload); return { schema_version: 1, report: parent, content: narrative } },
    plan: async (payload, selected) => { requests.push(payload); return plan = turnPlan(payload, selected) },
    start: async payload => starts.push(payload),
  })
  blocked(m, '#followup-challenge', '#followup-language', '.followup-review')
  m.props.selection = parent
  await m.wait('.challenge-context')
  await m.change('#followup-challenge')
  await m.change('#followup-question', 'What supports this claim?')
  await m.change('#followup-language', 'zh')
  blocked(m, '.followup-review')
  assert.deepEqual(reads, [])
  await m.change('.challenge-read')
  await m.wait('.challenge-pin input')
  assert.deepEqual(reads, [{ schema_version: 1, report_id: parent.report_id, plan_sha256: parent.plan_sha256 }])
  blocked(m, '.followup-review')
  assert.deepEqual(requests, [])
  await m.change('.challenge-pin input')
  await m.change('.followup-review')
  await m.wait('.followup-start')
  assert.equal(requests.length, 1)
  assert.equal(requests[0].question, '[Evidence] [[' + citation + ']] What supports this claim?')
  assert.equal(requests[0].report_plan_sha256, parent.plan_sha256)
  assert.equal(requests[0].output_language, 'zh')
  const record = saved(plan)
  const fresh = await reopen(t, m, 'followup', record)
  assert.ok(fresh.one('.turn-record').textContent.includes(record.published_history_head_sha256))
  assert.ok(fresh.one('.turn-record').textContent.includes(requests[0].question))
  assert.deepEqual(starts, [])
})
