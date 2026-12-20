import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash, webcrypto } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { checkpointReport, includeCheckpointPage, phaseOf, exportCheckpointEvidence,
  openCheckpointEvidence, CHECKPOINT_EVIDENCE_BYTES } from '../src/api/checkpointEvidence.js'
import { checkpointCopyFor } from '../src/i18n/checkpointEvidence.js'

globalThis.crypto ||= webcrypto
const canonical = value => JSON.stringify(value, (_, item) => item && typeof item === 'object' && !Array.isArray(item)
  ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0)) : item)
const hash = raw => createHash('sha256').update(raw).digest('hex')
const uid = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0')

function fixture(profile = 5) {
  const platforms = profile === 5 ? ['twitter', 'reddit'] : profile === 2 ? ['twitter'] : ['reddit']
  const names = profile === 5 ? platforms.flatMap(p => [p + '_simulation.db', p + '/actions.jsonl'])
    : profile === 2 ? ['native.sqlite3', 'actions.jsonl'] : ['native.sqlite3']
  const files = names.map(name => ({ name, size: 8192, sha256: hash(name) }))
  const manifest = { schema_version: 1, files }
  const checkpoint = { mode: 'continue', source_run_id: uid(1), checkpoint_sha256: hash('parent') }
  const launch = {
    schema_version: profile, checkpoint, launch_sha256: hash('child launch'), state: 'completed',
    request: { run_id: uid(2), platforms, max_rounds: profile === 5 ? 4 : 1, seed: 7,
      runtime_sha256: hash('runtime'), artifact_sha256: hash('artifact'), principal: 'private-owner' },
    receipt: { outcome: 'completed', request_fingerprint: hash('request'),
      evidence_sha256: profile === 4 ? files[0].sha256 : hash(canonical(manifest)) },
  }
  const info = { source_run_id: uid(1), checkpoint_sha256: hash('parent'), completed_round: profile === 4 ? 0 : 1,
    prefix_records: profile === 5 ? { twitter: 20, reddit: 1 } : profile === 2 ? { twitter: 20 } : { reddit: 3 } }
  const selection = { launch, checkpoint_info: info, preparation: { plan_sha256: hash('plan'),
    projection_sha256: hash('graph'), actors: [{ name: 'private-name' }, {}],
    options: profile === 5 ? { paired_checkpoint_round: 3 } : {} } }
  function page(platform, offset = 0) {
    const base = { schema_version: profile, platform, launch, offset }
    if (profile === 4) {
      const records = ['sign_up', 'sign_up', 'create_post', 'create_comment'].map((action, index) => ({
        index, action, actor_id: index % 2, trace_id: index + 1, simulated_at: '2026-12-20 00:00:00',
        data: index < 2 ? {} : { [index === 2 ? 'post_id' : 'comment_id']: 1, content: 'private-message' },
      }))
      return { ...base, evidence: { file: files[0] }, total_records: 4, limit: 3, records: records.slice(offset, offset + 3) }
    }
    const total = platform === 'twitter' ? 21 : 2
    const records = Array.from({ length: total }, (_, index) => {
      const raw_json = JSON.stringify({ action_type: 'CREATE_POST', agent_id: index % 2, success: true,
        action_args: { content: 'private-message', post_id: index + 1 }, result: 'private-response', round: 1 })
      return { index, raw_json, record_sha256: hash(raw_json) }
    })
    const counts = { action_records: total, successful_action_records: total, failed_action_records: 0, event_records: 0 }
    return { ...base, manifest, counts, total_records: total, limit: 20, records: records.slice(offset, offset + 20) }
  }
  return { selection, page }
}

test('paired report keeps exact windows, unknown boundaries and an early cut independently of record rounds', async () => {
  const { selection, page } = fixture()
  const first = includeCheckpointPage(checkpointReport(selection), page('twitter'))
  assert.equal(first.planned_round, 3)
  assert.equal(first.completed_round, 1)
  assert.equal(first.lanes[0].omitted, 1)
  assert.equal(first.lanes[1].omitted, null)
  assert.equal(includeCheckpointPage(first, page('twitter')), first)
  const later = includeCheckpointPage(first, page('twitter', 20))
  const both = includeCheckpointPage(later, page('reddit'))
  assert.deepEqual(both.lanes.map(lane => lane.omitted), [0, 0])
  assert.equal(phaseOf(both.lanes[0], 19), 'inherited')
  assert.equal(phaseOf(both.lanes[0], 20), 'resumed')
  assert.equal(phaseOf(both.lanes[1], 1), 'resumed')
  const raw = await exportCheckpointEvidence(both)
  assert.doesNotMatch(raw, /private-|raw_json|action_args|principal|token/)
  assert.deepEqual(await openCheckpointEvidence(raw), both)
  const changed = page('twitter')
  changed.records[0].record_sha256 = hash('changed')
  assert.throws(() => includeCheckpointPage(both, changed))
  const foreign = structuredClone(selection)
  foreign.checkpoint_info.source_run_id = uid(9)
  assert.throws(() => checkpointReport(foreign))
  selection.checkpoint_info.completed_round = 4
  assert.throws(() => checkpointReport(selection))
  delete selection.checkpoint_info
  assert.equal(phaseOf(checkpointReport(selection).lanes[0], 0), 'unknown')
})

