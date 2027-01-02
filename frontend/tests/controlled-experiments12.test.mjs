import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { checkReport, controlledPayload, controlledReply, nextMember, validDesign, verifyControlledFile } from '../src/api/controlledExperiments.js'
import { createWorkbenchClient } from '../src/api/workbench.js'
import { controlledCopy } from '../src/i18n/controlledExperiments.js'

const uid = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0')
const hash = 'a'.repeat(64), other = 'b'.repeat(64)
const experiment_id = uid(12), model = 'synthetic', models = [model]
const specs = [2, 3].map(actors => ({ actors, seed: 11, rounds: 3, model }))
const preparation = { operation_id: uid(6), plan_sha256: hash }
const ready = { ...preparation, state: 'ready', display_graph_id: 'graph', model_calls_started: true,
  actors: [{}, {}, {}], receipt: { artifact_sha256: hash }, options: { seed: 11, max_rounds: 3, platforms: ['twitter'] },
  project_revision: 2, scope: { project_id: uid(2) }, source: { source_revision: hash, source_sha256: other } }
const header = { experiment_id, title: 'Library', revision: hash }
const members = specs.map((m, i) => ({ ...m, ordinal: i + 1, launch_id: uid(20 + i), launch_sha256: hash,
  artifact_sha256: hash, ceiling_microusd: '11', state: 'completed', charge: 'settled', graph: 'unknown',
  cancel_requested: false, cleanup_pending: false, replicate: 1 }))
const plan = { ...header, version: 1, factor: 'population', project_revision: 2, project_id: uid(2),
  preparation, platforms: ['twitter'], ceiling_microusd: '22', members, reports: [] }
const query = { action: 'report', experiment_id, revision: hash, left: 1, right: 2,
  language: 'en', question: 'summary', parent_revision: null }
const metric = { platform: 'twitter', metric: 'logged_actions', unit: 'actions', delta_unit: 'actions',
  first_round: 1, last_round: 3, left: 4, right: 6, delta: 2, left_citations: ['e'], right_citations: [] }
const content = { version: 3, experiment_id, project_id: plan.project_id, project_revision: 2, plan_revision: hash,
  title: plan.title, factor: plan.factor, left: 1, right: 2, language: 'en', question: 'summary', parent_revision: null,
  markdown: '# Library', answer: '<img src=x>', limits: ['Descriptive'], direction: 'increase', roster: members,
  platforms: ['twitter'], series_last_round: 3, metrics: [metric], distributions: [], pairs: [], transfers: [], extensions: [],
  citations: { e: { ordinal: 1, platform: 'twitter', stream: 'recording', kind: 'post', index: 0, round: 1, actor_id: 0, sha256: hash } } }
const ordered = obj => Array.isArray(obj) ? obj.map(ordered) : obj && typeof obj === 'object'
  ? Object.fromEntries(Object.keys(obj).sort().map(key => [key, ordered(obj[key])])) : obj
const digest = createHash('sha256').update(JSON.stringify(ordered(content))).digest('hex')
const report = { ...content, digest }
const json = JSON.stringify(ordered(report))
const wire = data => JSON.stringify({ success: true, data })
const bytes = str => new TextEncoder().encode(str)

test('only one reviewed factor varies, including balanced population blocks and seed replicates', () => {
  const block = specs.map(m => ({ ...m, seed: 23 }))
  const valid = data => validDesign('population', data, ready, models)
  assert.ok(valid([...specs, ...block]))
  assert.ok(!valid([...specs, block[0]]))
  assert.ok(!valid([...specs, ...block, block[0]]))
  assert.ok(!valid([specs[0], { ...specs[1], rounds: 1 }]))
  assert.ok(!valid(Array(9).fill(specs).flat()))
  assert.ok(validDesign('seed', [specs[0], specs[0]], ready, models))
  assert.ok(validDesign('horizon', [specs[0], { ...specs[0], rounds: 2 }], ready, models))
  const payload = { action: 'plan', experiment_id, preparation, factor: 'population', members: specs, title: 'Library' }
  assert.deepEqual(controlledPayload(payload, { models }, ready, 'graph'), payload)
  assert.throws(() => controlledPayload(payload, { models }, ready, 'other'))
  assert.throws(() => controlledPayload({ ...payload, prompt: 'extra' }, { models }, ready, 'graph'))
})

test('held, cleaning or uncertain members block a later start. Changed bindings or ceilings cannot replace a plan', async () => {
  const waiting = { ...members[1], state: 'planned', charge: 'none' }
  const payload = { action: 'advance', experiment_id, revision: hash, ordinal: 2 }
  for (const patch of [{ charge: 'held' }, { cleanup_pending: true }, { state: 'uncertain' }]) {
    const roster = [{ ...members[0], ...patch }, waiting]
    assert.equal(nextMember(roster).ordinal, 1)
    assert.throws(() => controlledPayload(payload, { plan: { ...plan, members: roster } }))
  }
  assert.deepEqual(controlledPayload(payload, { plan: { ...plan, members: [members[0], waiting] } }), payload)
  const reopen = { action: 'open', experiment_id }
  assert.equal(await controlledReply(plan, reopen, { expected: header }), plan)
  for (const patch of [{ revision: other }, { members: members.slice().reverse() }, { ceiling_microusd: '21' }]) {
    await assert.rejects(controlledReply({ ...plan, ...patch }, reopen, { expected: header }))
  }
})

