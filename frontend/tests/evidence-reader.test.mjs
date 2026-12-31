import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash, webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1/' })
for (const key of ['window', 'document', 'Document', 'Node', 'Element', 'HTMLElement', 'SVGElement', 'ShadowRoot']) {
  globalThis[key] = dom.window[key]
}
globalThis.crypto ||= webcrypto
const { createApp, nextTick, h, reactive } = await import('vue')
const { CitationReader, recordedTools } = await import('../src/components/workbench/citationReader.js')
const { FileReceipt } = await import('../src/components/workbench/fileDelivery.js')
const { highlightedParts, passagePositions } = await import('../src/components/workbench/passageDetails.js')
const { readerCopy } = await import('../src/i18n/evidenceReader.js')
function mount(t, component, data) {
  const root = document.createElement('div')
  document.body.append(root)
  const props = reactive(data)
  const app = createApp({ render: () => h(component, props) })
  app.mount(root)
  t.after(() => { app.unmount(); root.remove() })
  return { root, props }
}
test('citation inspector preserves Unicode occurrence, language, inert text and keyboard return', async t => {
  const key = 'source:11111111-1111-1111-1111-111111111111'
  const marker = '[[' + key + ']]'
  const line = '📘 East 32. ' + marker
  const body = '# Study\n<img src=x onerror=alert(1)> [[action:launch]]\n' + line + '\n' + line
  const digest = createHash('sha256').update(body).digest('hex')
  let hint
  const { root, props } = mount(t, CitationReader, {
    references: [key], body, digest, review: true, language: 'en', locale: 'zh', onInspect: value => { hint = value },
  })
  assert.equal(root.querySelector('img,script,a'), null)
  const chips = root.querySelectorAll('.citation-chip')
  assert.equal(chips.length, 2)
  assert.ok(root.textContent.includes('[[action:launch]]'))
  assert.ok(!root.textContent.includes(key))
  chips[1].click()
  await nextTick()
  await nextTick()
  assert.equal(document.activeElement, root.querySelector('aside'))
  assert.equal(root.querySelector('code').textContent, marker)
  props.locale = 'ms'
  await nextTick()
  assert.equal(root.querySelector('article').lang, 'en')
  assert.equal(root.querySelector('.inspect-citation').textContent, readerCopy('ms').inspect)
  root.querySelector('.inspect-citation').click()
  assert.deepEqual(hint, { marker, digest, offset: Array.from(body.slice(0, body.lastIndexOf(marker))).length })
  document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { bubbles: true, key: 'Escape' }))
  await nextTick()
  await nextTick()
  assert.equal(document.activeElement, chips[1])
})

test('only schema-bound saved tools are described as a trace', () => {
  const data = { schema_version: 1, executed: [] }
  assert.deepEqual(recordedTools(JSON.stringify(data)), [])
  assert.equal(recordedTools('{}'), null)
  assert.equal(recordedTools('{"schema_version":1,"executed":[],"executed":[]}'), null)
  data.executed.push({ tool: 'recorded_native_events', parameters: {}, observation: '<img src=x>' })
  assert.deepEqual(recordedTools(JSON.stringify(data)), data.executed)
  data.executed[0].tool = 'launch'
  assert.equal(recordedTools(JSON.stringify(data)), null)
})

test('retained offsets identify separate cells and page-relative regions without guessing geometry', () => {
  const source = { project_id: 'p', source_revision: 'v2', text_sha256: 'b'.repeat(64) }
  const passage = { start: 11, end: 28, page: 3 }
  const text = '📘 East 32 West 25'
  const blocks = [18,26].map((start, i) => ({ kind: 'table_cell', table: 0, row: i, cell: 1, start, end: start + 2 }))
  assert.deepEqual(passagePositions(source, passage, text, { source, blocks }).map(p => [p.coordinates, p.text]),
    [['1 / 1 / 2', '32'], ['1 / 2 / 2', '25']])
  assert.deepEqual(passagePositions(source, passage, text, { source: { ...source, source_revision: 'v1' }, blocks }), [])
  assert.deepEqual(passagePositions(source, passage, text, null), [])
  const region = { start: 7, end: 9, box: [11, 13, 27, 21] }
  const analysis = { page_analysis: [{ page: 3, regions: [region] }] }
  assert.equal(passagePositions(source, passage, text, { source, analysis })[0].text, '32')
  assert.deepEqual(passagePositions(source, { ...passage, page: 1 }, text, { source, analysis }), [])
  assert.deepEqual(highlightedParts(text, '32'), ['📘 East ', '32', ' West 25'])
})

test('cancelling a slow download returns keyboard focus to the interruption message', async t => {
  const row = { phase: 'fetching', elapsed: 10500, running: true, times: [] }
  const { root, props } = mount(t, FileReceipt, { row, locale: 'en', cancellable: true,
    onCancel: () => { props.row = { ...row, running: false, phase: 'interrupted' } } })
  const button = root.querySelector('button')
  button.focus()
  button.click()
  await nextTick()
  await nextTick()
  assert.equal(document.activeElement, root.querySelector('[role=status]'))
  assert.equal(document.activeElement.textContent, readerCopy('en').interrupted)
})

test('request state requires independent matching local bytes before a match is displayed', async t => {
  const sha256 = createHash('sha256').update('abc').digest('hex')
  const row = { phase: 'requested', size: 3, sha256, name: 'review.json', elapsed: 124, times: [] }
  const { root } = mount(t, FileReceipt, { row, locale: 'en' })
  assert.match(root.textContent, /Request sent/)
  assert.ok(!root.textContent.includes(readerCopy('en').matching))
  const input = root.querySelector('input')
  for (const [body, state] of [['abcd', 'mismatch'], ['bad', 'mismatch'], ['abc', 'matching']]) {
    Object.defineProperty(input, 'files', { configurable: true, value: [new Blob([body])] })
    input.dispatchEvent(new window.Event('change'))
    await nextTick()
    const end = Date.now() + 2000
    while (!root.textContent.includes(readerCopy('en')[state]) && Date.now() < end) await new Promise(resolve => setImmediate(resolve))
    assert.ok(root.textContent.includes(readerCopy('en')[state]))
  }
})