test('standalone Twitter and Reddit use native record and database citations respectively', async () => {
  for (const profile of [2, 4]) {
    const { selection, page } = fixture(profile)
    const platform = profile === 2 ? 'twitter' : 'reddit'
    let report = includeCheckpointPage(checkpointReport(selection), page(platform))
    report = includeCheckpointPage(report, page(platform, profile === 2 ? 20 : 3))
    const raw = await exportCheckpointEvidence(report)
    assert.doesNotMatch(raw, /private-/)
    const saved = await openCheckpointEvidence(raw)
    const lane = saved.lanes[0], last = lane.windows[1].records[0]
    assert.equal(phaseOf(lane, last.index), 'resumed')
    if (profile === 4) {
      assert.equal(last.kind, 'CREATE_COMMENT')
      assert.equal(last.trace_id, 4)
      assert.equal(saved.files[0].sha256, saved.evidence_sha256)
    } else assert.equal(last.record_sha256, page(platform, 20).records[0].record_sha256)
  }
})

test('local reader rejects altered, oversized, duplicate and structurally invalid rehashed files', async () => {
  const { selection, page } = fixture()
  const raw = await exportCheckpointEvidence(includeCheckpointPage(checkpointReport(selection), page('twitter')))
  await assert.rejects(openCheckpointEvidence(raw.replace(uid(1), uid(9))))
  await assert.rejects(openCheckpointEvidence(raw.replace('"seed":7', '"seed":7,"seed":7')))
  await assert.rejects(openCheckpointEvidence(' '.repeat(CHECKPOINT_EVIDENCE_BYTES + 1)))
  for (const mutate of [
    r => { r.run_id = r.source_run_id }, r => { r.completed_round = 4 }, r => { r.files[0].sha256 = hash('wrong') },
    r => { r.lanes.reverse() }, r => { r.lanes[0].windows[0].records[0].content = 'secret' },
    r => { r.lanes[0].windows[0].records[1].index = 0 }, r => { r.lanes[0].omitted = 0 },
    r => { r.lanes[0].prefix_records = 22 }, r => { r.lanes[0].windows.push(r.lanes[0].windows[0]) },
  ]) {
    const body = JSON.parse(raw)
    delete body.sha256
    mutate(body.report)
    await assert.rejects(openCheckpointEvidence(canonical({ ...body, sha256: hash(canonical(body)) })))
  }
})

test('disconnected file reopen renders local citations only and reset fences a delayed read', async () => {
  const dom = new JSDOM('<!doctype html><body><main></main></body>')
  for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) {
    globalThis[key] = key === 'window' ? dom.window : dom.window[key]
  }
  const { createApp, h, nextTick, reactive } = await import('vue')
  function compile(name, child = '') {
    const file = new URL('../src/components/workbench/' + name + '.vue', import.meta.url)
    const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
    const script = compileScript(descriptor, { id: name, inlineTemplate: true }).content
      .replace(/from (['"])vue\1/g, () => 'from ' + JSON.stringify(import.meta.resolve('vue')))
      .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, q, path) => 'from ' + JSON.stringify(new URL(path, file).href))
      .replace(/import\((['"])\.\/CheckpointEvidence\.vue\1\)/, () => "import('" + child + "')")
    return 'data:text/javascript;base64,' + Buffer.from(script).toString('base64')
  }
  const { default: component } = await import(compile('NativeObservations', compile('CheckpointEvidence')))
  const { selection, page } = fixture()
  let report = includeCheckpointPage(checkpointReport(selection), page('twitter'))
  report = includeCheckpointPage(report, page('reddit'))
  const raw = await exportCheckpointEvidence(report)
  const props = reactive({ connected: false, locale: 'en', resetVersion: 0,
    methods: { page: () => assert.fail('Local evidence cannot authorize page reads') } })
  const root = document.querySelector('main')
  const app = createApp({ setup: () => () => h(component, props) })
  app.mount(root)
  try {
    const input = root.querySelector('.reopen-evidence input')
    const choose = blob => {
      Object.defineProperty(input, 'files', { value: [blob], configurable: true })
      input.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    }
    choose(new Blob([raw]))
    const deadline = Date.now() + 3000
    while (!root.querySelector('.archive') && Date.now() < deadline) await new Promise(resolve => setImmediate(resolve))
    const archive = root.querySelector('.archive')
    assert.ok(archive)
    assert.equal(archive.querySelectorAll('.citations li').length, 22)
    assert.equal(root.querySelector('.inspect-citation, .export-checkpoint, .load'), null)
    for (const locale of ['zh', 'ms', 'en']) {
      props.locale = locale
      await nextTick()
      assert.ok(archive.textContent.includes(checkpointCopyFor(locale).local))
    }
    let release
    choose({ size: raw.length, arrayBuffer: () => new Promise(resolve => { release = resolve }) })
    props.resetVersion++
    await nextTick()
    release(new TextEncoder().encode(raw).buffer)
    await nextTick()
    assert.equal(root.querySelector('.archive'), null)
  } finally {
    app.unmount()
    dom.window.close()
  }
})
