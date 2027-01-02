import { WorkbenchError, displayId, localOrigin, uniqueJson } from './workbench.js'
import { guardWorkbenchPromise } from './nativeEnsemble.js'
import { sha256, validateSourceResult } from './sourceLibrary.js'

export const archiveLimit = 1024 ** 3
const id = value => typeof value === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value)
const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const count = n => Number.isSafeInteger(n) && n >= 0
const object = x => !!x && typeof x === 'object' && !Array.isArray(x)
const text = x => typeof x === 'string' && x.length > 0
const fail = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
function fields(x, keys) {
  const list = keys.split(' ')
  if (!object(x) || Object.keys(x).length !== list.length || !list.every(k => Object.hasOwn(x, k))) fail()
}
function receipt(value, known) {
  fields(value, 'operation_id target_id sha256 state')
  if (!id(value.operation_id) || !id(value.target_id) || !hash(value.sha256) ||
      !['staged', 'graph', 'completed', 'cancelled'].includes(value.state)) fail()
  if (known && ['operation_id', 'target_id', 'sha256'].some(k => value[k] !== known[k])) fail()
  if (known?.state === 'graph' && value.state === 'staged' ||
      ['completed', 'cancelled'].includes(known?.state) && value.state !== known.state) fail()
}
// Mirror the states that can actually contribute an omission in the V1
// history validator. The short codes are for display, never operation IDs.
const omittedStates = {
  'mf_preparation.plans': 'planned queued preparing failed cancelled uncertain',
  'mf_native_launch.plans': 'planned queued starting running failed cancelled uncertain',
  'mf_native_execution.runs': 'declared starting running completed failed cancelled uncertain',
  'mf_actor.operations': 'planned queued running cancelled uncertain failed',
  'mf_report.plans': 'planned queued generating failed cancelled uncertain',
  'mf_followup.turns': 'planned queued generating failed cancelled uncertain',
  'mf_app.report_review_intents': 'reserved',
  'mf_app.investigation_turns': 'unresolved',
}

function omissionGroups(value) {
  if (value.scope !== 'full' || !value.history || !Array.isArray(value.omission_groups)) fail()
  const seen = new Set()
  let total = 0
  for (const group of value.omission_groups) {
    fields(group, 'table state reason short_ids')
    const { table, state, reason, short_ids } = group
    if (!text(table) || !Object.hasOwn(omittedStates, table) || !omittedStates[table].split(' ').includes(state) ||
        reason !== (state === 'completed' ? 'no_recording_seal' : 'no_completed_output') ||
        !Array.isArray(short_ids) || !short_ids.length ||
        !short_ids.every(code => text(code) && /^[a-f0-9]{12}$/.test(code))) fail()
    total += short_ids.length
    const key = table + '/' + state
    if (seen.has(key) || total > 100000 || total > value.history) fail()
    seen.add(key)
  }
  if (!total && value.omissions.includes('incomplete_history')) fail()
}

function summary(value) {
  const details = object(value) && Object.hasOwn(value, 'omission_groups')
  fields(value, 'sha256 version scope documents history graphs bytes omissions' + (details ? ' omission_groups' : ''))
  if (!hash(value.sha256) || value.version !== 1 || !['full', 'limited'].includes(value.scope) ||
      ![value.documents, value.history, value.graphs, value.bytes].every(count) ||
      !value.bytes || value.bytes > archiveLimit || !Array.isArray(value.omissions) || !value.omissions.every(text)) fail()
  if (details) omissionGroups(value)
}

