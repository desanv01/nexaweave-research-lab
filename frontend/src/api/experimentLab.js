// Only the launch registry populated by a protected plan or reopen can admit a read.
import { WorkbenchError, uniqueJson } from './workbench.js'
import { nativeLaunchIdentity } from './nativeLaunch.js'
import { sha256 } from './sourceLibrary.js'
import { validateActivityEvent } from './runActivity.js'

const ensure = (ok, code = 'invalid_reply') => { if (!ok) throw new WorkbenchError(code) }
const object = value => value && Object.getPrototypeOf(value) === Object.prototype
const count = (n, max = Number.MAX_SAFE_INTEGER) => Number.isSafeInteger(n) && n >= 0 && n <= max
const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const text = value => typeof value === 'string' && value.length <= 1024
const same = (a, b) => a === b || object(a) && object(b) &&
  Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => Object.hasOwn(b, k) && same(a[k], b[k]))

// Keep the exact number token from the server. Parsing 1.0 as 1 before
// canonicalization would change the signed bytes. Sort keys by code point.
class NumericToken {
  constructor(value) { this.token = value }
}
function lexicalJson(raw) {
  return JSON.parse(raw, (key, value, context) => {
    if (typeof value !== 'number') return value
    ensure(Number.isFinite(value))
    return new NumericToken(context?.source ?? JSON.stringify(value))
  })
}
function order(a, b) {
  const x = Array.from(a), y = Array.from(b)
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const cmp = x[i].codePointAt(0) - y[i].codePointAt(0)
    if (cmp) return cmp
  }
  return x.length - y.length
}
function canonical(value) {
  if (value instanceof NumericToken) return value.token
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  if (object(value)) return '{' + Object.keys(value).sort(order).map(k => canonical(k) + ':' + canonical(value[k])).join(',') + '}'
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))
}
const digest = raw => sha256(new TextEncoder().encode(raw))

// v3 keeps the same Python canonical number tokens and ASCII escaping as the lab.
export async function canonicalReportJson(raw, trusted, envelope = false) {
  const parsed = lexicalJson(raw)
  const exact = envelope ? parsed.data : parsed
  const { digest: receipt, ...content } = exact
  ensure(hash(trusted) && receipt === trusted && await digest(canonical(content)) === trusted)
  return canonical(exact)
}
const eventBytes = Symbol('eventBytes')
const comparisonBytes = Symbol('comparisonBytes')
export const comparisonJson = data => data[comparisonBytes]

export async function verifyLabWire(operation, data, raw, query) {
  if (operation === 'recording' && query?.stream === 'journal') {
    await Promise.all(data.events.map((row, i) => validateActivityEvent(row, query.offset + i + 1, ['twitter', 'reddit'])))
    return data
  }
  const exact = lexicalJson(raw).data
  if (operation === 'recording') {
    ensure(object(data.manifest) && data.manifest.launch_id === data.launch_id &&
      data.manifest.cut === data.cut && same(data.manifest.counts, data.counts) &&
      await digest(canonical(exact.manifest)) === data.revision)
    data[eventBytes] = exact.events.map(canonical)
  } else if (operation === 'experiment-report') {
    const { revision, ...result } = exact
    ensure(revision === data.revision && await digest(canonical(result)) === revision)
    data[comparisonBytes] = canonical(exact)
  } else {
    const { digest: receipt, ...result } = exact
    ensure(receipt === data.digest && await digest(canonical(result)) === receipt)
    for (const row of [data.first_decision?.control, data.first_decision?.fork, data.receipt]) {
      if (!row) continue
      ensure(count(row.seq, 20000) && row.seq > 0)
      await validateActivityEvent(row, row.seq, ['twitter', 'reddit'])
    }
    data[comparisonBytes] = canonical(exact)
  }
  return data
}

export async function verifyComparisonFile(raw, trusted) {
  ensure(typeof raw === 'string' && raw.length <= 2 * 1024 * 1024 && hash(trusted))
  const parsed = uniqueJson(raw)
  ensure(parsed?.version === 1 && typeof parsed.markdown === 'string')
  const field = Object.hasOwn(parsed, 'digest') ? 'digest' : 'revision'
  if (field === 'revision') ensure(hash(parsed.parent_digest) && ['summary', 'challenge', 'followup'].includes(parsed.question))
  const { [field]: receipt, ...content } = lexicalJson(raw)
  ensure(receipt === trusted && await digest(canonical(content)) === trusted)
  return parsed.markdown
}

