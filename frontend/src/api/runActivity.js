import { awareTimestamp, displayId, localOrigin, uniqueJson, WorkbenchError } from './workbench.js'
import { nativeLaunchIdentity } from './nativeLaunch.js'
import { guardWorkbenchPromise } from './nativeEnsemble.js'
import { validOperationId } from './recentOperations.js'
import { sha256 } from './sourceLibrary.js'

export const pageSize = 50
const platforms = ['twitter', 'reddit']
const actions = {
  twitter: ['CREATE_POST', 'LIKE_POST', 'REPOST', 'FOLLOW', 'DO_NOTHING', 'QUOTE_POST'],
  reddit: ['LIKE_POST', 'DISLIKE_POST', 'CREATE_POST', 'CREATE_COMMENT', 'LIKE_COMMENT',
    'DISLIKE_COMMENT', 'SEARCH_POSTS', 'SEARCH_USER', 'TREND', 'REFRESH', 'DO_NOTHING', 'FOLLOW', 'MUTE'],
}
const reads = ['REFRESH', 'SEARCH_POSTS', 'SEARCH_USER', 'TREND']
const kinds = ['round_start', 'round_end', 'selection', 'exposure', 'action', 'transfer', 'seed', 'initial_follow', 'diagnostic']
const outcomes = ['committed', 'abstained', 'empty', 'failed', 'rejected', 'uncertain', 'selected', 'ineligible', 'unselected', 'observed', 'started', 'completed']
const states = ['planned', 'queued', 'starting', 'running', 'completed', 'failed', 'cancelled', 'uncertain']
const fail = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const number = n => Number.isSafeInteger(n) && n >= 0
const digest = hash => typeof hash === 'string' && /^[a-f0-9]{64}$/.test(hash)
const plain = value => value && Object.getPrototypeOf(value) === Object.prototype
const exact = (obj, keys) => plain(obj) && Object.keys(obj).length === keys.length && keys.every(k => Object.hasOwn(obj, k))
const utf8 = new TextEncoder()
function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  if (plain(value)) {
    return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}'
  }
  if (typeof value === 'number' && !Number.isSafeInteger(value)) fail()
  return JSON.stringify(value)
}
function timestamp(value) {
  try { awareTimestamp(value) } catch { fail() }
}
export async function validateActivityEvent(row, seq, allowed) {
  const timing = plain(row) && Object.hasOwn(row, 'graph_completed_at')
  if (!exact(row, [...(timing ? ['graph_completed_at'] : []), 'seq', 'event_id', 'platform_index', 'recorded_at', 'graph_state', 'sha256', 'platform', 'round', 'actor_id',
    'kind', 'action', 'outcome', 'native_id', 'simulated_minutes', 'data'])) fail()
  const { event_id, recorded_at, graph_state, graph_completed_at, sha256: hash, seq: position, platform_index, ...event } = row
  if (timing && graph_completed_at !== null) {
    if (graph_state !== 'verified') fail()
    timestamp(graph_completed_at)
  }
  if (position !== seq || !number(platform_index) || !validOperationId(event_id) || !digest(hash) || !allowed.includes(event.platform) ||
    !number(event.round) || !kinds.includes(event.kind) || !outcomes.includes(event.outcome) ||
    (event.kind === 'action' && (!event.action || event.actor_id === null)) ||
    !['pending', 'blocked', 'verified', 'excluded'].includes(graph_state) ||
    (event.action !== '' && !actions[event.platform].includes(event.action) &&
      !(event.kind === 'exposure' && event.action === 'REFRESH')) ||
    [event.actor_id, event.native_id, event.simulated_minutes].some(n => n !== null && !number(n)) ||
    !plain(event.data)) fail()
  timestamp(recorded_at)
  const bytes = utf8.encode(canonical(event))
  if (bytes.length > 32768 || await sha256(bytes) !== hash) fail()
}
export async function validateActivityPage(page, query, allowed) {
  if (!exact(page, ['schema_version', 'launch_id', 'launch_sha256', 'after', 'limit', 'state', 'platforms',
    'latest', 'next', 'events', 'counts', 'coverage']) ||
    Object.keys(query).some(k => query[k] !== page[k]) || !states.includes(page.state) ||
    !Array.isArray(page.platforms) || page.platforms.length !== allowed.length ||
    !allowed.every((p, i) => platforms.includes(p) && page.platforms[i] === p) ||
    !number(page.latest) || page.latest < query.after || !Array.isArray(page.events) ||
    page.events.length > Math.min(query.limit, page.latest - query.after) ||
    (!page.events.length && page.latest !== query.after) ||
    page.next !== query.after + page.events.length || !exact(page.counts, platforms)) fail()
  const c = page.coverage
  if (!exact(c, ['eligible', 'verified', 'blocked', 'pending', 'excluded', 'through', 'oldest_pending_at']) ||
    ![c.eligible, c.verified, c.pending, c.blocked, c.excluded, c.through].every(number) ||
    c.eligible + c.excluded !== page.latest || c.verified + c.pending + c.blocked !== c.eligible ||
    c.through > c.verified + c.excluded ||
    (c.through < page.latest && !c.pending && !c.blocked)) fail()
  if (c.oldest_pending_at !== null) timestamp(c.oldest_pending_at)
  let total = 0
  const seen = new Set()
  for (const platform of platforms) {
    const counts = page.counts[platform]
    if (!exact(counts, outcomes) || !Object.values(counts).every(number)) fail()
    for (const count of Object.values(counts)) {
      if (count && !allowed.includes(platform)) fail()
      total += count
    }
  }
  if (total !== page.latest) fail()
  await Promise.all(page.events.map((row, i) => validateActivityEvent(row, query.after + i + 1, allowed)))
  const observed = { twitter: {}, reddit: {} }, disposition = { verified: 0, pending: 0, blocked: 0, excluded: 0 }
  for (const row of page.events) {
    if (seen.has(row.event_id)) fail()
    seen.add(row.event_id)
    if (++disposition[row.graph_state] > c[row.graph_state] ||
      row.seq <= c.through && ['pending', 'blocked'].includes(row.graph_state) ||
      row.seq === c.through + 1 && !['pending', 'blocked'].includes(row.graph_state)) fail()
    const counts = observed[row.platform]
    counts[row.outcome] = (counts[row.outcome] ?? 0) + 1
    if (counts[row.outcome] > page.counts[row.platform][row.outcome]) fail()
  }
  return page
}

