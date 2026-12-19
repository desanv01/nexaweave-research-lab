// A local, read-only projection. Nothing in an imported file is a launch selector.
import { uniqueJson, WorkbenchError } from './workbench.js'
import { sha256 } from './sourceLibrary.js'

const profiles = { 2: ['twitter'], 4: ['reddit'], 5: ['twitter', 'reddit'] }
const counts = ['event_records', 'action_records', 'successful_action_records', 'failed_action_records']
const kinds = new Set([
  'simulation_start', 'simulation_end', 'round_start', 'round_end', 'propagation', 'propagation_feed',
  'SIGN_UP', 'CREATE_POST', 'CREATE_COMMENT', 'LIKE_POST', 'DISLIKE_POST', 'REPOST', 'QUOTE_POST',
  'LIKE_COMMENT', 'DISLIKE_COMMENT', 'FOLLOW', 'UNFOLLOW', 'MUTE', 'UNMUTE', 'SEARCH_POSTS',
  'SEARCH_USER', 'TREND', 'REFRESH', 'DO_NOTHING', 'other',
])
const transfers = ['queued', 'delivered', 'quota', 'horizon', 'hop_limit', 'echo', 'feed']
const omissions = ['unloaded_records', 'free_text', 'private_memory', 'model_inputs', 'live_graph_state']
const encoder = new TextEncoder()
export const CHECKPOINT_EVIDENCE_BYTES = 8 * 1024 * 1024
const maxRecords = profile => profile === 4 ? 10 : 10000
const pageSize = profile => profile === 4 ? 3 : 20
const digest = value => sha256(encoder.encode(canonical(value)))
function canonical(value) {
  return JSON.stringify(value, (_, item) => item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item)
}
function requireEvidence(ok) {
  if (!ok) throw new WorkbenchError('invalid_reply')
}
function exact(value, keys) {
  requireEvidence(value && Object.getPrototypeOf(value) === Object.prototype)
  const expected = keys.split(' ')
  requireEvidence(Object.keys(value).length === expected.length && expected.every(key => Object.hasOwn(value, key)))
}
function number(value, min, max) {
  requireEvidence(Number.isSafeInteger(value) && value >= min && value <= max)
}
function hash(value) {
  requireEvidence(typeof value === 'string' && /^[a-f0-9]{64}$/.test(value))
}
function uuid(value) {
  requireEvidence(typeof value === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(value))
}

function checkBoundary(report) {
  const { profile, planned_round: planned, completed_round: cut, max_rounds: rounds, actor_count: actors } = report
  requireEvidence([2, 4, 5].includes(profile))
  number(rounds, profile === 5 ? 2 : 1, profile === 5 ? 24 : 1)
  number(actors, 2, profile === 2 ? 2 : 8)
  if (profile === 4) requireEvidence(planned === null)
  else number(planned, 1, profile === 5 ? rounds - 1 : 1)
  if (cut !== null) number(cut, profile === 4 ? 0 : 1, planned ?? 0)
  requireEvidence(Array.isArray(report.lanes) && report.lanes.length === profiles[profile].length)
  report.lanes.forEach((lane, i) => {
    requireEvidence(lane.platform === profiles[profile][i])
    if (lane.prefix_records !== null) {
      number(lane.prefix_records, 1, maxRecords(profile))
      if (profile === 4) requireEvidence(lane.prefix_records === actors + 1)
    }
  })
}

