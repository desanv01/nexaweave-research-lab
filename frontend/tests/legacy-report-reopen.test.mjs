import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'

const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1/' })
for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) {
  globalThis[key] = dom.window[key]
}
const { createApp, nextTick, reactive } = await import('vue')
const { createI18n } = await import('vue-i18n')
const en = JSON.parse(readFileSync(new URL('../../locales/en.json', import.meta.url), 'utf8'))
const moduleUrl = source => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64')
const vue = JSON.stringify(import.meta.resolve('vue'))
const vueUrl = moduleUrl('export * from ' + vue + '\n' +
  'export const TransitionGroup = { inheritAttrs:false, setup(_, {slots}) { return () => slots.default?.() } }')
const fixtureUrl = moduleUrl(`
  const fixture = () => globalThis.__legacyReportRead
  export const useRoute = () => fixture().route
  export const useRouter = () => ({push: target => fixture().routes.push(target)})
  export const getReport = id => fixture().read('report', id)
  export const getReportStatus = id => fixture().read('status', id)
  export const getGraphData = id => fixture().read('graph', id)
  export const getAgentLog = id => fixture().read('agent', id)
  export const getConsoleLog = id => fixture().read('console', id)
  export const setTimeout = fn => fixture().schedule(fn, false)
  export const setInterval = fn => fixture().schedule(fn, true)
  export const clearTimeout = handle => fixture().timers.delete(handle)
  export const clearInterval = clearTimeout
`)
const imports = {
  vue: vueUrl, 'vue-i18n': import.meta.resolve('vue-i18n'), 'vue-router': fixtureUrl,
  '../api/graph': fixtureUrl, '../api/report': fixtureUrl,
  '../utils/safeMarkdown': new URL('../src/utils/safeMarkdown.js', import.meta.url).href,
  '../i18n/reportProgress.js': new URL('../src/i18n/reportProgress.js', import.meta.url).href,
  '../components/GraphPanel.vue': moduleUrl('import {h} from ' + vue + `
    export default {props:['graphData'], emits:['refresh'], setup(props, {emit}) {
      return () => h('button', {'data-graph':props.graphData?.graph_id, onClick:()=>emit('refresh')})
    }}`),
  '../components/LanguageSwitcher.vue': moduleUrl('export default { render: () => null }')
}
function compile(path) {
  const url = new URL('../src/' + path, import.meta.url)
  const { descriptor } = parse(readFileSync(url, 'utf8'), { filename: url.pathname })
  const script = compileScript(descriptor, { id: 'legacy-report', inlineTemplate: true }).content
    .replace(/from (['"])([^'"]+)\1/g, (original, _, specifier) =>
      imports[specifier] ? 'from ' + JSON.stringify(imports[specifier]) : original)
  return moduleUrl('import { setTimeout, clearTimeout, setInterval, clearInterval } from ' +
    JSON.stringify(fixtureUrl) + '\n' + script)
}
imports['../components/Step4Report.vue'] = compile('components/Step4Report.vue')
const View = (await import(compile('views/ReportView.vue'))).default
const ok = data => ({ success: true, data })
const saved = id => ({
  report_id: id, simulation_id: 'sim_1', graph_id: 'historical_' + id, status: 'completed',
  outline: { title: 'Saved ' + id, summary: 'Summary', sections: [
    { title: 'First', content: '**Recorded** 雨' }, { title: 'Second', content: 'Second paragraph' }
  ] },
  markdown_content: 'Full report'
})
const graph = id => ok({ graph_id: id, nodes: [], edges: [] })
const logs = (...entries) => ok({ from_line: 0, logs: entries })
async function flush() {
  await new Promise(resolve => setImmediate(resolve))
  await nextTick()
}

function mount(t, handlers) {
  const root = document.createElement('div')
  document.body.append(root)
  const fixture = globalThis.__legacyReportRead = {
    route: reactive({ params: { reportId: 'A' } }), routes: [], calls: [], timers: new Map(),
    schedule(fn, repeat) {
      const handle = Symbol()
      this.timers.set(handle, { fn, repeat })
      return handle
    },
    async read(kind, id) {
      this.calls.push([kind, id])
      if (handlers[kind]) return handlers[kind](id)
      if (kind === 'agent' || kind === 'console') return logs()
      if (kind === 'graph') return graph(id)
      throw Error('Unexpected read')
    },
    async poll() {
      const pending = [...this.timers].filter(([, timer]) => !timer.repeat)
      assert.equal(pending.length, 1)
      const [handle, timer] = pending[0]
      this.timers.delete(handle)
      timer.fn()
      await flush()
    },
    root, find: selector => root.querySelector(selector)
  }
  const app = createApp(View)
  app.use(createI18n({ legacy: false, locale: 'en', messages: { en } }))
  app.mount(root)
  t.after(() => {
    app.unmount()
    assert.equal(fixture.timers.size, 0)
    root.remove()
    delete globalThis.__legacyReportRead
  })
  return fixture
}

test('sealed report reopens without a terminal log and refreshes only its historical graph', async t => {
  let available = false
  const view = mount(t, {
    report: id => ok(saved(id)),
    graph: id => graph(available ? id : 'current_project_graph')
  })
  await flush()
  assert.equal(view.find('.main-title').textContent, 'Saved A')
  assert.equal(view.find('.status-indicator').textContent.trim(), en.common.completed)
  assert.deepEqual([...view.root.querySelectorAll('.generated-content')].map(node => node.textContent.trim()),
    ['Recorded 雨', 'Second paragraph'])
  assert.equal(view.find('.complete-banner'), null)
  assert.equal(view.timers.size, 0)
  assert.equal(view.find('[data-graph]'), null)
  assert.equal(view.find('.left .read-state code').textContent, 'historical_A')
  available = true
  view.find('.left .read-state button').click()
  await flush()
  assert.equal(view.find('[data-graph]').dataset.graph, 'historical_A')
  view.find('[data-graph]').click()
  await flush()
  assert.deepEqual(view.calls.filter(([kind]) => kind === 'graph').map(([, id]) => id),
    ['historical_A', 'historical_A', 'historical_A'])
  view.find('.next-step-btn').click()
  assert.deepEqual(view.routes, [{ name: 'Interaction', params: { reportId: 'A' } }])
})

test('status reopens saved sections before a delayed log can replace them', async t => {
  let sealed = false
  let release
  const view = mount(t, {
    report: id => ok({ ...saved(id), status: sealed ? 'completed' : 'generating' }),
    status: id => ok({ report_id: id, simulation_id: 'sim_1', status: 'completed' }),
    agent: () => new Promise(resolve => { release = resolve })
  })
  await flush()
  assert.equal(view.find('.next-step-btn'), null)
  sealed = true
  await view.poll()
  release(logs({ action: 'section_complete', section_index: 1, details: { content: 'stale' }, timestamp: 'old' }))
  await flush()
  assert.equal(view.find('.generated-content').textContent.trim(), 'Recorded 雨')
  assert.ok(view.find('.next-step-btn'))
  assert.equal(view.timers.size, 0)
  assert.deepEqual(view.calls.filter(([kind]) => kind === 'status' || kind === 'report'),
    [['report', 'A'], ['status', 'A'], ['report', 'A']])
})

test('old graph and report replies cannot replace the next route, including a missing graph', async t => {
  let releaseGraph, releaseReport
  const view = mount(t, {
    report: id => id === 'B' ? new Promise(resolve => { releaseReport = resolve }) : ok(saved(id)),
    graph: id => {
      if (id === 'historical_A') return new Promise(resolve => { releaseGraph = resolve })
      throw Error('unavailable')
    }
  })
  await flush()
  view.route.params.reportId = 'B'
  await flush()
  view.route.params.reportId = 'C'
  await flush()
  releaseGraph(graph('historical_A'))
  releaseReport(ok(saved('B')))
  await flush()
  assert.equal(view.find('.main-title').textContent, 'Saved C')
  assert.equal(view.find('[data-graph]'), null)
  assert.equal(view.find('.left .read-state code').textContent, 'historical_C')
  assert.ok(view.find('.next-step-btn'))
  assert.deepEqual(view.calls.filter(([kind]) => kind === 'graph'),
    [['graph', 'historical_A'], ['graph', 'historical_C']])
})

test('a premature terminal log and conflicting completed identity never unlock interaction', async t => {
  let current = { ...saved('A'), status: 'planning' }
  const view = mount(t, {
    report: () => ok(current),
    agent: () => logs({ action: 'report_complete', details: {}, timestamp: 'early' }),
    status: () => ok({ report_id: 'A', simulation_id: 'sim_1', status: 'completed' })
  })
  await flush()
  assert.equal(view.find('.next-step-btn'), null)
  assert.equal(view.find('.complete-banner'), null)
  current = { ...saved('A'), simulation_id: 'other' }
  await view.poll()
  assert.ok(view.find('.right [role=alert]'))
  assert.equal(view.find('.next-step-btn'), null)
  assert.equal(view.find('[data-graph]'), null)
  assert.equal(view.timers.size, 0)
  current = saved('other')
  view.find('.right button').click()
  await flush()
  assert.ok(view.find('.right [role=alert]'))
  assert.equal(view.find('.main-title'), null)
})

test('an early status lookup never generates and a legacy markdown-only result needs no graph', async t => {
  let ready = false
  const view = mount(t, {
    report: id => {
      if (!ready) throw Object.assign(new Error('pending'), { response: { status: 404 } })
      return ok({ ...saved(id), outline: null, graph_id: null, markdown_content: '**Archived** text' })
    },
    status: id => ok({ report_id: id, simulation_id: 'sim_1', status: 'processing' })
  })
  await flush()
  assert.equal(view.find('.next-step-btn'), null)
  ready = true
  await view.poll()
  assert.equal(view.find('.generated-content').textContent.trim(), 'Archived text')
  assert.ok(view.find('.next-step-btn'))
  assert.equal(view.find('.left button'), null)
  assert.deepEqual(view.calls.filter(([kind]) => !['console', 'agent'].includes(kind)),
    [['report', 'A'], ['status', 'A'], ['report', 'A']])
})
