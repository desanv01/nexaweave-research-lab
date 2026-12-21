// Session recovery never derives execution authority from imported evidence.
import { WorkbenchError } from './workbench.js'
import { nativeReadyPreparation, nativeLaunchIdentity, validateNativeLaunchResult, completedCapture } from './nativeLaunch.js'

export const checkpointRoutes = Object.freeze({
  nativeLaunchHistory: 'history', nativeLaunchReopen: 'reopen',
  nativeLaunchCut: 'request-cut', nativeLaunchProfile: 'checkpoint-profile'
})
const ensure = (ok, code = 'invalid_reply') => { if (!ok) throw new WorkbenchError(code) }
const keys = (v, fields) => v && typeof v === 'object' && !Array.isArray(v) &&
  Object.keys(v).sort().join(' ') === fields.split(' ').sort().join(' ')
const id = x => typeof x === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(x)
const hex = x => typeof x === 'string' && /^[0-9a-f]{64}$/.test(x)
const count = (x, min, max) => Number.isSafeInteger(x) && x >= min && x <= max
const ref = v => v && [2, 4, 5].includes(v.schema_version) && id(v.launch_id) && hex(v.launch_sha256)
const matches = (value, query) => Object.entries(query).every(([k, v]) => value[k] === v)

export function checkpointRequest(route, v) {
  const valid = route === 'history' ? keys(v, 'schema_version offset') && v.schema_version === 1 && count(v.offset, 0, 1000000)
    : route === 'checkpoint-profile' ? keys(v, 'schema_version operation_id plan_sha256') && v.schema_version === 1 && id(v.operation_id) && hex(v.plan_sha256)
      : keys(v, 'schema_version launch_id launch_sha256') && ref(v) && (route !== 'request-cut' || v.schema_version === 5)
  ensure(valid, 'invalid_request')
  return JSON.stringify(v)
}

export function validateBoundary(info, source, digest, platforms, version, horizon) {
  ensure(keys(info, 'completed_round prefix_records source_run_id checkpoint_sha256') &&
    info.source_run_id === source && info.checkpoint_sha256 === digest &&
    (version === 5 ? count(info.completed_round, 1, horizon - 1) : info.completed_round === (version === 4 ? 0 : 1)) &&
    keys(info.prefix_records, platforms.join(' ')) &&
    platforms.every(p => count(info.prefix_records[p], 1, 8 * 1024 * 1024)))
  return info
}

export async function validateCheckpointReply(route, value, query, graph, known) {
  const data = JSON.parse(JSON.stringify(value))
  if (route === 'history') {
    ensure(keys(data, 'schema_version offset next_offset items') && matches(data, query) &&
      (data.next_offset === null || data.next_offset === query.offset + 10) &&
      Array.isArray(data.items) && data.items.length <= 10)
    const seen = new Set()
    for (const item of data.items) {
      ensure(keys(item, 'schema_version launch_id launch_sha256 state updated_at actors rounds project_revision compatible') &&
        typeof item.compatible === 'boolean' &&
        ref(item) && !seen.has(item.launch_id) && count(item.actors, 2, 8) &&
        (item.schema_version === 5 ? count(item.rounds, 2, 24) : item.rounds === 1) &&
        count(item.project_revision, 1, Number.MAX_SAFE_INTEGER) &&
        typeof item.updated_at === 'string' && item.updated_at.length <= 40 && Number.isFinite(Date.parse(item.updated_at)) &&
        ['planned', 'queued', 'starting', 'running', 'completed', 'failed', 'cancelled', 'uncertain'].includes(item.state))
      seen.add(item.launch_id)
    }
    return data
  }
  if (route === 'request-cut') {
    ensure(keys(data, 'schema_version launch_id launch_sha256 requested') && matches(data, query) && data.requested === true)
    return data
  }
  if (route === 'checkpoint-profile') {
    ensure(keys(data, 'schema_version operation_id plan_sha256 version eligible reason completed_round horizon') &&
      matches(data, query) && [2, 4, 5].includes(data.version) && data.eligible === (data.reason === null) &&
      [null, 'preparation', 'actors', 'model', 'clock', 'configuration', 'seed'].includes(data.reason) &&
      count(data.horizon, 1, 24) && count(data.completed_round, 0, 23))
    return data
  }
  ensure(keys(data, 'schema_version preparation capture continuation checkpoint_info' +
    (Object.hasOwn(data, 'fork') ? ' fork' : '')) && data.schema_version === 1)
  const preparation = await nativeReadyPreparation(data.preparation, graph)
  const admit = async launch => {
    ensure(launch?.request && (ref(nativeLaunchIdentity(launch)) || launch.schema_version === 3))
    const prior = known.get(launch.request.run_id)?.plan
    return await validateNativeLaunchResult(launch, {
      graph, payload: nativeLaunchIdentity(launch), known: prior || launch, preparation
    })
  }
  const capture = await admit(data.capture)
  ensure(matches(nativeLaunchIdentity(capture), query) && capture.checkpoint.mode === 'capture')
  if (!completedCapture(capture, query.schema_version)) {
    ensure(data.continuation === null && data.checkpoint_info === null && data.fork == null)
    return data
  }
  const r = capture.request
  validateBoundary(data.checkpoint_info, r.run_id, capture.receipt.evidence_sha256, r.platforms, query.schema_version, r.max_rounds)
  if (query.schema_version === 5) ensure(data.checkpoint_info.completed_round <= (preparation.options.paired_checkpoint_round ?? 1))
  for (const [mode, row] of [['continue', data.continuation], ['fork', data.fork ?? null]]) {
    if (row === null) continue
    const child = await admit(row)
    const version = mode === 'fork' && capture.schema_version === 2 ? 3 : capture.schema_version
    ensure(child.schema_version === version && child.checkpoint.mode === mode &&
      child.request.source_run_id === r.run_id && child.request.run_id !== r.run_id &&
      child.request.checkpoint_sha256 === capture.receipt.evidence_sha256 &&
      child.request.principal === r.principal && child.request.runtime_sha256 === r.runtime_sha256)
    if (mode === 'fork') {
      ensure(child.request.run_id !== data.continuation?.request.run_id)
      if (version === 5) ensure(child.request.intervention.round === data.checkpoint_info.completed_round + 1)
    }
  }
  return data
}
