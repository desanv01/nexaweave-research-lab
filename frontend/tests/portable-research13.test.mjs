import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, webcrypto } from 'node:crypto'
import { parse, compileScript } from '@vue/compiler-sfc'
import { JSDOM } from 'jsdom'
import { createTransferChannel } from '../src/api/portableResearch.js'
import { transferCopy } from '../src/i18n/portableResearch.js'

globalThis.crypto ||= webcrypto
const digest = bytes => createHash('sha256').update(bytes).digest('hex')
const id = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0')
const credentials = { origin: 'http://127.0.0.1:5123', graph: 'graph_a', token: 'private-token' }
const ok = data => Response.json({ success: true, data })
const zip = Buffer.from('test fixture')
const file = new Blob([zip])
const summary = { sha256:digest(zip), bytes:zip.length, version:1, scope:'full', documents:1, history:1, graphs:0, omissions:[] }
const known = { operation_id:id(1), target_id:id(2), sha256:summary.sha256, state:'completed' }
const text = '😀 <script>bad()</script> 研究'
const passage = { evidence_id:id(4), start:0, end:[...text].length, page:1, excerpt:text, excerpt_sha256:digest(text) }
const doc = { project_id:id(5), source_revision:id(6), name:'<img src=x>.txt', text, recorded_at:'2026-01-02T00:00:00Z',
  byte_length:Buffer.byteLength(text), codepoint_length:[...text].length, text_sha256:digest(text), passages:[passage],
  original:{ media_type:'text/plain', sha256:digest(text), byte_length:Buffer.byteLength(text) } }
const project = { receipt:known, summary, documents:[doc], mapping:{ [id(4)]:id(7), [id(6)]:id(8) },
  history:{ claims:[{ fact:text, evidence_ids:[id(4)], recorded_at:doc.recorded_at }] }, graphs:[], legacy:[], archives:[] }
const catalog = { revision:3, sources:[{ source_revision:id(6), name:doc.name }], operations:[known] }

test('only pinned ZIPs, mapped evidence and byte-matching attachments pass the protected boundary', async () => {
  const calls = []
  let response, denied
  const channel = createTransferChannel({ denied: code => { denied = code }, fetchImpl: async (url, options) => {
    calls.push({ url, options }); return response
  } })
  assert.throws(() => channel.bind({ ...credentials, origin:'https://example.org:444' }))
  channel.bind(credentials)
  response = ok(summary)
  await channel.request('inspect',{ file })
  assert.equal(calls[0].options.body, file)
  assert.equal(calls[0].options.headers.Authorization, 'Bearer private-token')
  assert.equal(calls[0].options.credentials,'omit')
  assert.equal(calls[0].options.redirect,'error')
  await assert.rejects(channel.request('restore',{ file, expected:'f'.repeat(64), summary }), {code:'invalid_request'})
  assert.equal(calls.length,1)
  response = ok(known)
  await channel.request('restore',{ file, expected:summary.sha256, summary })
  assert.equal(calls[1].url, credentials.origin + '/api/transfer/restore/graph_a/' + summary.sha256)
  response = ok(project)
  assert.deepEqual(await channel.request('open',{ known }),project)
  const seal = { run_id:id(22), revision:digest('recording'), manifest:{ journal_count:0 } }
  const replay = { run_id:seal.run_id, revision:seal.revision, journal:[],
    events:[{ index:0, sha256:digest('first'), kind:'simulation_start', platform:'twitter', round:0 }] }
  response = ok(replay)
  assert.deepEqual(await channel.request('replay',{ known, seal }),replay)
  assert.deepEqual(JSON.parse(calls.at(-1).options.body),{ operation_id:known.operation_id, run_id:seal.run_id })
  response = ok({ ...replay, revision:digest('different') })
  await assert.rejects(channel.request('replay',{ known, seal }), {code:'invalid_reply'})
  response = ok({ ...replay, events:[{ ...replay.events[0], index:3 }] })
  await assert.rejects(channel.request('replay',{ known, seal }), {code:'invalid_reply'})
  for (const change of [
    item => { item.receipt.target_id = id(99) },
    item => { item.documents[0].passages[0].excerpt = 'forged' },
    item => { item.mapping[id(4)] = id(8) },
    item => { item.summary.sha256 = digest('other') },
  ]) {
    const forged = structuredClone(project)
    change(forged)
    response = ok(forged)
    await assert.rejects(channel.request('open',{ known }), { code:'invalid_reply' })
  }
  response = new Response(text, { headers:{'Content-Type':'application/octet-stream'} })
  const original = await channel.request('original',{ known,document:doc })
  assert.equal(await original.blob.text(), text)
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), { operation_id:id(1), source_revision:id(6) })
  response = new Response(zip, { headers:{'Content-Type':'application/zip','X-Archive-SHA256':digest('tampered')} })
  await assert.rejects(channel.request('reexport',{known}), {code:'invalid_reply'})
  const reviewed = { revision: 1, selection: null, expected: digest(zip) }
  const archive = () => new Response(zip, { headers: { 'Content-Type':'application/zip', 'X-Archive-SHA256':digest(zip) } })
  response = archive()
  assert.equal((await channel.request('export', reviewed)).digest, reviewed.expected)
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), reviewed)
  response = archive()
  await assert.rejects(channel.request('export', { ...reviewed, expected: digest('other') }), {code:'conflict'})
  await assert.rejects(channel.request('export', { ...reviewed, expected: null }), {code:'invalid_request'})
  response = new Response(null,{status:403})
  await assert.rejects(channel.request('catalog'), {code:'origin_denied'})
  assert.equal(denied,'origin_denied')
  await assert.rejects(channel.request('catalog'), {code:'disconnected'})
})

