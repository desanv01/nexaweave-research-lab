import { WorkbenchError, awareTimestamp, sameAwareTimestamp, citation } from './workbench.js'

export const investigationMethods = ['lexical', 'graph', 'embedding', 'hybrid', 'reranked']
const layers = ['source', 'assumption', 'inference', 'simulation', 'analysis']
const uuid = v => typeof v === 'string' && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(v)
const display = v => typeof v === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(v)
const hash = v => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v)
const text = v => typeof v === 'string' && !!v.trim() && !/[\uD800-\uDFFF]/u.test(v)
const count = n => Number.isSafeInteger(n) && n >= 0
const positive = n => count(n) && n > 0
const object = o => !!o && typeof o === 'object' && !Array.isArray(o)
const optional = (v, fn) => v === null || fn(v)
const unique = items => Array.isArray(items) && new Set(items).size === items.length
function check(ok) { if (!ok) throw new WorkbenchError('invalid_reply') }
function shape(obj, keys) {
  const names = keys.split(' ')
  check(object(obj) && names.length === Object.keys(obj).length && names.every(k => Object.hasOwn(obj, k)))
}
function index(rows, field, max = 2500) {
  check(Array.isArray(rows) && rows.length <= max)
  const map = new Map(rows.map(row => [row[field], row]))
  check(map.size === rows.length)
  return map
}

const common = 'schema_version display_graph_id operation'
const required = common + ' operation_id project_revision text displays method top_k'
const filters = ['valid_at', 'recorded_before', 'round_number', 'platform', 'source_node_id', 'target_node_id', 'evidence_ids']
const clocks = filters.slice(0, 2)
const normalize = v => ({ ...Object.fromEntries(filters.map(k => [k, null])), ...v })
function validRequest(v, graph) {
  check(object(v) && v.schema_version === 4 && display(graph) && v.display_graph_id === graph)
  if (v.operation === 'catalogue') return shape(v, common)
  check(uuid(v.operation_id))
  if (v.operation === 'reopen') return shape(v, common + ' operation_id')
  check(v.operation === 'investigate')
  shape(v, required + ' ' + filters.join(' '))
  check(text(v.text) && [...v.text].length <= 2000 && positive(v.project_revision))
  check(investigationMethods.includes(v.method) && positive(v.top_k) && v.top_k <= 20)
  check(unique(v.displays) && v.displays.length >= 1 && v.displays.length <= 5 && v.displays.every(display))
  for (const k of clocks) check(v[k] === null || /(?:Z|\+00:00)$/.test(awareTimestamp(v[k])))
  check(optional(v.round_number, n => count(n) && n <= 2147483647) && [null, 'twitter', 'reddit'].includes(v.platform))
  check((v.source_node_id === null && v.target_node_id === null) ||
    (uuid(v.source_node_id) && uuid(v.target_node_id) && v.source_node_id !== v.target_node_id))
  check(optional(v.evidence_ids, ids => unique(ids) && ids.length >= 1 && ids.length <= 100 && ids.every(uuid)))
}

export function investigationPayload(value, graph) {
  try {
    validRequest(value, graph)
    const raw = JSON.stringify(value)
    validRequest(JSON.parse(raw), graph)
    return raw
  } catch { throw new WorkbenchError('invalid_request') }
}

// Compare at the service's full microsecond precision, including the last
// three digits which Date.parse drops.
function instant(stamp) {
  const ms = Date.parse(awareTimestamp(stamp))
  const fraction = (stamp.match(/\.(\d+)/)?.[1] || '').padEnd(6, '0')
  return BigInt(ms) * 1000n + BigInt(fraction.slice(3))
}
function catalogue(v) {
  shape(v, common + ' project_id project_revision layers saved methods')
  check(unique(v.methods) && v.methods.length && v.methods.every(m => investigationMethods.includes(m)))
  const items = index(v.layers, 'display_graph_id', 100)
  check(items.has(v.display_graph_id))
  for (const item of v.layers) {
    shape(item, 'display_graph_id layer run_id branch_id')
    check(display(item.display_graph_id) && layers.includes(item.layer) &&
      optional(item.run_id, uuid) && optional(item.branch_id, uuid))
  }
  index(v.saved, 'operation_id', 50)
  for (const record of v.saved) {
    shape(record, 'operation_id created_at')
    check(uuid(record.operation_id) && awareTimestamp(record.created_at))
  }
}

function validateRanking(v, q, refs) {
  index(v.hits, 'evidence_id', q.top_k)
  v.hits.forEach((hit, i) => {
    shape(hit, 'evidence_id rank score ranks scores citation')
    const ref = refs.get(hit.evidence_id)
    citation(hit.citation)
    check(ref && Object.keys(ref).every(key => ref[key] === hit.citation[key]))
    check(hit.rank === i + 1 && Number.isFinite(hit.score) && object(hit.ranks) && object(hit.scores))
    const names = Object.keys(hit.ranks)
    check(names.length && names.length === Object.keys(hit.scores).length)
    for (const name of names) {
      check(investigationMethods.includes(name) && positive(hit.ranks[name]) && Number.isFinite(hit.scores[name]))
      if (name === 'embedding') check(Math.abs(hit.scores[name]) <= 1)
    }
    if (q.method !== 'hybrid') check(hit.ranks[q.method] === hit.rank && hit.scores[q.method] === hit.score)
    if (i) check(v.hits[i - 1].score >= hit.score)
  })
}