async function verifyProject(value, known, signal) {
  fields(value, 'receipt summary documents history graphs legacy mapping archives')
  receipt(value.receipt, known)
  summary(value.summary)
  if (value.receipt.state !== 'completed' || value.summary.sha256 !== known.sha256 ||
      !Array.isArray(value.documents) || value.documents.length !== value.summary.documents ||
      !object(value.mapping) || !object(value.history) || !Object.values(value.history).every(Array.isArray) ||
      !Array.isArray(value.graphs) || value.graphs.length !== value.summary.graphs ||
      !Array.isArray(value.legacy) || !Array.isArray(value.archives)) fail()
  if (Object.values(value.history).reduce((sum, rows) => sum + rows.length, 0) !== value.summary.history ||
      value.summary.scope === 'limited' && (value.summary.history || value.summary.graphs || value.legacy.length || value.archives.length)) fail()
  if (value.summary.omission_groups) {
    // On reopen the full inventory is also present. Match its order and
    // multiplicity within each group, including any short-ID collisions.
    if (!Array.isArray(value.history.omissions)) fail()
    const groups = new Map(value.summary.omission_groups.map(group =>
      [group.table + '/' + group.state, { group, index: 0 }]))
    for (const row of value.history.omissions) {
      fields(row, 'table state reason owner_id')
      if (!id(row.owner_id) || !text(row.table) || !text(row.state)) fail()
      const item = groups.get(row.table + '/' + row.state)
      if (!item || row.table !== item.group.table || row.state !== item.group.state ||
          row.reason !== item.group.reason ||
          item.group.short_ids[item.index++] !== row.owner_id.slice(0, 8) + row.owner_id.slice(-4)) fail()
    }
    for (const { group, index } of groups.values()) if (index !== group.short_ids.length) fail()
  }
  for (const g of value.graphs) {
    if (!object(g) || !Array.isArray(g.nodes) || !Array.isArray(g.edges)) fail()
  }
  for (const item of value.archives) {
    if (!object(item) || !text(item.name) || !hash(item.sha256) || !count(item.byte_length)) fail()
  }
  const mapped = new Set(), origins = new Set()
  const owner = value.history.origin?.[0]?.project_id || value.documents[0]?.project_id
  for (const doc of value.documents) {
    if (signal.aborted) fail('cancelled')
    if (!object(doc) || !Array.isArray(doc.passages) || typeof doc.text !== 'string') fail()
    const { project_id, source_revision, text_sha256, byte_length, codepoint_length, recorded_at, original } = doc
    if (project_id !== owner || project_id === known.target_id) fail()
    if (original !== null && (!object(original) || !hash(original.sha256) || !count(original.byte_length) ||
        original.byte_length > 2097152 || !text(original.media_type))) fail()
    for (const key of [source_revision, ...doc.passages.map(p => p.evidence_id)]) {
      const target = value.mapping[key]
      if (!id(key) || !id(target) || target === key || mapped.has(target) || origins.has(key)) fail()
      mapped.add(target)
      origins.add(key)
    }
    // Reuse the library's byte length, Unicode offset and digest checks. Verify
    // the displayed excerpt as well, since it travels separately from the text.
    const source = { project_id, source_revision, source_name: doc.name, text_sha256, byte_length, codepoint_length, recorded_at }
    const passages = doc.passages.map(({ excerpt, ...selector }) => selector)
    await validateSourceResult('sourceGet', { schema_version: 1, binary_retained: false, graph_ingestion_executed: false,
      offset_unit: 'unicode_codepoint', source, text: doc.text, passages }, { source_revision })
    const points = Array.from(doc.text)
    for (const p of doc.passages) if (points.slice(p.start, p.end).join('') !== p.excerpt) fail()
  }
  if (Object.keys(value.mapping).length !== mapped.size || [...mapped].some(target => origins.has(target))) fail()
}

