// NW-08. Keep the page, navigation, preparation and launch panels mounted
// together. The rest of the workbench has no role in these two actions.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { bindingReply, revision } from './workbench-reader-fixture.mjs'
import { populationCopyFor } from '../src/i18n/populationWorkbench.js'
import { copyFor } from '../src/i18n/workbench.js'

const { window } = new JSDOM('<!doctype html><body></body>', {
  url: 'http://127.0.0.1:5173/research?entry=open', pretendToBeVisual: true,
})
for (const key of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot', 'localStorage']) globalThis[key] = window[key]
const { createApp, h, nextTick } = await import('vue')
const dataModule = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
const locale = dataModule('import { ref } from ' + JSON.stringify(import.meta.resolve('vue')) + '\nexport const uiLocale = ref("en")')
const empty = dataModule('export default {render(){return null}}')
function compile(path, views = {}) {
  const file = new URL('../src/' + path + '.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const script = compileScript(descriptor, { id: path, inlineTemplate: true, genDefaultAs: '__component' })
  function resolve(specifier) {
    if (specifier === 'vue') return import.meta.resolve('vue')
    if (specifier.endsWith('/i18n/index.js')) return locale
    if (specifier.endsWith('?raw')) return dataModule('export default ' + JSON.stringify(readFileSync(new URL(specifier, file), 'utf8')))
    if (specifier === '../components/workbench/AllowanceReview.js') return new URL('./allowance-render-fixture.mjs', import.meta.url).href
    if (specifier.endsWith('.vue')) return views[specifier.split('/').at(-1)] || empty
    return new URL(specifier, file).href
  }
  const code = script.content.replace(/(from |import\()(['"])([^'"]+)\2/g, (_, prefix, q, name) => prefix + JSON.stringify(resolve(name)))
  return dataModule(code + '\nexport default __component')
}
const views = Object.fromEntries(['JourneyRail', 'SimulationPreparation', 'NativeLaunch', 'PopulationWorkbench'].map(name =>
  [name + '.vue', compile('components/workbench/' + name)]))
const workbench = (await import(compile('views/ResearchWorkbench', views))).default
const shell = (await import(compile('App'))).default

test('local population guidance, late errors and focus stay scoped across journey navigation', async t => {
  const original = globalThis.fetch
  const { uiLocale } = await import(locale)
  const root = document.body.appendChild(document.createElement('div'))
  const app = createApp(workbench)
  t.after(() => { globalThis.fetch = original; app.unmount(); root.remove(); uiLocale.value = 'en' })
  let delayed = false, release, previews = 0, questions = 0
  const response = (payload, status = 200) => Response.json(payload, {
    status, headers: { 'X-Project-Revision': revision },
  })
  globalThis.fetch = async (url, options) => {
    if (url.endsWith('/api/projects/binding')) return bindingReply(url, options, 'local-fixture', '00000000-0000-4000-8000-000000000002')
    if (url.endsWith('/api/graph/data/graph_1')) return response({ success: true,
      data: { graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 } })
    if (url.endsWith('/research/graph_1')) {
      if (++questions === 2) await new Promise(resolve => { release = resolve })
      return response({ success: false, error: { code: 'research_busy' } }, 503)
    }
    assert.ok(url.endsWith('/population/graph_1/preview'))
    previews++
    if (delayed) await new Promise(resolve => { release = resolve })
    return response({ success: false, error: { code: 'empty_selection' } }, 422)
  }
  app.component('RouterLink', { render() { return h('a', this.$slots.default?.()) } })
  app.mount(root)
  const find = selector => root.querySelector(selector)
  const click = async selector => { find(selector).click(); await nextTick() }
  const until = async predicate => {
    const end = Date.now() + 3000
    while (!predicate() && Date.now() < end) await new Promise(resolve => setImmediate(resolve))
    assert.ok(predicate())
  }
  find('#bearer-token').value = 'local-fixture'
  find('#bearer-token').dispatchEvent(new window.Event('input', { bubbles: true }))
  await click('.connection-form button[type=submit]')
  await until(() => find('.rail [data-stage="2"]'))
  await click('.rail [data-stage="2"]')
  const topic = find('[data-panel="prepare"]')
  topic.focus()
  topic.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  assert.equal(document.activeElement, find('[data-panel="population"]'))
  await click('[data-panel="population"]')
  for (const locale of ['en', 'zh', 'ms']) {
    const picker = find('#workbench-language')
    picker.value = locale
    picker.dispatchEvent(new window.Event('change', { bubbles: true }))
    await nextTick()
    await click('.population-workbench .preview')
    await until(() => !find('.population-workbench fieldset').disabled)
    assert.equal(find('#population-feedback').textContent, populationCopyFor(locale).emptyGraph)
    assert.equal(find('#population-feedback').getAttribute('role'), 'status')
    assert.equal(find('#connection-status').textContent.trim(), copyFor(locale).status.connected)
    assert.ok(!find('#connection-status').classList.contains('problem'))
  }
  delayed = true
  await click('.population-workbench .preview')
  await until(() => release)
  await click('.rail [data-stage="5"]')
  assert.equal(document.activeElement, find('#stage-title'))
  release()
  await until(() => !find('.connection > button'))
  assert.equal(document.activeElement, find('#stage-title'))
  assert.equal(find('#connection-status').textContent.trim(), copyFor('ms').status.connected)
  assert.equal(previews, 4)
  const ask = async () => {
    await click('.rail [data-stage="1"]')
    await click('[data-panel="question"]')
    const field = find('#question')
    field.value = 'Which edition applies?'
    field.dispatchEvent(new window.Event('input', { bubbles: true }))
    await click('.query-section[aria-labelledby="query-title"] button[type=submit]')
  }
  await ask()
  await until(() => find('#connection-status.problem'))
  await click('.rail [data-stage="5"]')
  assert.equal(find('#connection-status.problem'), null)
  release = null
  await ask()
  await until(() => release)
  await click('.rail [data-stage="5"]')
  await click('.rail [data-stage="1"]')
  release()
  await until(() => !find('.connection > button'))
  assert.equal(questions, 2)
  assert.equal(find('#connection-status').textContent.trim(), copyFor('ms').status.connected)
  assert.equal(document.activeElement, find('#stage-title'))
})

test('Prepare en — open the exact third-party notice, navigate to Simulation and return without launching', async t => {
  const requests = [], original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    requests.push([options.method, new URL(url).pathname])
    if (url.endsWith('/api/projects/binding')) return bindingReply(url, options, 'local-fixture', '00000000-0000-4000-8000-000000000002')
    if (!url.endsWith('/api/graph/data/graph_1')) throw new Error('Unexpected operation')
    const data = { graph_id: 'graph_1', nodes: [], edges: [], node_count: 0, edge_count: 0 }
    return new Response(JSON.stringify({ success: true, data }), {
      headers: { 'Content-Type': 'application/json', 'X-Project-Revision': revision },
    })
  }
  const root = document.body.appendChild(document.createElement('div'))
  const app = createApp(shell)
  t.after(() => { globalThis.fetch = original; app.unmount(); root.remove() })
  app.component('RouterView', workbench)
  app.component('RouterLink', { render() { return h('a', this.$slots.default?.()) } })
  app.mount(root)
  const find = selector => root.querySelector(selector)
  const click = async selector => { find(selector).click(); await nextTick() }
  const type = (selector, value) => {
    const field = find(selector)
    field.value = value
    field.dispatchEvent(new window.Event('input', { bubbles: true }))
  }
  assert.equal(find('.stage-footer'), null)
  type('#bearer-token', 'local-fixture')
  await click('.connection-form button[type=submit]')
  const end = Date.now() + 3000
  const preparation = '.rail [data-stage="2"]'
  while (!find(preparation) && Date.now() < end) await new Promise(resolve => setImmediate(resolve))
  assert.ok(find(preparation), find('#connection-status')?.textContent)
  await click(preparation)
  assert.equal(find('.working-surface').dataset.workspace, 'prepare')
  type('#draft-name', 'Memo comparison')
  await click('.legal > details > summary')
  const notices = [...root.querySelectorAll('.legal details details > summary')]
    .filter(node => node.textContent === 'Third-party notices')
  assert.equal(notices.length, 1)
  const disclosure = notices[0].parentElement
  assert.equal(disclosure.open, false)
  notices[0].click()
  assert.equal(disclosure.open, true)
  assert.equal(disclosure.querySelector('pre[tabindex="0"]').textContent,
    readFileSync(new URL('../../THIRD_PARTY_NOTICES.md', import.meta.url), 'utf8'))
  notices[0].click()
  assert.equal(disclosure.open, false)
  await click('.legal > details > summary')
  assert.equal(find('.stage-footer button:last-child').textContent.trim(), 'Simulation →')
  await click('.stage-footer button:last-child')
  assert.equal(find('.working-surface').dataset.workspace, 'launch')
  assert.equal(find('.rail [aria-current="step"]').dataset.stage, '3')
  assert.equal(document.activeElement, find('#stage-title'))
  assert.ok(find('.native-launch .review:disabled'))
  await click('.stage-footer button:first-child')
  assert.equal(find('.working-surface').dataset.workspace, 'prepare')
  assert.equal(find('#draft-name').value, 'Memo comparison')
  assert.deepEqual(requests, [['GET', '/api/projects/binding'], ['GET', '/api/graph/data/graph_1']])
})
