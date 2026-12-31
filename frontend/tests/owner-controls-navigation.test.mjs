// NW-08. Keep the page, navigation, preparation and launch panels mounted
// together. The rest of the workbench has no role in these two actions.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { bindingReply, revision } from './workbench-reader-fixture.mjs'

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
const views = Object.fromEntries(['JourneyRail', 'SimulationPreparation', 'NativeLaunch'].map(name =>
  [name + '.vue', compile('components/workbench/' + name)]))
const workbench = (await import(compile('views/ResearchWorkbench', views))).default
const shell = (await import(compile('App'))).default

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
