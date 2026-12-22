import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { parse, compileScript } from '@vue/compiler-sfc'
import { bindingReply, observeDownloads, revision } from './workbench-reader-fixture.mjs'

const digest = text => createHash('sha256').update(text).digest('hex')
const result = {
  version: 1, sample: { positive: 1, complete_support: 0 }, baseline: 'a'.repeat(40), candidate: 'b'.repeat(40), workload: digest('matched'), hardware: digest('host'),
  profile: 'local', model: null,
  metrics: [
    { name: 'estimated_usd', baseline: 0, candidate: 0, status: 'equivalent' },
    { name: 'held_usd', baseline: null, candidate: null, status: 'unavailable' }
  ],
  attempts: [
    { operation: 'search', attempt: 1, status: 'completed', receipt: digest('receipt'), elapsed_ms: 47,
      evidence: { report: digest('report'), decisive: digest('source'), opposing: null },
      ranks: { lexical: [1, 0], embedding: null, hybrid: [1, 2], graph: null } },
    { operation: 'save', attempt: 1, status: 'uncertain', elapsed_ms: null, receipt: null, ranks: null }
  ]
}
const json = JSON.stringify(result), hash = digest(json)
const markdown = '# Summary\n\nResult SHA-256: ' + hash + '\n'

async function waitFor(predicate) {
  for (let i = 0; i < 200; i++) {
    if (predicate()) return
    await new Promise(resolve => setTimeout(resolve, 5))
  }
  assert.fail('Expected reader state did not arrive')
}

test('mounted Quality and cost shares a localized result, verifies both files and blocks revoked delivery', async t => {
  const dom = new JSDOM('<main></main>', { pretendToBeVisual: true })
  globalThis.window = dom.window
  for (const key of ['document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot']) globalThis[key] = window[key]
  const { createApp, h, ref, nextTick } = await import('vue')
  const { createAccessGuard } = await import('../src/api/access14.js')
  const { createQualityReader } = await import('../src/api/quality.js')
  const file = new URL('../src/components/workbench/QualityResult.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
  const compiled = compileScript(descriptor, { id: 'quality', inlineTemplate: true })
  const code = compiled.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.\.\/[^'"]+)\1/g, (_m, _q, path) => 'from ' + JSON.stringify(new URL(path, file).href))
  const { default: Reader } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))

  const auth = { origin: 'http://127.0.0.1:5001', graph: 'graph_1', token: 'test-token', revision }
  const denials = [], calls = [], downloads = observeDownloads()
  const guard = createAccessGuard({ denied: code => denials.push(code) })
  guard.bind(auth)
  const read = createQualityReader(auth, guard.fetch)
  const url = auth.origin + '/api/projects/quality'
  let revoked = false, revokeAfterFile = false, corrupt = false
  let summary = { digest: hash, encoded: json, markdown_sha256: digest(markdown) }
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    if (path.endsWith('/binding')) {
      if (revoked) return new Response('denied', { status: 403 })
      return bindingReply(path, options, auth.token, '11111111-1111-1111-1111-111111111111')
    }
    calls.push(path)
    assert.equal(options.method, 'GET')
    assert.equal(options.cache, 'no-store')
    assert.equal(options.headers.get('X-Project-Revision'), revision)
    assert.equal(options.headers.get('Authorization'), 'Bearer ' + auth.token)
    const headers = { 'Content-Type': 'application/json', 'X-Project-Revision': revision }
    if (path === url) return new Response(JSON.stringify({ success: true, data: summary }), { headers })
    const md = path === url + '/' + hash + '/markdown'
    if (!md) assert.equal(path, url + '/' + hash + '/json')
    const text = md ? markdown : json
    if (md) headers['Content-Type'] = 'text/markdown; charset=utf-8'
    headers['Content-Disposition'] = 'attachment; filename="quality.' + (md ? 'md' : 'json') + '"'
    headers['X-Content-SHA256'] = digest(text)
    revoked = revokeAfterFile
    return new Response(corrupt ? text + 'changed' : text, { headers })
  })

  const locale = ref('en'), advanced = ref(false), open = ref(false)
  let reviews = 0
  const app = createApp({ render: () => open.value && h(Reader, {
    reviewLabel: 'Challenge a report', onReview: () => { reviews++ },
    locale: locale.value, advanced: advanced.value, read, onClose: () => { open.value = false }
  }) })
  const root = document.querySelector('main'), find = selector => root.querySelector(selector)
  app.mount(root)
  t.after(() => { app.unmount(); guard.clear(); downloads.restore(); window.close() })
  assert.deepEqual(calls, [])
  open.value = true
  await waitFor(() => find('.summary'))
  assert.equal(document.activeElement, find('h2'))
  assert.match(root.textContent, /1 \/ 2/)
  assert.match(root.textContent, /0 USD/)
  assert.match(root.textContent, /Unavailable/)
  assert.equal(find('table'), null)
  assert.ok(root.textContent.includes(digest('source')))
  find('[data-review]').click()
  assert.equal(reviews, 1)
  advanced.value = true
  for (const [lang, title, missing] of [['en', 'Quality and cost', 'Missing'], ['zh', '质量与成本', '未找到'], ['ms', 'Kualiti dan kos', 'Tiada']]) {
    locale.value = lang
    await nextTick()
    assert.equal(find('h2').textContent, title)
    assert.ok(find('article').textContent.includes(missing))
    assert.ok(find('article').textContent.includes(digest('receipt')))
    assert.ok(find('table th[scope=row]'))
  }
  assert.deepEqual(calls, [url])
  for (const [format, name, expected] of [['json', 'quality.json', json], ['markdown', 'quality.md', markdown]]) {
    find('[data-export=' + format + ']').click()
    await waitFor(() => downloads.clicked.at(-1)?.name === name)
    assert.equal(await downloads.created.at(-1).text(), expected)
    assert.ok(find('[role=status]').textContent.includes(digest(expected)))
  }
  corrupt = true
  find('[data-export=json]').click()
  await waitFor(() => find('[role=alert]'))
  assert.equal(find('table'), null)
  assert.equal(downloads.created.length, 2)
  corrupt = false
  find('button').click()
  await waitFor(() => find('table'))
  revokeAfterFile = true
  find('[data-export=markdown]').click()
  await waitFor(() => find('[role=alert]'))
  assert.deepEqual(denials, ['source_denied'])
  assert.equal(downloads.created.length, 2)
  assert.ok(!root.textContent.includes(hash))

  revoked = false
  guard.bind(auth)
  summary = { ...summary, encoded: JSON.stringify({ ...result, profile: 'hosted', model: 'deepseek-flash' }) }
  await assert.rejects(read(new AbortController().signal), { code: 'invalid_reply' })
  summary = null
  find('button').click()
  await waitFor(() => root.textContent.includes('Belum ada hasil'))
  find('h2').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  await nextTick()
  assert.equal(find('section'), null)
})
