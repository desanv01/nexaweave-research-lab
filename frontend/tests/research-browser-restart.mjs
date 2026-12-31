import path from 'node:path'
import { open } from 'node:fs/promises'
import { createHash } from 'node:crypto'

// Restart-only acceptance: recover one exact retained source revision through
// the authenticated inspector before any catalog load, then preserve the
// existing old-PDF and origin-denial assertions.
const readText = (locator, limit) => locator.evaluate((node, cap) => {
  const value = node.textContent
  return value !== null && value.length <= cap ? value : null
}, limit)

async function inspectEdition(inspector, revision, requireTrue) {
  const edition = inspector.locator(':scope > .edition-details')
  if (await edition.getAttribute('open') === null) await edition.locator('summary').click()
  const id = edition.locator(':scope > .mono')
  await id.waitFor({ state: 'visible' })
  requireTrue(await readText(id, 36) === revision)
  const details = inspector.locator(':scope > details:has(> .exact-text)')
  if (await details.getAttribute('open') === null) await details.locator('summary').click()
  await details.locator('.exact-text').waitFor({ state: 'visible' })
}

async function recoverRetainedNotes({ page, notes, readItem, enabled, sha, requireTrue, setPhase }) {
  setPhase('source-inspect')
  requireTrue(notes && notes.byte_length > 0 && notes.byte_length <= 1024)
  requireTrue(await page.locator('.source-window').count() === 0)
  const revision = page.locator('#source-inspect-revision')
  const submit = page.locator('#source-revision-inspect')
  await enabled(submit)
  await revision.fill(notes.source_revision)

  const { request, value } = await readItem(notes.source_revision, () => revision.press('Enter'))
  requireTrue(request === null && value.schema_version === 1 && value.binary_retained === false
    && value.graph_ingestion_executed === false && value.offset_unit === 'unicode_codepoint')
  const { source, text, passages } = value
  requireTrue(source.project_id === notes.project_id && source.source_revision === notes.source_revision
    && source.source_name === notes.source_name && source.text_sha256 === notes.text_sha256
    && source.byte_length === notes.byte_length && source.codepoint_length === notes.codepoint_length
    && typeof text === 'string' && Buffer.byteLength(text) === notes.byte_length && sha(text) === notes.text_sha256)
  const points = Array.from(text)
  requireTrue(points.length === notes.codepoint_length && Array.isArray(passages) && passages.length === 1)
  const [passage] = passages
  requireTrue(passage.start === 0 && passage.end === points.length && passage.page === null
    && passage.excerpt_sha256 === notes.text_sha256)

  const inspector = page.locator('#source-inspector')
  await inspector.waitFor({ state: 'visible', timeout: 15000 })
  await enabled(submit)
  requireTrue(await inspector.evaluate(node => node === document.activeElement))
  requireTrue(await readText(inspector.locator('h3'), 256) === notes.source_name)
  await inspectEdition(inspector, notes.source_revision, requireTrue)
  requireTrue(await readText(inspector.locator('.exact-text'), 1024) === text)

  const passageButton = inspector.locator('ol button').filter({ hasText: passage.evidence_id })
  await passageButton.click()
  const excerpt = inspector.locator('#source-excerpt')
  await excerpt.waitFor({ state: 'visible', timeout: 15000 })
  requireTrue(await readText(excerpt.locator('.excerpt-text'), 1024) === text)
  requireTrue(await readText(excerpt.locator('dd').last(), 64) === passage.excerpt_sha256)
  await excerpt.press('Escape')
  await excerpt.waitFor({ state: 'hidden', timeout: 15000 })
  await inspector.press('Escape')
  await inspector.waitFor({ state: 'hidden', timeout: 15000 })
  await page.waitForFunction(() => document.activeElement?.id === 'source-revision-inspect', null, { timeout: 15000 })
  requireTrue(await page.locator('.source-window').count() === 0)
  return { source_revision: source.source_revision, text_sha256: source.text_sha256,
    evidence_id: passage.evidence_id, excerpt_sha256: passage.excerpt_sha256 }
}