function bodyFor(action, input) {
  const { file, expected, known, document, archive, revision, selection } = input
  if (action === 'catalog') return '{}'
  if (action === 'inspect' || action === 'restore') {
    if (!(file instanceof Blob) || !file.size || file.size > archiveLimit) fail('invalid_request')
    if (action === 'restore' && (!hash(expected) || expected !== input.summary?.sha256 || file.size !== input.summary.bytes)) fail('invalid_request')
    return file
  }
  if (action === 'export') {
    if (!count(revision) || selection !== null && (!Array.isArray(selection) || !selection.length ||
        !selection.every(id) || new Set(selection).size !== selection.length)) fail('invalid_request')
    if (expected !== undefined && !hash(expected)) fail('invalid_request')
    return JSON.stringify({ revision, selection, expected })
  }
  if (!['status', 'resume', 'cancel', 'open', 'reexport', 'original', 'archive', 'search', 'replay'].includes(action)) fail('invalid_request')
  receipt(known)
  if (['resume', 'cancel'].includes(action) && !['staged', 'graph'].includes(known.state) ||
      ['open', 'reexport', 'original', 'archive', 'search', 'replay'].includes(action) && known.state !== 'completed') fail('invalid_request')
  const body = { operation_id: known.operation_id }
  if (action === 'replay') {
    if (!id(input.seal?.run_id) || !hash(input.seal.revision)) fail('invalid_request')
    body.run_id = input.seal.run_id
  }
  if (action === 'search') {
    if (!text(input.text) || !input.text.trim() || input.text.length > 1024) fail('invalid_request')
    body.text = input.text
  }
  if (action === 'original') {
    if (!id(document?.source_revision) || !hash(document.original?.sha256)) fail('invalid_request')
    body.source_revision = document.source_revision
  }
  if (action === 'archive') {
    if (!hash(archive?.sha256)) fail('invalid_request')
    body.sha256 = archive.sha256
  }
  return JSON.stringify(body)
}

async function validate(action, data, input, signal) {
  if (action === 'catalog') {
    fields(data, 'revision sources operations')
    if (!count(data.revision) || !Array.isArray(data.sources) || !Array.isArray(data.operations)) fail()
    for (const source of data.sources) {
      fields(source, 'source_revision name')
      if (!id(source.source_revision) || !text(source.name)) fail()
    }
    for (const row of data.operations) receipt(row)
    if (new Set(data.sources.map(s => s.source_revision)).size !== data.sources.length ||
        new Set(data.operations.map(row => row.operation_id)).size !== data.operations.length) fail()
  } else if (action === 'inspect') {
    summary(data)
    if (data.bytes !== input.file.size || data.sha256 !== await sha256(await input.file.arrayBuffer())) fail()
  } else if (action === 'replay') {
    fields(data, 'run_id revision events journal')
    const { seal } = input
    if (data.run_id !== seal.run_id || data.revision !== seal.revision ||
        !Array.isArray(data.events) || !Array.isArray(data.journal) ||
        data.journal.length !== seal.manifest.journal_count || !data.events.length) fail()
    const offsets = new Map()
    for (const e of data.events) {
      if (!object(e) || !['twitter','reddit'].includes(e.platform) || !text(e.kind) ||
          !hash(e.sha256) || e.index !== (offsets.get(e.platform) || 0)) fail()
      offsets.set(e.platform, e.index + 1)
    }
    for (const [i,event] of data.journal.entries()) {
      if (event.seq !== i + 1 || !hash(event.sha256)) fail()
    }
  } else if (action === 'search') {
    if (!Array.isArray(data) || data.length > 100 || new Set(data.map(x => x.evidence_id)).size !== data.length) fail()
    for (const item of data) {
      fields(item, 'evidence_id excerpt')
      if (!id(item.evidence_id) || !text(item.excerpt)) fail()
    }
  } else if (action === 'open') {
    await verifyProject(data, input.known, signal)
  } else {
    receipt(data, input.known)
    if (action === 'restore' && data.sha256 !== input.expected || action === 'cancel' && data.state !== 'cancelled') fail()
  }
  return data
}

