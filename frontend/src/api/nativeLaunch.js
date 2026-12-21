// Identifier-only native launch contract. No model, provider or storage access.
import { WorkbenchError } from './workbench.js'
import { sha256 } from './sourceLibrary.js'
import { pairedCheckpointRound, preparationIdentity, validateDynamicBridge, validatePreparationResult } from './simulationPreparation.js'
import { verifiedEnsemblePreparation } from './nativeEnsemble.js'
const enc = new TextEncoder()
const bad = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const fields = (v, keys) => { if (!v || typeof v !== 'object' || Array.isArray(v) || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).sort().join('|') !== keys.split(' ').sort().join('|')) bad() }
const uuid = v => { if (typeof v !== 'string' || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(v)) bad() }
const hash = v => { if (typeof v !== 'string' || !/^[0-9a-f]{64}$/.test(v)) bad() }
const int = (v, max, min = 1) => { if (!Number.isSafeInteger(v) || v < min || v > max) bad() }
const text = (v, cap) => { if (typeof v !== 'string' || [...v].length > cap || v.includes('\0') || /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(v)) bad() }
const ordered = v => Array.isArray(v) ? v.map(ordered) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map(k => [k, ordered(v[k])])) : v
const ascii = v => JSON.stringify(ordered(v)).replace(/[\u007f-\uffff]/g, unit => '\\u' + unit.charCodeAt(0).toString(16).padStart(4, '0'))
const same = (a, b) => ascii(a) === ascii(b)
function detached(v, depth = 0) {
  if (depth > 16) bad()
  if (v === null || typeof v === 'boolean') return v
  if (typeof v === 'number') { if (!Number.isFinite(v)) bad(); return v }
  if (typeof v === 'string') { text(v, 262144); return v }
  if (Array.isArray(v)) { if (v.length > 10000) bad(); return Array.from(v, item => detached(item, depth + 1)) }
  if (!v || typeof v !== 'object' || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).length > 1000) bad()
  return Object.fromEntries(Object.entries(v).map(([k, item]) => { text(k, 256); return [k, detached(item, depth + 1)] }))
}
export const NATIVE_LAUNCH_CODES = new Set('invalid_request not_found unauthorized origin_denied conflict busy tombstoned result_too_large model_calls_disabled budget_denied native_launch_unavailable native_launch_uncertain native_launch_failed invalid_reply internal_error'.split(' '))
export const NATIVE_ERROR_STATUS = Object.freeze({ invalid_request: 400, not_found: 404, unauthorized: 401, origin_denied: 403, conflict: 409, busy: 503, tombstoned: 410, result_too_large: 413, model_calls_disabled: 409, budget_denied: 409, native_launch_unavailable: 503, native_launch_uncertain: 503, native_launch_failed: 503, invalid_reply: 502, internal_error: 500 })
const identityKeys = 'schema_version display_graph_id scope preparation request limits ceiling_microusd model_label'.split(' ')
export const nativeLaunchIdentity = plan => ({ schema_version: plan.schema_version, launch_id: plan.request.run_id, launch_sha256: plan.launch_sha256 })
const completed = launch => launch.state === 'completed' && launch.receipt?.outcome === 'completed'
const hasSeedBridge = options => Object.hasOwn(options, 'twitter_to_reddit_seed_index') ||
  Object.hasOwn(options, 'twitter_to_reddit_seed_delay_rounds') || Object.hasOwn(options, 'information_bridge')