function validatePaths(routes, q, edges) {
  shape(routes, 'status paths')
  const { status, paths } = routes
  check(['candidate', 'alternatives', 'insufficient_evidence', 'evidence_unavailable', 'no_route', 'incomplete_scan', 'not_requested'].includes(status))
  check((status === 'not_requested') === !q.source_node_id && Array.isArray(paths) && paths.length <= 3)
  if (status === 'candidate') check(paths.length === 1)
  else if (status === 'alternatives') check(paths.length >= 2)
  else if (status !== 'insufficient_evidence') check(paths.length === 0)
  const seen = new Set()
  for (const path of paths) {
    shape(path, 'middle edge_ids score reason')
    check(text(path.middle) && ![q.source_node_id, q.target_node_id].includes(path.middle) &&
      unique(path.edge_ids) && path.edge_ids.length === 2 && Number.isFinite(path.score) &&
      ['both_hops_match', 'single_hop_match', 'no_question_match', 'shared_neighbor'].includes(path.reason))
    const key = JSON.stringify(path.edge_ids)
    check(!seen.has(key))
    seen.add(key)
    const [a, b] = path.edge_ids.map(id => edges.get(id))
    const shared = path.reason === 'shared_neighbor'
    check(a && b && a.layer !== 'simulation' && a.display_graph_id === b.display_graph_id &&
      a.source_node_id === q.source_node_id && a.target_node_id === path.middle &&
      b.source_node_id === (shared ? q.target_node_id : path.middle) &&
      b.target_node_id === (shared ? path.middle : q.target_node_id) &&
      a.evidence_ids.length && b.evidence_ids.length && a.episode_ids.length && b.episode_ids.length)
  }
}