export async function runResearchBrowserRestart({
  page, context, pdfRevision, notes, connect, readPdf, readItem, observe, enabled, sha, requireTrue, setPhase,
  afterConnect = null, afterRestart = null, layoutPdf = false,
}) {
  await page.locator('.connection-form button[type=button]').last().click()
  await enabled(page.locator('.connection-form button[type=submit]'))
  // Exercise the wrong credential through the form, then reconnect.
  await connect(page, 401)
  const { value: graph } = await connect(page)
  // The recovery must run while no source catalog window exists.
  const recoveredSource = await recoverRetainedNotes({ page, notes, readItem, enabled, sha, requireTrue, setPhase })
  let layout
  if (layoutPdf) {
    setPhase('source-inspect')
    requireTrue(await page.locator('.source-window').count() === 0)
    const revision = page.locator('#source-inspect-revision')
    await enabled(page.locator('#source-revision-inspect'))
    await revision.fill(pdfRevision)
    const { request, value } = await readItem(pdfRevision, () => revision.press('Enter'))
    requireTrue(request === null)
    layout = await inspectPdfPages({ page, item: value, revision: pdfRevision, sha, requireTrue })
    await page.locator('#source-inspector').press('Escape')
    await page.locator('#source-inspector').waitFor({ state: 'hidden' })
    requireTrue(await page.locator('.source-window').count() === 0)
  }
  if (afterConnect) { setPhase('graph-connect'); await afterConnect(graph) }
  const original = await readPdf()
  // Use a second ordinary frontend origin to observe actual server refusal.
  const denied = await context.newPage()
  observe(denied)
  try {
    setPhase('page-load')
    await denied.goto('http://localhost:4317/research', { waitUntil: 'domcontentloaded' })
    await denied.locator('#workbench-language').selectOption('en')
    await connect(denied, 403)
  } finally { await denied.close() }
  requireTrue(await page.locator('#bearer-token').inputValue() === '')
  setPhase('protocol')
  if (afterRestart) await afterRestart(graph)
  return {
    reference: { source_revision: pdfRevision },
    proof: { pdf: original, auth_denied: true, origin_denied: true, token_cleared: true, recovered_source: recoveredSource,
      ...(layout ? { layout_pdf: layout } : {}) },
  }
}

export async function readOriginalPdf({ page, pdf, stage, setPhase, exchange, sourceRoute, enabled, hashDownload, requireTrue, checkedDelivery }) {
  setPhase('pdf-metadata')
  await page.locator('#source-original-revision').fill(pdf.source_revision)
  const panel = page.locator('.source-library .source-form').filter({ has: page.locator('#source-original-revision') })
  const lookupButton = panel.locator('button').nth(0)
  await enabled(lookupButton)
  const metadata = await exchange(page, sourceRoute('original-metadata', pdf.source_revision), 'GET', () => lookupButton.click(), 4195328)
  requireTrue(metadata.value.source.source_revision === pdf.source_revision && metadata.value.binary.byte_length === pdf.size && metadata.value.binary.sha256 === pdf.sha256)
  setPhase('pdf-download')
  // Download is conditional on asynchronous metadata admission and Vue render.
  // Its fixed second position cannot alias the always-present Lookup button.
  const downloadButton = panel.locator('button').nth(1)
  await enabled(downloadButton)
  const pending = page.waitForEvent('download', { timeout: 15000 }).then(download => ({ download }), () => ({ failed: true }))
  const content = await exchange(page, sourceRoute('original', pdf.source_revision), 'GET', () => checkedDelivery(() => downloadButton.click()), 4195328)
  requireTrue(content.value.source.source_revision === pdf.source_revision && content.value.binary.byte_length === pdf.size && content.value.binary.sha256 === pdf.sha256)
  const result = await pending; requireTrue(!result.failed)
  const proof = await hashDownload(result.download, stage === 'connect' ? 'original-before.pdf' : 'original-after.pdf', 2097152)
  requireTrue(proof.size === pdf.size && proof.sha256 === pdf.sha256)
  return proof
}

