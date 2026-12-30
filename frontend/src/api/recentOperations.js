import { awareTimestamp, displayId, localOrigin, uniqueJson, WorkbenchError } from './workbench.js'
import { guardWorkbenchPromise } from './nativeEnsemble.js'
import { validatePreparationResult } from './simulationPreparation.js'
import { nativeLaunchIdentity, validateNativeLaunchResult } from './nativeLaunch.js'
import { validateIngestionResult } from './sourceIngestion.js'
import { allowanceRequest, validateAllowance } from './allowance.js'

export const filters = Object.freeze(['all', 'attention', 'running', 'completed', 'cancelled'])
const kinds = ['ingestion', 'preparation', 'native', 'report', 'followup', 'source']
const states = {
  work: ['ready', 'queued', 'starting', 'running', 'completed', 'failed', 'cancel_requested', 'cancelled', 'unknown'],
  delivery: ['unsent', 'sent', 'reply_missing', 'verified', 'unknown'],
  charge: ['unreserved', 'reserved', 'held', 'settled', 'released', 'unknown'],
  cleanup: ['active', 'stopping', 'pending', 'closed', 'unknown'],
}
const actions = ['check', 'open', 'cancel', 'reconcile', 'retry_cleanup', 'verify_graph', 'review_replacement']
const fail = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const plain = value => value && Object.getPrototypeOf(value) === Object.prototype
const exact = (value, fields) => plain(value) && Object.keys(value).length === fields.length &&
  fields.every(key => Object.hasOwn(value, key))
export const validOperationId = id => typeof id === 'string' && id !== '00000000-0000-0000-0000-000000000000' &&
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)
const digest = hash => typeof hash === 'string' && /^[0-9a-f]{64}$/.test(hash)
const cursor = value => typeof value === 'string' && /^[\x21-\x7e]{1,320}$/.test(value)
export const sameOperation = (a, b) => !!a && !!b && a.kind === b.kind && a.schema_version === b.schema_version &&
  a.operation_id === b.operation_id && a.fingerprint === b.fingerprint

export function recentRequest(query) {
  if (!plain(query) || Object.keys(query).some(key => !['cursor', 'operation_id', 'filter', 'limit'].includes(key)) ||
      'cursor' in query && !cursor(query.cursor) ||
      'filter' in query && !filters.includes(query.filter) ||
      'limit' in query && (!Number.isSafeInteger(query.limit) || query.limit < 1 || query.limit > 50) ||
      'operation_id' in query && (!validOperationId(query.operation_id) || 'cursor' in query || 'filter' in query)) fail('invalid_request')
  return JSON.stringify(query)
}

export function validateRecentOperations(data, query = {}) {
  if (!exact(data, ['items', 'next_cursor']) || !Array.isArray(data.items) ||
      data.items.length > (query.limit ?? 20) || data.next_cursor !== null &&
      (!cursor(data.next_cursor) || data.next_cursor === query.cursor || query.operation_id)) fail()
  const seen = new Set()
  const items = data.items.map(row => {
    if (!exact(row, ['kind', 'schema_version', 'operation_id', 'fingerprint', 'updated_at', ...Object.keys(states), 'actions']) ||
        !Number.isSafeInteger(row.schema_version) || row.schema_version < 1 ||
        row.schema_version > (row.kind === 'native' ? 5 : row.kind === 'preparation' ? 2 : 1) ||
        !kinds.includes(row.kind) || !validOperationId(row.operation_id) ||
        query.operation_id && query.operation_id !== row.operation_id ||
        row.fingerprint !== null && !digest(row.fingerprint) ||
        Object.entries(states).some(([field, allowed]) => !allowed.includes(row[field])) ||
        !Array.isArray(row.actions) || row.actions.length > actions.length ||
        new Set(row.actions).size !== row.actions.length || row.actions.some(action => !actions.includes(action))) fail()
    const key = row.kind + '/' + row.operation_id
    if (seen.has(key)) fail()
    seen.add(key)
    if (row.updated_at !== null) {
      try { awareTimestamp(row.updated_at) } catch { fail() }
    }
    return Object.freeze({ ...row, actions: Object.freeze([...row.actions]) })
  })
  return { items, next_cursor: data.next_cursor }
}

