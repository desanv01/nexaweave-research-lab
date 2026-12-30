import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash, randomUUID, webcrypto } from 'node:crypto'
import { activityOrigin, logOrigin, reviewDetails, reviewOrigin } from '../src/utils/nativeOrigin.js'
import { nativeOriginCopy } from '../src/i18n/nativeOrigin.js'
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { compileScript, parse } from '@vue/compiler-sfc'
import { reportReviewCopy } from '../src/i18n/reportReview.js'

const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://127.0.0.1:5173/' })
for (const name of ['window','document','Document','Node','Element','HTMLElement','SVGElement','ShadowRoot']) {
  globalThis[name] = dom.window[name]
}
Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true })
const { createApp, nextTick, h, reactive } = await import('vue')
const file = new URL('../src/components/workbench/ReportReview.vue', import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const code = compileScript(descriptor, { id: 'review', inlineTemplate: true }).content
  .replace(/from (['"])vue\1/g, () => 'from ' + JSON.stringify(import.meta.resolve('vue')))
  .replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g, (_, quote, relative) => 'from ' + JSON.stringify(new URL(relative, file).href))
const Reader = (await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))).default
const target = { kind: 'review', operation_id: randomUUID() }
const pin = randomUUID()
const statement = '📚 A repeated claim.'
const malicious = '<img src=x onerror=alert(1)>'
const plan = {
  model: 'test', plan_sha256: 'a'.repeat(64), description: 'Pinned scope', coverage: ['Partial'],
  ceiling_microusd: 42, available_microusd: 100,
}
function record(key = target) {
  const length = Array.from(statement).length
  return {
    target: key, digest: 'b'.repeat(64), title: 'Two editions', markdown: statement + '\n' + statement,
    claims: [0,1].map(i => ({
      id: String(i + 1).repeat(64), text: statement, category: 'fact', section: 'S' + i,
      start: i * (length + 1), end: i * (length + 1) + length, refs: ['S1'],
    })),
    history: [], evidence: [{ id: 'S1', label: 'Memo', text: malicious, kind: 'source', source_revision: randomUUID() }],
    calculations: [{ label: 'Proportion', formula: '1 / 2', result: '50%', refs: ['S1'] }],
    tools: [{ name: 'query', status: 'executed', parameters: { term: malicious }, refs: ['S1'] }],
    limitations: [], investigation_ids: [pin],
  }
}
async function tick() {
  await new Promise(resolve => setImmediate(resolve))
  await nextTick()
}
async function mount(t, review, options = {}) {
  const root = document.createElement('div')
  document.body.append(root)
  const calls = []
  const props = reactive({
    graphId: 'test', connected: true, locale: 'en', target,
    review: async payload => { calls.push(payload); return review(payload) },
    ...options,
  })
  const app = createApp({ render: () => h(Reader, props) })
  app.mount(root)
  t.after(() => { app.unmount(); root.remove() })
  await tick()
  const find = selector => root.querySelector(selector)
  const field = name => find('#review-' + name)
  function change(element, value) {
    element.value = value
    element.dispatchEvent(new window.Event(element.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
  }
  const edit = (name,value) => change(field(name),value)
  async function click(name) {
    const button = field(name)
    assert.ok(button && !button.disabled, name + ' should be available')
    button.click()
    await tick()
  }
  return { root, find, field, props, calls, click, edit, change }
}

test('seed interpretation requires a successful setup action and preserves uncertain records', () => {
  const post = { action_type: 'CREATE_POST', action_args: { content: 'Opening' }, success: true, round: 0 }
  const origin = fields => {
    const item = { ...post, ...fields }
    return logOrigin(JSON.stringify(item), item)
  }
  assert.equal(origin({}), 'seed')
  assert.equal(origin({ success: false }), 'unsuccessful')
  assert.equal(origin({ event_type: 'round_start' }), '')
  assert.equal(origin({ action_type: 'LIKE_POST' }), 'unknown')
  assert.equal(origin({ action_type: 'FOLLOW' }), 'initial_follow')
  assert.equal(origin({ action_type: 'DO_NOTHING', round: 2 }), 'abstained')
  assert.equal(origin({ round: 2, action_args: { seed_transfer: {} } }), 'transfer')
  assert.equal(origin({ round: 0, action_args: { propagation: {} } }), 'transfer')
  assert.equal(origin({ round: 2 }), 'later')
  assert.equal(logOrigin(JSON.stringify(post).replace('"round":0', '"round":1e-400'), post), 'unknown')
  assert.equal(activityOrigin({ kind: 'selection', outcome: 'ineligible', round: 0 }), '')
  assert.equal(activityOrigin({ kind: 'seed', outcome: 'committed', round: 2 }), 'seed')
  assert.equal(activityOrigin({ kind: 'action', outcome: 'committed', action: 'REFRESH' }), 'exposure')
})

function native(index, item, platform = 'twitter') {
  const raw_json = typeof item === 'string' ? item : JSON.stringify(item)
  const record_sha256 = createHash('sha256').update(raw_json).digest('hex')
  const id = `[[native:${platform}:${index}:${record_sha256}]]`
  return { kind: 'simulation', id, label: id, reference: id, index, platform, text: raw_json, raw_json, record_sha256 }
}

const opening = {
  round: 0, agent_id: 0, action_type: 'CREATE_POST', success: true,
  action_args: { content: '{"post_id":77}' }, result: '{"success":true,"post_id":2}',
}
const repost = {
  round: 1, agent_id: 1, action_type: 'REPOST', success: true,
  action_args: { reposted_id: 2, new_post_id: 5, original_content: '{"post_id":77}' }, result: null,
}

test('native post IDs are displayed separately from offsets in both evidence views', async t => {
  const doc = record()
  doc.evidence.push(native(3, opening), native(9, repost), native(0, opening, 'reddit'),
    { ...native(8, opening), kind: 'source' })
  doc.claims[0].refs = doc.evidence.slice(1).map(item => item.id)
  const before = structuredClone(doc)
  const { root, props } = await mount(t, () => doc)
  for (const locale of ['en', 'zh', 'ms']) {
    props.locale = locale
    await tick()
    const copy = nativeOriginCopy(locale)
    const expected = [
      `Twitter · ${copy.offset} 3 · ${copy.created} 2`,
      `Twitter · ${copy.offset} 9 · ${copy.reposted} 2 · ${copy.created} 5`,
      `Reddit · ${copy.offset} 0 · ${copy.created} 2`,
    ]
    for (const selector of ['article.entry', 'details details']) {
      assert.deepEqual([...root.querySelectorAll(selector + ' .native-facts')].map(e => e.textContent), expected)
    }
  }
  assert.deepEqual(doc, before)
})

test('post facts reject mismatched citations, mixed origins and ambiguous native numbers', () => {
  const ref = native(3, opening)
  for (const item of [
    { ...ref, kind: 'source' }, { ...ref, text: 'altered' }, { ...ref, index: 2 },
    { ...ref, reference: 'wrong' }, { ...ref, record_sha256: '0'.repeat(64) },
    native(-0, opening), native('3', opening), native(10000, opening), native(3, opening, 'example'),
    native(3, { ...opening, platform: 'reddit' }), native(3, { ...opening, agent_id: true }),
    native(3, { ...opening, success: false }), native(3, { ...opening, result: '{"success":false,"post_id":2}' }),
    native(3, { ...opening, result: '{"success":true,"post_id":1,"post_id":2}' }),
    native(3, { ...opening, action_args: { ...opening.action_args, seed_transfer: {} } }),
    native(3, { ...opening, action_args: { ...opening.action_args, propagation: {} } }),
    native(3, { ...opening, event_type: null }), native(3, { ...opening, dependencies: [] }),
    native(9, { ...repost, result: 'failed' }), native(9, { ...repost, round: 0 }),
    native(9, JSON.stringify(repost).replace('"round":1', '"round":1.00000000000000001')),
    native(9, JSON.stringify(repost).replace('"new_post_id":5', '"new_post_id":5,"new_post_id":6')),
  ]) assert.equal(reviewDetails(item)?.posts, undefined)
  for (const value of ['0', '-1', 'true', '"2"', '2e0', '2.00000000000000001', '9007199254740992']) {
    const seed = native(3, { ...opening, result: `{"success":true,"post_id":${value}}` })
    assert.equal(reviewDetails(seed)?.posts, undefined)
    for (const field of ['"reposted_id":2', '"new_post_id":5']) {
      const raw = JSON.stringify(repost).replace(field, field.slice(0, -1) + value)
      assert.equal(reviewDetails(native(9, raw))?.posts, undefined)
    }
  }
})

test('claim review labels the exact native occurrence and keeps literal evidence unchanged across languages', async t => {
  const doc = record()
  const seed = native(0, { round: 0, action_type: 'CREATE_POST', action_args: { content: malicious }, success: true })
  const response = native(1, { event: { kind: 'action', outcome: 'committed', action: 'LIKE_POST', data: { origin: 'explicit' } },
    dependencies: [{ kind: 'seed', outcome: 'committed' }] })
  assert.equal(reviewOrigin({ ...seed, kind: 'source' }), '')
  assert.equal(reviewOrigin({ ...seed, id: response.id }), '')
  doc.evidence.push(seed, response)
  doc.claims[0].refs = [seed.id, response.id]
  const { root, props } = await mount(t, () => doc)
  for (const locale of ['en', 'zh', 'ms']) {
    props.locale = locale
    await tick()
    const copy = nativeOriginCopy(locale)
    assert.deepEqual([...root.querySelectorAll('article.entry .native-origin')].map(e => e.textContent), [copy.seed, copy.explicit])
    assert.equal(root.querySelector('article.entry blockquote').textContent, seed.raw_json)
    assert.equal(root.querySelector('img'), null)
  }
})

test('review messages cover all eight investigation locales', () => {
  const titles = new Set()
  for (const locale of ['en','zh','ms','es','fr','pt','ru','de']) {
    const copy = reportReviewCopy(locale)
    assert.deepEqual(Object.keys(copy), Object.keys(reportReviewCopy('en')))
    assert.ok(Object.values(copy).every(value => value.trim()))
    titles.add(copy.title)
  }
  assert.equal(titles.size, 8)
})

test('the second identical occurrence keeps its own anchor, reference verdicts and successor receipts', async t => {
  const doc = record()
  const saves = []
  const { root, find, field, click, change, edit } = await mount(t, payload => {
    if (payload.operation === 'read') return doc
    saves.push(payload)
    if (saves.length === 1) throw { code: 'timeout' }
    const row = { ...payload, principal: 'Reviewer', receipt_sha256: randomUUID(), binding: { ref_verdicts: payload.ref_verdicts } }
    doc.history = [...doc.history, row]
    return { ...doc }
  })
  assert.equal(find('img'), null)
  assert.ok(find('.review-tools').textContent.includes(malicious))
  assert.ok(find('.review-calculations').textContent.includes('50%'))
  const button = root.querySelectorAll('.review-claim')[1]
  button.click()
  await tick()
  assert.equal(find('mark').previousSibling.textContent, statement + '\n')
  document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  assert.equal(document.activeElement, button)
  change(find('.review-rating'), 'contradicted')
  find('input[value="contradicted"]').click()
  edit('reason', 'A different edition.')
  await tick()
  await click('save')
  await click('save')
  assert.deepEqual(saves[1], saves[0])
  assert.equal(saves[0].claim_id, doc.claims[1].id)
  assert.equal(saves[0].expected, null)
  assert.deepEqual(saves[0].ref_verdicts, { S1: 'contradicted' })
  assert.equal(field('save'), null)
  await click('reassess')
  find('input[value="insufficient"]').click()
  await tick()
  assert.ok(field('save').disabled)
  edit('reason', 'Cutoff uncertain.')
  await tick()
  await click('save')
  assert.equal(saves[2].expected, saves[1].intent_id)
  assert.notEqual(saves[2].intent_id, saves[1].intent_id)
  assert.match(find('.review-history').textContent, /A different edition[\s\S]*Cutoff uncertain/)
  edit('filter', 'unreviewed')
  await tick()
  assert.equal(root.querySelectorAll('.review-claim').length, 1)
})

test('changing plan inputs requires a new preview, a lost start is recovered by reading once', async t => {
  const { click, edit, calls, field } = await mount(t, payload => {
    if (payload.operation === 'plan') return plan
    if (payload.operation === 'start') throw { code: 'timeout' }
    if (payload.operation === 'read') return record(payload.target)
  })
  await click('challenge')
  edit('question', 'Why?')
  await tick()
  await click('plan')
  assert.equal(field('include'), null)
  assert.equal(calls[1].kind, 'challenge')
  assert.deepEqual(calls[1].parent, target)
  assert.equal(calls[1].claim_id, '1'.repeat(64))
  edit('language', 'ms')
  await tick()
  assert.equal(field('start'), null)
  await click('plan')
  assert.notEqual(calls[1].operation_id, calls[2].operation_id)
  await click('start')
  assert.equal(calls[3].plan_sha256, plan.plan_sha256)
  assert.equal(calls[3].operation_id, calls[2].operation_id)
  assert.equal(field('start'), null)
  await click('recover')
  assert.deepEqual(calls[4], { operation: 'read', target: { kind: 'review', operation_id: calls[3].operation_id } })
  assert.equal(calls.filter(p => p.operation === 'start').length, 1)
})

test('uncited assertions require evidence for a positive or negative verdict, and can include a contrary source', async t => {
  const doc = record()
  doc.claims[0].refs = []
  const { click, edit, calls, field, find } = await mount(t, payload => {
    if (payload.operation === 'read') return doc
    return { ...doc, history: [{ ...payload, receipt_sha256: 'saved' }] }
  })
  find('input[value="contradicted"]').click()
  edit('reason', 'The roster reports different numbers.')
  await tick()
  assert.ok(field('save').disabled)
  find('.other-refs input').click()
  await tick()
  await click('save')
  assert.deepEqual(calls.at(-1).refs, ['S1'])
})

test('explicit cancellation supersedes a late generation response', async t => {
  let finish
  const { click, edit, calls, field } = await mount(t, payload => {
    if (payload.operation === 'read') return record()
    if (payload.operation === 'plan') return plan
    if (payload.operation === 'cancel') return { status: 'uncertain' }
    return new Promise(resolve => { finish = resolve })
  })
  await click('revise')
  edit('question', 'Check the date.')
  await tick()
  await click('plan')
  await click('start')
  await click('cancel')
  const operation_id = calls[2].operation_id
  assert.deepEqual(calls[3], { operation: 'cancel', operation_id })
  finish({ ...record({ kind: 'review', operation_id }), title: 'Late title' })
  await tick()
  assert.ok(!field('document').textContent.includes('Late title'))
  assert.equal(field('status').textContent.trim(), reportReviewCopy('en').uncertain)
})

test('an ordered investigation selection excludes removed IDs and respects the available allowance', async t => {
  const { calls, edit, click, field, find } = await mount(t, () => ({ ...plan, available_microusd: 0 }), { target: null })
  const ids = [randomUUID(),randomUUID(),randomUUID()]
  for (const id of ids) {
    edit('investigation', id)
    await tick()
    await click('include')
  }
  find('.pins li:nth-child(2) button').click()
  edit('question', 'Which edition?')
  await tick()
  await click('plan')
  assert.deepEqual(calls[0].investigation_ids, [ids[0],ids[2]])
  assert.equal(calls[0].parent, null)
  assert.equal(calls[0].claim_id, null)
  assert.ok(field('start').disabled)
})

test('nested external targets survive serialization and changed export authority clears all displayed content', async t => {
  const dossier = { kind: 'dossier', request: { selected: [pin], filters: { group: 4 } } }
  const { calls, field, click, root } = await mount(t, payload => {
    if (payload.operation === 'read') return record(structuredClone(payload.target))
    throw { code: 'unauthorized' }
  }, { target: dossier })
  assert.ok(field('document'))
  assert.equal(field('revise'), null)
  await click('json')
  assert.deepEqual(calls.at(-1), { operation: 'export', target: dossier })
  assert.equal(field('document'), null)
  assert.ok(!root.textContent.includes(malicious))
})

test('catalogue and comparison reauthorize saved records without starting a generation', async t => {
  const other = randomUUID()
  const { click, edit, calls, find } = await mount(t, payload => {
    if (payload.operation === 'catalogue') return {
      recent: [{ operation_id: other, kind: 'report', status: 'completed' }], investigations: [],
    }
    const data = record(payload.target)
    if (payload.target.operation_id === other) data.claims.pop()
    return data
  })
  await click('load')
  edit('record', other)
  await tick()
  await click('compare')
  // Each fixture has a different source_revision. Matching prose cannot
  // carry a judgment across that change, even for the repeated occurrence.
  assert.match(find('.review-comparison').textContent, /Added · 2/)
  assert.match(find('.review-comparison').textContent, /Removed · 1/)
  assert.deepEqual(calls.map(c => c.operation), ['read','catalogue','read','read'])
})

test('changing the project while comparing drops the late reply', async t => {
  let finish
  const other = randomUUID()
  const { click, calls, props, field, edit, root } = await mount(t, payload => {
    if (payload.target.operation_id === other) return new Promise(resolve => { finish = resolve })
    return record()
  })
  edit('record', other)
  await tick()
  await click('compare')
  assert.deepEqual(calls.map(call => call.target.operation_id), [target.operation_id, target.operation_id, other])
  props.connected = false
  props.target = null
  props.graphId = 'other'
  await tick()
  finish(record({ kind: 'review', operation_id: other }))
  props.connected = true
  await tick()
  assert.equal(field('document'), null)
  assert.ok(!root.textContent.includes(malicious))
})

test('a verified citation opens its exact repeated occurrence without leaking navigation hints into a challenge', async t => {
  const marker = '[[source:' + randomUUID() + ']]'
  const identity = { kind: 'report', report_id: randomUUID(), plan_sha256: 'a'.repeat(64) }
  const doc = record(identity)
  const line = statement + ' ' + marker
  doc.markdown = line + '\n' + line
  doc.digest = createHash('sha256').update(doc.markdown).digest('hex')
  const start = Array.from(line).length + 1
  doc.evidence[0].id = marker
  doc.claims[0].refs = [marker]
  Object.assign(doc.claims[1], { start, end: start + Array.from(statement).length, refs: [marker] })
  const readerHint = { marker, digest: doc.digest, offset: doc.claims[1].end + 1 }
  const { find, click, edit, calls, props } = await mount(t, payload => payload.operation === 'plan' ? plan : doc,
    { target: { ...identity, readerHint } })
  assert.deepEqual(calls[0].target, identity)
  assert.equal(find('mark').previousSibling.textContent, line + '\n')
  await click('challenge')
  edit('question', 'Check this occurrence')
  await tick()
  await click('plan')
  assert.equal(calls[1].claim_id, doc.claims[1].id)
  assert.deepEqual(calls[1].parent, identity)
  props.target = { ...identity, readerHint: { ...readerHint, digest: '0'.repeat(64) } }
  await tick()
  assert.equal(find('#review-challenge'), null)
  assert.match(find('#review-document').textContent, /no matching claim/)
})

test('legacy adapter placeholders are unavailable while measured empty lists retain zero', async t => {
  const doc = record()
  Object.assign(doc, { tools: [], calculations: [], limitations: ['legacy_scope'] })
  const { find, click } = await mount(t, () => structuredClone(doc))
  assert.match(find('.review-tools').textContent, /Generation history unavailable/)
  assert.match(find('.review-calculations').textContent, /Unavailable/)
  doc.limitations = []
  await click('reopen')
  assert.match(find('.review-tools').textContent, /0 recorded tools/)
  assert.match(find('.review-calculations').textContent, /0/)
})

test('opposing evidence stays bound to the marked claim and its prior assessment', async t => {
  const doc = record()
  doc.history.push({ claim_id: doc.claims[0].id, verdict: 'contradicted', intent_id: randomUUID(),
    binding: { refs: ['S1'], ref_verdicts: { S1: 'contradicted' } } })
  const { root, find } = await mount(t, () => doc)
  assert.equal(find('.opposition blockquote').textContent, malicious)
  assert.equal(find('img'), null)
  root.querySelectorAll('.review-claim')[1].click()
  await tick()
  assert.equal(find('.opposition blockquote'), null)
})