// A fresh installation can be inspected before its first graph read. Keep the
// bearer in this closure only and fence every pending read on rebind or denial.
export function createTransferChannel({ fetchImpl = globalThis.fetch, denied, deadlineMs = 180000 } = {}) {
  let connection, active
  function cancel() { active?.abort(); active = null }
  function clear() { cancel(); connection = null }
  function bind({ origin, graph, token }) {
    clear()
    if (typeof token !== 'string' || !/^[\x21-\x7e]{1,505}$/.test(token)) fail('invalid_connection')
    connection = { origin: localOrigin(origin), graph: displayId(graph), token }
  }
  async function request(action, input = {}) {
    if (!connection) fail('disconnected')
    if (active) fail('busy')
    const body = bodyFor(action, input)
    const context = { ...input, known: input.known && { ...input.known } }
    if (action === 'replay') context.seal = JSON.parse(JSON.stringify(input.seal))
    const zip = ['export', 'reexport'].includes(action)
    const attachment = action === 'original' ? input.document.original : action === 'archive' ? input.archive : null
    const expected = attachment ? { ...attachment } : null
    const { origin, graph, token } = connection
    const url = origin + '/api/transfer/' + action + '/' + graph + (action === 'restore' ? '/' + input.expected +
      (input.after ? '/after/' + encodeURIComponent(input.after) : '') : '')
    const controller = new AbortController()
    active = controller
    let expired = false, reader, response
    const timer = setTimeout(() => { expired = true; controller.abort() }, deadlineMs)
    const guard = guardWorkbenchPromise(controller, () => expired)
    try {
      response = await guard(fetchImpl(url, { method: 'POST', body, signal: controller.signal,
        headers: { Authorization: 'Bearer ' + token, 'Content-Type': typeof body === 'string' ? 'application/json' : 'application/zip' },
        redirect: 'error', credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer' }))
      if (controller.signal.aborted) fail('cancelled')
      if (response.status === 401 || response.status === 403 || response.status === 410) {
        const code = response.status === 401 ? 'unauthorized' : 'origin_denied'
        clear()
        denied?.(code)
        fail(code)
      }
      const binary = response.status === 200 && (zip || expected)
      const type = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase()
      if (response.redirected || response.type === 'opaqueredirect' || !response.body?.getReader ||
          (binary ? zip ? type !== 'application/zip' : type !== 'application/octet-stream' : type !== 'application/json')) fail()
      const limit = binary ? zip ? archiveLimit : 256 * 1024 ** 2 : ['open','replay'].includes(action) ? 128 * 1024 ** 2 : 4194304
      const length = response.headers.get('content-length')
      if (length && (!/^\d+$/.test(length) || Number(length) > limit)) fail('result_too_large')
      reader = response.body.getReader()
      const chunks = [], decoder = new TextDecoder('utf-8', { fatal: true })
      let size = 0, raw = ''
      while (true) {
        const part = await guard(reader.read())
        if (part.done) break
        size += part.value.byteLength
        if (size > limit) fail('result_too_large')
        if (binary) chunks.push(part.value)
        else raw += decoder.decode(part.value, { stream: true })
      }
      if (binary) {
        const digest = zip ? response.headers.get('x-archive-sha256') : expected.sha256
        if (!hash(digest) || !size || expected && size !== expected.byte_length) fail()
        if (action === 'export' && context.expected !== undefined && context.expected !== digest) fail('conflict')
        const blob = new Blob(chunks, { type: zip ? type : 'application/octet-stream' })
        chunks.length = 0
        if (digest !== await guard(blob.arrayBuffer().then(bytes => sha256(bytes)))) fail()
        return { blob, digest }
      }
      let result
      try { result = uniqueJson(raw + decoder.decode(), 'portable') } catch { fail() }
      if (response.status !== 200 || result?.success !== true) {
        fields(result, 'success error')
        fields(result.error, 'code')
        if (response.ok || result.success !== false) fail()
        if (response.status === 413) fail('result_too_large')
        if (action === 'inspect' && response.status === 503) fail('inspection_unavailable')
        if ([400, 409, 422].includes(response.status)) fail(response.status === 409 ? 'conflict' : 'invalid_request')
        if (response.status === 404) fail('not_found')
        fail('transport_failure')
      }
      fields(result, 'success data')
      return await guard(validate(action, result.data, context, controller.signal))
    } catch (e) {
      if (e instanceof WorkbenchError) throw e
      fail('transport_failure')
    } finally {
      clearTimeout(timer)
      controller.abort()
      try { void (reader || response?.body)?.cancel().catch(() => {}) } catch { /* already closed */ }
      reader?.releaseLock()
      if (active === controller) active = null
    }
  }
  return Object.freeze({ request, cancel, clear, bind })
}