test('ordered operands, summary lineage and exact occurrence ownership are bound to the reviewed report', async () => {
  assert.equal(checkReport(report, query, plan), report)
  for (const patch of [{ left: 2, right: 1 }, { parent_revision: other }, { version: 4 }, { plan_revision: other },
    { roster: members.slice().reverse() }, { metrics: [{ ...metric, delta: -2 }] },
    { metrics: [{ ...metric, left: null }] }, { metrics: [{ ...metric, right_citations: ['e'] }] }]) {
    assert.throws(() => checkReport({ ...report, ...patch }, query, plan))
  }
  const challenge = { ...query, question: 'challenge', parent_revision: digest }
  assert.deepEqual(controlledPayload(challenge, { plan, summary: report }), challenge)
  assert.throws(() => controlledPayload({ ...challenge, language: 'ms' }, { plan, summary: report }))
  assert.throws(() => controlledPayload({ ...challenge, parent_revision: other }, { plan, summary: report }))
  const saved = { ...plan, reports: [{ ...query, digest }] }
  const request = { action: 'read', experiment_id, digest }
  assert.equal((await controlledReply(report, request, { plan: saved }, wire(report))).json, json)
  await assert.rejects(controlledReply({ ...report, digest: other }, request, { plan: saved }, wire(report)))
  await assert.rejects(controlledReply(report, request, { plan: saved }, wire({ ...report, answer: 'other' })))
  assert.equal(await verifyControlledFile(bytes(json), digest), report.markdown)
  for (const bad of [json.slice(1), json + ' ', json.replace('Library', 'Other'), json.replace('{', '{"version":3,')]) {
    await assert.rejects(verifyControlledFile(bytes(bad), digest))
  }
  await assert.rejects(verifyControlledFile(bytes(json), other))
})

test('cold history uses protected POST and a revoked connection cannot reuse the previous result', async () => {
  const catalog = { models, plans: [header] }
  let requests = 0
  const client = createWorkbenchClient({ fetchImpl: async (url, init) => {
    if (!requests++) return Response.json({ success: true, data: { graph_id: 'graph', nodes: [], edges: [], node_count: 0, edge_count: 0 } })
    assert.equal(url, 'http://127.0.0.1:5001/api/native-launch/experiments/graph')
    assert.equal(init.method, 'POST')
    assert.equal(init.credentials, 'omit')
    assert.equal(init.headers.Authorization, 'Bearer synthetic')
    assert.equal(init.cache, 'no-store')
    assert.equal(init.redirect, 'error')
    return requests === 2 ? Response.json({ success: true, data: catalog }) : new Response('', { status: 403 })
  } })
  await client.connect({ graph: 'graph', origin: 'http://127.0.0.1:5001', token: 'synthetic' })
  assert.deepEqual(await client.controlled({ action: 'list' }), catalog)
  await assert.rejects(client.controlled({ action: 'open', experiment_id }), { code: 'origin_denied' })
  await assert.rejects(client.controlled({ action: 'list' }), { code: 'disconnected' })
  assert.equal(requests, 3)
})

function compile(name, child) {
  const file = new URL('../src/components/workbench/' + name + '.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const { content } = compileScript(descriptor, { id: name, inlineTemplate: true, genDefaultAs: 'Component' })
  const source = content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, _q, path) =>
      'from ' + JSON.stringify(path.endsWith('ControlledReport.vue') ? child : new URL(path, file).href))
  return 'data:text/javascript;base64,' + Buffer.from(source + '\nexport default Component').toString('base64')
}

test('mounted Workbench reopens without a donor, restores focus, preserves actor zero, and stops a late export', async () => {
  const dom = new JSDOM('<!doctype html><body><main></main></body>')
  for (const k of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[k] = dom.window[k]
  const { createApp, h } = await import('vue')
  const Panel = (await import(compile('ControlledExperiments', compile('ControlledReport')))).default
  const root = document.querySelector('main')
  const settle = () => new Promise(resolve => setImmediate(resolve))
  const click = async selector => { root.querySelector(selector).click(); await settle() }
  let downloads = 0
  dom.window.HTMLAnchorElement.prototype.click = () => { downloads++ }
  for (const locale of ['en', 'zh', 'ms']) {
    const noPlans = createApp({ render: () => h(Panel, { locale, connected: true,
      request: async () => ({ models: [], plans: [] }) }) })
    noPlans.mount(root)
    try {
      await click('.cx-list')
      assert.equal(root.querySelector('.cx-status').textContent, controlledCopy(locale).noPlans)
      assert.equal(root.querySelector('.cx-open'), null)
    } finally { noPlans.unmount() }
    const calls = []
    let release
    const request = async (q, context, signal) => {
      calls.push(q)
      if (q.action === 'list') return { models, plans: [header] }
      if (q.action === 'open') return { ...plan, reports: [{ ...query, digest }] }
      if (calls.length > 3) await new Promise(resolve => { release = resolve })
      return { report, json }
    }
    const app = createApp({ render: () => h(Panel, { locale, connected: true, request }) })
    app.mount(root)
    try {
      await click('.cx-list')
      assert.ok(root.textContent.includes(controlledCopy(locale).models))
      await click('.cx-open')
      await click('.cx-read')
      assert.equal(root.querySelector('img'), null)
      assert.ok(root.querySelector('.cx-delta').textContent.includes('+2'))
      await click('.cx-inspect')
      assert.ok(root.querySelector('[data-citation]').textContent.includes(controlledCopy(locale).actor + ' 0'))
      await click('.cx-close')
      assert.equal(document.activeElement, root.querySelector('.cx-inspect'))
      await click('.cx-json')
      await click('.cx-stop')
      release()
      await settle()
      assert.equal(downloads, 0)
      assert.deepEqual(calls.map(q => q.action), ['list', 'open', 'read', 'read'])
    } finally { app.unmount() }
  }
  dom.window.close()
})
