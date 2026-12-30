import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { workspaceCopy } from '../src/i18n/workspace.js'
import { journeyCopy } from '../src/i18n/journey.js'

const { window } = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1:5173/research', pretendToBeVisual: true })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[name] = window[name]
const { createApp, nextTick, h, ref } = await import('vue')

async function component(name) {
  const url = new URL('../src/components/workbench/' + name + '.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(url, 'utf8'), { filename: url.pathname })
  const { content } = compileScript(descriptor, { id: name, inlineTemplate: true, genDefaultAs: '__component' })
  const code = content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, q, file) => 'from ' + JSON.stringify(new URL(file, url).href))
  return (await import('data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64'))).default
}

const History = await component('RecentOperations')
const Reader = await component('PreparationRecord')
const Rail = await component('JourneyRail')
const operation = suffix => ({
  operation_id: '00000000-0000-4000-8000-00000000000' + suffix,
  schema_version: 1, kind: 'preparation', work: 'completed', actions: ['check','open'],
  charge: 'settled', cleanup: 'closed', delivery: 'verified', fingerprint: 'a'.repeat(64), updated_at: null,
})
const ready = {
  operation_id: operation(2).operation_id, scope: { project_id: 'fixture' },
  state: 'ready', options: { platforms: ['reddit'], seed: 0, max_agents: 4, max_rounds: 2, simulation_requirement: 'Stored request' },
  source: { source_name: 'Memo', source_revision: 'edition-2', source_sha256: 'b'.repeat(64) },
  actors: [{ source_entity_uuid: 'actor', name: 'Analyst', labels: ['Person'] }],
  receipt: { artifact_sha256: 'c'.repeat(64), files: [] },
}
const settle = async () => { await new Promise(resolve => setImmediate(resolve)); await nextTick() }

test('keyboard travel does not change a stage or open history before activation', async () => {
  const host = document.body.appendChild(document.createElement('div'))
  const stage = ref(0), recent = ref(false), locale = ref('en')
  const app = createApp({
    render: () => h(Rail, { labels: journeyCopy[locale.value], stage: stage.value, home: 'Home',
      recent: recent.value, working: !recent.value, onNavigate: value => { stage.value = value },
      onHistory: () => { recent.value = true } }),
  })
  app.component('RouterLink', { render() { return h('a', this.$slots.default()) } })
  const key = value => document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { key: value, bubbles: true }))
  try {
    app.mount(host)
    const buttons = [...host.querySelectorAll('button')]
    assert.equal(buttons.length, 6)
    buttons[0].focus()
    key('ArrowRight')
    assert.equal(document.activeElement, buttons[1])
    assert.equal(stage.value, 0)
    buttons[1].click()
    await nextTick()
    assert.equal(buttons[1].getAttribute('aria-current'), 'step')
    for (const lang of ['zh', 'ms', 'en']) {
      locale.value = lang
      await nextTick()
      assert.ok(buttons[1].getAttribute('aria-label').includes(journeyCopy[lang].stages[1]))
    }
    key('End')
    assert.equal(document.activeElement, buttons[5])
    assert.equal(recent.value, false)
    buttons[5].click()
    await nextTick()
    assert.equal(host.querySelector('[aria-current]'), null)
    assert.equal(buttons[5].getAttribute('aria-expanded'), 'true')
    key('Home')
    assert.equal(document.activeElement, buttons[0])
  } finally {
    app.unmount()
    host.remove()
  }
})

test('history preserves the selected page record and exposes verified READY inputs separately from a draft', async () => {
  const host = document.body.appendChild(document.createElement('main'))
  const shown = ref(false), locale = ref('en')
  const calls = []
  const draft = Object.freeze({ ...ready.options, simulation_requirement: 'Unsent draft', platforms: ['twitter'] })
  const methods = {
    recent: async query => query.cursor ? { items: [operation(3)], next_cursor: null } :
      { items: [operation(1), operation(2)], next_cursor: 'second' },
    async verify(row, action) { calls.push([row.operation_id, action]); return row },
    async status(row, action) { calls.push([row.operation_id, 'status', action]); return { preparation: ready } },
  }
  const app = createApp({
    render: () => h('div', [
      h(History, { graph: 'fixture', methods, locale: locale.value, onPreparation: item => { shown.value = item } }),
      shown.value && h(Reader, { record: shown.value, draft, locale: locale.value, onDraft: () => { shown.value = false } }),
    ]),
  })
  const node = selector => host.querySelector(selector)
  try {
    app.mount(host)
    await settle()
    assert.ok(node('.refresh-time time'))
    const input = node('#operation-search')
    input.value = '0000'
    input.dispatchEvent(new window.Event('input'))
    await nextTick()
    host.querySelectorAll('.operation-row')[1].click()
    await settle()
    node('.next').click()
    await settle()
    assert.equal(input.value, '0000')
    node('.prev').click()
    await settle()
    assert.ok(node('.operation-row[aria-current=true]').getAttribute('aria-label').includes(ready.operation_id))
    node('[data-action=open]').click()
    await settle()
    assert.deepEqual(calls, [[ready.operation_id, 'open'], [ready.operation_id, 'status', 'open']])
    assert.equal(document.activeElement, node('#saved-preparation-title'))
    for (const lang of ['en', 'ms', 'zh']) {
      locale.value = lang
      await nextTick()
      const article = node('.saved-preparation')
      assert.ok(article.textContent.includes(workspaceCopy[lang].viewOnly))
      assert.ok(article.textContent.includes('Stored request'))
      assert.ok(article.textContent.includes('Unsent draft'))
      assert.equal(article.querySelectorAll('button').length, 1)
      assert.equal(article.querySelector('input,textarea,form'), null)
      assert.equal(article.querySelector('button').textContent, workspaceCopy[lang].back)
    }
    node('.saved-preparation button').click()
    await nextTick()
    assert.equal(node('.saved-preparation'), null)
    assert.equal(calls.length, 2)
    assert.equal(draft.simulation_requirement, 'Unsent draft')
  } finally {
    app.unmount()
    host.remove()
  }
})