export function checkpointReport({ launch, preparation, checkpoint_info: info = null }) {
  const { schema_version: profile, checkpoint, request, receipt } = launch
  if (profile === 1) {
    requireEvidence(info === null)
    return null
  }
  requireEvidence(checkpoint.mode === 'continue' && launch.state === 'completed' && receipt.outcome === 'completed')
  if (info) {
    exact(info, 'source_run_id checkpoint_sha256 completed_round prefix_records')
    requireEvidence(info.prefix_records && Object.getPrototypeOf(info.prefix_records) === Object.prototype)
    requireEvidence(info.source_run_id === checkpoint.source_run_id && info.checkpoint_sha256 === checkpoint.checkpoint_sha256)
    requireEvidence(Object.keys(info.prefix_records).every(key => request.platforms.includes(key)))
    if (info.completed_round !== null) number(info.completed_round, 0, 24)
    for (const size of Object.values(info.prefix_records)) number(size, 1, maxRecords(profile))
  }
  const report = {
    profile, source_run_id: checkpoint.source_run_id, checkpoint_sha256: checkpoint.checkpoint_sha256,
    run_id: request.run_id, launch_sha256: launch.launch_sha256, evidence_sha256: receipt.evidence_sha256,
    request_fingerprint: receipt.request_fingerprint, plan_sha256: preparation.plan_sha256,
    artifact_sha256: request.artifact_sha256, projection_sha256: preparation.projection_sha256,
    runtime_sha256: request.runtime_sha256, seed: request.seed, actor_count: preparation.actors.length,
    max_rounds: request.max_rounds, planned_round: profile === 4 ? null : preparation.options.paired_checkpoint_round ?? 1,
    completed_round: info?.completed_round ?? null, graph_boundary: 'frozen_preparation',
    exclusions: [...omissions], files: null, propagation: null,
    lanes: request.platforms.map(platform => ({ platform, prefix_records: info?.prefix_records[platform] ?? null,
      total_records: null, counts: null, windows: [], omitted: null })),
  }
  checkBoundary(report)
  return report
}

export function phaseOf(lane, index) {
  return lane.prefix_records === null ? 'unknown' : index < lane.prefix_records ? 'inherited' : 'resumed'
}

function propagationSummary(view) {
  if (!view) return null
  const summary = { enabled: view.dynamic_bridge.enabled, total: view.total, omitted: view.omitted,
    delivered: 0, queued: 0, quota: 0, horizon: 0, hop_limit: 0, echo: 0 }
  for (const record of view.records) summary[record.status]++
  return summary
}

function smallId(value, max = Number.MAX_SAFE_INTEGER) {
  return Number.isSafeInteger(value) && value >= 0 && value <= max ? value : null
}

// Keep only finite identifiers, whitelisted categories and record pins. Free-form
// content, responses, arguments, actor names and the original JSON stay on the live page.
function redact(record, report) {
  if (report.profile === 4) {
    return { index: record.index, kind: record.action.toUpperCase(), actor_id: record.actor_id,
      trace_id: record.trace_id, simulated_at: record.simulated_at,
      object_id: record.data.comment_id ?? record.data.post_id ?? null }
  }
  // Avoid citing an integer rounded from a fractional or exponent token.
  // The observation reader has already checked syntax, duplicates and raw hashes.
  const row = JSON.parse(record.raw_json, (_, value, context) =>
    typeof value === 'number' && context?.source !== String(value) ? null : value)
  const kind = row.action_type ?? row.event_type
  const args = row.action_args
  const transfer = row.event_type === 'propagation' ? row.transfer : args?.propagation
  const status = row.event_type === 'propagation_feed' ? 'feed' : transfer?.status
  return {
    index: record.index, record_sha256: record.record_sha256, kind: kinds.has(kind) ? kind : 'other',
    actor_id: smallId(row.agent_id ?? transfer?.actor_id, report.actor_count - 1),
    round: smallId(row.round, report.profile === 2 ? 2 : report.max_rounds), simulated_hour: smallId(row.simulated_hour, 168),
    success: typeof row.success === 'boolean' ? row.success : null,
    trace_id: smallId(row.trace_id ?? transfer?.trace_id ?? transfer?.source_trace_id),
    object_id: smallId(args?.comment_id ?? args?.post_id ?? args?.quoted_id ?? transfer?.post_id ?? transfer?.source_object_id),
    transfer: report.profile === 5 && transfers.includes(status) ? status : null,
  }
}

