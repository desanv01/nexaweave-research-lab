import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { nativeForkPreviewPayload, nativeLaunchIdentity, observableNativeLaunch, validateNativeForkPreviewResult } from '../src/api/nativeLaunch.js'
import { labRequest, loadRecording, alignOutcomes, occurrence, validateLabReply } from '../src/api/experimentLab.js'
import { labCopy } from '../src/i18n/experimentLab.js'
import { comparisonJson, verifyComparisonFile, verifyLabWire } from '../src/api/experimentLab.js'

const uid = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0')
const seal = 'a'.repeat(64), revision = 'b'.repeat(64), digest = 'c'.repeat(64)
const ref = { schema_version: 5, launch_id: uid(1), launch_sha256: seal }
const prep = { operation_id: uid(4), plan_sha256: seal }
const launch = { schema_version: 5, display_graph_id: 'test', launch_sha256: seal,
  preparation: prep, request: { run_id: uid(1), platforms: ['twitter', 'reddit'], max_rounds: 3 },
  workflow: {}, receipt: { outcome: 'completed', evidence_sha256: seal },
  state: 'completed', checkpoint: { mode: 'capture' } }
const e = (index, round = 0) => ({ platform: 'twitter', index, sha256: revision, round,
  actor_id: 0, kind: 'post', success: false, record: { body: '<img src="/denied">' } })
const intervention = { kind: 'withhold_turn_v1', platform: 'reddit', actor_id: 0, round: 3,
  selected_event: occurrence(e(0)) }
function child(mode, n) {
  const lineage = { source_run_id: uid(1), checkpoint_sha256: seal, ...(mode === 'fork' ? { intervention } : {}) }
  return { ...launch, checkpoint: { mode, ...lineage }, receipt: { outcome: 'completed', evidence_sha256: digest },
    request: { ...launch.request, ...lineage, run_id: uid(n) } }
}
const control = child('continue', 2), fork = child('fork', 3)
const plans = new Map([launch, control, fork].map(plan => [plan.request.run_id, { plan }]))
const recording = { version: 1, launch_id: uid(1), revision, mode: 'capture', cut: 2, intervention: null,
  application: 'none', coverage: ['snapshot_only'], graph: { state: 'pending', verified: 0, total: 2 },
  events: [e(0), e(1)], journal_count: 2, counts: { twitter: { actors: 1, actions: 2, failures: 2, successes: 0 } },
  total: 2, next: null }

test('preview binds platform, actor zero, selected occurrence, parent and exact single change', () => {
  const selector = { ...ref, fork_launch_id: uid(3), intervention }
  const value = { schema_version: 5, launch_id: uid(3), checkpoint: fork.checkpoint, preparation: prep }
  assert.deepEqual(validateNativeForkPreviewResult(value, selector, launch), value)
  for (const patch of [{ round: 4 }, { actor_id: 1 }, { platform: 'twitter' }, { selected_event: occurrence(e(1)) }]) {
    assert.throws(() => validateNativeForkPreviewResult(value, { ...selector, intervention: { ...intervention, ...patch } }, launch))
  }
  assert.throws(() => nativeForkPreviewPayload({ ...selector, intervention: { ...intervention, prompt: 'change' } }))
  assert.throws(() => nativeForkPreviewPayload({ ...selector, schema_version: 2 }))
  assert.doesNotThrow(() => nativeForkPreviewPayload({ ...selector, schema_version: 4,
    intervention: { kind: 'replace_commenter_v1', actor_id: 0 } }))
  assert.equal(observableNativeLaunch({ ...fork, schema_version: 3, request: { platforms: ['twitter'] } }), true)
})