// Retain identities and totals across cursor changes, never unbounded event payloads.
// Graph disposition may change between polls. The native event must remain identical.
export function createActivityLedger() {
  const identities = [], ids = new Set()
  const ordinal = { twitter: 0, reddit: 0 }
  const completed = { twitter: [], reddit: [] }
  const stats = Object.fromEntries(platforms.map(p => [p, {
    accounts: new Set(), decisions: 0, mutations: 0, reads: 0, scheduled: 0, round: null, finished: null,
  }]))
  let latest = 0
  return page => {
    if (page.latest < latest || page.after > identities.length) fail()
    for (const row of page.events) {
      const prior = identities[row.seq - 1]
      if (prior ? prior !== row.event_id + row.sha256 + row.recorded_at + '/' + row.platform_index : ids.has(row.event_id)) fail()
    }
    latest = page.latest
    for (const row of page.events) {
      if (row.seq <= identities.length) continue
      ids.add(row.event_id)
      if (ordinal[row.platform]++ !== row.platform_index) fail()
      identities.push(row.event_id + row.sha256 + row.recorded_at + '/' + row.platform_index)
      const s = stats[row.platform]
      if (row.actor_id !== null) s.accounts.add(row.actor_id)
      if (row.kind === 'round_start' || row.kind === 'round_end') s.round = row.round
      if (row.kind === 'round_end' && row.outcome === 'completed') {
        s.finished = row.round
        completed[row.platform].push({ seq: row.seq, round: row.round })
      }
      if (row.kind === 'selection') s.scheduled++
      if (row.kind === 'action') {
        s.decisions++
        if (reads.includes(row.action)) s.reads++
        else if (row.action && row.action !== 'DO_NOTHING' && row.outcome === 'committed') s.mutations++
      }
    }
    const result = { through: identities.length }
    for (const p of platforms) {
      const last = completed[p].findLast(row => row.seq <= page.coverage.through)
      result[p] = { ...stats[p], accounts: stats[p].accounts.size, verifiedRound: last?.round ?? null }
    }
    return result
  }
}

export function createRunActivityChannel({ fetchImpl = globalThis.fetch, denied, deadlineMs = 15000 } = {}) {
  let session = null, active = null
  function clear() { session = null; active?.abort(); active = null }
  function bind({ origin, graph, token }, admittedGraph) {
    clear()
    if (graph !== admittedGraph || typeof token !== 'string' || !/^[\x21-\x7e]{1,505}$/.test(token)) fail('invalid_connection')
    session = { origin: localOrigin(origin), graph: displayId(graph), token }
  }
  async function page(launch, after, { signal } = {}) {
    if (!session) fail('disconnected')
    if (signal?.aborted) fail('cancelled')
    if (!number(after) || after > 2147483647 || launch?.display_graph_id !== session.graph || ![1, 2, 3, 4, 5].includes(launch.schema_version) ||
      !validOperationId(launch.request?.run_id) || !digest(launch.launch_sha256)) fail('invalid_request')
    const query = { ...nativeLaunchIdentity(launch), after, limit: pageSize }
    const allowed = [...launch.request.platforms]
    active?.abort()
    const current = session, controller = new AbortController()
    active = controller
    const abort = () => controller.abort()
    signal?.addEventListener('abort', abort, { once: true })
    let expired = false, reader, response
    const timer = setTimeout(() => { expired = true; abort() }, deadlineMs)
    const guard = guardWorkbenchPromise(controller, () => expired)
    const owned = () => {
      if (current !== session || controller !== active || controller.signal.aborted) fail(expired ? 'deadline' : 'cancelled')
    }
    try {
      response = await guard(fetchImpl(current.origin + '/api/native-observations/activity/' + current.graph, {
        method: 'POST', body: JSON.stringify(query), signal: controller.signal, redirect: 'error',
        cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer',
        headers: { Authorization: 'Bearer ' + current.token, 'Content-Type': 'application/json' },
      }))
      owned()
      if ([401, 403].includes(response.status)) {
        const code = response.status === 401 ? 'unauthorized' : 'origin_denied'
        clear(); denied?.(code); fail(code)
      }
      if ([404, 409, 410].includes(response.status)) fail('conflict')
      if ([429, 500, 503, 504].includes(response.status)) fail('transport_failure')
      if (response.status !== 200 || response.redirected || response.type === 'opaqueredirect' ||
        !/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || '') || !response.body?.getReader) fail()
      const cap = 256 * 1024 + 128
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
      const admitted = await guard(validateActivityPage(result.data, query, allowed))
      owned()
      return admitted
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
  return Object.freeze({ bind, clear, page })
}