// Called only after the ordinary protected reader validated this exact page.
export function includeCheckpointPage(report, page) {
  const index = report.lanes.findIndex(lane => lane.platform === page.platform)
  const lane = report.lanes[index]
  requireEvidence(lane && page.schema_version === report.profile && page.launch.request.run_id === report.run_id &&
    page.launch.launch_sha256 === report.launch_sha256 && page.launch.receipt.evidence_sha256 === report.evidence_sha256)
  const files = report.profile === 4 ? [page.evidence.file] : page.manifest.files
  const propagation = propagationSummary(page.propagation)
  if (report.files) {
    requireEvidence(canonical(report.files) === canonical(files) && canonical(report.propagation) === canonical(propagation))
  }
  const next = { ...lane, total_records: page.total_records, counts: page.counts ?? null }
  if (lane.total_records !== null) {
    requireEvidence(lane.total_records === next.total_records && canonical(lane.counts) === canonical(next.counts))
  }
  if (lane.prefix_records !== null) requireEvidence(lane.prefix_records <= next.total_records)
  const size = pageSize(report.profile)
  requireEvidence(page.limit === size && page.offset % size === 0)
  const window = { offset: page.offset, records: page.records.map(record => redact(record, report)) }
  const old = lane.windows.find(w => w.offset === window.offset)
  if (old) {
    requireEvidence(canonical(old) === canonical(window))
    return report
  }
  next.windows = [...lane.windows, window].sort((a, b) => a.offset - b.offset)
  next.omitted = next.total_records - next.windows.reduce((sum, part) => sum + part.records.length, 0)
  const lanes = report.lanes.slice()
  lanes[index] = next
  return { ...report, files, lanes, propagation }
}

function checkRow(row, index, report) {
  requireEvidence(row.index === index)
  if (report.profile === 4) {
    exact(row, 'index kind actor_id trace_id simulated_at object_id')
    const actors = report.actor_count
    const action = index < actors ? 'SIGN_UP' : index === actors ? 'CREATE_POST' : 'CREATE_COMMENT'
    requireEvidence(row.kind === action && row.trace_id === index + 1 && row.object_id === (index < actors ? null : 1))
    number(row.actor_id, 0, actors - 1)
    if (index < actors) requireEvidence(row.actor_id === index)
    if (index > actors) requireEvidence(row.actor_id === report.seed % actors)
    requireEvidence(typeof row.simulated_at === 'string' && /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(row.simulated_at))
    const utc = row.simulated_at.replace(' ', 'T') + '.000Z'
    requireEvidence(new Date(utc).toISOString() === utc)
    return
  }
  exact(row, 'index record_sha256 kind actor_id round simulated_hour success trace_id object_id transfer')
  hash(row.record_sha256)
  requireEvidence(kinds.has(row.kind) && (row.success === null || typeof row.success === 'boolean'))
  requireEvidence(row.transfer === null || report.profile === 5 && transfers.includes(row.transfer))
  if (row.actor_id !== null) number(row.actor_id, 0, report.actor_count - 1)
  if (row.round !== null) number(row.round, 0, report.profile === 2 ? 2 : report.max_rounds)
  if (row.simulated_hour !== null) number(row.simulated_hour, 0, 168)
  for (const id of [row.trace_id, row.object_id]) if (id !== null) number(id, 0, Number.MAX_SAFE_INTEGER)
}

function checkLane(lane, report) {
  exact(lane, 'platform prefix_records total_records counts windows omitted')
  requireEvidence(Array.isArray(lane.windows))
  if (!lane.windows.length) {
    requireEvidence(lane.total_records === null && lane.counts === null && lane.omitted === null)
    return
  }
  const reddit = report.profile === 4, size = pageSize(report.profile)
  number(lane.total_records, 0, maxRecords(report.profile))
  if (lane.prefix_records !== null) requireEvidence(lane.prefix_records <= lane.total_records)
  if (reddit) requireEvidence(lane.total_records === report.actor_count + 2 && lane.counts === null)
  else {
    exact(lane.counts, counts.join(' '))
    for (const key of counts) number(lane.counts[key], 0, lane.total_records)
    requireEvidence(lane.counts.successful_action_records + lane.counts.failed_action_records <= lane.counts.action_records)
  }
  requireEvidence(lane.windows.length <= Math.max(1, Math.ceil(lane.total_records / size)))
  let previous = -1, loaded = 0
  for (const part of lane.windows) {
    exact(part, 'offset records')
    number(part.offset, 0, Math.max(0, lane.total_records - 1))
    requireEvidence(part.offset % size === 0 && part.offset > previous && Array.isArray(part.records) &&
      part.records.length === Math.min(size, lane.total_records - part.offset))
    part.records.forEach((row, i) => checkRow(row, part.offset + i, report))
    loaded += part.records.length
    previous = part.offset
  }
  requireEvidence(lane.omitted === lane.total_records - loaded)
}