function supportsLiveLaunch(ready, version) {
  if (!Object.hasOwn(ready.options, 'dynamic_bridge')) return true
  if (![1, 5].includes(version) || !Array.isArray(ready.actors)) return false
  try { validateDynamicBridge(ready.options, ready.actors.length); return true } catch { return false }
}
export function checkpointVersion(ready) {
  if (ready?.state !== 'ready' || !Array.isArray(ready.options?.platforms) ||
      hasSeedBridge(ready.options) || !supportsLiveLaunch(ready, 5)) return null
  const { platforms, max_rounds: rounds, reddit_checkpoint: redditCheckpoint } = ready.options
  if (!Array.isArray(ready.actors) || Object.hasOwn(ready.options, 'execution_controls')) return null
  const count = ready.actors.length
  if (count < 2 || count > 8 || !Array.from(ready.actors).every(actor => actor && typeof actor === 'object')) return null
  if (pairedCheckpointRound(ready.options, count) !== null) return 5
  if (rounds !== 1 || Object.hasOwn(ready.options, 'paired_checkpoint_round')) return null
  if (redditCheckpoint) return ready.schema_version === 2 && same(platforms, ['reddit']) ? 4 : null
  return count === 2 && same(platforms, ['twitter']) ? 2 : null
}
export const checkpointReady = ready => checkpointVersion(ready) === 2
export const completedCapture = (launch, version = 2) => (version === 2 || version === 4 || version === 5) &&
  launch?.schema_version === version && launch.checkpoint?.mode === 'capture' && completed(launch) &&
  !launch.cancel_requested && (version !== 5 || !!launch.workflow)
const readyBinding = ready => ({ operation_id: ready.operation_id, plan_sha256: ready.plan_sha256,
  simulation_id: ready.receipt.simulation_id, artifact_sha256: ready.receipt.artifact_sha256 })

export function validateCheckpointLaunchPlan(payload, ready, capture) {
  const version = payload.schema_version
  const reddit = version === 4
  if (!supportsLiveLaunch(ready, version) || reddit !== !!ready.options.reddit_checkpoint ||
      version !== 1 && hasSeedBridge(ready.options)) bad('invalid_request')
  if (version === 1) {
    if (Object.hasOwn(ready.options, 'paired_checkpoint_round') && checkpointVersion(ready) !== 5) bad('invalid_request')
    return
  }
  if (checkpointVersion(ready) !== (version === 3 ? 2 : version)) bad('invalid_request')
  if (!reddit && version !== 5) return
  if (payload.checkpoint.mode === 'capture') return
  if (!completedCapture(capture, version) || capture.display_graph_id !== ready.display_graph_id ||
      !same(capture.scope, ready.scope) || !same(capture.preparation, readyBinding(ready)) ||
      capture.request.project_revision !== ready.project_revision ||
      capture.request.run_id !== payload.checkpoint.source_run_id ||
      capture.receipt.evidence_sha256 !== payload.checkpoint.checkpoint_sha256) bad('invalid_request')
}
export const observableNativeLaunch = launch => completed(launch) &&
  (launch.schema_version === 1 || (launch.schema_version === 2 || launch.schema_version === 3 ||
    launch.schema_version === 4 && !!launch.workflow && same(launch.request.platforms, ['reddit']) ||
    launch.schema_version === 5 && !!launch.workflow && same(launch.request.platforms, ['twitter', 'reddit']))
    && ['continue', 'fork'].includes(launch.checkpoint?.mode) && !launch.cancel_requested
    && launch.receipt.evidence_sha256 !== launch.checkpoint.checkpoint_sha256)
