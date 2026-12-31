import { awareTimestamp, displayId, localOrigin, uniqueJson, WorkbenchError } from './workbench.js'
import { guardWorkbenchPromise } from './nativeEnsemble.js'
import { sha256 } from './sourceLibrary.js'

const enc = new TextEncoder()
const fail = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const check = condition => { if (!condition) fail() }
const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const uuid = value => typeof value === 'string' && /^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value)
const number = value => Number.isSafeInteger(value) && value >= 0
const text = (value, max) => typeof value === 'string' && value.trim() && [...value].length <= max &&
  !/[\u0000-\u0008\u000b\u000c\u000e-\u001f\ud800-\udfff]/u.test(value)
const equal = (a, b) => a.length === b.length && a.every((value, i) => value === b[i])
const sameSource = (a, b) => a.launch_id === b.launch_id && a.launch_sha256 === b.launch_sha256 && a.schema_version === b.schema_version
export const slotKey = row => [row.platform, row.agent_id, row.entity_id].join('/')
export const actorIdentity = ({ platform, agent_id, entity_id }) => ({ platform, agent_id, entity_id })
export const operationRef = ({ operation_id, plan_sha256 }) => ({ operation_id, plan_sha256 })
export const actorStates = ['answered', 'declined', 'missing', 'cancelled', 'uncertain', 'unavailable']
export const audience = rows => ({
  unique: new Set(rows.map(row => row.entity_id)).size,
  twitter: rows.filter(row => row.platform === 'twitter').length,
  reddit: rows.filter(row => row.platform === 'reddit').length,
})
function source(value, mode) {
  check(mode === 'live' ? value.schema_version === 1 : mode === 'restored' && [2, 4, 5].includes(value.schema_version))
  check(uuid(value.launch_id) && digest(value.launch_sha256) && Object.keys(value).length === 3)
}
function recipients(rows, named = true) {
  check(Array.isArray(rows) && rows.length <= 1000)
  const seen = new Set(), entities = new Set()
  for (const row of rows) {
    check(['twitter', 'reddit'].includes(row.platform) && number(row.agent_id) && uuid(row.entity_id))
    if (named) check(text(row.name, 512))
    const id = row.platform + '/' + row.agent_id
    const entity = row.platform + '/' + row.entity_id
    check(!seen.has(id) && !entities.has(entity))
    seen.add(id)
    entities.add(entity)
  }
}
export function validQuestions(kind, count, questions) {
  return count > 0 && ['interview', 'batch', 'survey'].includes(kind) && (kind !== 'interview' || count === 1) &&
    Array.isArray(questions) && questions.length > 0 &&
    (kind === 'survey' ? questions.length <= 10 && [...questions.join('\n')].length <= 4096 :
      questions.length === 1 || kind === 'batch' && questions.length === count) &&
    questions.every(q => text(q, 400))
}
function validateClock(data, count) {
  if (data.mode !== 'live') return
  const clock = data.timing
  check(clock && clock.session_id === data.context_sha256 && digest(clock.session_id))
  awareTimestamp(clock.server_time)
  if (clock.expires_at !== null) awareTimestamp(clock.expires_at)
  check(number(clock.remaining_ms) && number(clock.slot_ms) && clock.slot_ms > 0 &&
    number(clock.finalize_ms) && clock.finalize_ms > 0 &&
    clock.required_ms === clock.slot_ms * count + clock.finalize_ms &&
    clock.available === (clock.remaining_ms > 0) && clock.admissible === (clock.remaining_ms >= clock.required_ms))
}
export function validateRoster(data, request) {
  source(data.source, data.mode)
  check(data.mode === request.mode && sameSource(data.source, request.source) && number(data.round))
  check(typeof data.available === 'boolean')
  recipients(data.roster)
  validateClock(data, 1)
  if (data.expires_at != null) awareTimestamp(data.expires_at)
  if (data.available) {
    check(data.roster.length && digest(data.context_sha256) && text(data.model, 128))
    check((data.remaining_microusd === null || number(data.remaining_microusd)) && number(data.slot_ceiling_microusd))
    if (data.mode === 'restored') check(digest(data.checkpoint_sha256))
  }
  return data
}
function assignedQuestions(plan) {
  return plan.kind === 'batch' && plan.questions.length === 1
    ? plan.recipients.map(() => plan.questions[0]) : plan.questions
}
function reviewed(data, known, named = true) {
  source(data.source, data.mode)
  check(uuid(data.operation_id) && digest(data.context_sha256))
  check(['en', 'zh', 'ms'].includes(data.language))
  check(data.predecessor_sha256 === null || data.kind === 'interview' && digest(data.predecessor_sha256))
  recipients(data.recipients, named)
  check(validQuestions(data.kind, data.recipients.length, data.questions))
  if (!known) return
  check(['operation_id', 'context_sha256', 'mode', 'kind', 'language', 'predecessor_sha256'].every(key => known[key] === data[key]))
  check(sameSource(known.source, data.source))
  check(known.plan_sha256 ? equal(known.questions, data.questions) :
    equal(assignedQuestions(known), assignedQuestions(data)))
  check(equal(known.recipients.map(slotKey), data.recipients.map(slotKey)))
  check(known.recipients.every((row, i) => !row.name || row.name === data.recipients[i].name))
  if (known.plan_sha256) check(known.plan_sha256 === data.plan_sha256)
}
export function validateSummary(data, known) {
  reviewed(data, known)
  check(number(data.round) && digest(data.plan_sha256) && text(data.model, 128))
  check(['planned', 'queued', 'running', 'completed', 'partial', 'cancelled', 'uncertain', 'failed'].includes(data.state))
  check(typeof data.cancel_requested === 'boolean' && data.requested === data.recipients.length &&
    number(data.answered) && data.answered <= data.requested)
  check(number(data.ceiling_microusd) && number(data.held_microusd))
  check(data.artifact_sha256 === null || digest(data.artifact_sha256))
  validateClock(data, data.requested)
  if (data.outcomes) {
    check(Array.isArray(data.outcomes) && data.outcomes.length === data.requested &&
      data.outcomes.every(state => actorStates.includes(state) || state === null && ['planned', 'queued', 'running'].includes(data.state)) &&
      data.outcomes.filter(state => state === 'answered').length === data.answered)
    check(Array.isArray(data.stages) && data.stages.length === data.requested)
    for (const step of data.stages) if (step !== null) {
      check(['claimed', 'context_verified', 'request_admitted', 'reply_received', 'trace_verified'].includes(step.stage))
      awareTimestamp(step.at)
    }
  }
  if (data.response_evidence) {
    check(Array.isArray(data.response_evidence) && data.response_evidence.length === data.requested)
    for (const receipt of data.response_evidence) if (receipt !== null) {
      check(uuid(receipt.request_reference) && typeof receipt.after_close === 'boolean')
      awareTimestamp(receipt.at)
    }
  }
  awareTimestamp(data.created_at)
  if (known?.plan_sha256) {
    check(known.round === data.round && known.model === data.model && known.ceiling_microusd === data.ceiling_microusd)
    check(!known.artifact_sha256 || data.artifact_sha256 === known.artifact_sha256)
    check(!known.cancel_requested || data.cancel_requested)
  }
  return data
}
export function validateResult(data, known) {
  reviewed(data, known)
  check(digest(known.artifact_sha256) && data.round === known.round)
  check(data.schema_version === 1 && data.billing_reference === known.operation_id &&
    data.model === known.model && data.ceiling_microusd === known.ceiling_microusd &&
    data.checkpoint_sha256 === known.checkpoint_sha256)
  check(Array.isArray(data.slots) && equal(data.slots.map(slotKey), known.recipients.map(slotKey)))
  check(data.audience.requested === known.requested && data.audience.unique_actors === audience(known.recipients).unique &&
    data.audience.possible_items === known.requested * (known.kind === 'survey' ? known.questions.length : 1))
  for (const state of actorStates) check(data.audience[state] === data.slots.filter(row => row.state === state).length)
  check(data.slots.filter(row => row.state === 'answered').length === known.answered)
  for (const [i, row] of data.slots.entries()) {
    check(row.name === known.recipients[i].name && actorStates.includes(row.state))
    if (known.outcomes) check(row.state === known.outcomes[i])
    if (known.response_evidence?.[i]) check(row.request_reference === known.response_evidence[i].request_reference)
    if (row.at !== null) awareTimestamp(row.at)
    check(row.trace_sha256 === null || digest(row.trace_sha256))
    if (row.state === 'answered') check(row.at && row.trace_sha256 && text(row.answer, 4096))
    if (row.answer !== null) check(['answered', 'declined'].includes(row.state) && text(row.answer, 4096) && enc.encode(row.answer).length <= 4096)
    check(row.coverage === null || Array.isArray(row.coverage) && row.coverage.length === (data.kind === 'survey' ? data.questions.length : 1) &&
      row.coverage.every(item => typeof item === 'boolean'))
  }
  return data
}
function page(action, data, limit) {
  check(typeof data.more === 'boolean' && Array.isArray(data.items) && data.items.length <= limit)
  const seen = new Set()
  for (const item of data.items) {
    if (action === 'sources') {
      source(item.source, item.mode)
      check((number(item.round) || item.mode === 'restored' && item.round === null) && typeof item.available === 'boolean')
    } else validateSummary(item)
    const key = action === 'sources' ? item.source.launch_id : item.operation_id
    check(!seen.has(key))
    seen.add(key)
  }
  return data
}
function requestBody(action, value) {
  try {
    if (['history', 'sources'].includes(action)) {
      check(number(value.offset) && number(value.limit) && value.limit > 0 && value.limit <= 50)
      return JSON.stringify({ offset: value.offset, limit: value.limit })
    }
    if (action === 'roster' || action === 'finish') {
      source(value.source, action === 'finish' ? 'live' : value.mode)
      return JSON.stringify(action === 'finish' ? { source: value.source } : { source: value.source, mode: value.mode })
    }
    if (action === 'plan') {
      reviewed(value, null, false)
      const { operation_id, source, mode, context_sha256, kind, language, questions, predecessor_sha256 } = value
      if (value.repeat_of) check(uuid(value.repeat_of.operation_id) && digest(value.repeat_of.plan_sha256))
      return JSON.stringify({ operation_id, source, mode, context_sha256, kind, language, questions,
        repeat_of: value.repeat_of && operationRef(value.repeat_of),
        recipients: value.recipients.map(actorIdentity), predecessor_sha256 })
    }
    check(['start', 'status', 'cancel', 'read', 'download'].includes(action) && uuid(value.operation_id) && digest(value.plan_sha256))
    if (action === 'start') check(value.state === 'planned' && !value.cancel_requested)
    if (['download', 'read'].includes(action)) check(digest(value.artifact_sha256))
    return JSON.stringify(operationRef(value))
  } catch { fail('invalid_request') }
}
const safeCodes = new Set(['invalid_request', 'busy', 'conflict', 'budget_denied', 'model_calls_disabled',
  'not_found', 'unavailable', 'stale', 'unsupported', 'tombstoned', 'result_too_large', 'reconciliation_required',
  'native_launch_unavailable', 'native_launch_uncertain'])
