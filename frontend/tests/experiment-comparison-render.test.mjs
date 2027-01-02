// Actual compiled SFC, with controlled method promises; execution belongs to Main.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { copyFor } from '../src/i18n/workbench.js'
import { experimentPairwiseCopyFor } from '../src/i18n/experimentPairwise.js'
import { experimentTables } from '../src/api/experimentComparison.js'
const dom = new JSDOM('<!doctype html><html><body></body></html>')
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = name === 'window' ? dom.window : dom.window[name]
const { createApp, nextTick, h, reactive } = await import('vue')
const file = new URL('../src/components/workbench/ExperimentComparison.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
let code = compileScript(descriptor, { id: 'experiment-comparison', inlineTemplate: true, genDefaultAs: '__component' }).content
code = code.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`).replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_match, _quote, relative) => `from ${JSON.stringify(new URL(relative, file).href)}`)
const component = (await import(`data:text/javascript;base64,${Buffer.from(code + '\nexport default __component').toString('base64')}`)).default
const project = '11111111-1111-1111-1111-111111111111', hash = 'a'.repeat(64), malicious = '<img src=x onerror=alert(1)> 中😀 https://evil.test'
function catalog() { return { version: 1, project_id: project, project_revision: 1, cohort_manifest_digest: hash, public_projection_digest: hash, members: [{ member_id: 'm0', member_label: malicious, case_label: 'Case', run_id: project, state: 'completed', cancel_requested: true, seed: '9007199254740993', max_rounds: 2, platforms: ['twitter', 'reddit'] }, { member_id: 'm1', member_label: 'Pending member', case_label: 'Case', run_id: '22222222-2222-2222-2222-222222222222', state: 'running', cancel_requested: false, seed: '-9223372036854775808', max_rounds: 2, platforms: ['twitter'] }] } }
function result(cat, payload) {
  const members = cat.members.filter(m => payload.member_ids.includes(m.member_id)).map(m => ({ ...structuredClone(m), disposition: m.state === 'completed' ? 'successful' : 'pending', project_revision: 1, runtime_sha256: hash, prepared_artifact_sha256: hash, request_fingerprint: hash, record_digest: hash, metrics: null, recording: null }))
  const successful = members.filter(m => m.disposition === 'successful')
  for (const m of successful) {
    m.metrics = Object.fromEntries(m.platforms.map(platform => [platform, { logged_action_total: 0, logged_action_by_type: {}, final_table_counts: Object.fromEntries(experimentTables.map(t => [t, t === 'post' ? 0 : null])) }]))
    m.recording = { version: 1, recording_revision: hash, anchors: { graph_id: 'recorded.graph', simulation_id: 'simulation', branch_id: 'branch', run_id: m.run_id, project_id: project, project_revision: 1 }, platforms: [...m.platforms], runtime_sha256: hash, runtime_versions: { python: '3.11', sqlite: '3', oasis: '0.2', camel: '0.2' }, artifact_sha256: Object.fromEntries(['simulation_config.json', 'source_grounding.json', ...m.platforms.map(platform => platform === 'twitter' ? 'twitter_profiles.csv' : 'reddit_profiles.json')].map(name => [name, hash])) }
  }
  const dist = (sample, eligible) => ({ sample_count: sample, missing_count: eligible - sample, min: sample ? 0 : null, max: sample ? 0 : null, arithmetic_mean: sample ? 0 : null, median: sample ? 0 : null, population_standard_deviation: sample ? 0 : null })
  const distributions = []
  for (const label of new Set(members.map(m => m.case_label))) for (const platform of ['twitter', 'reddit']) {
    const eligible = members.filter(m => m.case_label === label && m.platforms.includes(platform))
    if (!eligible.length) continue
    const available = eligible.filter(m => m.metrics !== null)
    distributions.push({ case_label: label, platform, member_count: eligible.length, successful_count: available.length, non_successful_count: eligible.length - available.length, distinct_declared_seed_count: new Set(eligible.map(m => m.seed)).size, distinct_successful_seed_count: new Set(available.map(m => m.seed)).size, metrics: { logged_action_total: dist(available.length, eligible.length), logged_action_by_type: {}, final_table_counts: Object.fromEntries(experimentTables.map(t => [t, dist(available.filter(m => m.metrics[platform].final_table_counts[t] !== null).length, eligible.length)])) } })
  }
  const comparability_matrix = members.length === 2 ? [{ left_member_id: 'm0', right_member_id: 'm1', fields: Object.fromEntries(['seed', 'max_rounds', 'runtime_sha256', 'platforms', 'project_revision', 'prepared_artifact_sha256', 'artifact_sha256', 'runtime_versions'].map(field => { const retained = ['artifact_sha256', 'runtime_versions'].includes(field), l = retained ? members[0].recording?.[field] ?? null : members[0][field], r = retained ? members[1].recording?.[field] ?? null : members[1][field]; return [field, { left: l, right: r, equal: retained ? null : JSON.stringify(l) === JSON.stringify(r) }] })) }] : []
  return { version: 1, title: payload.title, project_id: project, project_revision: 1, cohort_manifest_digest: hash, members, accounting: { successful: successful.length, failed: 0, cancelled: 0, pending: members.length - successful.length, uncertain: 0 }, distributions, cancellation_intent: { cancel_requested_count: successful.length, overlaps_disposition_accounting: true }, distinct_declared_seed_count: members.length, distinct_successful_seed_count: successful.length, comparability_matrix, native_result_digest: hash, public_projection_digest: hash, causal_attribution_supported: false, provider_quality_assessed: false, shared_budget_enforcement_supported: false, actual_provider_spend: null, ensemble_launch_supported: false, coverage: { atomic_cohort_snapshot: false, statistics: 'descriptive_completed_available_observations_only', labels_prove_controlled_intervention: false, hashes_prove_semantic_equivalence: false, digests_are_signatures: false, possible_initial_log_duplicates: true, post_log_interviews_may_exist_in_trace: true, exact_event_row_links: false, historical_or_causal_truth: false, missing_metrics_are_zero: false } }
}
function mount(overrides = {}) {
  const props = reactive({ methods: { catalog: async () => catalog(), compare: async (payload, cat) => result(cat, payload) }, connected: true, busy: false, resetVersion: 0, locale: 'en', ...overrides })
  const root = document.createElement('div'); document.body.append(root)
  const app = createApp({ setup: () => () => h(component, props) }); app.mount(root)
  return { root, props, cleanup() { app.unmount(); root.remove() } }
}
async function settle() { for (let i = 0; i < 16; i++) { await Promise.resolve(); await nextTick() } }
function input(root, selector, value) { const el = root.querySelector(selector); el.value = value; el.dispatchEvent(new dom.window.Event('input', { bubbles: true })) }
function select(root, index) { root.querySelector('#experiment-member-' + index).click() }
async function prepare(mounted) { mounted.root.querySelector('.catalog-load').click(); await settle(); select(mounted.root, 1); await settle(); select(mounted.root, 0); await settle(); input(mounted.root, '#experiment-comparison-title', malicious); await settle() }
function submit(root) { root.querySelector('form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true })) }
test('Compare checks only setup on entry and offers saved experiments without a catalog', async () => {
  for (const locale of ['en', 'zh', 'ms']) {
    const calls = []
    const text = experimentPairwiseCopyFor(locale)
    const mounted = mount({ active: false, locale, onOpenControlled: () => calls.push('open'),
      methods: { status: async () => { calls.push('status'); return { configured: false } },
        catalog: async () => { calls.push('catalog'); return catalog() } } })
    try {
      await settle()
      assert.deepEqual(calls, [])
      mounted.props.active = true
      await settle()
      assert.equal(mounted.root.querySelector('.catalog-load'), null)
      assert.equal(mounted.root.querySelector('.feedback').textContent, text.missing)
      const button = mounted.root.querySelector('.controlled-history')
      assert.equal(button.textContent, text.saved)
      button.click()
      mounted.props.locale = 'ms'
      await settle()
      assert.deepEqual(calls, ['status', 'open'])
    } finally { mounted.cleanup() }
  }
})
test('configured runs distinguish no completions, rejected setup, denied access and unavailable reads', async () => {
  for (const [code, key] of [['experiment_binding_rejected', 'rejected'], ['experiment_access_denied', 'restricted'],
    ['experiment_unavailable', 'temporary'], [null, 'empty']]) {
    let reads = 0
    const mounted = mount({ active: true, methods: { status: async () => ({ configured: true }),
      catalog: async () => {
        reads++
        if (code) throw { code }
        const data = catalog()
        data.members[0].state = 'failed'
        return data
      } } })
    try {
      await settle()
      assert.equal(reads, 0)
      mounted.root.querySelector('.catalog-load').click()
      await settle()
      assert.equal(reads, 1)
      assert.equal(mounted.root.querySelector('.feedback').textContent, experimentPairwiseCopyFor('en')[key])
      assert.equal(mounted.root.querySelectorAll('.catalog-member').length, code ? 0 : 2)
      assert.ok(mounted.root.querySelector('.controlled-history:enabled'))
    } finally { mounted.cleanup() }
  }
})
test('leaving Compare cancels a late setup reply and keeps the newer setup result', async () => {
  let resolve, signal, calls = 0
  const mounted = mount({ active: true, methods: { status: s => ++calls === 1
    ? new Promise(r => { resolve = r; signal = s }) : Promise.resolve({ configured: false }) } })
  try {
    await settle()
    mounted.props.active = false
    await settle()
    assert.equal(signal.aborted, true)
    mounted.props.active = true
    await settle()
    resolve({ configured: true })
    await settle()
    assert.equal(mounted.root.querySelector('.catalog-load'), null)
    assert.equal(mounted.root.querySelector('.feedback').textContent, experimentPairwiseCopyFor('en').missing)
  } finally { mounted.cleanup() }
})
test('actual SFC makes no automatic requests on mount/connect/locale and uses labeled native controls', async () => {
  let calls = 0
  const mounted = mount({ connected: false, methods: { catalog: async () => { calls++; return catalog() } } })
  try {
    await settle(); assert.equal(calls, 0); assert.equal(mounted.root.querySelector('.catalog-load').disabled, true)
    mounted.props.connected = true; mounted.props.locale = 'zh'; await settle(); assert.equal(calls, 0)
    mounted.root.querySelector('.catalog-load').focus(); mounted.root.querySelector('.catalog-load').click(); await settle()
    assert.equal(calls, 1); assert.equal(mounted.root.querySelector('.member-choice').htmlFor, 'experiment-member-0')
    assert.equal(mounted.root.querySelector('#experiment-member-0').type, 'checkbox')
    assert.equal(mounted.root.querySelector('.feedback').getAttribute('role'), 'status')
    assert.equal(mounted.root.querySelector('.catalog-provenance summary').tagName, 'SUMMARY')
    mounted.props.locale = 'ms'; await settle(); assert.equal(calls, 1)
  } finally { mounted.cleanup() }
})
test('actual SFC renders inert labels, exact seeds, unavailable versus zero, comparability and provenance in three languages', async () => {
  for (const locale of ['en', 'zh', 'ms']) {
    let loads = 0, compares = 0, submitted
    const mounted = mount({
      locale,
      methods: {
        catalog: async () => { loads++; return catalog() },
        compare: async (payload, cat) => { compares++; submitted = payload; return result(cat, payload) }
      }
    })
    try {
      await prepare(mounted); assert.equal(compares, 0); submit(mounted.root); await settle()
      assert.equal(compares, 1); assert.deepEqual(submitted.member_ids, ['m0', 'm1'])
      const panel = mounted.root.querySelector('.comparison-result'), copy = copyFor(locale).experiments
      assert.equal(document.activeElement, panel)
      assert.ok(panel.textContent.includes(malicious)); assert.equal(mounted.root.querySelector('img,script,a'), null)
      assert.deepEqual([...panel.querySelectorAll('.seed')].map(n => n.textContent), ['9007199254740993', '-9223372036854775808'])
      assert.equal(panel.querySelector('.logged-total').textContent, '0'); assert.ok(panel.querySelector('.unavailable-metrics').textContent.includes(copy.unavailable))
      const table = panel.querySelector('.action-total-comparison')
      assert.equal(table.caption.textContent.trim(), copy.loggedTotal)
      const headers = [...table.tHead.rows[0].cells]
      assert.deepEqual(headers.map(cell => [cell.tagName, cell.scope, cell.textContent.trim()]), [
        ['TH', 'col', copy.members], ['TH', 'col', 'twitter']
      ])
      assert.equal(table.textContent.includes('reddit'), false)
      assert.ok(panel.textContent.includes('reddit'))
      const rows = [...table.tBodies[0].rows]
      assert.deepEqual(rows.map(({ cells: [member, total] }) => [
        member.tagName, member.scope, member.querySelector('.mono').textContent,
        total.tagName, total.textContent.trim()
      ]), [['TH', 'row', 'm0', 'TD', '0'], ['TH', 'row', 'm1', 'TD', copy.unavailable]])
      assert.deepEqual(rows.map(row => row.cells.length), [2, 2])
      assert.ok(rows[0].cells[0].textContent.includes(malicious))
      assert.ok(panel.textContent.includes(copy.cancelOverlap)); assert.ok(panel.textContent.includes(copy.limitations)); assert.ok(panel.textContent.includes(copy.spend + ': ' + copy.unknown))
      assert.ok(panel.querySelector('.comparability').textContent.includes(copy.different)); assert.ok(panel.querySelector('.comparability').textContent.includes(copy.unavailable))
      const summary = panel.querySelector('.result-provenance summary'); summary.focus(); assert.equal(document.activeElement, summary)
      assert.ok(panel.querySelector('.distributions').textContent.includes(copy.statisticLabels.missing_count))
      select(mounted.root, 1); await settle()
      assert.equal(mounted.root.querySelector('.action-total-comparison'), null)
      assert.deepEqual([loads, compares], [1, 1])
    } finally { mounted.cleanup() }
  }
})
test('pairwise report binds both recordings and preserves signed counts, zero and unavailable', async () => {
  const cat = catalog()
  cat.members[1].state = 'completed'
  cat.members[1].member_label = 'Second recording'
  const rightRevision = 'b'.repeat(64)
  let compares = 0
  const mounted = mount({ methods: {
    catalog: async () => cat,
    compare: async (payload, admittedCatalog) => {
      compares++
      const reply = result(admittedCatalog, payload)
      const [left, right] = reply.members
      right.recording.recording_revision = rightRevision
      right.metrics.twitter.logged_action_total = 3
      right.metrics.twitter.logged_action_by_type = { create_post: 3 }
      left.metrics.twitter.final_table_counts.post = 4
      right.metrics.twitter.final_table_counts.follow = 0
      reply.cancellation_intent.cancel_requested_count = 1
      const fields = reply.comparability_matrix[0].fields
      fields.artifact_sha256.equal = false
      fields.runtime_versions.equal = true

      const metrics = reply.distributions[0].metrics
      Object.assign(metrics.logged_action_total, {
        max: 3, arithmetic_mean: 1.5, median: 1.5, population_standard_deviation: 1.5
      })
      metrics.logged_action_by_type.create_post = { ...metrics.logged_action_total }
      Object.assign(metrics.final_table_counts.post, {
        max: 4, arithmetic_mean: 2, median: 2, population_standard_deviation: 2
      })
      metrics.final_table_counts.follow = {
        sample_count: 1, missing_count: 1, min: 0, max: 0, arithmetic_mean: 0, median: 0,
        population_standard_deviation: 0
      }
      return reply
    }
  } })
  try {
    await prepare(mounted)
    submit(mounted.root)
    await settle()
    const report = mounted.root.querySelector('.pairwise-report')
    assert.ok(report)
    const picker = report.querySelector('select')
    assert.equal(picker.labels[0].htmlFor, picker.id)
    assert.deepEqual([...picker.options].map(option => option.textContent.trim()), ['m0 / m1'])
    assert.equal(picker.selectedIndex, 0)
    const identities = [...report.querySelectorAll('.pairwise-members dl')].map(member =>
      [...member.querySelectorAll('dd')].slice(1).map(item => item.textContent))
    assert.deepEqual(identities, [[cat.members[0].run_id, hash], [cat.members[1].run_id, rightRevision]])
    assert.deepEqual([...report.querySelectorAll('caption')].map(caption => caption.textContent), ['twitter'])
    const counts = name => {
      const row = [...report.querySelectorAll('tbody tr')].find(item => item.querySelector('th').textContent === name)
      return [...row.querySelectorAll('td')].map(cell => cell.textContent)
    }
    const { loggedTotal, unavailable } = copyFor('en').experiments
    assert.deepEqual(counts(loggedTotal), ['0', '3', '+3'])
    assert.deepEqual(counts('post'), ['4', '0', '-4'])
    assert.deepEqual(counts('follow'), [unavailable, '0', unavailable])
    mounted.props.locale = 'zh'
    await settle()
    assert.equal(report.querySelector('h4').textContent, '成对观察报告')
    mounted.props.locale = 'ms'
    await settle()
    assert.equal(report.querySelector('h4').textContent, 'Laporan pemerhatian berpasangan')
    assert.equal(compares, 1)
    input(mounted.root, '#experiment-comparison-title', 'Changed')
    await settle()
    assert.equal(mounted.root.querySelector('.pairwise-report'), null)
  } finally { mounted.cleanup() }
})
test('UTF8 invalid input stays local; selection/title edits and refresh invalidate an admitted result', async () => {
  let loads = 0, compares = 0
  const mounted = mount({ methods: { catalog: async () => { loads++; return catalog() }, compare: async (payload, cat) => { compares++; return result(cat, payload) } } })
  try {
    await prepare(mounted); input(mounted.root, '#experiment-comparison-title', '中'.repeat(54)); await settle()
    assert.equal(mounted.root.querySelector('.compare-submit').disabled, true); submit(mounted.root); await settle(); assert.equal(compares, 0)
    assert.ok(mounted.root.querySelector('.feedback').textContent.includes(copyFor('en').experiments.invalid)); assert.equal(document.activeElement, mounted.root.querySelector('.feedback'))
    input(mounted.root, '#experiment-comparison-title', 'Valid'); submit(mounted.root); await settle(); assert.ok(mounted.root.querySelector('.comparison-result'))
    select(mounted.root, 1); await settle(); assert.equal(mounted.root.querySelector('.comparison-result'), null)
    submit(mounted.root); await settle(); assert.ok(mounted.root.querySelector('.comparison-result'))
    input(mounted.root, '#experiment-comparison-title', 'Changed'); await settle(); assert.equal(mounted.root.querySelector('.comparison-result'), null)
    mounted.root.querySelector('.catalog-load').click(); await settle(); assert.equal(loads, 2); assert.equal(mounted.root.querySelector('#experiment-comparison-title').value, ''); assert.equal(mounted.root.querySelector('#experiment-member-0').checked, false)
  } finally { mounted.cleanup() }
})
test('reset/disconnect/unmount discard pending catalog and comparison without repopulating protected state', async () => {
  for (const phase of ['catalog', 'compare']) for (const change of ['reset', 'disconnect', 'unmount']) {
    let resolve, returned
    const mounted = mount({ methods: { catalog: () => phase === 'catalog' ? new Promise(r => { resolve = r; returned = catalog() }) : Promise.resolve(catalog()), compare: (payload, cat) => new Promise(r => { resolve = r; returned = result(cat, payload) }) } })
    try {
      if (phase === 'compare') { await prepare(mounted); submit(mounted.root) } else mounted.root.querySelector('.catalog-load').click()
      await settle(); assert.ok(resolve)
      if (change === 'reset') mounted.props.resetVersion++
      else if (change === 'disconnect') mounted.props.connected = false
      else mounted.cleanup()
      await settle(); resolve(returned); await settle()
      assert.equal(mounted.root.querySelector('.catalog-member'), null); assert.equal(mounted.root.querySelector('.comparison-result'), null)
      if (change === 'unmount') continue
    } finally { if (change !== 'unmount') mounted.cleanup() }
  }
})
test('failed comparison clears prior results and unavailable catalog recovery is explicit with no retry', async () => {
  let loads = 0, compares = 0
  const mounted = mount({ methods: { catalog: async () => { if (++loads === 1) throw { code: 'experiment_unavailable' }; return catalog() }, compare: async (payload, cat) => { if (++compares === 2) throw { code: 'experiment_unavailable' }; return result(cat, payload) } } })
  try {
    mounted.root.querySelector('.catalog-load').click(); await settle(); assert.equal(loads, 1)
    assert.ok(mounted.root.textContent.includes(experimentPairwiseCopyFor('en').temporary)); assert.equal(mounted.root.querySelector('.catalog-member'), null)
    await prepare(mounted); submit(mounted.root); await settle(); assert.ok(mounted.root.querySelector('.comparison-result'))
    submit(mounted.root); await settle(); assert.equal(mounted.root.querySelector('.comparison-result'), null); assert.equal(compares, 2)
    mounted.props.locale = 'zh'; await settle(); assert.equal(loads, 2); assert.equal(compares, 2)
    assert.ok(mounted.root.textContent.includes(experimentPairwiseCopyFor('zh').temporary))
  } finally { mounted.cleanup() }
})
test('unknown/foreign result never displays and locale copy keys remain complete', async () => {
  const mounted = mount({ methods: { catalog: async () => catalog(), compare: async (payload, cat) => ({ ...result(cat, payload), project_revision: 2 }) } })
  try { await prepare(mounted); submit(mounted.root); await settle(); assert.equal(mounted.root.querySelector('.comparison-result'), null); assert.ok(mounted.root.textContent.includes(copyFor('en').experiments.invalidReply)) } finally { mounted.cleanup() }
  const keys = value => Object.keys(value).sort()
  for (const locale of ['zh', 'ms']) {
    assert.deepEqual(keys(copyFor(locale).experiments), keys(copyFor('en').experiments))
    for (const field of ['states', 'anchorLabels', 'metricLabels', 'statisticLabels', 'fieldLabels']) assert.deepEqual(keys(copyFor(locale).experiments[field]), keys(copyFor('en').experiments[field]))
  }
})
