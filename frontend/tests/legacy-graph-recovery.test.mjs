import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'

// Mount the shared inherited panel with its real recovery controller. Replace
// only the application Axios entry point so no live graph service is needed.
const source = path => readFileSync(new URL(path, import.meta.url), 'utf8')
const moduleURL = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
const graphURL = moduleURL(source('../src/api/graph.js')
  .replace("import service from './index'", 'const service = request => globalThis.legacyGraphRequest(request)'))
const panelURL = moduleURL(source('../src/views/MainView.vue').split('<script>')[1].split('</script>')[0]
  .replace("from 'vue'", "from '" + import.meta.resolve('vue') + "'")
  .replace("from '../api/graph'", "from '" + graphURL + "'"))
const { createGraphRecovery, graphEvidence, graphSnapshot } = await import(graphURL)

function project(id) {
  return {
    success: true,
    data: { project_id: id, graph_id: 'published', graph_build_task_id: 'task_old', ontology: { entities: [] },
      zep_batch_id: 'earlier_batch', zep_batch_operation_id: 'earlier_operation', status: 'failed', updated_at: 'revision1' },
    graph_recovery: { generation: 5, graph_id: 'published', draft_id: 'draft', operation_id: 'batch_op',
      batch_id: 'batch', phase: 'adding', verified: 1, expected: 3, history: [] },
  }
}

function evidence(verified) {
  return { success: true, data: {
    generation: 5, operation_id: 'batch_op', graph_id: 'draft', batch_id: 'batch',
    phase: 'draft', verified, expected: 3, unconfirmed: 2 - verified, unsent: 1,
    receipts: Array.from({ length: verified }, (_, chunk_index) => ({
      chunk_index, mirofish_operation_id: 'batch_op', item_id: 'item_' + chunk_index,
      episode_uuid: 'episode_' + chunk_index, chunk_sha256: String(chunk_index).repeat(64),
    })),
  } }
}

const settle = () => new Promise(resolve => setImmediate(resolve))

test('legacy graph review checks receipts, recovers once and keeps a prior graph separate from a running task', async t => {
  const dom = new JSDOM('<div id="app"></div>')
  const saved = new Map()
  for (const key of ['window', 'document', 'Element', 'SVGElement', 'Node', 'HTMLElement', 'legacyGraphRequest']) {
    saved.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    globalThis[key] = dom.window[key]
  }
  let app
  t.after(() => {
    app?.unmount()
    dom.window.close()
    for (const [key, value] of saved) {
      if (value) Object.defineProperty(globalThis, key, value)
      else delete globalThis[key]
    }
  })
  const response = project('proj_review'), posts = [], unexpected = []
  let count = 1
  globalThis.legacyGraphRequest = async ({ method, url, data }) => {
    if (method === 'get' && url === '/api/graph/project/proj_review') return structuredClone(response)
    if (method === 'get' && url === '/api/graph/data/published') return { success: true, data: { graph_id: 'published' } }
    if (method === 'get' && url === '/api/graph/task/task_new') return new Promise(() => {})
    if (method === 'post' && url === '/api/graph/build') {
      posts.push(data)
      if (data.action === 'verify') return evidence(count)
      if (data.action === 'recover') {
        Object.assign(response.data, { status: 'graph_building', graph_build_task_id: 'task_new' })
        return { success: true, data: { project_id: 'proj_review', generation: 5, operation_id: 'batch_op',
          task_id: 'task_new', draft_id: 'draft', resumed: true } }
      }
    }
    unexpected.push([method, url])
    throw new Error('Unexpected request')
  }
  const { createApp, h, ref, nextTick } = await import('vue')
  const { GraphRecoveryPanel } = await import(panelURL)
  const locale = ref('en')
  let current
  app = createApp({ render: () => h(GraphRecoveryPanel, {
    projectId: 'proj_review', locale: locale.value, onChange: value => { current = value },
  }) })
  app.mount('#app')
  await settle()
  const action = key => document.querySelector('[data-graph-action="' + key + '"]')
  const click = async key => { assert.ok(action(key)); action(key).click(); await settle() }
  assert.deepEqual(posts, [])
  assert.equal(action('recover'), null)
  await click('verify')
  const pins = { project_id: 'proj_review', expected_generation: 5, expected_graph_id: 'published',
    expected_draft_id: 'draft', operation_id: 'batch_op' }
  assert.deepEqual(posts, [{ ...pins, action: 'verify' }])
  assert.equal(current.notice, 'blocked')
  assert.equal(action('recover'), null)
  assert.ok(document.querySelector('.gr-proof').textContent.includes('episode_0'))
  count = 2
  await click('verify')
  locale.value = 'zh'
  await nextTick()
  assert.equal(action('recover').textContent, '恢复原构建')
  locale.value = 'ms'
  await nextTick()
  assert.equal(action('recover').textContent, 'Pulihkan binaan asal')
  await click('recover')
  assert.equal(document.activeElement, document.querySelector('.gr-review'))
  assert.equal(posts.length, 2)
  document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  await nextTick()
  assert.equal(action('confirm'), null)
  await click('recover')
  const button = action('confirm')
  button.click()
  button.click()
  await settle()
  assert.deepEqual(posts.slice(2), [{ ...pins, action: 'recover' }])
  assert.equal(current.notice, 'running')
  assert.equal(current.graph.graph_id, 'published')
  assert.equal(current.active, true)
  assert.equal(action('replace'), null)
  assert.equal(action('reset'), null)
  assert.deepEqual(unexpected, [])
})