test('a stale reply cannot cross a transfer connection change', async () => {
  let release
  const channel = createTransferChannel({ fetchImpl: () => new Promise(resolve => { release = resolve }) })
  channel.bind(credentials)
  const pending = channel.request('catalog')
  channel.bind({ ...credentials, graph:'graph_b' })
  release(ok(catalog))
  await assert.rejects(pending,{code:'cancelled'})
  channel.clear()
})

test('inspection availability faults stay separate from uncertain writes and access refusal', async () => {
  const actions = []
  let status = 503
  const channel = createTransferChannel({ fetchImpl: async url => {
    actions.push(url.split('/').at(-2))
    return Response.json({ success: false, error: { code: 'inspection_unavailable' } }, { status })
  } })
  channel.bind(credentials)
  await assert.rejects(channel.request('inspect', { file }), { code: 'inspection_unavailable' })
  await assert.rejects(channel.request('resume', { known: { ...known, state: 'staged' } }), { code: 'transport_failure' })
  status = 403
  await assert.rejects(channel.request('inspect', { file }), { code: 'origin_denied' })
  await assert.rejects(channel.request('inspect', { file }), { code: 'disconnected' })
  assert.deepEqual(actions, ['inspect', 'resume', 'inspect'])
})

const dom = new JSDOM('<!doctype html><body></body>')
for (const name of ['window','document','Element','HTMLElement','SVGElement','Node','Document','ShadowRoot']) globalThis[name] = dom.window[name]
const { createApp, nextTick } = await import('vue')
function compile(name, child) {
  const file = new URL('../src/components/workbench/' + name + '.vue', import.meta.url)
  const { descriptor } = parse(readFileSync(file,'utf8'), { filename:file.pathname })
  const compiled = compileScript(descriptor, { id:name, inlineTemplate:true, genDefaultAs:'__component' })
  const code = compiled.content.replace(/from (['"])vue\1/g, 'from ' + JSON.stringify(import.meta.resolve('vue')))
    .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_m,_q,path) =>
      'from ' + JSON.stringify(path.endsWith('.vue') ? child : new URL(path,file).href))
  return 'data:text/javascript;base64,' + Buffer.from(code + '\nexport default __component').toString('base64')
}
const pane = (await import(compile('PortableResearch', compile('RecoveredResearch')))).default
async function settle() { for (let i=0;i<8;i++) await nextTick() }
function mount(locale, request, connected = true) {
  const root = document.createElement('div')
  document.body.append(root)
  const app = createApp(pane, { graph:'graph_a', connected, locale, request })
  app.mount(root)
  return { find: selector => root.querySelector(selector), root, cleanup: () => { app.unmount(); root.remove() } }
}

for (const locale of ['en','zh','ms']) {
  test(locale + ' reopens the journal, resolves an exact passage on demand and renders hostile text inertly', async () => {
    const calls = []
    const m = mount(locale, async action => {
      calls.push(action)
      if (action === 'catalog') return catalog
      if (action === 'open') return project
      if (action === 'search') return [{ evidence_id:id(7), excerpt:text }]
      throw new Error()
    })
    try {
      await settle()
      assert.equal(m.find('.open-recovered').textContent,transferCopy(locale).open)
      m.find('.open-recovered').click()
      await settle()
      const link = m.find('.history-row .follow-citation')
      link.click()
      await settle()
      assert.deepEqual(calls,['catalog','open','open'])
      assert.equal(m.find('.passage blockquote').textContent,text)
      assert.equal(m.find('.passage h4'),document.activeElement)
      assert.equal(m.find('img,script,a'),null)
      m.find('.passage button').click()
      await settle()
      assert.equal(link,document.activeElement)
      const search = m.find('#recovered-search')
      search.value = '研究'
      search.dispatchEvent(new dom.window.Event('input', {bubbles:true}))
      await settle()
      m.find('.search-destination').click()
      await settle()
      assert.equal(calls.at(-1),'search')
      assert.equal(m.find('blockquote').textContent,text)
    } finally { m.cleanup() }
  })
}

test('start-screen inspection needs no catalog and stages only with independent digest and consent', async () => {
  const calls = []
  const m = mount('en', async (action,input) => {
    calls.push(action)
    assert.equal(input.file,file)
    if (action === 'inspect') return summary
    if (action === 'restore') return {...known,state:'staged'}
    throw new Error()
  }, false)
  try {
    await settle()
    assert.deepEqual(calls,[])
    const field = m.find('#transfer-package')
    Object.defineProperty(field,'files',{value:[file]})
    field.dispatchEvent(new dom.window.Event('change',{bubbles:true}))
    await settle()
    m.find('.inspect-zip').click()
    await settle()
    assert.deepEqual(calls,['inspect'])
    const digestField = m.find('#transfer-sha256')
    for (const value of [digest('wrong'),summary.sha256]) {
      digestField.value = value
      digestField.dispatchEvent(new dom.window.Event('input',{bubbles:true}))
      await settle()
      assert.equal(m.find('#transfer-consent').disabled,value !== summary.sha256)
      assert.equal(m.find('.restore-package').disabled,true)
    }
    m.find('#transfer-consent').click()
    await settle()
    m.find('.restore-package').click()
    await settle()
    assert.deepEqual(calls,['inspect','restore'])
    assert.ok(m.find('.resume-restore'))
    assert.equal(m.find('.open-recovered'),null)
  } finally { m.cleanup() }
})

test('a lost resume reply reconciles through the catalog without a second write', async () => {
  const calls = []
  const m = mount('en', async action => {
    calls.push(action)
    if (action === 'catalog') return { ...catalog, operations:[{...known,state:calls.length === 1 ? 'staged':'graph'}] }
    throw new Error('lost')
  })
  try {
    await settle()
    m.find('.resume-restore').click()
    await settle()
    assert.deepEqual(calls,['catalog','resume','catalog'])
    assert.equal(m.find('.receipt strong').textContent,transferCopy('en').graph)
    assert.equal(m.find('.open-recovered'),null)
  } finally { m.cleanup() }
})

for (const locale of ['en', 'zh', 'ms']) {
  test(locale + ' retries inspection only by explicit request and points to an existing recovery', async () => {
    const calls = [], copy = transferCopy(locale)
    const m = mount(locale, async (action, input) => {
      calls.push(action)
      if (action === 'catalog') return catalog
      assert.equal(action, 'inspect')
      assert.equal(input.file, file)
      if (calls.length === 2) throw { code: 'inspection_unavailable', message: 'private reason' }
      return summary
    })
    try {
      await settle()
      const field = m.find('#transfer-package')
      Object.defineProperty(field, 'files', { value: [file] })
      field.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
      await settle()
      m.find('.inspect-zip').click()
      await settle()
      assert.deepEqual(calls, ['catalog', 'inspect'])
      assert.equal(m.find('#inspection-error').textContent, copy.inspectionUnavailable)
      assert.equal(m.find('.inspect-zip').textContent.trim(), copy.retryInspect)
      assert.equal(m.find('.restore-package'), null)
      m.find('.inspect-zip').click()
      await settle()
      assert.equal(m.find('#inspection-error'), null)
      assert.ok(m.find('#recovery-required').textContent.includes(copy.existingRecovery))
      const hash = m.find('#transfer-sha256')
      hash.value = summary.sha256
      hash.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
      await settle()
      assert.equal(m.find('#transfer-consent').disabled, true)
      assert.equal(m.find('.restore-package').disabled, true)
      m.find('#recovery-required button').click()
      assert.equal(document.activeElement, m.find('#transfer-saved'))
      assert.deepEqual(calls, ['catalog', 'inspect', 'inspect'])
    } finally { m.cleanup() }
  })
}

test('late inspection cannot enable restoration for a replacement selection', async () => {
  let release
  const m = mount('en', () => new Promise(resolve => { release = resolve }), false)
  try {
    const field = m.find('#transfer-package')
    const select = value => {
      Object.defineProperty(field, 'files', { configurable: true, value: [value] })
      field.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    }
    select(file)
    await settle()
    m.find('.inspect-zip').click()
    await settle()
    select(new Blob([zip]))
    release(summary)
    await settle()
    assert.equal(m.find('.restore-package'), null)
    assert.equal(m.find('#transfer-sha256'), null)
    assert.equal(m.find('.inspect-zip').disabled, false)
  } finally { m.cleanup() }
})

const projected = {
  ...summary, history: 15, omissions: ['incomplete_history'],
  omission_groups: [
    { table: 'mf_report.plans', state: 'failed', reason: 'no_completed_output',
      short_ids: ['123456780001', '123456780002', '123456780003'] },
    { table: 'mf_preparation.plans', state: 'cancelled', reason: 'no_completed_output',
      short_ids: ['123456780004'] },
    { table: 'mf_native_execution.runs', state: 'completed', reason: 'no_recording_seal',
      short_ids: ['123456780005'] },
    { table: 'mf_app.investigation_turns', state: 'unresolved', reason: 'no_completed_output',
      short_ids: ['123456780006'] },
  ],
}

test('inspection accepts old summaries but rejects unsupported or contradictory detail before restore', async () => {
  let value
  const channel = createTransferChannel({ fetchImpl: async (url) => {
    assert.ok(url.endsWith('/inspect/graph_a'))
    return ok(value)
  } })
  channel.bind(credentials)
  for (value of [summary, projected, { ...summary, omission_groups: [] }]) {
    assert.deepEqual(await channel.request('inspect', { file }), value)
  }
  for (const change of [
    s => { s.scope = 'limited' },
    s => { s.history = 2 },
    s => { s.omission_groups = [] },
    s => { s.omission_groups.push(s.omission_groups[1]) },
    s => { s.omission_groups[0].table = '__proto__' },
    s => { s.omission_groups[0].reason = 'no_recording_seal' },
    s => { s.omission_groups[0].state = 'completed' },
    s => { s.omission_groups[0].short_ids = ['<script>'] },
    s => { s.omission_groups[0].action = 'restore' },
  ]) {
    value = structuredClone(projected)
    change(value)
    await assert.rejects(channel.request('inspect', { file }), { code: 'invalid_reply' })
  }
  channel.clear()
})

test('reopen checks the omission summary against the retained history', async () => {
  const row = { table:'mf_report.plans', state:'failed', reason:'no_completed_output', owner_id:id(3) }
  const value = { ...project, history:{ omissions:[row] }, summary: { ...summary, omissions:['incomplete_history'],
    omission_groups:[{ ...projected.omission_groups[0], short_ids:['000000000003'] }] } }
  const channel = createTransferChannel({ fetchImpl: async () => ok(value) })
  channel.bind(credentials)
  assert.deepEqual(await channel.request('open', {known}), value)
  value.history.omissions[0].owner_id = id(4)
  await assert.rejects(channel.request('open', {known}), { code: 'invalid_reply' })
  channel.clear()
})

for (const locale of ['en', 'zh', 'ms']) {
  test(locale + ' lists six inert exclusions, distinguishes missing detail and explicit zero', async () => {
    let result = projected
    const calls = []
    const m = mount(locale, async action => { calls.push(action); return result }, false)
    const c = transferCopy(locale)
    try {
      const field = m.find('#transfer-package')
      Object.defineProperty(field, 'files', {value: [file]})
      field.dispatchEvent(new dom.window.Event('change', {bubbles:true}))
      await settle()
      m.find('.inspect-zip').click()
      await settle()
      const rows = m.root.querySelectorAll('.omission-list li')
      assert.equal(rows.length, 6)
      assert.ok(rows[0].textContent.includes(c['mf_report.plans']))
      assert.ok(rows[0].textContent.includes(c.omittedState_failed))
      assert.ok(rows[4].textContent.includes(c.no_recording_seal))
      assert.ok(rows[5].textContent.includes(c.omittedState_unresolved))
      assert.equal(rows[5].querySelector('bdi').textContent, '12345678…0006')
      assert.equal(m.find('.omission-list button'), null)
      assert.equal(m.find('.restore-package').disabled, true)
      assert.equal(m.find('#transfer-consent').checked, false)
      result = { ...summary, omissions:['incomplete_history'] }
      m.find('.inspect-zip').click()
      await settle()
      assert.equal(m.find('.omission-list'), null)
      assert.equal(m.find('.missing-inventory').textContent, c.absentInventory)
      result = { ...summary, omission_groups:[] }
      m.find('.inspect-zip').click()
      await settle()
      assert.equal(m.find('.missing-inventory'), null)
      assert.match(m.find('.omission-list').textContent, /0/)
      assert.deepEqual(calls, ['inspect', 'inspect', 'inspect'])
    } finally { m.cleanup() }
  })
}