function result(v, request) {
  const hasOriginals = Object.hasOwn(v, 'source_history')
  shape(v, common + ' project_id project_revision operation_id request effective known created_at model digest status hits edges citations coverage events routes conflicts history usage' +
    (hasOriginals ? ' source_history' : ''))
  const q = normalize(v.request)
  validRequest(q, request.display_graph_id)
  check(q.operation === 'investigate' && q.operation_id === v.operation_id && q.project_revision === v.project_revision &&
    v.operation_id === request.operation_id && hash(v.digest) && optional(v.model, text))
  if (request.operation === 'investigate') {
    for (const k of Object.keys(q)) check(clocks.includes(k) ? sameAwareTimestamp(q[k], request[k]) :
      JSON.stringify(q[k]) === JSON.stringify(request[k]))
  }
  check(['evidence', 'insufficient_evidence', 'incomplete_scan', 'competing', 'unavailable'].includes(v.status))
  const known = instant(v.known)
  check(known <= instant(v.created_at) && instant(v.effective) === instant(q.valid_at || v.known) &&
    known === instant(q.recorded_before || q.valid_at || v.created_at))
  shape(v.usage, 'local_embedding_inputs local_reranking_inputs')
  check(Object.values(v.usage).every(count))
  const scopes = index(v.coverage, 'display_graph_id', 5)
  check(scopes.size === q.displays.length && q.displays.every(key => scopes.has(key)))
  for (const c of v.coverage) {
    shape(c, 'display_graph_id layer pages scanned eligible excluded unknown truncated pending')
    check(layers.includes(c.layer) && (!q.evidence_ids || c.layer === 'source') &&
      ['pages', 'scanned', 'eligible', 'excluded', 'unknown', 'pending'].every(k => count(c[k])) &&
      typeof c.truncated === 'boolean')
    if (c.unknown || c.pending || c.truncated) check(v.status === 'incomplete_scan')
  }
  const refs = index(v.citations, 'evidence_id', 1000)
  if (hasOriginals) {
    check((q.valid_at || q.recorded_before) && !q.source_node_id && v.coverage.every(c => c.layer === 'source'))
    const originals = index(v.source_history, 'evidence_id', q.top_k)
    for (const id of originals.keys()) check(!refs.has(id))
  }
  for (const ref of [...v.citations, ...(v.source_history || [])]) {
    citation(ref)
    check(v.project_id === ref.project_id && instant(ref.source_recorded_at) <= known &&
      (!q.evidence_ids || q.evidence_ids.includes(ref.evidence_id)))
  }
  validateRanking(v, q, refs)
  const edges = index(v.edges, 'provider_id')
  for (const edge of v.edges) {
    shape(edge, 'provider_id display_graph_id layer name fact source_node_id target_node_id evidence_ids episode_ids valid_at invalid_at created_at expired_at')
    check(scopes.get(edge.display_graph_id)?.layer === edge.layer && text(edge.provider_id) &&
      text(edge.source_node_id) && text(edge.target_node_id) && text(edge.fact) &&
      optional(edge.name, s => typeof s === 'string') && unique(edge.episode_ids) && edge.episode_ids.every(text) &&
      unique(edge.evidence_ids) && edge.evidence_ids.every(id => edge.layer === 'simulation' ? uuid(id) : refs.has(id)))
    check(instant(edge.created_at) <= known && optional(edge.expired_at, s => instant(s) <= known))
    for (const key of ['valid_at', 'invalid_at']) check(optional(edge[key], awareTimestamp))
    if (edge.layer !== 'simulation') {
      check(edge.evidence_ids.length && edge.episode_ids.length &&
        ((edge.invalid_at === null) === (edge.expired_at === null)) &&
        (edge.valid_at === null ? !q.valid_at && !q.recorded_before : instant(edge.valid_at) <= instant(v.effective)) &&
        (edge.invalid_at === null || instant(edge.invalid_at) > instant(v.effective)))
    }
  }
  check(Array.isArray(v.conflicts) && v.conflicts.every(ids => unique(ids) && ids.length > 1 && ids.every(id => edges.has(id))))
  check(Array.isArray(v.history))
  for (const h of v.history) {
    shape(h, 'provider_id display_graph_id fact valid_at invalid_at expired_at evidence_ids')
    const edge = edges.get(h.provider_id)
    check(edge && Object.keys(h).every(k => JSON.stringify(h[k]) === JSON.stringify(edge[k])))
  }
  check(Array.isArray(v.events))
  for (const e of v.events) {
    shape(e, 'display_graph_id layer id action actor actor_id platform round evidence episode_id run_id branch_id source_run_id checkpoint_sha256 seq native_id sha256 graph_sha256 kind outcome recorded_at completed_at content')
    check(scopes.get(e.display_graph_id)?.layer === 'simulation' && e.layer === 'simulation' &&
      uuid(e.run_id) && optional(e.branch_id, uuid) && text(e.id) && count(e.round) &&
      ['action', 'initial_follow', 'seed', 'transfer', 'exposure', 'selection', 'diagnostic', 'round_start', 'round_end'].includes(e.kind) &&
      (text(e.action) || (e.action === '' && ['selection', 'diagnostic', 'round_start', 'round_end'].includes(e.kind))) &&
      optional(e.actor, name => typeof name === 'string') && optional(e.content, body => typeof body === 'string') &&
      hash(e.sha256) && hash(e.graph_sha256) && ['twitter', 'reddit'].includes(e.platform) &&
      instant(e.recorded_at) <= known && instant(e.completed_at) <= known &&
      (q.round_number === null || q.round_number === e.round) && (!q.platform || q.platform === e.platform))
  }
  validatePaths(v.routes, q, edges)
  if (v.status === 'evidence') check(!v.conflicts.length && ['candidate', 'alternatives', 'not_requested'].includes(v.routes.status) &&
    (v.hits.length || v.events.length || v.routes.paths.length))
}

export function investigationReply(data, request) {
  try {
    validRequest(request, request.display_graph_id)
    check(data.schema_version === 4 && data.display_graph_id === request.display_graph_id &&
      uuid(data.project_id) && positive(data.project_revision))
    if (request.operation === 'catalogue') {
      check(data.operation === 'catalogue')
      catalogue(data)
    } else {
      check(data.operation === 'investigate')
      result(data, request)
    }
    return data
  } catch { throw new WorkbenchError('invalid_reply') }
}

export async function verifyInvestigationCitations(data) {
  const encoder = new TextEncoder()
  for (const c of [...data.citations, ...(data.source_history || [])]) {
    const digest = await globalThis.crypto.subtle.digest('SHA-256', encoder.encode(c.excerpt))
    check(Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('') === c.excerpt_sha256)
  }
}

export function investigationAnswer(data, request, investigation) {
  shape(data, 'operation_id parent_id question answer references cost')
  shape(data.cost, 'held_microusd estimated_microusd')
  check(investigation.status === 'evidence' && investigation.routes.status !== 'alternatives' &&
    investigation.coverage.every(c => c.layer === 'source'))
  const links = investigation.routes.paths[0]?.edge_ids.map(key =>
    investigation.edges.find(edge => edge.provider_id === key).evidence_ids) || []
  const allowed = new Set(links.length ? links.flat() : investigation.hits.map(c => c.evidence_id))
  check(request.investigation_id === investigation.operation_id && uuid(data.operation_id) &&
    data.operation_id === request.operation_id && data.parent_id === request.parent_id &&
    data.question === request.question && text(data.question) && optional(data.parent_id, uuid) &&
    text(data.answer) && unique(data.references) &&
    data.references.every(id => allowed.has(id)) && Object.values(data.cost).every(count) &&
    (!data.references.length || links.every(ids => ids.some(id => data.references.includes(id)))))
  return data
}