function resolve(ref, plans, graph, mode) {
  const launch = plans.get(ref?.launch_id)?.plan
  ensure(launch && launch.display_graph_id === graph && same(ref, nativeLaunchIdentity(launch)) &&
    launch.state === 'completed' && launch.receipt?.outcome === 'completed' && !launch.cancel_requested &&
    (!mode || launch.checkpoint?.mode === mode), 'invalid_request')
  return launch
}

export function labRequest(operation, payload, plans, graph) {
  ensure(object(payload), 'invalid_request')
  if (operation === 'recording') {
    const { offset, limit, stream, ...ref } = payload
    ensure(!Object.hasOwn(payload, 'stream') || stream === 'journal', 'invalid_request')
    ensure(count(offset, 20000) && count(limit, 50) && limit > 0, 'invalid_request')
    resolve(ref, plans, graph)
  } else {
    if (operation === 'experiment-report') {
      ensure(Object.keys(payload).length === 6 && hash(payload.digest) &&
        ['en', 'zh', 'ms'].includes(payload.language) && ['summary', 'challenge', 'followup'].includes(payload.question) &&
        (payload.question === 'summary' ? payload.parent_revision === null : hash(payload.parent_revision)), 'invalid_request')
    } else ensure(operation === 'compare' && Object.keys(payload).length === 2, 'invalid_request')
    const a = resolve(payload.control, plans, graph, 'continue').request
    const b = resolve(payload.fork, plans, graph, 'fork').request
    ensure(a.run_id !== b.run_id && ['source_run_id', 'checkpoint_sha256', 'principal', 'project_id',
      'project_revision', 'runtime_sha256', 'artifact_sha256', 'simulation_id'].every(key => a[key] === b[key]), 'invalid_request')
  }
  return JSON.stringify(payload)
}

export function occurrence({ platform, index, sha256 }) { return { platform, index, sha256 } }

function event(e, platforms) {
  ensure(object(e) && platforms.includes(e.platform) && count(e.index, 9999) && hash(e.sha256) &&
    (e.round === null || count(e.round)) && (e.actor_id === null || count(e.actor_id)) &&
    text(e.kind) && (e.success === null || typeof e.success === 'boolean') && object(e.record))
}