test('reviewed reset retains history and only a new pinned replacement may follow it', async t => {
  const reply = project('proj_reset'), actions = []
  let current
  const session = createGraphRecovery(value => { current = value }, {
    getProject: async () => structuredClone(reply),
    getGraphData: async graph_id => ({ success: true, data: { graph_id } }),
    reset: async (id, body) => {
      actions.push([id, body])
      Object.assign(reply.data, { status: 'ontology_generated', graph_id: null, graph_build_task_id: null,
        zep_batch_id: null, zep_batch_operation_id: null })
      Object.assign(reply.graph_recovery, { generation: 6, graph_id: null, draft_id: null,
        operation_id: null, phase: null, expected: null, verified: null, batch_id: null,
        history: [{ generation: 4, graph_id: 'published', draft: false, deleted: false },
          { generation: 5, graph_id: 'draft', draft: true, deleted: false }] })
      return { success: true, data: { mode: 'reset', generation: 6, expected_generation: 5, retained: true,
        graph_id: null, previous_graph_id: 'published', previous_draft_id: 'draft', operation_id: body.operation_id,
        fingerprint: 'a'.repeat(64), state: 'completed' } }
    },
    buildGraph: async body => { actions.push(body); throw new Error('Reply lost') },
  })
  t.after(session.dispose)
  await session.open('proj_reset')
  session.propose('replace')
  reply.data.updated_at = 'revision2'
  await session.confirm()
  assert.equal(current.stale, true)
  assert.deepEqual(actions, [])
  await session.refresh()
  session.propose('reset')
  const resetId = current.review.payload.operation_id
  await Promise.all([session.confirm(), session.confirm()])
  assert.deepEqual(actions, [['proj_reset', { operation_id: resetId, expected_generation: 5,
    expected_graph_id: 'published', expected_draft_id: 'draft' }]])
  assert.equal(current.snapshot.state.history.length, 2)
  await session.open('proj_reset')
  assert.equal(current.canBuild, false)
  session.propose('build')
  await session.confirm()
  assert.equal(actions.length, 1)
  session.propose('replace')
  const replacement = current.review.payload.operation_id
  assert.notEqual(replacement, resetId)
  await session.confirm()
  assert.deepEqual(actions[1], { project_id: 'proj_reset', action: 'replace', operation_id: replacement,
    expected_generation: 6, expected_graph_id: null, expected_draft_id: null })
  assert.equal(current.notice, 'lost')
  await session.open('proj_reset')
  assert.equal(current.uncertain, replacement)
  assert.equal(current.canReplace, false)
  assert.equal(actions.length, 2)
})