// Never infer a command from any of the four states.
export function allowsVisit(row, action) {
  if (!row || !digest(row.fingerprint) || !row.actions.includes(action)) return false
  if (action === 'retry_cleanup') return row.kind === 'preparation' && row.cleanup === 'pending'
  if (action === 'reconcile') return ['native', 'preparation', 'ingestion', 'report', 'followup'].includes(row.kind) &&
    (['queued', 'starting', 'running', 'cancel_requested', 'unknown'].includes(row.work) ||
      row.kind === 'native' && ['failed', 'cancelled'].includes(row.work))
  if (action === 'verify_graph') return row.kind === 'ingestion' && ['unknown', 'running'].includes(row.work)
  if (action === 'open') return row.work === 'completed'
  return action === 'cancel' && ['native', 'report', 'followup'].includes(row.kind) &&
    ['queued', 'starting', 'running'].includes(row.work)
}

export function createRecentOperationsChannel({ fetchImpl = globalThis.fetch, denied, deadlineMs = 15000 } = {}) {
  let session = null, active = null, permission = null, revision = 0
  function cancel() { revision++; active?.abort(); active = null; permission = null }
  function clear() { cancel(); session = null }
  // Called only after the Workbench has authenticated this exact graph.
  function bind({ origin, graph, token }, admittedGraph) {
    clear()
    if (graph !== admittedGraph || typeof token !== 'string' || !/^[\x21-\x7e]{1,505}$/.test(token)) fail('invalid_connection')
    session = { origin: localOrigin(origin), graph: displayId(graph), token }
  }
  async function post(route, body, signal) {
    if (!session) fail('disconnected')
    if (signal?.aborted) fail('cancelled')
    cancel()
    const current = session, controller = new AbortController()
    const cap = route === 'allowance' ? 1048576 : ['preparation', 'verify-graph'].includes(route) ? 263168 : ['native', 'native-cancel'].includes(route) ? 65664 : 131072
    const path = route === 'preparation' ? '/api/preparation/' + current.graph + '/status'
      : route === 'native' ? '/api/native-launch/status/' + current.graph
        : route === 'native-cancel' ? '/api/native-launch/cancel/' + current.graph
        : route === 'verify-graph' ? '/api/source/ingestion/verify-graph/' + current.graph
        : '/api/operations/' + current.graph + '/' + route
    active = controller
    const abort = () => controller.abort()
    signal?.addEventListener('abort', abort, { once: true })
    let expired = false, reader, response
    const timer = setTimeout(() => { expired = true; abort() }, ['recent', 'retry-cleanup', 'allowance'].includes(route) ? deadlineMs : 125000)
    const guard = guardWorkbenchPromise(controller, () => expired)
    const owned = () => {
      if (session !== current || active !== controller || controller.signal.aborted) fail(expired ? 'deadline' : 'cancelled')
    }
    try {
      response = await guard(fetchImpl(current.origin + path, {
        method: 'POST', body, signal: controller.signal, redirect: 'error', cache: 'no-store', credentials: 'omit',
        referrerPolicy: 'no-referrer', headers: { Authorization: 'Bearer ' + current.token, 'Content-Type': 'application/json' },
      }))
      owned()
      if ([401, 403].includes(response.status)) {
        const code = response.status === 401 ? 'unauthorized' : 'origin_denied'
        clear(); denied?.(code); fail(code)
      }
      if (route === 'allowance' && response.status === 503 && response.headers.get('X-Project-Revision')) fail('allowance_unavailable')
      if (response.status === 404) fail('not_found')
      if (response.status === 409 || response.status === 410) fail('conflict')
      if (response.status === 503 || response.status === 501) fail('unsupported')
      if (response.status !== 200 || response.redirected || response.type === 'opaqueredirect' ||
          !/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || '') || !response.body?.getReader) fail()
      const length = response.headers.get('content-length')
      if (length !== null && (!/^\d+$/.test(length) || Number(length) > cap)) fail('result_too_large')
      reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8', { fatal: true })
      let size = 0, raw = ''
      while (true) {
        const part = await guard(reader.read())
        owned()
        if (part.done) break
        size += part.value.byteLength
        if (size > cap) fail('result_too_large')
        raw += decoder.decode(part.value, { stream: true })
      }
      const result = uniqueJson(raw + decoder.decode())
      if (!exact(result, ['success', 'data']) || result.success !== true) fail()
      if (route === 'allowance' && result.data?.schema_version === 2 &&
          result.data.grant_revision !== response.headers.get('X-Project-Revision')) fail('invalid_reply')
      return result.data
    } catch (error) {
      if (error instanceof WorkbenchError && ['unauthorized', 'origin_denied'].includes(error.code)) throw error
      owned()
      if (error instanceof WorkbenchError) throw error
      fail(response ? 'invalid_reply' : 'transport_failure')
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', abort)
      if (active === controller) active = null
      abort()
      try { void (reader || response?.body)?.cancel().catch(() => {}) } catch { /* already closed */ }
      reader?.releaseLock()
    }
  }
  async function recent(input = {}, { signal } = {}) {
    const body = recentRequest(input)
    return validateRecentOperations(await post('recent', body, signal), JSON.parse(body))
  }
  // Only the latest authenticated row can authorize a follow-on request.
  async function verify(row, action, signal) {
    const bound = session
    const data = await recent({ operation_id: row.operation_id }, { signal })
    const current = data.items.find(item => sameOperation(item, row))
    if (session !== bound || signal?.aborted || !current || (action !== 'check' && !allowsVisit(current, action))) fail('conflict')
    permission = { current, action }
    return current
  }
  async function cleanup(row, signal) {
    if (permission?.current !== row || permission.action !== 'retry_cleanup' || !allowsVisit(row, 'retry_cleanup')) fail('invalid_request')
    permission = null
    const { operation_id, fingerprint } = row
    const data = await post('retry-cleanup', JSON.stringify({ operation_id, fingerprint }), signal)
    const updated = validateRecentOperations(data, { operation_id }).items.find(item => sameOperation(item, row))
    if (!updated) fail('conflict')
    return updated
  }
  // Validate cold status against the separate discovery pins. Never publish a
  // recovered DTO to the preparation or launch client as a reviewed plan.
  async function status(row, action, signal) {
    if (!['open', 'reconcile'].includes(action)) fail('invalid_request')
    return readStatus(row, action, signal)
  }
  async function readStatus(row, action, signal, knownLaunch) {
    if (!session || permission?.current !== row || permission.action !== action ||
        !allowsVisit(row, action) ||
        !['native', 'preparation'].includes(row.kind)) fail('invalid_request')
    const current = session, graph = current.graph
    let lastRead
    const read = (route, payload) => {
      const result = post(route, JSON.stringify(payload), signal)
      lastRead = revision
      return result
    }
    const owned = () => { if (session !== current || revision !== lastRead || signal?.aborted) fail('cancelled') }
    const prepared = async (id, hash) => {
      if (!validOperationId(id) || !digest(hash)) fail()
      const payload = { schema_version: 1, operation_id: id, plan_sha256: hash }
      const raw = await read('preparation', payload)
      owned()
      const value = await validatePreparationResult(raw, { graph, payload, known: raw })
      owned()
      return value
    }
    if (row.kind === 'preparation') {
      const preparation = await prepared(row.operation_id, row.fingerprint)
      if (preparation.schema_version !== row.schema_version || action === 'open' && preparation.state !== 'ready') fail()
      return { preparation }
    }
    const payload = { schema_version: row.schema_version, launch_id: row.operation_id, launch_sha256: row.fingerprint }
    const raw = await read('native', payload)
    owned()
    if (raw?.request?.run_id !== payload.launch_id || raw.launch_sha256 !== payload.launch_sha256 ||
        raw.schema_version !== payload.schema_version || raw.display_graph_id !== graph) fail()
    const preparation = await prepared(raw.preparation?.operation_id, raw.preparation?.plan_sha256)
    const launch = await validateNativeLaunchResult(raw, { graph, payload, preparation, known: knownLaunch ?? raw })
    owned()
    if (action === 'open' && launch.state !== 'completed') fail()
    if (action === 'cancel' && (launch.state !== row.work || launch.cancel_requested ||
        launch.receipt !== null || launch.error_code !== null)) fail('conflict')
    return { preparation, launch }
  }
  // Review and dispatch are one operation. Never insert a recovered launch
  // into the planning client or make it eligible for Start.
  async function cancelNative(row, signal, confirm) {
    if (row?.kind !== 'native' || typeof confirm !== 'function') fail('invalid_request')
    const bound = session
    const reviewed = await readStatus(row, 'cancel', signal)
    const stamp = revision
    const approved = await confirm(Object.freeze({
      operation_id: row.operation_id, fingerprint: row.fingerprint,
      preparation_id: reviewed.preparation.operation_id, state: reviewed.launch.state,
    }))
    if (approved !== true) return null
    if (stamp !== revision || session !== bound || signal?.aborted) fail('cancelled')
    // Recheck permission and both immutable bindings after the human delay.
    const fresh = await verify(row, 'cancel', signal)
    const { launch, preparation } = await readStatus(fresh, 'cancel', signal, reviewed.launch)
    if (session !== bound || signal?.aborted) fail('cancelled')
    const payload = nativeLaunchIdentity(launch)
    try {
      const request = post('native-cancel', JSON.stringify(payload), signal)
      const sent = revision
      const raw = await request
      const reply = await validateNativeLaunchResult(raw, {
        graph: bound.graph, payload, preparation, known: launch,
      })
      if (sent !== revision || session !== bound || signal?.aborted) fail('cancelled')
      if (!reply.cancel_requested || !['queued', 'starting', 'running', 'cancelled'].includes(reply.state)) fail()
      const updated = await verify(fresh, 'check', signal)
      if (!['cancel_requested', 'cancelled'].includes(updated.work) || updated.actions.includes('cancel') ||
          reply.state === 'cancelled' && updated.work !== 'cancelled') fail()
      return updated
    } catch (error) {
      if (['unauthorized', 'origin_denied', 'disconnected'].includes(error?.code)) throw error
      // A late or missing reply is never a reason to resend cancellation.
      fail('cancel_unconfirmed')
    }
  }
  async function verifyGraph(row, signal, known, project) {
    if (permission?.current !== row || permission.action !== 'verify_graph' || !allowsVisit(row, 'verify_graph')) fail('invalid_request')
    const current = session
    const payload = { operation_id: row.operation_id, fingerprint: row.fingerprint }
    const raw = await post('verify-graph', JSON.stringify(payload), signal)
    const value = await validateIngestionResult('ingestionStatus', raw, { payload, known, project })
    if (current !== session || signal?.aborted) fail('cancelled')
    if (value.state !== 'completed' || !['started', 'uncertain', 'settled'].includes(value.budget_state) ||
        value.fingerprint !== payload.fingerprint || !value.receipt) fail()
    return value
  }
  async function allowance(operationId = null, { signal } = {}) {
    const data = await post('allowance', allowanceRequest(operationId), signal)
    return validateAllowance(data, operationId)
  }
  return Object.freeze({ bind, clear, cancel, recent, verify, cleanup, status, verifyGraph, cancelNative, allowance })
}