export function validateLabReply(operation, data, query, plans, graph) {
  labRequest(operation, query, plans, graph)
  if (operation === 'experiment-report') {
    const control = plans.get(query.control.launch_id).plan
    ensure(data?.version === 1 && hash(data.revision) && data.parent_digest === query.digest &&
      data.parent_revision === query.parent_revision && data.question === query.question &&
      data.language === query.language && typeof data.markdown === 'string' && data.markdown.length > 0 &&
      data.control_id === query.control.launch_id && data.fork_id === query.fork.launch_id &&
      data.parent_id === control.request.source_run_id && data.checkpoint_sha256 === control.request.checkpoint_sha256 &&
      Array.isArray(data.evidence) && data.evidence.length <= 256 &&
      Array.isArray(data.sources) && data.sources.length === 3 && ['parent', 'control', 'fork'].every((arm, i) =>
        data.sources[i].arm === arm && data.sources[i].run_id === data[arm + '_id'] && hash(data.sources[i].recording_revision)))
    const keys = new Set()
    for (const item of data.evidence) {
      ensure(object(item) && text(item.id) && !keys.has(item.id) && ['control', 'fork'].includes(item.arm) &&
        query[item.arm].launch_id === item.run_id && hash(item.sha256) && ['recording', 'journal'].includes(item.stream) &&
        count(item.index, 20000) && plans.get(item.run_id).plan.request.platforms.includes(item.platform) &&
        (item.stream === 'recording' ? item.seq === null && item.event_id === null :
          count(item.seq, 20000) && item.seq > 0 && text(item.event_id)))
      const launch = plans.get(item.run_id).plan
      ensure(item.recording_revision === data.sources[item.arm === 'control' ? 1 : 2].recording_revision &&
        item.parent_recording_revision === data.sources[0].recording_revision &&
        item.segment === 'suffix' && item.parent_id === data.parent_id && item.launch_sha256 === launch.launch_sha256 &&
        item.project_revision === launch.request.project_revision && item.attempt_id === launch.receipt.attempt_id &&
        item.instance_id === launch.receipt.instance_id && text(item.branch_id) &&
        same(item.scope, { ...launch.scope, layer: 'simulation', run_id: item.run_id, branch_id: item.branch_id }))
      keys.add(item.id)
    }
    ensure(Array.isArray(data.claims) && data.claims.every(claim =>
      Array.isArray(claim.citations) && claim.citations.every(id => keys.has(id))))
    return data
  }
  if (operation === 'recording' && query.stream === 'journal') {
    const platforms = plans.get(query.launch_id).plan.request.platforms
    ensure(data?.version === 1 && data.launch_id === query.launch_id && hash(data.revision) &&
      count(data.total, 20000) && query.offset <= data.total && Array.isArray(data.events) &&
      data.events.length === Math.min(query.limit, data.total - query.offset))
    const end = query.offset + data.events.length
    ensure(data.next === (end < data.total ? end : null))
    const ids = new Set(), previous = new Map()
    for (const [i, e] of data.events.entries()) {
      ensure(platforms.includes(e.platform) && e.seq === query.offset + i + 1 && !ids.has(e.event_id) &&
        count(e.platform_index, e.seq - 1) && (!previous.has(e.platform) || e.platform_index === previous.get(e.platform) + 1))
      previous.set(e.platform, e.platform_index)
      ids.add(e.event_id)
    }
    return data
  }
  ensure(data?.version === 1 && Array.isArray(data.coverage) && data.coverage.every(text) &&
    ['applied', 'not_applied', 'none', 'unknown'].includes(data.application) && (data.cut === null || count(data.cut, 24)))
  if (operation === 'recording') {
    const launch = plans.get(query.launch_id).plan, { platforms } = launch.request
    const end = Math.min(data.total, query.offset + query.limit)
    ensure(data.launch_id === query.launch_id && data.mode === (launch.checkpoint?.mode ?? 'ordinary') && hash(data.revision) &&
      same(data.intervention, launch.request.intervention ?? null) && count(data.total, 20000) && query.offset <= data.total &&
      Array.isArray(data.events) && data.events.length === end - query.offset && data.next === (end < data.total ? end : null))
    if (launch.request.source_run_id) ensure(data.parent_id === launch.request.source_run_id &&
      data.checkpoint_sha256 === launch.request.checkpoint_sha256)
    if (data.manifest) ensure(data.manifest.launch_sha256 === launch.launch_sha256 &&
      data.manifest.native_sha256 === launch.receipt.evidence_sha256 &&
      data.manifest.attempt_id === launch.receipt.attempt_id && data.manifest.instance_id === launch.receipt.instance_id &&
      data.manifest.project_revision === launch.request.project_revision &&
      data.manifest.request_sha256 === launch.receipt.request_fingerprint &&
      data.manifest.runtime_sha256 === launch.request.runtime_sha256 && data.manifest.artifact_sha256 === launch.request.artifact_sha256)
    ensure(object(data.graph) && count(data.graph.total) && count(data.graph.verified, data.graph.total) &&
      text(data.graph.state) && count(data.journal_count) && object(data.counts))
    for (const [p, row] of Object.entries(data.counts)) {
      ensure(['twitter', 'reddit'].includes(p) && object(row) &&
        ['actions', 'successes', 'failures', 'actors'].every(key => count(row[key])))
    }
    data.events.forEach(e => event(e, platforms))
  } else {
    const fork = plans.get(query.fork.launch_id).plan.request
    ensure(data.control_id === query.control.launch_id && data.fork_id === query.fork.launch_id &&
      data.parent_id === fork.source_run_id && data.checkpoint_sha256 === fork.checkpoint_sha256 &&
      same(data.intervention, fork.intervention) && hash(data.digest) && typeof data.markdown === 'string' &&
      object(data.prefix_records) && fork.platforms.every(p => count(data.prefix_records[p], 10000)))
    ensure(Array.isArray(data.metrics) && data.metrics.length <= 256)
    for (const m of data.metrics) {
      ensure(text(m.platform) && text(m.metric) && [m.control, m.fork, m.delta].every(x => x === null || Number.isFinite(x)))
      if (m.control === null || m.fork === null) ensure(m.delta === null)
      else ensure(m.delta !== null && Math.abs((m.fork - m.control) - m.delta) < 1e-8)
    }
    const first = data.first_difference
    if (data.first_decision != null) {
      const pair = data.first_decision
      ensure(object(pair) && (pair.control || pair.fork) &&
        [pair.control, pair.fork].every(e => e === null || (object(e) && fork.platforms.includes(e.platform))))
    }
    if (first !== null) {
      ensure(fork.platforms.includes(first.platform) && count(first.index) && (first.control || first.fork))
      for (const e of [first.control, first.fork]) if (e !== null) event(e, [first.platform])
    }
  }
  return data
}

