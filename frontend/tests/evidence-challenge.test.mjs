import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { reportCitations, challengeQuestion, matchesParent } from '../src/api/evidenceChallenge.js'

const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
const pin = 'a'.repeat(64)
const source = 'source:' + id(5), event = 'native:twitter:0:' + pin
const content = 'Earlier proposal [[' + source + ']]\n' + 'x'.repeat(15100) +
  ' <img src=x> Reaction [[' + event + ']]\nRepeated [[' + source + ']]'
const hash = data => createHash('sha256').update(data).digest('hex')
const digest = data => hash(JSON.stringify(data, (_, v) => v && typeof v === 'object' && !Array.isArray(v)
  ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v))

function completedReport() {
  const binding = {
    display_graph_id: 'g1', principal: 'reader', scope: { schema_version: 1, workspace_id: id(1), project_id: id(2),
      graph_id: id(3), run_id: null, branch_id: null, layer: 'source' },
    project_revision: 2, source: { source_name: 'Memo', source_revision: id(4), source_sha256: pin },
    preparation: { operation_id: id(6), plan_sha256: pin, artifact_sha256: pin, simulation_id: 'sim_' + id(6).replaceAll('-', '') },
    native: { run_id: id(7), launch_sha256: pin, request_fingerprint: pin, evidence_sha256: pin, platforms: ['twitter'] },
    coverage: [{ platform: 'twitter', total_records: 1, selected_records: 1, complete: true, windows: [{ offset: 0, count: 1 }] }],
    reference_keys: [source, event],
  }
  const immutable = { schema_version: 1, report_id: id(8), binding,
    options: { requirement: 'Review', native_windows: null, output_language: 'en' },
    context_sha256: pin, source_projection_sha256: pin, model_label: 'fixture', ceiling_microusd: 50,
    limits: { max_calls: 8, max_input_bytes: 50000, max_output_tokens: 4096, max_run_seconds: 300 } }
  const manifest = { schema_version: 1, files: ['meta.json', 'outline.json', 'full_report.md', 'retrieval_evidence.json',
    'native_evidence.json', 'section_01.md'].map(name => ({ name, size: Buffer.byteLength(content), sha256: hash(content) })) }
  const receipt = { schema_version: 1, report_id: id(8), plan_sha256: digest(immutable), context_sha256: pin,
    manifest_sha256: digest(manifest), output_language: 'en', reference_integrity: 'validated', semantic_support_status: 'not_reviewed' }
  return { ...immutable, receipt, manifest, receipt_sha256: digest(receipt), plan_sha256: digest(immutable),
    authorization: { model_calls_enabled: false, budget_configured: true }, state: 'completed', workflow: null,
    progress: { stage: 'completed', percent: 100, completed_sections: 1, total_sections: 1 },
    cleanup: { known: true, pending: false, owner_thread_alive: false }, cancel_requested: false, error_code: null }
}

test('only cited pins, bounded complete question and immutable report identity', () => {
  const report = completedReport()
  const choices = reportCitations({ report, content })
  assert.deepEqual(choices.map(c => c.key), [source, event])
  assert.match(choices[1].before, /Reaction/)
  assert.throws(() => reportCitations({ report, content: '[[unknown]]' }))
  for (const pins of [[], [source, source], ['source:' + id(4)]]) {
    assert.throws(() => challengeQuestion('Question?', pins, choices))
  }
  for (const text of ['  ', '[[unknown]]', '[Evidence] why?', 'x'.repeat(4000)]) {
    assert.throws(() => challengeQuestion(text, [source], choices))
  }
  const original = { report_id: report.report_id, plan_sha256: report.plan_sha256, receipt_sha256: report.receipt_sha256,
    manifest_sha256: report.receipt.manifest_sha256, full_report_sha256: hash(content) }
  const turn = { binding: { report: original } }
  assert.equal(matchesParent(turn, report), true)
  for (const key of Object.keys(original)) {
    assert.equal(matchesParent({ binding: { report: { ...original, [key]: 'changed' } } }, report), false)
  }
})

test('real follow-up form requires explicit reads and keeps ordinary chat unchanged', async () => {
  globalThis.crypto ||= webcrypto
  const { window } = new JSDOM('<!doctype html><body></body>')
  for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = window[name]
  const { createApp, nextTick, reactive, h } = await import('vue')
  const file = new URL('../src/components/workbench/ConnectedFollowup.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: 'challenge', inlineTemplate: true, genDefaultAs: '__component' })
  const code = compiled.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, q, p) => 'from ' + JSON.stringify(new URL(p, file).href))
  const component = (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
  const report = completedReport(), sent = [], reads = []
  const props = reactive({ connected: true, displayGraphId: 'g1', locale: 'en', selection: report, methods: {
    readParent: async payload => { reads.push(payload); return { schema_version: 1, report, content } },
    plan: async payload => { sent.push(payload); throw { code: 'history_changed' } },
  } })
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) })
  const find = selector => root.querySelector(selector)
  async function waitFor(condition) {
    const end = Date.now() + 3000
    while (!condition() && Date.now() < end) await new Promise(resolve => setImmediate(resolve))
    assert.ok(condition())
  }
  app.mount(root)
  try {
    await waitFor(() => !find('fieldset').disabled)
    find('#followup-challenge').click()
    await nextTick()
    assert.equal(reads.length, 0)
    assert.ok(find('.followup-review').disabled)
    find('.challenge-read').click()
    await waitFor(() => find('.challenge-pin input') && !find('fieldset').disabled)
    assert.deepEqual(reads, [{ schema_version: 1, report_id: report.report_id, plan_sha256: report.plan_sha256 }])
    assert.equal(find('.challenge-panel img'), null)
    for (const box of root.querySelectorAll('.challenge-pin input')) { box.click(); await nextTick() }
    const question = find('#followup-question')
    question.value = 'Which passage?'
    question.dispatchEvent(new window.Event('input', { bubbles: true }))
    await nextTick()
    find('.followup-review').click()
    await waitFor(() => sent.length === 1 && !find('fieldset').disabled)
    assert.equal(sent[0].question, '[Evidence] [[' + source + ']] [[' + event + ']] Which passage?')
    assert.equal(question.value, 'Which passage?')
    props.locale = 'ms'
    await nextTick()
    assert.equal(root.querySelectorAll('.challenge-pin input:checked').length, 2)
    find('#followup-challenge').click()
    await nextTick()
    find('.followup-review').click()
    await waitFor(() => sent.length === 2)
    assert.equal(sent[1].question, question.value)
    assert.notEqual(sent[0].turn_id, sent[1].turn_id)
    props.connected = false
    await nextTick()
    assert.equal(find('.challenge-panel'), null)
    assert.equal(question.value, '')
  } finally { app.unmount(); root.remove() }
})