function forkChange(change, version) {
  const selected = Object.hasOwn(change, 'selected_event')
  fields(change, 'kind actor_id' + (version === 5 ? ' platform round' : '') + (selected ? ' selected_event' : ''))
  int(change.actor_id, 7, 0)
  if (version === 4) {
    if (change.kind !== 'replace_commenter_v1') bad()
  } else {
    if (change.kind !== 'withhold_turn_v1' || !['twitter', 'reddit'].includes(change.platform)) bad()
    int(change.round, 24, 2)
  }
  if (selected) {
    const event = change.selected_event
    fields(event, 'platform index sha256')
    if (event.platform !== 'reddit' && !(version === 5 && event.platform === 'twitter')) bad()
    int(event.index, 9999, 0); hash(event.sha256)
  }
}
function checkpoint(value, launchId, version) {
  if (version === 3) {
    fields(value, 'mode source_run_id checkpoint_sha256 intervention')
    if (value.mode !== 'fork' || value.source_run_id === launchId) bad()
    uuid(value.source_run_id); hash(value.checkpoint_sha256)
    fields(value.intervention, 'kind manifest_sha256 runner_state_sha256')
    if (value.intervention.kind !== 'swap_active_actor_v1') bad()
    hash(value.intervention.manifest_sha256); hash(value.intervention.runner_state_sha256)
  } else if (value?.mode === 'fork' && [4, 5].includes(version)) {
    fields(value, 'mode source_run_id checkpoint_sha256 intervention')
    if (value.source_run_id === launchId) bad()
    uuid(value.source_run_id); hash(value.checkpoint_sha256)
    forkChange(value.intervention, version)
  } else if (value?.mode === 'capture') {
    fields(value, 'mode')
  } else {
    fields(value, 'mode source_run_id checkpoint_sha256')
    if (value.mode !== 'continue' || value.source_run_id === launchId) bad()
    uuid(value.source_run_id); hash(value.checkpoint_sha256)
  }
}
export function newNativeLaunchId() { if (!globalThis.crypto?.randomUUID) bad('invalid_request'); return globalThis.crypto.randomUUID() }
export function nativeLaunchPayload(v, planning = false) {
  try {
    if (![1, 2, 3, 4, 5].includes(v?.schema_version)) bad()
    fields(v, planning ? 'schema_version launch_id preparation' + (v.schema_version >= 2 ? ' checkpoint' : v.retain_actors === true ? ' retain_actors' : '') : 'schema_version launch_id launch_sha256')
    uuid(v.launch_id)
    if (planning) {
      fields(v.preparation, 'operation_id plan_sha256'); uuid(v.preparation.operation_id); hash(v.preparation.plan_sha256)
      if (v.schema_version >= 2) checkpoint(v.checkpoint, v.launch_id, v.schema_version)
    } else hash(v.launch_sha256)
    const raw = JSON.stringify(v)
    if (enc.encode(raw).length > 4096) bad()
    return raw
  } catch { bad('invalid_request') }
}
export function nativeForkPreviewPayload(value) {
  try {
    fields(value, 'schema_version launch_id launch_sha256 fork_launch_id' + (value.schema_version === 2 ? '' : ' intervention'))
    if (![2, 4, 5].includes(value.schema_version) || value.launch_id === value.fork_launch_id) bad()
    if (value.schema_version !== 2) forkChange(value.intervention, value.schema_version)
    uuid(value.launch_id); hash(value.launch_sha256); uuid(value.fork_launch_id)
    return JSON.stringify(value)
  } catch { bad('invalid_request') }
}
export function validateNativeForkPreviewResult(value, payload, capture) {
  try {
    value = detached(value)
    nativeForkPreviewPayload(payload)
    nativeLaunchPayload(value, true)
    if (value.schema_version !== (payload.schema_version === 2 ? 3 : payload.schema_version) ||
        !completedCapture(capture, payload.schema_version) || value.checkpoint.mode !== 'fork' ||
        payload.schema_version !== 2 && !same(value.checkpoint.intervention, payload.intervention) ||
        !same(nativeLaunchIdentity(capture), {
          schema_version: payload.schema_version, launch_id: payload.launch_id, launch_sha256: payload.launch_sha256,
        }) || value.launch_id !== payload.fork_launch_id ||
        value.preparation.operation_id !== capture.preparation.operation_id ||
        value.preparation.plan_sha256 !== capture.preparation.plan_sha256 ||
        value.checkpoint.source_run_id !== capture.request.run_id ||
        value.checkpoint.checkpoint_sha256 !== capture.receipt.evidence_sha256) bad()
    return value
  } catch { bad('invalid_reply') }
}
export async function nativeReadyPreparation(value, graph) {
  try {
    value = detached(value)
    if (value.state !== 'ready') bad()
    return await validatePreparationResult(value, { graph, payload: preparationIdentity(value), known: value })
  } catch { bad('invalid_reply') }
}
export async function validateNativeLaunchResult(value, { graph, payload, preparation, known, capture, planning = false } = {}) {
  try {
    const derived = verifiedEnsemblePreparation(preparation, graph)
    value = detached(value); payload = detached(payload); if (known) known = detached(known); if (capture) capture = detached(capture)
    const ready = derived ?? await nativeReadyPreparation(preparation, graph)
    if (derived && (payload.schema_version !== 1 || Object.hasOwn(ready.options, 'dynamic_bridge'))) bad()
    if (enc.encode(JSON.stringify(value)).length > 65536) bad()
    nativeLaunchPayload(payload, planning)
    const checkpointed = payload.schema_version >= 2
    const fork = checkpointed && value.checkpoint?.mode === 'fork'
    const reddit = payload.schema_version === 4
    const paired = payload.schema_version === 5
    if (reddit !== !!ready.options.reddit_checkpoint) bad()
    if (planning && (reddit || paired)) {
      validateCheckpointLaunchPlan(payload, ready, capture)
      if (paired && payload.checkpoint.mode !== 'capture') {
        capture = await validateNativeLaunchResult(capture, {
          graph, payload: nativeLaunchIdentity(capture), preparation: ready, known: capture,
        })
      }
    }
    if (planning && payload.retain_actors !== value.retain_actors) bad()
    const identity = checkpointed ? [...identityKeys, 'checkpoint'] :
      value.retain_actors === true ? [...identityKeys, 'retain_actors'] : identityKeys
    fields(value, [...identity, 'launch_sha256', 'state', 'error_code', 'authorization', 'workflow', 'receipt', 'cancel_requested', 'cleanup'].join(' '))
    if (typeof graph !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(graph) || value.schema_version !== payload.schema_version || value.display_graph_id !== graph || !same(value.scope, ready.scope)) bad()
    if (checkpointed) {
      checkpoint(value.checkpoint, payload.launch_id, payload.schema_version)
      if (checkpointVersion(ready) !== (reddit || paired ? payload.schema_version : 2) ||
          planning && !same(value.checkpoint, payload.checkpoint)) bad()
    }
    fields(value.preparation, 'operation_id plan_sha256 simulation_id artifact_sha256')
    const binding = readyBinding(ready)
    if (!same(value.preparation, binding)) bad()
    const r = value.request
    const continuing = checkpointed && value.checkpoint.mode !== 'capture'
    fields(r, 'schema_version principal project_id project_revision simulation_id run_id artifact_sha256 runtime_sha256 platforms seed max_rounds' +
      (continuing ? ' source_run_id checkpoint_sha256' : '') + (fork ? ' intervention' : ''))
    if (r.schema_version !== (continuing ? payload.schema_version : 1) || typeof r.principal !== 'string' || !/^[\x20-\x7e]{1,128}$/.test(r.principal) || !r.principal.trim()) bad()
    if (continuing && (r.source_run_id !== value.checkpoint.source_run_id || r.checkpoint_sha256 !== value.checkpoint.checkpoint_sha256)) bad()
    if (fork && (!same(r.intervention, value.checkpoint.intervention) || planning &&
        (!capture || !completedCapture(capture, checkpointVersion(ready)) || capture.display_graph_id !== graph ||
          !same(capture.scope, value.scope) || !same(capture.preparation, binding) ||
          capture.request.run_id !== r.source_run_id || capture.receipt.evidence_sha256 !== r.checkpoint_sha256 ||
          capture.request.principal !== r.principal || capture.request.runtime_sha256 !== r.runtime_sha256))) bad()
    if (fork && (reddit || paired) && (r.intervention.actor_id >= ready.actors.length ||
        (reddit ? r.intervention.actor_id === ready.options.seed % ready.actors.length :
          r.intervention.round > r.max_rounds))) bad()
    if ((reddit || paired) && planning && continuing && (
        capture.request.principal !== r.principal || capture.request.runtime_sha256 !== r.runtime_sha256 ||
        !same(capture.limits, value.limits) || capture.model_label !== value.model_label ||
        capture.ceiling_microusd !== value.ceiling_microusd)) bad()
    uuid(r.project_id); uuid(r.run_id); int(r.project_revision, 2147483647); hash(r.artifact_sha256); hash(r.runtime_sha256)
    int(r.seed, 4294967295, 0); int(r.max_rounds, 24)
    if (r.project_id !== ready.scope.project_id || r.project_revision !== ready.project_revision || r.simulation_id !== binding.simulation_id || r.artifact_sha256 !== binding.artifact_sha256 || !same(r.platforms, ready.options.platforms) || r.seed !== ready.options.seed || r.max_rounds !== ready.options.max_rounds) bad()
    fields(value.limits, 'max_calls max_input_bytes max_output_tokens max_run_seconds')
    for (const [k, max] of Object.entries({ max_calls: 10000, max_input_bytes: 2097152, max_output_tokens: 4096, max_run_seconds: 600 })) int(value.limits[k], max)
    const ceiling = value.ceiling_microusd
    if (ceiling !== null && (typeof ceiling !== 'string' || !/^[1-9][0-9]{0,18}$/.test(ceiling) || ceiling.length === 19 && ceiling > '9223372036854775807')) bad()
    text(value.model_label, 128)
    if (/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$/u.test(value.model_label)) bad()
    fields(value.authorization, 'model_calls_enabled')
    if (typeof value.authorization.model_calls_enabled !== 'boolean' || value.authorization.model_calls_enabled && ceiling === null || typeof value.cancel_requested !== 'boolean') bad()
    if (!['planned', 'queued', 'starting', 'running', 'completed', 'failed', 'cancelled', 'uncertain'].includes(value.state) || value.error_code !== null && !NATIVE_LAUNCH_CODES.has(value.error_code)) bad()
    fields(value.cleanup, 'known pending owner_thread_alive')
    if (typeof value.cleanup.known !== 'boolean' || (value.cleanup.known ? typeof value.cleanup.pending !== 'boolean' || typeof value.cleanup.owner_thread_alive !== 'boolean' : value.cleanup.pending !== null || value.cleanup.owner_thread_alive !== null)) bad()
    const requestFingerprint = await sha256(enc.encode(ascii(r)))
    if (value.workflow !== null) {
      fields(value.workflow, 'workflow_id temporal_run_id native_run_id'); uuid(value.workflow.temporal_run_id)
      if (value.workflow.native_run_id !== r.run_id || value.workflow.workflow_id !== 'mf-native-v1-' + r.run_id.replaceAll('-', '') + '-' + requestFingerprint) bad()
    }
    if (value.receipt !== null) {
      fields(value.receipt, 'run_id attempt_id instance_id request_fingerprint outcome evidence_sha256')
      uuid(value.receipt.attempt_id); uuid(value.receipt.instance_id); hash(value.receipt.evidence_sha256)
      if (!['completed', 'failed', 'cancelled'].includes(value.state) || value.receipt.outcome !== value.state || value.receipt.run_id !== r.run_id || value.receipt.request_fingerprint !== requestFingerprint) bad()
    }
    if (value.state === 'completed' && (value.receipt === null || paired && !value.workflow ||
        (fork || (reddit || paired) && continuing) && value.receipt.evidence_sha256 === r.checkpoint_sha256)) bad()
    hash(value.launch_sha256)
    if (value.launch_sha256 !== await sha256(enc.encode(ascii(Object.fromEntries(identity.map(k => [k, value[k]])))))) bad()
    if (r.run_id !== payload.launch_id) bad()
    if (planning) { if (payload.preparation.operation_id !== binding.operation_id || payload.preparation.plan_sha256 !== binding.plan_sha256 || !known && value.state !== 'planned') bad() }
    else if (!known || value.launch_sha256 !== payload.launch_sha256) bad()
    if (known && (identity.some(k => !same(value[k], known[k])) || value.launch_sha256 !== known.launch_sha256 || known.cancel_requested && !value.cancel_requested || known.workflow && !same(value.workflow, known.workflow) || known.receipt && (!same(value.receipt, known.receipt) || value.state !== known.state))) bad()
    return value
  } catch { bad('invalid_reply') }
}