async function checkReport(report) {
  exact(report, 'profile source_run_id checkpoint_sha256 run_id launch_sha256 evidence_sha256 request_fingerprint plan_sha256 artifact_sha256 projection_sha256 runtime_sha256 seed actor_count max_rounds planned_round completed_round graph_boundary exclusions files lanes propagation')
  requireEvidence(report.graph_boundary === 'frozen_preparation' && canonical(report.exclusions) === canonical(omissions))
  checkBoundary(report)
  uuid(report.source_run_id)
  uuid(report.run_id)
  requireEvidence(report.source_run_id !== report.run_id && report.checkpoint_sha256 !== report.evidence_sha256)
  number(report.seed, 0, 4294967295)
  for (const key of Object.keys(report)) {
    if (key.endsWith('_sha256') || key === 'request_fingerprint') hash(report[key])
  }
  requireEvidence(report.lanes.some(lane => lane.windows.length))
  for (const lane of report.lanes) checkLane(lane, report)
  if (report.propagation !== null) {
    const summary = report.propagation
    exact(summary, 'enabled total omitted delivered queued quota horizon hop_limit echo')
    requireEvidence(report.profile === 5 && typeof summary.enabled === 'boolean')
    number(summary.total, 0, summary.enabled ? 20000 : 0)
    const included = Math.min(16, summary.total)
    requireEvidence(summary.omitted === summary.total - included)
    let observed = 0
    for (const status of transfers) {
      if (status === 'feed') continue
      number(summary[status], 0, included)
      observed += summary[status]
    }
    requireEvidence(observed === included)
  }
  const names = report.profile === 4 ? ['native.sqlite3'] : report.profile === 2 ? ['native.sqlite3', 'actions.jsonl']
    : ['twitter_simulation.db', 'twitter/actions.jsonl', 'reddit_simulation.db', 'reddit/actions.jsonl']
  requireEvidence(Array.isArray(report.files) && report.files.length === names.length)
  report.files.forEach((file, index) => {
    exact(file, 'name size sha256')
    requireEvidence(file.name === names[index])
    hash(file.sha256)
    if (report.profile === 4) number(file.size, 512, 4 * 1024 * 1024)
    else number(file.size, 0, file.name.endsWith('.jsonl') ? 8388608 : 67108864)
  })
  const evidence = report.profile === 4 ? report.files[0].sha256 : await digest({ schema_version: 1, files: report.files })
  requireEvidence(evidence === report.evidence_sha256)
}

export async function exportCheckpointEvidence(report) {
  const snapshot = JSON.parse(JSON.stringify(report))
  await checkReport(snapshot)
  const body = { schema_version: 1, kind: 'checkpoint_evidence', report: snapshot }
  const raw = canonical({ ...body, sha256: await digest(body) })
  requireEvidence(encoder.encode(raw).length <= CHECKPOINT_EVIDENCE_BYTES)
  return raw
}

export async function openCheckpointEvidence(raw) {
  requireEvidence(typeof raw === 'string' && encoder.encode(raw).length <= CHECKPOINT_EVIDENCE_BYTES)
  const data = uniqueJson(raw)
  exact(data, 'schema_version kind report sha256')
  requireEvidence(data.schema_version === 1 && data.kind === 'checkpoint_evidence')
  hash(data.sha256)
  // Only the canonical file produced by this exporter is admitted, including integer spellings.
  requireEvidence(raw === canonical(data))
  await checkReport(data.report)
  const { sha256: pin, ...body } = data
  requireEvidence(pin === await digest(body))
  return data.report
}