test('a missing task allows inspection only after rechecking identity and rejects substituted receipts', async t => {
  const reply = project('proj_missing')
  reply.data.status = 'graph_building'
  const snapshot = graphSnapshot(reply, 'proj_missing')
  for (const edit of [{ chunk_index: 0 }, { mirofish_operation_id: 'other' }, { episode_uuid: 'episode_0' }]) {
    const forged = evidence(2)
    Object.assign(forged.data.receipts[1], edit)
    assert.throws(() => graphEvidence(forged, snapshot), /invalid_graph_receipt/)
  }
  let current, status = 503, reads = 0
  const session = createGraphRecovery(value => { current = value }, {
    getProject: async () => { reads++; return structuredClone(reply) },
    getGraphData: async graph_id => ({ success: true, data: { graph_id } }),
    getTaskStatus: async () => { throw Object.assign(new Error(), { response: { status } }) },
  })
  t.after(session.dispose)
  await session.open('proj_missing')
  await settle()
  assert.equal(current.stale, true)
  assert.equal(current.canReplace, false)
  status = 404
  await session.refresh()
  await settle()
  assert.equal(reads, 3)
  assert.equal(current.notice, 'interrupted')
  assert.equal(current.canVerify, true)
  assert.equal(current.canRecover, false)
})

test('isolated replacement stays running with the previous graph until the new graph is published', async t => {
  const reply = project('proj_replace'), posts = []
  let current, finish
  const session = createGraphRecovery(value => { current = value }, {
    getProject: async () => structuredClone(reply),
    getGraphData: async graph_id => ({ success: true, data: { graph_id } }),
    getTaskStatus: () => new Promise(resolve => { finish = resolve }),
    buildGraph: async body => {
      posts.push(body)
      Object.assign(reply.data, { graph_build_task_id: 'replacement_task', status: 'graph_building' })
      Object.assign(reply.graph_recovery, { generation: 6, draft_id: 'isolated', operation_id: 'new_batch_op',
        phase: 'planned', batch_id: null, verified: 0 })
      return { success: true, data: { project_id: 'proj_replace', mode: 'replace', state: 'claimed',
        operation_id: body.operation_id, task_id: 'replacement_task', fingerprint: 'f'.repeat(64),
        previous_graph_id: 'published', previous_draft_id: 'draft', generation: 6, expected_generation: 5,
        graph_id: 'isolated', draft_id: 'isolated', batch_operation_id: 'new_batch_op' } }
    },
  })
  t.after(session.dispose)
  await session.open('proj_replace')
  session.propose('replace')
  const operation_id = current.review.payload.operation_id
  assert.notEqual(operation_id, 'batch_op')
  assert.deepEqual(posts, [])
  await session.confirm()
  assert.deepEqual(posts, [{ project_id: 'proj_replace', action: 'replace', operation_id,
    expected_generation: 5, expected_graph_id: 'published', expected_draft_id: 'draft' }])
  assert.equal(current.notice, 'running')
  assert.equal(current.graph.graph_id, 'published')
  assert.equal(current.canReplace, false)
  Object.assign(reply.data, { graph_id: 'isolated', status: 'graph_completed', zep_batch_operation_id: 'new_batch_op',
    zep_batch_id: 'new_batch' })
  Object.assign(reply.graph_recovery, { graph_id: 'isolated', draft_id: null, batch_id: 'new_batch',
    phase: null, verified: null, expected: null })
  finish({ success: true, data: { status: 'completed', task_id: 'replacement_task',
    result: { project_id: 'proj_replace', graph_id: 'isolated' } } })
  await settle()
  assert.equal(current.notice, 'completed')
  assert.equal(current.graph.graph_id, 'isolated')
  assert.equal(posts.length, 1)
})