test('protected playback retains identical failed occurrences and refuses revision drift or duplicate rows', async () => {
  const q = { ...ref, offset: 0, limit: 20 }
  assert.deepEqual(validateLabReply('recording', recording, q, plans, 'test'), recording)
  assert.throws(() => labRequest('recording', q, plans, 'other'))
  assert.throws(() => labRequest('recording', { ...q, path: 'untrusted' }, plans, 'test'))
  assert.throws(() => validateLabReply('recording', { ...recording, launch_id: uid(2) }, q, plans, 'test'))
  const pages = async patch => loadRecording(async ({ offset }) => offset === 0
    ? { ...recording, events: Array.from({ length: 20 }, (_, i) => e(i)), total: 21, next: 20 }
    : { ...recording, events: [e(20)], total: 21, ...patch }, launch, () => true, () => {})
  assert.equal((await pages({})).events.length, 21)
  await assert.rejects(pages({ revision: digest }), { code: 'conflict' })
  await assert.rejects(pages({ events: [e(0)] }), { code: 'invalid_reply' })
})

test('comparison refuses crossed links and false signed differences. Shared history appears once', () => {
  const query = { control: nativeLaunchIdentity(control), fork: nativeLaunchIdentity(fork) }
  const metric = { platform: 'twitter', metric: 'actions', control: 2, fork: 1, delta: -1 }
  const comparison = { version: 1, control_id: uid(2), fork_id: uid(3), parent_id: uid(1), checkpoint_sha256: seal,
    prefix_records: { twitter: 2, reddit: 0 }, digest, markdown: 'Comparison', cut: 2, application: 'applied',
    intervention, coverage: [], metrics: [metric], first_difference: { platform: 'twitter', index: 3, control: e(3, 3), fork: null } }
  const admit = value => validateLabReply('compare', value, query, plans, 'test')
  assert.deepEqual(admit(comparison), comparison)
  assert.throws(() => admit({ ...comparison, parent_id: uid(7) }))
  assert.throws(() => admit({ ...comparison, metrics: [{ ...metric, delta: 1 }] }))
  assert.throws(() => labRequest('compare', { ...query, fork: query.control }, plans, 'test'))
  const arms = [2, 1].map(n => ({ events: [...recording.events, ...Array.from({ length: n }, (_, i) => e(i + 2, 3))] }))
  const rows = alignOutcomes(recording, ...arms, comparison)
  assert.equal(rows.length, 2)
  assert.equal(rows[0].fork.actor_id, 0)
  assert.equal(rows[1].fork, undefined)
  arms[1].events[0] = { ...e(0), sha256: seal }
  assert.throws(() => alignOutcomes(recording, ...arms, comparison), { code: 'conflict' })
})

test('offline verification retains decimal lexical precision and requires a separate trusted digest', async () => {
  const expected = '{"first_difference":{"value":1.0},"markdown":"\\u4e2d","version":1}'
  const trusted = createHash('sha256').update(expected).digest('hex')
  const raw = '{"markdown":"中","version":1,"first_difference":{"value":1.0},"digest":"' + trusted + '"}'
  const envelope = '{"success":true,"data":' + raw + '}'
  const checked = await verifyLabWire('compare', JSON.parse(raw), envelope)
  const file = comparisonJson(checked)
  assert.equal(await verifyComparisonFile(file, trusted), '中')
  await assert.rejects(verifyComparisonFile(file.replace('1.0', '1'), trusted))
  await assert.rejects(verifyComparisonFile(file.replace('"version":1', '"version":2,"version":1'), trusted))
  await assert.rejects(verifyComparisonFile(file, digest))
})

test('journal requests keep their own cursor, sequence and event checksum', async () => {
  const query = { ...ref, stream: 'journal', offset: 0, limit: 5 }
  const payload = { action: '', actor_id: 0, data: {}, kind: 'selection', native_id: null,
    outcome: 'unselected', platform: 'twitter', round: 0, simulated_minutes: 0 }
  const event = { ...payload, event_id: uid(12), seq: 1, platform_index: 0, recorded_at: '2026-12-21T00:00:00Z',
    graph_state: 'pending', sha256: createHash('sha256').update(JSON.stringify(payload)).digest('hex') }
  const page = { version: 1, launch_id: uid(1), revision, total: 1, next: null, events: [event] }
  assert.equal(validateLabReply('recording', page, query, plans, 'test'), page)
  assert.equal(await verifyLabWire('recording', page, '', query), page)
  assert.throws(() => labRequest('recording', { ...query, stream: 'unknown' }, plans, 'test'))
  assert.throws(() => validateLabReply('recording', { ...page, next: 1 }, query, plans, 'test'))
  await assert.rejects(verifyLabWire('recording', { ...page, events: [{ ...event, outcome: 'selected' }] }, '', query))
})

