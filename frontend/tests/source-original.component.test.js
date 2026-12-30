// Focused V2 source component read/download contract; Main executes this case.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createHash, webcrypto } from 'node:crypto'
import { JSDOM } from 'jsdom'
import { authorizedComponentImport } from './workbench-reader-fixture.mjs'
import { parse, compileScript } from '@vue/compiler-sfc'
import { copyFor } from '../src/i18n/workbench.js'

Object.defineProperty(globalThis, 'crypto', { value: webcrypto, configurable: true })
const pendingDigests = new Set(), actualDigest = webcrypto.subtle.digest.bind(webcrypto.subtle)
webcrypto.subtle.digest = (...args) => {
  const work = actualDigest(...args); pendingDigests.add(work)
  return work.finally(() => pendingDigests.delete(work))
}
const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://127.0.0.1:5173/research' })
for (const name of ['window', 'document', 'Element', 'HTMLElement', 'SVGElement', 'Node', 'Document', 'ShadowRoot'])
  globalThis[name] = name === 'window' ? dom.window : dom.window[name]
const { createApp, nextTick, h, reactive } = await import('vue')
const path = '../src/components/workbench/SourceLibrary.vue'
const file = new URL(path, import.meta.url)
const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file.pathname })
const compiled = compileScript(descriptor, { id: path, inlineTemplate: true, genDefaultAs: '__component' })
let code = compiled.content.replace(/from (['"])vue\1/g, `from ${JSON.stringify(import.meta.resolve('vue'))}`)
code = code.replace(/from (['"])(\.{1,2}\/[^'"]+)\1/g,
  (_match, _quote, relative) => `from ${JSON.stringify(authorizedComponentImport(relative, file))}`)
const Component = (await import(`data:text/javascript;base64,${Buffer.from(`${code}\nexport default __component`).toString('base64')}`)).default
const revision = '11111111-1111-4111-8111-111111111111'
const project = '22222222-2222-4222-8222-222222222222'
const bytes = new TextEncoder().encode('%PDF-1.7\noriginal\n%%EOF')
const encoded = Buffer.from(bytes).toString('base64')
const sha = createHash('sha256').update(bytes).digest('hex')
const source = { project_id: project, source_revision: revision, source_name: 'original.pdf',
  text_sha256: createHash('sha256').update('text').digest('hex'), byte_length: 4,
  codepoint_length: 4, recorded_at: '2026-10-07T00:00:00Z' }
const binary = { contract_version: 1, project_id: project, source_revision: revision,
  media_type: 'application/pdf', byte_length: bytes.length, sha256: sha }
const metadata = { schema_version: 2, binary_retained: true, graph_ingestion_executed: false,
  source, binary }
async function settle() { for (let i = 0; i < 20; i++) { await Promise.resolve(); await nextTick() } }
async function cryptoSettle() {
  const deadline = Date.now() + 2000
  await settle()
  while (pendingDigests.size) {
    const left = deadline - Date.now()
    assert.ok(left > 0, 'bounded WebCrypto validation did not complete')
    let timer
    try {
      await Promise.race([Promise.all([...pendingDigests]), new Promise((_resolve, reject) => {
        timer = setTimeout(() => reject(new Error('bounded WebCrypto validation did not complete')), left)
      })])
    } finally { clearTimeout(timer) }
    await settle()
  }
}

const copy = copyFor('en').sources
function mountOriginal(methods) {
  const props = reactive({ connected: true, busy: false, resetVersion: 0, locale: 'en', methods })
  const root = document.createElement('div'); document.body.append(root)
  const app = createApp({ setup: () => () => h(Component, props) }); app.mount(root)
  const button = label => [...root.querySelectorAll('button')].find(item => item.textContent.trim() === label)
  const input = (selector, value) => {
    const field = root.querySelector(selector)
    field.value = value; field.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
  }
  return { props, root, app, button, input, close: () => { app.unmount(); root.remove() } }
}

for (const field of ['project_id', 'source_name', 'text_sha256', 'byte_length', 'codepoint_length', 'recorded_at']) {
  test(`original download rejects changed lookup source ${field} even with the same valid PDF bytes`, async () => {
    const effects = [], oldCreate = URL.createObjectURL, oldRevoke = URL.revokeObjectURL
    const oldClick = dom.window.HTMLAnchorElement.prototype.click
    URL.createObjectURL = () => { effects.push('blob'); return 'blob:swapped-source' }
    URL.revokeObjectURL = () => effects.push('revoke')
    dom.window.HTMLAnchorElement.prototype.click = () => effects.push('click')
    const changedSource = { ...source, [field]: {
      project_id: '33333333-3333-4333-8333-333333333333', source_name: 'different.pdf',
      text_sha256: '0'.repeat(64), byte_length: 5, codepoint_length: 3,
      recorded_at: '2026-10-08T00:00:00Z'
    }[field] }
    let changed = true
    const mounted = mountOriginal({ originalMetadata: async () => metadata,
      originalRead: async () => ({ ...metadata,
        source: changed ? changedSource : source,
        binary: changed && field === 'project_id' ? { ...binary, project_id: changedSource.project_id } : binary,
        content_base64: encoded }) })
    try {
      mounted.input('#source-original-revision', revision)
      mounted.button(copy.originalLookup).click(); await cryptoSettle()
      mounted.button(copy.originalDownload).click(); await cryptoSettle()
      assert.deepEqual(effects, [])
      assert.ok(mounted.root.querySelector('#source-feedback').textContent.includes(copy.invalidReply))
      // A failed read must not prevent a later exact read of the verified binding.
      changed = false
      mounted.button(copy.originalDownload).click(); await cryptoSettle()
      assert.deepEqual(effects, ['blob', 'click'])
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.deepEqual(effects, ['blob', 'click', 'revoke'])
    } finally {
      mounted.close(); URL.createObjectURL = oldCreate; URL.revokeObjectURL = oldRevoke
      dom.window.HTMLAnchorElement.prototype.click = oldClick
    }
  })
}

for (const late of ['success', 'failure']) {
  test(`superseded original metadata ${late} cannot replace a newer revision or its feedback`, async () => {
    const newer = '44444444-4444-4444-8444-444444444444'
    let release, firstSignal
    const newerMetadata = { ...metadata, source: { ...source, source_revision: newer },
      binary: { ...binary, source_revision: newer } }
    const mounted = mountOriginal({ originalMetadata: (identity, options) => {
      if (identity.source_revision === revision) {
        firstSignal = options.signal
        return new Promise((resolve, reject) => { release = () => late === 'success'
          ? resolve(metadata) : reject({ code: 'source_denied' }) })
      }
      assert.equal(identity.source_revision, newer)
      return Promise.resolve(newerMetadata)
    } })
    try {
      mounted.input('#source-original-revision', revision)
      mounted.button(copy.originalLookup).click(); await settle()
      mounted.input('#source-original-revision', newer); await settle()
      assert.equal(firstSignal.aborted, true)
      assert.equal(mounted.button(copy.originalLookup).disabled, false)
      mounted.button(copy.originalLookup).click(); await cryptoSettle()
      const feedback = mounted.root.querySelector('#source-feedback').textContent
      assert.ok(mounted.button(copy.originalDownload))
      release(); await cryptoSettle()
      assert.equal(mounted.root.querySelector('#source-original-revision').value, newer)
      assert.equal(mounted.root.querySelector('#source-feedback').textContent, feedback)
      assert.ok(mounted.button(copy.originalDownload))
      assert.equal(mounted.button(copy.originalLookup).disabled, false)
    } finally { mounted.close() }
  })
}

for (const mismatch of ['name', 'project']) {
  test(`uncertain original retention rejects changed ${mismatch} and keeps reconciliation identity`, async () => {
    let submitted, changed = true, submissions = 0
    const mounted = mountOriginal({
      list: async () => ({ sources: [source], has_more: false, window_limit: 20 }),
      retainOriginal: async payload => { submitted = { ...payload }; submissions++; throw { code: 'outcome_unknown' } },
      get: async () => ({ schema_version: 1, binary_retained: false, graph_ingestion_executed: false,
        source: { ...source, source_revision: submitted.source_revision, source_name: submitted.source_name }, text: 'text', passages: [] }),
      originalMetadata: async () => {
        const id = changed && mismatch === 'project' ? '33333333-3333-4333-8333-333333333333' : project
        return { ...metadata, source: { ...source, source_revision: submitted.source_revision,
          project_id: id, source_name: changed && mismatch === 'name' ? 'changed.pdf' : submitted.source_name },
        binary: { ...binary, source_revision: submitted.source_revision, project_id: id } }
      },
      originalRead: async () => { throw new Error('download must not be invoked by reconciliation') }
    })
    try {
      mounted.button(copy.load).click(); await settle()
      mounted.input('#source-name', 'original.pdf')
      const radio = mounted.root.querySelector('input[type="radio"][value="file"]')
      radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
      await settle()
      const fileInput = mounted.root.querySelector('#source-file')
      Object.defineProperty(fileInput, 'files', { configurable: true, value: [{ name: 'original.pdf',
        size: bytes.length, arrayBuffer: async () => bytes.slice().buffer }] })
      fileInput.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
      await settle()
      mounted.root.querySelector('form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
      await cryptoSettle()
      assert.ok(mounted.button(copy.originalRetain))
      mounted.button(copy.originalRetain).click(); await settle()
      assert.equal(submissions, 1)
      assert.equal(mounted.root.querySelector('.attempt h3').textContent, copy.uncertain)
      mounted.button(copy.inspectAttempt).click(); await settle()
      assert.ok(mounted.root.querySelector('#source-inspector'))
      assert.equal(mounted.root.querySelector('.attempt h3').textContent, copy.uncertain)
      mounted.input('#source-original-revision', submitted.source_revision)
      mounted.button(copy.originalLookup).click(); await cryptoSettle()
      assert.equal(mounted.root.querySelector('.attempt h3').textContent, copy.uncertain)
      assert.ok(mounted.root.querySelector('.attempt').textContent.includes(submitted.source_revision))
      assert.ok(mounted.root.querySelector('.attempt').textContent.includes(submitted.input_sha256))
      assert.ok(mounted.root.querySelector('.attempt').textContent.includes(submitted.source_name))
      assert.equal(mounted.button(copy.originalDownload), undefined)
      assert.ok(mounted.root.querySelector('#source-feedback').textContent.includes(copy.invalidReply))
      changed = false
      mounted.button(copy.originalLookup).click(); await cryptoSettle()
      assert.equal(mounted.root.querySelector('.attempt h3').textContent, copy.revision)
      assert.ok(mounted.button(copy.originalDownload))
      assert.equal(submissions, 1)
    } finally { mounted.close() }
  })
}

test('synchronous download failure revokes its URL immediately without duplicate lifecycle cleanup', async () => {
  const revoked = [], downloads = []
  const oldCreate = URL.createObjectURL, oldRevoke = URL.revokeObjectURL
  const oldClick = dom.window.HTMLAnchorElement.prototype.click
  URL.createObjectURL = blob => { assert.equal(blob.size, bytes.length); return 'blob:click-failure' }
  URL.revokeObjectURL = url => revoked.push(url)
  dom.window.HTMLAnchorElement.prototype.click = function () { downloads.push(this.download); throw new Error('fixture click failure') }
  const mounted = mountOriginal({ originalMetadata: async () => metadata,
    originalRead: async () => ({ ...metadata, content_base64: encoded }) })
  try {
    mounted.input('#source-original-revision', revision)
    mounted.button(copy.originalLookup).click(); await cryptoSettle()
    mounted.button(copy.originalDownload).click(); await cryptoSettle()
    assert.deepEqual(downloads, [`${revision}.pdf`])
    assert.deepEqual(revoked, ['blob:click-failure'])
    assert.ok(mounted.root.querySelector('#source-feedback').textContent.includes(copy.invalidReply))
    mounted.props.resetVersion++; await settle()
    mounted.close()
    assert.deepEqual(revoked, ['blob:click-failure'])
  } finally {
    if (mounted.root.isConnected) mounted.close()
    URL.createObjectURL = oldCreate; URL.revokeObjectURL = oldRevoke
    dom.window.HTMLAnchorElement.prototype.click = oldClick
  }
})

for (const lifecycle of ['revision edit', 'disconnect', 'unmount']) {
  for (const phase of ['fetch', 'digest']) {
    test(`${lifecycle} aborts an original read delayed at ${phase} without publishing a download`, async () => {
      const calls = [], revoked = []
      const oldCreate = URL.createObjectURL, oldRevoke = URL.revokeObjectURL
      const oldClick = dom.window.HTMLAnchorElement.prototype.click, trackedDigest = webcrypto.subtle.digest
      let release, signal, closed = false
      URL.createObjectURL = () => { calls.push('blob'); return 'blob:late' }
      URL.revokeObjectURL = url => revoked.push(url)
      dom.window.HTMLAnchorElement.prototype.click = () => calls.push('click')
      const result = { ...metadata, content_base64: encoded }
      const mounted = mountOriginal({ originalMetadata: async () => metadata,
        originalRead: (_identity, options) => {
          signal = options.signal
          return phase === 'fetch' ? new Promise(resolve => { release = () => resolve(result) }) : Promise.resolve(result)
        } })
      try {
        mounted.input('#source-original-revision', revision)
        mounted.button(copy.originalLookup).click(); await cryptoSettle()
        assert.ok(mounted.button(copy.originalDownload))
        if (phase === 'digest') webcrypto.subtle.digest = (...args) => new Promise((resolve, reject) => {
          release = () => Promise.resolve(trackedDigest(...args)).then(resolve, reject)
        })
        mounted.button(copy.originalDownload).click(); await settle()
        assert.equal(typeof release, 'function')
        assert.equal(signal.aborted, false)
        if (lifecycle === 'revision edit') mounted.input('#source-original-revision', '44444444-4444-4444-8444-444444444444')
        else if (lifecycle === 'disconnect') mounted.props.connected = false
        else { mounted.close(); closed = true }
        await settle()
        assert.equal(signal.aborted, true)
        webcrypto.subtle.digest = trackedDigest
        release(); await cryptoSettle()
        assert.deepEqual(calls, [])
        assert.deepEqual(revoked, [])
        if (!closed) {
          assert.equal(mounted.button(copy.originalDownload), undefined)
          assert.equal(mounted.root.textContent.includes(sha), false)
          assert.equal(mounted.root.querySelector('#source-original-revision').value,
            lifecycle === 'revision edit' ? '44444444-4444-4444-8444-444444444444' : '')
        }
      } finally {
        webcrypto.subtle.digest = trackedDigest
        if (!closed) mounted.close()
        URL.createObjectURL = oldCreate; URL.revokeObjectURL = oldRevoke
        dom.window.HTMLAnchorElement.prototype.click = oldClick
      }
    })
  }
}

test('owned original lookup and exact download revoke URL on completion and reset', async () => {
  const requests = [], downloads = [], revoked = []
  const oldCreate = URL.createObjectURL, oldRevoke = URL.revokeObjectURL
  const oldClick = dom.window.HTMLAnchorElement.prototype.click
  let published, passage, downloadBlob
  let fileReads = 0, createdUrls = 0
  const foreignRevision = '44444444-4444-4444-8444-444444444444'
  URL.createObjectURL = blob => { downloadBlob = blob; createdUrls++; return 'blob:fixture' }
  URL.revokeObjectURL = url => revoked.push(url)
  dom.window.HTMLAnchorElement.prototype.click = function () { downloads.push(this.download) }

  const text = 'PUBLIC LIBRARY NOTICE\n中😀'
  const textBytes = new TextEncoder().encode(text)
  const textSha = createHash('sha256').update(textBytes).digest('hex')
  const page = { empty: false, end: Array.from(text).length, excerpt_sha256: textSha, page: 1, start: 0 }
  const mounted = mountOriginal({
    retain: async payload => {
      requests.push(['unexpected-text-retain', payload.source_revision])
      assert.fail('Inspect and original lookup must never submit another retention request')
    },
    retainOriginal: async (payload, { signal }) => {
      requests.push(['retain', payload.source_revision])
      assert.equal(signal.aborted, false)
      assert.equal(payload.schema_version, 2)
      assert.equal(payload.format, 'pdf')
      assert.equal(payload.content, encoded)
      assert.equal(payload.input_sha256, sha)

      const pageId = createHash('sha1')
        .update(Buffer.from(payload.source_revision.replaceAll('-', ''), 'hex'))
        .update('pdf-page-text-v1:' + JSON.stringify(page)).digest().subarray(0, 16)
      pageId[6] = (pageId[6] & 15) | 80
      pageId[8] = (pageId[8] & 63) | 128
      const evidenceId = pageId.toString('hex').replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5')
      published = { ...metadata,
        source: { ...source, source_revision: payload.source_revision, source_name: payload.source_name,
          text_sha256: textSha, byte_length: textBytes.length, codepoint_length: page.end },
        binary: { ...binary, source_revision: payload.source_revision } }
      passage = { evidence_id: evidenceId, start: page.start, end: page.end, page: page.page, excerpt_sha256: textSha }
      return { ...published, offset_unit: 'unicode_codepoint', passages: [passage],
        extraction: { format: 'pdf', input_hash_verified: true, input_sha256: sha, input_digest_persisted: true,
          blocks_persisted: false, original_document_verified: true, binary_persistently_bound: true, ocr_performed: true,
          page_layout: 'unknown', semantic_quality: 'unknown', coverage: ['page_text'], page_text: [text], pages: [page],
          page_count: 1, empty_page_count: 0, declared_passage_count: 1 } }
    },
    get: async identity => {
      requests.push(['inspect', identity.source_revision])
      assert.equal(identity.project_id, project)
      if (identity.source_revision === foreignRevision) throw { code: 'not_found' }
      assert.equal(identity.source_revision, published.source.source_revision)
      return { schema_version: 1, binary_retained: false, graph_ingestion_executed: false,
        source: published.source, offset_unit: 'unicode_codepoint', text, passages: [passage] }
    },
    originalMetadata: async (identity, { signal }) => {
      requests.push(['lookup', identity.source_revision])
      assert.ok(signal instanceof AbortSignal); assert.equal(signal.aborted, false)
      if (identity.source_revision === foreignRevision) throw { code: 'not_found' }
      assert.equal(identity.source_revision, published.source.source_revision)
      return published
    },
    originalRead: async (identity, { signal }) => {
      requests.push(['read', identity.source_revision])
      assert.ok(signal instanceof AbortSignal); assert.equal(signal.aborted, false)
      assert.equal(identity.source_revision, published.source.source_revision)
      return { ...published, content_base64: encoded }
    }
  })
  const { root, props } = mounted
  try {
    mounted.input('#source-name', 'original.pdf')
    const radio = root.querySelector('input[type="radio"][value="file"]')
    radio.checked = true; radio.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    await settle()
    const fileInput = root.querySelector('#source-file')
    Object.defineProperty(fileInput, 'files', { configurable: true, value: [{ name: 'original.pdf',
      size: bytes.length, arrayBuffer: async () => { fileReads++; return bytes.slice().buffer } }] })
    fileInput.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    await settle()
    root.querySelector('form').dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
    await cryptoSettle()
    assert.deepEqual(requests, [])

    mounted.button(copy.originalRetain).click(); await cryptoSettle()
    const retainedRevision = published.source.source_revision
    for (const locale of ['zh', 'ms', 'en']) {
      props.locale = locale; await settle()
      const labels = copyFor(locale).sources
      const receipt = root.querySelector('.receipt')
      assert.ok(receipt.textContent.includes(labels.originalOcrExtraction))
      assert.ok(receipt.textContent.includes(retainedRevision))
      assert.ok(receipt.textContent.includes(sha))
      assert.ok(receipt.textContent.includes(textSha))
      assert.ok(receipt.querySelector('.pdf-summary li').textContent.includes(`${labels.page} 1`))
      assert.equal(root.querySelector('#source-original-help').textContent, labels.originalNotice)
      assert.deepEqual(requests, [['retain', retainedRevision]])
    }
    assert.equal(root.querySelector('#source-inspector'), null)
    mounted.button(copy.inspectAttempt).click(); await settle()
    const inspector = root.querySelector('#source-inspector')
    assert.ok(inspector)
    assert.equal(inspector.querySelector('p.mono').textContent, retainedRevision)
    assert.equal(inspector.querySelector('.exact-text').textContent, text)
    const passageButton = inspector.querySelector('button[aria-controls="source-excerpt"]')
    assert.ok(passageButton.textContent.includes(passage.evidence_id))
    passageButton.click(); await settle()
    assert.equal(passageButton.getAttribute('aria-expanded'), 'true')
    const excerpt = inspector.querySelector('#source-excerpt')
    const fields = [...excerpt.querySelectorAll('dt')].map(term => [term.textContent, term.nextElementSibling.textContent])
    assert.deepEqual(fields, [[copy.evidence, passage.evidence_id], [copy.offsets, `0–${page.end}`],
      [copy.page, '1'], [copy.excerptDigest, textSha]])
    assert.equal(excerpt.querySelector('.excerpt-text').textContent, text)
    const expected = [['retain', retainedRevision], ['inspect', retainedRevision]]
    assert.deepEqual(requests, expected)

    mounted.button(copy.originalLookup).click(); await cryptoSettle()
    mounted.button(copy.originalDownload).click(); await cryptoSettle()
    expected.push(['lookup', retainedRevision], ['read', retainedRevision])
    assert.deepEqual(requests, expected)
    assert.equal(downloadBlob.type, 'application/pdf')
    assert.deepEqual(new Uint8Array(await downloadBlob.arrayBuffer()), bytes)
    assert.deepEqual(downloads, [`${retainedRevision}.pdf`])
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.deepEqual(revoked, ['blob:fixture'])

    const feedback = () => root.querySelector('#source-feedback').textContent
    mounted.input('#source-inspect-revision', foreignRevision)
    root.querySelector('#source-inspect-revision').form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }))
    await settle()
    expected.push(['inspect', foreignRevision])
    assert.equal(feedback(), 'This source revision was not found in the current connection.')
    assert.equal(root.querySelector('#source-inspector, #source-excerpt'), null)
    assert.deepEqual(requests, expected)

    mounted.input('#source-original-revision', foreignRevision)
    await settle()
    mounted.button(copy.originalLookup).click(); await cryptoSettle()
    expected.push(['lookup', foreignRevision])
    for (const locale of ['en', 'zh', 'ms']) {
      props.locale = locale; await settle()
      const labels = copyFor(locale).sources
      assert.equal(feedback(), labels.notFound)
      assert.equal(mounted.button(labels.originalDownload), undefined)
      assert.equal(root.querySelector('#source-inspector, #source-excerpt'), null)
      assert.deepEqual(requests, expected)
    }
    assert.equal(fileReads, 1)
    assert.equal(createdUrls, 1)
    assert.deepEqual(downloads, [`${retainedRevision}.pdf`])
    props.resetVersion++; await settle()
    assert.equal(root.querySelector('.source-window'), null)
    assert.equal(root.querySelector('.receipt'), null)
    assert.deepEqual(requests, expected)
    assert.deepEqual(revoked, ['blob:fixture'])
  } finally {
    mounted.close(); URL.createObjectURL = oldCreate; URL.revokeObjectURL = oldRevoke
    dom.window.HTMLAnchorElement.prototype.click = oldClick
  }
})

test('digest delayed beyond reset cannot publish original metadata, bytes or Blob', async () => {
  const calls = [], revoked = []
  const oldCreate = URL.createObjectURL, oldRevoke = URL.revokeObjectURL
  const oldClick = dom.window.HTMLAnchorElement.prototype.click
  const trackedDigest = webcrypto.subtle.digest
  URL.createObjectURL = () => { calls.push('blob'); return 'blob:unexpected' }
  URL.revokeObjectURL = url => revoked.push(url)
  dom.window.HTMLAnchorElement.prototype.click = function () { calls.push('click') }
  let releaseDigest
  const props = reactive({ connected: true, busy: false, resetVersion: 0, locale: 'en',
    methods: { originalMetadata: async () => metadata,
      originalRead: async () => ({ ...metadata, content_base64: encoded }) } })
  const root = document.createElement('div'); document.body.append(root)
  const app = createApp({ setup: () => () => h(Component, props) }); app.mount(root)
  try {
    const revisionInput = root.querySelector('#source-original-revision')
    revisionInput.value = revision
    revisionInput.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
    const button = label => [...root.querySelectorAll('button')].find(item => item.textContent.includes(label))
    button('Check original PDF').click()
    await cryptoSettle()
    assert.ok(button('Download verified original'))
    webcrypto.subtle.digest = (...args) => new Promise((resolve, reject) => {
      releaseDigest = () => Promise.resolve(trackedDigest(...args)).then(resolve, reject)
    })
    button('Download verified original').click()
    await settle()
    assert.equal(typeof releaseDigest, 'function')
    props.resetVersion++
    await settle()
    assert.equal(root.querySelector('#source-original-revision').value, '')
    assert.equal(root.textContent.includes(sha), false)
    assert.equal(button('Download verified original'), undefined)
    webcrypto.subtle.digest = trackedDigest
    releaseDigest()
    await cryptoSettle()
    assert.deepEqual(calls, [])
    assert.deepEqual(revoked, [])
  } finally {
    webcrypto.subtle.digest = trackedDigest
    app.unmount(); root.remove(); URL.createObjectURL = oldCreate
    URL.revokeObjectURL = oldRevoke; dom.window.HTMLAnchorElement.prototype.click = oldClick
  }
})