export async function inspectPdfPages({ page, item, revision, sha, requireTrue }) {
  const { source, text, passages } = item
  const points = Array.from(text)
  requireTrue(item.schema_version === 1 && item.binary_retained === false
    && item.graph_ingestion_executed === false && item.offset_unit === 'unicode_codepoint'
    && source.source_revision === revision && Buffer.byteLength(text) === source.byte_length
    && points.length === source.codepoint_length && sha(text) === source.text_sha256
    && passages.length === 3)
  const inspector = page.locator('#source-inspector')
  await inspector.waitFor({ state: 'visible' })
  await inspectEdition(inspector, revision, requireTrue)
  const exact = inspector.locator('.exact-text')
  await exact.waitFor({ state: 'visible' })
  requireTrue(await readText(exact, 32768) === text)
  const pages = []
  for (const [index, passage] of passages.entries()) {
    const { evidence_id, start, end, page: number, excerpt_sha256 } = passage
    requireTrue(number === index + 1)
    const button = inspector.locator('ol button[aria-controls="source-excerpt"]').filter({ hasText: evidence_id })
    await button.click()
    const panel = inspector.locator('#source-excerpt')
    await panel.getByText(evidence_id, { exact: true }).waitFor({ state: 'visible' })
    const [id, offsets, shownPage, digest] = await panel.locator('dd').allTextContents()
    const excerpt = await readText(panel.locator('.excerpt-text'), 32768)
    requireTrue(id === evidence_id && offsets === `${start}–${end}` && shownPage === String(number)
      && digest === excerpt_sha256 && excerpt === points.slice(start, end).join('') && sha(excerpt) === digest)
    pages.push({ evidence_id: id, start, end, page: number, excerpt_sha256: digest })
    await panel.press('Escape')
    await panel.waitFor({ state: 'hidden' })
  }
  return { source_revision: revision, text_sha256: source.text_sha256, pages }
}

export async function hashBrowserFile(download, name, cap, { downloadRoot, inside, physical, requireTrue, integer }) {
  requireTrue(await download.failure() === null)
  const saved = path.join(downloadRoot, name); inside(downloadRoot, saved)
  await download.saveAs(saved)
  await physical(saved)
  const file = await open(saved, 'r')
  try {
    const before = await file.stat(); requireTrue(before.isFile()); integer(before.size, cap, 1)
    const hashing = createHash('sha256'), buffer = Buffer.alloc(32768); let total = 0
    while (true) {
      const { bytesRead } = await file.read(buffer, 0, Math.min(buffer.length, cap + 1 - total), null)
      if (bytesRead === 0) break
      total += bytesRead; requireTrue(total <= cap); hashing.update(buffer.subarray(0, bytesRead))
    }
    const after = await file.stat(); requireTrue(total === before.size && after.size === before.size && after.mtimeMs === before.mtimeMs && after.ino === before.ino)
    return { size: total, sha256: hashing.digest('hex') }
  } finally { await file.close(); await download.delete() }
}
export async function checkBrowserDelivery(action, { connection, page, projectRevision, requireTrue, integer }) {
  const url = connection.api_origin + '/api/projects/binding'
  const [response] = await Promise.all([
    page.waitForResponse(reply => reply.url() === url && reply.request().method() === 'GET', { timeout: 15000 }),
    action()
  ])
  const request = response.request(), headers = response.headers()
  requireTrue(request.postData() === null && request.headers().authorization === 'Bearer ' + connection.token)
  requireTrue(response.status() === 200 && headers['x-project-revision'] === projectRevision)
  requireTrue(/^application\/json(?:\s*;|$)/i.test(headers['content-type'] || '') &&
    /^\d+$/.test(headers['content-length'] || '') && !headers['content-encoding'])
  integer(Number(headers['content-length']), 2048, 1)
}