test('comparison questions bind to a summary and both ordered arms', () => {
  const input = { control: nativeLaunchIdentity(control), fork: nativeLaunchIdentity(fork), digest,
    question: 'summary', language: 'ms', parent_revision: null }
  const wire = query => labRequest('experiment-report', query, plans, 'test')
  assert.deepEqual(JSON.parse(wire(input)), input)
  assert.throws(() => wire({ ...input, parent_revision: seal }))
  assert.throws(() => wire({ ...input, control: input.fork }))
  for (const question of ['challenge', 'followup']) {
    assert.throws(() => wire({ ...input, question }))
    assert.doesNotThrow(() => wire({ ...input, question, parent_revision: seal }))
  }
  assert.throws(() => wire({ ...input, question: 'unbounded' }))
})

test('Lab displays round zero, keyboard steps between identical rows and never renders original evidence as markup', async () => {
  const dom = new JSDOM('<!doctype html><body><main></main></body>')
  for (const k of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[k] = dom.window[k]
  const { createApp, h, nextTick } = await import('vue')
  const file = new URL('../src/components/workbench/ExperimentLab.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const { content } = compileScript(descriptor, { id: 'lab11', inlineTemplate: true, genDefaultAs: 'Lab' })
  const code = content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, _q, path) => 'from ' + JSON.stringify(new URL(path, file).href))
  const Lab = (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default Lab').toString('base64'))).default
  const record = { value: launch, preparation: { actors: [{ name: '<img src=x>' }], options: { seed: 0 }, source: {} } }
  for (const locale of ['en', 'ms', 'zh']) {
    const root = document.querySelector('main')
    const calls = []
    const app = createApp({ render: () => h(Lab, { record, locale, methods: { recording: async payload => {
      calls.push(payload)
      return recording
    } } }) })
    app.mount(root)
    try {
      root.querySelector('.replay').click()
      await new Promise(resolve => setImmediate(resolve))
      assert.equal(calls.length, 1)
      assert.equal(calls[0].stream, undefined)
      assert.ok(root.querySelector('.open-journal'))
      assert.ok(root.textContent.includes(labCopy(locale).round + ' 0'))
      assert.ok(root.textContent.includes('twitter #0'))
      root.querySelector('.lanes').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight' }))
      await nextTick()
      assert.ok(root.textContent.includes('twitter #1'))
      const dialog = root.querySelector('dialog')
      dialog.showModal = () => {}
      root.querySelector('.evidence').click()
      await nextTick()
      assert.ok(dialog.textContent.includes('<img'))
      assert.equal(root.querySelector('img'), null)
    } finally { app.unmount() }
  }
  for (const [failed, label] of [[1, 'shared'], [2, 'control'], [3, 'fork']]) {
    const root = document.querySelector('main')
    const reads = []
    const methods = {
      recording: async payload => {
        reads.push(payload.launch_id)
        if (payload.launch_id === uid(failed)) throw { code: 'observations_unavailable' }
        return { ...recording, launch_id: payload.launch_id }
      },
      compare: async () => { reads.push('unexpected comparison') }
    }
    const app = createApp({ render: () => h(Lab, {
      record, control: { value: control }, fork: { value: fork }, methods
    }) })
    app.mount(root)
    try {
      root.querySelector('.compare').click()
      await new Promise(resolve => setImmediate(resolve))
      assert.deepEqual(reads, [uid(1), uid(2), uid(3)].slice(0, failed))
      assert.ok(root.textContent.includes(labCopy('en')[label] + ' · ' + labCopy('en').error))
    } finally { app.unmount() }
  }
  dom.window.close()
})