// Keep original order, even with repeated content, equal clocks or round zero.
// A stale page never gets spliced into a newly sealed recording.
export async function loadRecording(read, launch, active, progress) {
  const identity = nativeLaunchIdentity(launch), events = [], seen = new Set(), exact = []
  let offset = 0, first, bytes = 0
  do {
    ensure(active(), 'cancelled')
    const page = await read({ ...identity, offset, limit: 20 })
    ensure(active(), 'cancelled')
    first ??= page
    if (page[eventBytes]) exact.push(...page[eventBytes])
    ensure(first.revision === page.revision && first.total === page.total && first.cut === page.cut, 'conflict')
    bytes += JSON.stringify(page.events).length
    ensure(bytes <= 32 * 1024 * 1024, 'result_too_large')
    for (const e of page.events) {
      const key = e.platform + '/' + e.index
      ensure(!seen.has(key))
      seen.add(key)
      events.push(e)
    }
    progress(events.length, first.total)
    offset = page.next
  } while (offset !== null)
  ensure(events.length === first.total)
  if (first.manifest) {
    ensure(exact.length === first.total && await digest('[' + exact.join(',') + ']') === first.manifest.event_sha256)
    ensure(active(), 'cancelled')
  }
  return { ...first, events, next: null }
}

// Align only corresponding occurrences. Missing observations occupy an empty cell.
export function alignOutcomes(parent, control, fork, comparison) {
  const prefix = comparison.prefix_records
  if (comparison.sources) {
    ensure(comparison.sources.length === 3 && [parent, control, fork].every((value, i) =>
      value.launch_id === comparison.sources[i].launch_id && value.revision === comparison.sources[i].revision))
  }
  const inherited = new Map(parent.events.map(e => [e.platform + '/' + e.index, e.sha256]))
  ensure(inherited.size === Object.values(prefix).reduce((total, n) => total + n, 0), 'conflict')
  const rows = new Map()
  for (const [arm, recording] of [['control', control], ['fork', fork]]) {
    const seen = new Map(), matched = new Set()
    for (const e of recording.events) {
      if (e.index < prefix[e.platform]) {
        const location = e.platform + '/' + e.index
        ensure(inherited.get(location) === e.sha256 && !matched.has(location), 'conflict')
        matched.add(location)
        continue
      }
      const base = JSON.stringify([e.round, e.platform, e.actor_id, e.kind])
      const n = seen.get(base) ?? 0
      seen.set(base, n + 1)
      const key = base + '/' + n
      if (!rows.has(key)) rows.set(key, { round: e.round, platform: e.platform, actor_id: e.actor_id })
      rows.get(key)[arm] = e
    }
    ensure(matched.size === inherited.size, 'conflict')
  }
  return [...rows.values()].sort((a, b) => (a.round ?? Infinity) - (b.round ?? Infinity) ||
    Number(a.platform === 'reddit') - Number(b.platform === 'reddit') ||
    (a.control ?? a.fork).index - (b.control ?? b.fork).index)
}