const limit = 8 * 1024 * 1024 + 1024
async function readBytes(response, guard) {
  check(!response.redirected && response.type !== 'opaqueredirect' && /^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || ''))
  const size = response.headers.get('content-length')
  if (size !== null && (!/^\d+$/.test(size) || Number(size) > limit)) fail('result_too_large')
  const reader = response.body.getReader()
  const chunks = []
  let total = 0
  try {
    for (;;) {
      const part = await guard(reader.read())
      if (part.done) break
      total += part.value.byteLength
      if (total > limit) fail('result_too_large')
      chunks.push(part.value)
    }
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
  const bytes = new Uint8Array(total)
  let offset = 0
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength }
  return bytes
}

// A connection is held only in this closure. Every action rechecks server access.
// On transport loss the caller can look up the saved operation, never retry a send.
export function createActorChannel({ fetchImpl = globalThis.fetch, denied } = {}) {
  let session
  const pending = new Map()
  function cancel() {
    for (const controller of pending.values()) controller.abort()
    pending.clear()
  }
  // Only opaque references. Access and the exact frozen digest are checked by
  // the server on every reconnect. The durable plan also remains in history.
  const key = () => 'actor.pending.' + session.origin + '/' + session.graph
  function recovery() {
    if (!session) return null
    try {
      const saved = JSON.parse(sessionStorage.getItem(key()))
      if (uuid(saved?.operation_id) && digest(saved?.plan_sha256)) return operationRef(saved)
    } catch { /* storage may be disabled */ }
    return null
  }
  function clear() { cancel(); session = null }
  function bind({ graph, token, origin }, admittedGraph) {
    clear()
    if (graph !== admittedGraph || typeof token !== 'string' || !/^[\x21-\x7e]{1,505}$/.test(token)) fail('invalid_connection')
    session = { graph: displayId(graph), origin: localOrigin(origin), token }
  }
  async function request(action, input) {
    if (!session) fail('disconnected')
    const value = JSON.parse(JSON.stringify(input))
    const body = requestBody(action, value)
    if (enc.encode(body).length > 128 * 1024) fail('invalid_request')
    const lane = ['status', 'cancel'].includes(action) ? action : 'main'
    if (pending.has(lane)) fail('busy')
    const current = session, controller = new AbortController()
    pending.set(lane, controller)
    if (action === 'start') {
      try { sessionStorage.setItem(key(), body) } catch { /* use authenticated history */ }
    }
    let expired = false, response
    const timer = setTimeout(() => { expired = true; controller.abort() }, ['history', 'sources'].includes(action) ? 30000 : 125000)
    const guard = guardWorkbenchPromise(controller, () => expired)
    const owned = () => {
      if (current !== session || pending.get(lane) !== controller || controller.signal.aborted) fail(expired ? 'deadline' : 'cancelled')
    }
    try {
      response = await guard(fetchImpl(current.origin + '/api/native-launch/actors/' + action + '/' + current.graph, {
        method: 'POST', body, signal: controller.signal, redirect: 'error', credentials: 'omit',
        cache: 'no-store', referrerPolicy: 'no-referrer',
        headers: { Authorization: 'Bearer ' + current.token, 'Content-Type': 'application/json' },
      }))
      owned()
      if ([401, 403].includes(response.status)) {
        const code = response.status === 401 ? 'unauthorized' : 'origin_denied'
        clear()
        denied?.(code)
        fail(code)
      }
      const bytes = await readBytes(response, guard)
      owned()
      const reply = uniqueJson(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
      if (response.status !== 200) {
        const code = reply?.error?.code ?? reply?.error
        fail(reply?.success === false && safeCodes.has(code) ? code : 'unavailable')
      }
      if (action === 'download') {
        check(/^attachment(?:;|$)/i.test(response.headers.get('content-disposition') || ''))
        check(await guard(sha256(bytes)) === value.artifact_sha256)
        owned()
        validateResult(reply, value)
        return bytes
      }
      check(reply.success === true && Object.keys(reply).length === 2)
      const data = reply.data
      if (action === 'history' || action === 'sources') return page(action, data, value.limit)
      if (action === 'roster') return validateRoster(data, value)
      if (action === 'read') return validateResult(data, value)
      if (action === 'finish') { check(data.closed === true); return data }
      if (action === 'status' && !value.source) {
        check(value.operation_id === data.operation_id && value.plan_sha256 === data.plan_sha256)
        validateSummary(data)
      } else {
        // A matching review in another tab may already own the intent. Only a
        // plan response may substitute the ID, never a status or Start reply.
        validateSummary(data, action === 'plan' ? { ...value, operation_id: data.operation_id } : value)
      }
      if (recovery()?.operation_id === data.operation_id && !['planned', 'queued', 'running'].includes(data.state)) {
        try { sessionStorage.removeItem(key()) } catch { /* optional */ }
      }
      return data
    } catch (error) {
      if (error instanceof WorkbenchError) throw error
      owned()
      fail(response ? 'invalid_reply' : 'transport_failure')
    } finally {
      clearTimeout(timer)
      if (pending.get(lane) === controller) pending.delete(lane)
      controller.abort()
      try { void response?.body?.cancel().catch(() => {}) } catch { /* closed */ }
    }
  }
  return Object.freeze({ request, cancel, bind, clear, recovery })
}
