// Receipt-bound reads only. This channel never starts an engine or a model.
import { WorkbenchError, uniqueJson } from './workbench.js'
import { nativeLaunchIdentity, observableNativeLaunch, validateNativeLaunchResult } from './nativeLaunch.js'
import { sha256 } from './sourceLibrary.js'
import { redditCheckpointText } from './simulationPreparation.js'
import { labRequest, validateLabReply, verifyLabWire } from './experimentLab.js'
const encoder = new TextEncoder()
const fail = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const fields = (v, keys) => { if (!v || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).sort().join('|') !== keys.split(' ').sort().join('|')) fail() }
const integer = (v, max, min = 0) => { if (!Number.isSafeInteger(v) || v < min || v > max) fail() }
const hash = v => { if (typeof v !== 'string' || !/^[0-9a-f]{64}$/.test(v)) fail() }
const validText = v => { if (typeof v !== 'string' || /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(v)) fail() }
const ordered = v => Array.isArray(v) ? v.map(ordered) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map(k => [k, ordered(v[k])])) : v
const ascii = v => JSON.stringify(ordered(v)).replace(/[\u007f-\uffff]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'))
// Detach before the first digest await. Do not normalize raw record evidence.
function detach(v, depth = 0) {
  if (depth > 20) fail()
  if (v === null || typeof v === 'boolean') return v
  if (typeof v === 'number') { if (!Number.isFinite(v)) fail(); return v }
  if (typeof v === 'string') { validText(v); if (encoder.encode(v).length > 262144) fail(); return v }
  if (Array.isArray(v)) { if (v.length > 10000) fail(); return Array.from(v, x => detach(x, depth + 1)) }
  if (!v || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).length > 1000) fail()
  return Object.fromEntries(Object.entries(v).map(([k, x]) => { validText(k); return [k, detach(x, depth + 1)] }))
}
export const OBSERVATION_ERROR_STATUS = Object.freeze({ invalid_request: 400, not_found: 404, unauthorized: 401, origin_denied: 403, conflict: 409, tombstoned: 410, busy: 503, result_too_large: 413, observations_unavailable: 503, evidence_invalid: 502, invalid_reply: 502, internal_error: 500 })
const REDDIT_VERSION = 4
const PAIRED_VERSION = 5
const REDDIT_TRACE_RECORDS = 10
const REDDIT_TRACE_BYTES = 4 * 1024 * 1024
export function nativeObservationsPayload(value) {
  try {
    fields(value, 'schema_version launch_id launch_sha256 platform offset limit')
    const reddit = value.schema_version === REDDIT_VERSION
    const platforms = reddit ? ['reddit'] : [2, 3].includes(value.schema_version) ? ['twitter'] : ['twitter', 'reddit']
    if (![1, 2, 3, REDDIT_VERSION, PAIRED_VERSION].includes(value.schema_version) || !canonicalUuid(value.launch_id) || !platforms.includes(value.platform)) fail()
    hash(value.launch_sha256); integer(value.offset, reddit ? REDDIT_TRACE_RECORDS : 10000); integer(value.limit, 20, 1)
    const raw = JSON.stringify(value); if (encoder.encode(raw).length > 4096) fail()
    return raw
  } catch { fail('invalid_request') }
}
import { validateBoundary } from './checkpointHistory.js'

export async function nativeObservationSelection(value, graph) {
  try {
    value = detach(value); fields(value, Object.hasOwn(value, 'checkpoint_info') ? 'launch preparation checkpoint_info' : 'launch preparation')
    const launch = await validateNativeLaunchResult(value.launch, { graph, payload: nativeLaunchIdentity(value.launch), preparation: value.preparation, known: value.launch })
    if (!observableNativeLaunch(launch)) fail()
    if (Object.hasOwn(value, 'checkpoint_info')) {
      if (!['continue', 'fork'].includes(launch.checkpoint?.mode)) fail()
      const r = launch.request
      validateBoundary(value.checkpoint_info, r.source_run_id, r.checkpoint_sha256, r.platforms, launch.schema_version, r.max_rounds)
      return { launch, preparation: value.preparation, checkpoint_info: value.checkpoint_info }
    }
    return { launch, preparation: value.preparation }
  } catch { fail() }
}
// Scan original JSON number tokens outside strings after syntax admission.
function checkNumberTokens(raw, accepts) {
  const number = /-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/y
  for (let i = 0; i < raw.length; i++) {
    if (raw[i] === '"') {
      for (i++; i < raw.length; i++) {
        if (raw[i] === '\\') i++
        else if (raw[i] === '"') break
      }
    } else if (raw[i] === '-' || /[0-9]/.test(raw[i])) {
      number.lastIndex = i
      const token = number.exec(raw)?.[0]
      if (!token || !accepts(token)) fail()
      i = number.lastIndex - 1
    }
  }
}
// JSON syntax/duplicate admission is independent from the byte digest. Large
// finite numeric lexemes remain literal evidence; convenience labels use strings.
export function parseObservationRecord(raw) {
  validText(raw)
  if (encoder.encode(raw).length > 8192 || /[\r\n]/.test(raw)) fail()
  let value
  try { value = uniqueJson(raw) } catch { fail() }
  if (!value || Object.getPrototypeOf(value) !== Object.prototype) fail()
  checkNumberTokens(raw, token => Number.isFinite(Number(token)))
  function inspect(v, depth) {
    if (v && typeof v === 'object') {
      if (depth > 8) fail()
      for (const [k, x] of Object.entries(v)) { validText(k); if (typeof x === 'number' && !Number.isSafeInteger(x)) v[k] = null; else inspect(x, depth + 1) }
    } else if (typeof v === 'string') validText(v)
  }
  inspect(value, 1)
  return value
}
function validateRedditRecord(record, index, actorCount, preparation, commenter) {
  fields(record, 'index trace_id actor_id action simulated_at data')
  integer(record.index, index, index)
  integer(record.trace_id, index + 1, index + 1)
  integer(record.actor_id, actorCount - 1)
  const at = record.simulated_at
  if (typeof at !== 'string' || !/^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$/.test(at)
      || at.length !== 19 || at.startsWith('0000')) fail()
  // Check the calendar exactly and retain the original simulated wall time.
  const iso = at.replace(' ', 'T') + '.000Z'
  const time = new Date(iso)
  if (!Number.isFinite(time.getTime()) || time.toISOString() !== iso) fail()
  const action = index < actorCount ? 'sign_up' : index === actorCount ? 'create_post' : 'create_comment'
  if (record.action !== action) fail()
  if (action === 'sign_up') {
    if (record.actor_id !== index || !record.data || Object.getPrototypeOf(record.data) !== Object.prototype
        || Object.keys(record.data).length !== 0) fail()
    return
  }
  const { seed, reddit_checkpoint: checkpoint } = preparation.options
  const post = action === 'create_post'
  const id = post ? 'post_id' : 'comment_id'
  fields(record.data, id + ' content')
  integer(record.data[id], 1, 1)
  redditCheckpointText(record.data.content)
  if (record.actor_id !== (post ? checkpoint.seed_post.poster_agent_id : commenter ?? seed % actorCount)
      || record.data.content !== (post ? checkpoint.seed_post.content : checkpoint.comment)) fail()
}

function validateRedditPage(value, launch, preparation, knownPage) {
  fields(value.evidence, 'kind file')
  const { kind, file } = value.evidence
  fields(file, 'name sha256 size')
  if (kind !== 'reddit_sqlite_trace_v1' || file.name !== 'native.sqlite3'
      || file.sha256 !== launch.receipt.evidence_sha256) fail()
  hash(file.sha256); integer(file.size, REDDIT_TRACE_BYTES, 512)
  const total = value.total_records
  integer(total, REDDIT_TRACE_RECORDS, 4)
  const actorCount = total - 2
  if (actorCount !== preparation.actors.length) fail()
  const end = Math.min(total, value.offset + value.limit)
  if (value.offset > total || !Array.isArray(value.records) || value.records.length !== end - value.offset
      || value.next_offset !== (end < total ? end : null)) fail()
  for (const [i, record] of value.records.entries()) validateRedditRecord(record, value.offset + i, actorCount, preparation, launch.request.intervention?.actor_id)
  if (!knownPage) return
  if (knownPage.schema_version !== REDDIT_VERSION || knownPage.platform !== value.platform
      || knownPage.total_records !== total || ascii(knownPage.evidence) !== ascii(value.evidence)
      || !knownPage.launch || ascii(nativeLaunchIdentity(knownPage.launch)) !== ascii(nativeLaunchIdentity(launch))
      || ascii(knownPage.launch.receipt) !== ascii(launch.receipt) || !Array.isArray(knownPage.records)) fail()
  for (const record of value.records) {
    const previous = knownPage.records.find(item => item?.index === record.index)
    if (previous && ascii(record) !== ascii(previous)) fail()
  }
}

export function bridgeReport(selection, page) {
  const { launch, preparation } = selection, run = launch.request
  const { information_bridge: policy, ...options } = preparation.options
  const { enabled, delay_rounds, ...distribution } = policy
  const match = {
    options, distribution, project_id: run.project_id, project_revision: run.project_revision,
    sources: (preparation.sources ?? [preparation.source]).map(s => s.source_sha256),
    actors: preparation.actors.map(a => a.source_entity_uuid),
    runtime: run.runtime_sha256, model: launch.model_label,
    profiles: ['twitter_profiles.csv', 'reddit_profiles.json'].map(name =>
      preparation.receipt.files.find(file => file.name === name).sha256),
    inputs: page.bridge_evidence.initial_plan_sha256
  }
  return { schema_version: 1, run_id: run.run_id, evidence_sha256: launch.receipt.evidence_sha256,
    artifact_sha256: run.artifact_sha256, match, projection: page.bridge_evidence }
}

// Local comparisons are explicitly labelled imports. They never become trusted
// observations or event locators, and never modify the selected launch.
export function compareBridgeReport(raw, selection, page) {
  if (typeof raw !== 'string' || encoder.encode(raw).length > 65536) fail()
  const imported = detach(uniqueJson(raw)), current = bridgeReport(selection, page)
  fields(imported, 'schema_version run_id evidence_sha256 artifact_sha256 match projection')
  hash(imported.evidence_sha256); hash(imported.artifact_sha256)
  if (imported.schema_version !== 1 || !canonicalUuid(imported.run_id) ||
      imported.run_id === current.run_id || ascii(imported.match) !== ascii(current.match)) fail()
  const policy = imported.projection.information_bridge
  fields(policy, 'source distribution seed_index enabled delay_rounds transform')
  if (policy.enabled !== !current.projection.information_bridge.enabled ||
      policy.seed_index !== current.match.distribution.seed_index ||
      imported.projection.agent_id !== current.projection.agent_id ||
      imported.projection.initial_plan_sha256 !== current.match.inputs) fail()
  integer(policy.delay_rounds, policy.enabled ? selection.launch.request.max_rounds - 1 : 0)
  if (ascii(policy) !== ascii({ ...current.match.distribution, enabled: policy.enabled, delay_rounds: policy.delay_rounds })) fail()
  validateBridgeView(imported.projection, policy, selection.launch, null)
  return imported
}

function validateBridgeView(view, policy, launch, knownPage) {
  fields(view, 'schema_version information_bridge destination_platform agent_id initial_availability provenance delivery eligible_from_round observed_exposure subsequent_actions initial_plan_sha256')
  hash(view.initial_plan_sha256)
  const source = policy.source, dest = source === 'twitter' ? 'reddit' : 'twitter'
  if (launch.schema_version !== 1 || view.schema_version !== 1 || ascii(view.information_bridge) !== ascii(policy) ||
      view.destination_platform !== dest || (view.observed_exposure !== null && view.delivery.delivered !== true) ||
      (knownPage && ascii(view) !== ascii(knownPage.bridge_evidence))) fail()
  integer(view.agent_id, 499)
  fields(view.initial_availability, 'twitter reddit')
  for (const name of [source, dest]) {
    const item = view.initial_availability[name]
    fields(item, 'available post_id record_index')
    if (item.available !== (name === source || policy.distribution === 'shared')) fail()
    if (item.available) {
      integer(item.post_id, Number.MAX_SAFE_INTEGER, 1)
      integer(item.record_index, 9999)
    } else if (item.post_id !== null || item.record_index !== null) fail()
  }
  const d = view.delivery, link = view.provenance, later = view.subsequent_actions
  fields(d, 'scheduled_round delivered round record_index')
  const scheduled = policy.enabled ? (policy.delay_rounds ? policy.delay_rounds + 1 : 0) : null
  if (d.scheduled_round !== scheduled) fail()
  if (d.delivered !== true) {
    if (d.delivered !== (policy.enabled ? null : false) || d.round !== null || d.record_index !== null ||
        link !== null || view.eligible_from_round !== null || later !== null) fail()
    return
  }
  if (!policy.enabled || d.round !== scheduled || view.eligible_from_round !== Math.max(scheduled, 1)) fail()
  integer(d.record_index, 9999)
  fields(link, 'source_ordinal source_platform destination_platform transformation twitter_post_id reddit_post_id twitter_trace_id reddit_trace_id')
  if (link.source_platform !== source || link.destination_platform !== dest || link.transformation !== policy.transform ||
      link.source_ordinal !== policy.seed_index || link[source + '_post_id'] !== view.initial_availability[source].post_id) fail()
  for (const name of [source, dest]) {
    integer(link[name + '_post_id'], Number.MAX_SAFE_INTEGER, 1)
    integer(link[name + '_trace_id'], Number.MAX_SAFE_INTEGER, 1)
  }
  const initial = view.initial_availability[dest]
  const exposure = view.observed_exposure
  if (exposure !== null) {
    fields(exposure, 'refreshes appearances first')
    integer(exposure.refreshes, 10000, 1)
    integer(exposure.appearances, exposure.refreshes)
    if ((exposure.first === null) !== (exposure.appearances === 0)) fail()
    if (exposure.first !== null) {
      fields(exposure.first, 'agent_id round trace_id record_index')
      integer(exposure.first.agent_id, 499)
      integer(exposure.first.round, launch.request.max_rounds, view.eligible_from_round)
      integer(exposure.first.trace_id, Number.MAX_SAFE_INTEGER, link[dest + '_trace_id'] + 1)
      integer(exposure.first.record_index, 9999, d.record_index + 1)
    }
  }
  if (initial.available && (initial.post_id >= link[dest + '_post_id'] || initial.record_index >= d.record_index)) fail()
  fields(later, 'count by_type first')
  integer(later.count, 10000)
  if (!later.by_type || Object.getPrototypeOf(later.by_type) !== Object.prototype) fail()
  let sum = 0
  for (const [key, count] of Object.entries(later.by_type)) {
    if (!['LIKE_POST', 'DISLIKE_POST', 'CREATE_COMMENT', 'REPOST', 'QUOTE_POST'].includes(key)) fail()
    integer(count, 10000, 1)
    sum += count
  }
  if (later.count !== sum || (later.first === null) !== (sum === 0)) fail()
  if (sum) {
    const first = later.first
    fields(first, 'record_index round agent_id action_type')
    if (!Object.hasOwn(later.by_type, first.action_type)) fail()
    integer(first.agent_id, 499)
    integer(first.round, launch.request.max_rounds, view.eligible_from_round)
    integer(first.record_index, 9999, d.record_index + 1)
  }
}

export const PROPAGATION_FILE_BYTES = 128 * 1024
function transferId(id) {
  if (typeof id !== 'string' || !/^[!-~]{1,256}$/.test(id)) fail()
}

function validatePropagation(view, policy, selection) {
  const { launch, preparation } = selection
  const shortened = Object.hasOwn(view, 'effective_rounds')
  const rounds = shortened ? view.effective_rounds : launch.request.max_rounds
  const lastActor = preparation.actors.length - 1
  if (shortened) integer(rounds, launch.request.max_rounds - 1, policy.delay_rounds + 1)
  fields(view, 'schema_version dynamic_bridge records total omitted initial_plan_sha256' + (shortened ? ' effective_rounds' : ''))
  hash(view.initial_plan_sha256)
  if (![1, PAIRED_VERSION].includes(launch.schema_version) || view.schema_version !== 1 ||
      ascii(view.dynamic_bridge) !== ascii(policy) || !Array.isArray(view.records)) fail()
  integer(view.total, policy.enabled ? 20000 : 0)
  integer(view.omitted, view.total)
  if (view.records.length !== Math.min(16, view.total) || view.omitted !== view.total - view.records.length) fail()
  const ids = new Map(), posts = new Set(), traces = new Set(), scheduled = new Map()
  const children = new Map()
  let previous
  for (const item of view.records) {
    fields(item, 'id root parent source source_trace_id source_object_id kind actor_id source_round destination due_round hop transform status post_id trace_id delivery_round original content appearances first_actor subsequent_actions')
    transferId(item.id)
    transferId(item.root)
    if (item.parent !== null) transferId(item.parent)
    if (ids.has(item.id) || item.parent === item.id ||
        !['twitter', 'reddit'].includes(item.source) || item.destination !== (item.source === 'twitter' ? 'reddit' : 'twitter') ||
        policy.direction !== 'both' && policy.direction !== item.source + '_to_' + item.destination ||
        !policy.events.includes(item.kind) || item.transform !== policy.transform) fail()
    integer(item.actor_id, lastActor)
    if (policy.actors && !policy.actors.includes(item.actor_id)) fail()
    integer(item.source_trace_id, Number.MAX_SAFE_INTEGER, 1)
    integer(item.source_object_id, Number.MAX_SAFE_INTEGER, 1)
    const source = item.source + ':' + item.source_trace_id
    if (traces.has(source)) fail()
    traces.add(source)
    const sourceObject = item.source + (item.kind === 'CREATE_COMMENT' ? ':comment:' : ':post:') + item.source_object_id
    if (posts.has(sourceObject)) fail()
    posts.add(sourceObject)
    integer(item.source_round, rounds, 1)
    if (previous && (previous.source_round > item.source_round ||
        previous.source_round === item.source_round && (previous.source === item.source
          ? previous.source_trace_id >= item.source_trace_id : previous.source === 'reddit'))) fail()
    previous = item
    if (item.due_round !== item.source_round + policy.delay_rounds) fail()
    integer(item.hop, policy.max_hops + 1, 1)
    if (item.parent === null) {
      if (item.hop !== 1 || item.root !== item.id) fail()
    } else {
      // Earlier rounds precede their reactions even in a bounded prefix.
      const parent = ids.get(item.parent)
      if (item.kind === 'CREATE_POST' || !parent || parent.status !== 'delivered' || parent.destination !== item.source ||
          parent.root !== item.root || parent.delivery_round > item.source_round ||
          parent.trace_id >= item.source_trace_id || parent.hop + 1 !== item.hop) fail()
      const count = (children.get(parent.id) ?? 0) + 1
      if (count > parent.subsequent_actions) fail()
      children.set(parent.id, count)
    }
    ids.set(item.id, item)
    for (const text of [item.original, item.content]) {
      validText(text)
      if ([...text].length > 256) fail()
    }
    if (item.transform === 'verbatim' && item.original !== item.content) fail()
    if (item.transform === 'quote') {
      const quote = `[via ${item.source} by ${item.actor_id}]\n${item.original}`
      if (item.content !== [...quote].slice(0, 256).join('')) fail()
    }
    const slot = item.source + ':' + item.source_round
    const count = scheduled.get(slot) ?? 0
    if (item.hop > policy.max_hops) {
      if (item.status !== 'hop_limit') fail()
    } else if (item.parent !== null && item.kind === 'REPOST') {
      if (item.status !== 'echo') fail()
    } else if (item.due_round > rounds) {
      if (item.status !== 'horizon') fail()
    } else if (count === policy.max_per_round) {
      if (item.status !== 'quota') fail()
    } else {
      if (item.status !== 'queued' && item.status !== 'delivered') fail()
      scheduled.set(slot, count + 1)
    }
    integer(item.subsequent_actions, 10000)
    if (item.status !== 'delivered') {
      if (item.post_id !== null || item.trace_id !== null || item.delivery_round !== null ||
          item.appearances !== null || item.first_actor !== null || item.subsequent_actions !== 0) fail()
      continue
    }
    integer(item.post_id, Number.MAX_SAFE_INTEGER, 1)
    integer(item.trace_id, Number.MAX_SAFE_INTEGER, 1)
    const post = item.destination + ':post:' + item.post_id, trace = item.destination + ':' + item.trace_id
    if (item.delivery_round !== item.due_round || posts.has(post) || traces.has(trace)) fail()
    posts.add(post)
    traces.add(trace)
    if (item.appearances !== null) integer(item.appearances, 10000)
    if (item.appearances > 0) integer(item.first_actor, lastActor)
    else if (item.first_actor !== null) fail()
  }
}

async function validateOutputManifest(manifest, platforms, restored, evidenceHash) {
  fields(manifest, 'schema_version files')
  const names = restored ? ['native.sqlite3', 'actions.jsonl'] : platforms.flatMap(p => [p + '_simulation.db', p + '/actions.jsonl'])
  if (manifest.schema_version !== 1 || !Array.isArray(manifest.files) || manifest.files.length !== names.length) fail()
  manifest.files.forEach((file, i) => {
    fields(file, 'name sha256 size'); hash(file.sha256); integer(file.size, 67108864)
    if (file.name !== names[i] || file.name.endsWith('actions.jsonl') && file.size > 8388608) fail()
  })
  if (await sha256(encoder.encode(ascii(manifest))) !== evidenceHash) fail()
}

// Only a fingerprint of private setup inputs leaves the panel. The projection
// contains the bounded previews and the exact settings used for propagation.
export async function propagationReport(selection, page) {
  const { launch, preparation } = selection, run = launch.request
  const { dynamic_bridge, ...options } = preparation.options
  const match = {
    scope: launch.scope, principal: run.principal, revision: run.project_revision, schema_version: launch.schema_version,
    sources: preparation.sources ?? [preparation.source], projection: preparation.projection_sha256,
    initialPlan: page.propagation.initial_plan_sha256,
    actors: preparation.actors, options, runtime: run.runtime_sha256, model: launch.model_label,
    limits: launch.limits, ceiling_microusd: launch.ceiling_microusd,
    profiles: ['twitter_profiles.csv', 'reddit_profiles.json'].map(name =>
      preparation.receipt.files.find(file => file.name === name).sha256)
  }
  const report = detach({ schema_version: 1, run_id: run.run_id, launch_sha256: launch.launch_sha256,
    artifact_sha256: run.artifact_sha256, evidence_sha256: launch.receipt.evidence_sha256,
    manifest: page.manifest, projection: page.propagation })
  validatePropagation(report.projection, dynamic_bridge, selection)
  report.match_sha256 = await sha256(encoder.encode(ascii(match)))
  await validateOutputManifest(report.manifest, ['twitter', 'reddit'], false, report.evidence_sha256)
  report.trace_sha256 = await sha256(encoder.encode(ascii(report)))
  return report
}

export async function comparePropagationReport(raw, selection, page) {
  if (typeof raw !== 'string' || encoder.encode(raw).length > PROPAGATION_FILE_BYTES) fail()
  const imported = detach(uniqueJson(raw))
  fields(imported, 'schema_version run_id launch_sha256 artifact_sha256 evidence_sha256 manifest projection match_sha256 trace_sha256')
  checkNumberTokens(raw, token => /^(0|[1-9][0-9]*)$/.test(token))
  const { trace_sha256, ...body } = imported
  hash(imported.launch_sha256); hash(imported.evidence_sha256); hash(imported.artifact_sha256)
  const current = await propagationReport(selection, page)
  if (imported.schema_version !== 1 || !canonicalUuid(imported.run_id) || imported.run_id === current.run_id ||
      imported.launch_sha256 === current.launch_sha256 || imported.match_sha256 !== current.match_sha256 ||
      imported.projection.initial_plan_sha256 !== current.projection.initial_plan_sha256 ||
      trace_sha256 !== await sha256(encoder.encode(ascii(body)))) fail()
  const policy = current.projection.dynamic_bridge
  await validateOutputManifest(imported.manifest, ['twitter', 'reddit'], false, imported.evidence_sha256)
  validatePropagation(imported.projection, { ...policy, enabled: !policy.enabled }, selection)
  return imported
}

export async function validateNativeObservationsResult(value, { graph, payload, selection, knownPage = null } = {}) {
  try {
    value = detach(value); payload = detach(payload); selection = detach(selection); if (knownPage) knownPage = detach(knownPage)
    nativeObservationsPayload(payload)
    const selected = await nativeObservationSelection(selection, graph)
    if (payload.schema_version !== selected.launch.schema_version || payload.launch_id !== selected.launch.request.run_id || payload.launch_sha256 !== selected.launch.launch_sha256 || !selected.launch.request.platforms.includes(payload.platform)) fail()
    if (encoder.encode(JSON.stringify(value)).length > 262144) fail()
    const reddit = payload.schema_version === REDDIT_VERSION
    const bridge = selected.preparation.options.information_bridge
    const dynamic = selected.preparation.options.dynamic_bridge
    fields(value, 'schema_version launch platform offset limit total_records next_offset records' +
      (reddit ? ' evidence' : ' manifest counts') + (bridge ? ' bridge_evidence' : '') + (dynamic ? ' propagation' : ''))
    if (value.schema_version !== payload.schema_version || value.platform !== payload.platform || value.offset !== payload.offset || value.limit !== payload.limit) fail()
    const launch = await validateNativeLaunchResult(value.launch, { graph, payload: nativeLaunchIdentity(selected.launch), preparation: selected.preparation, known: selected.launch })
    if (!observableNativeLaunch(launch) || ascii(launch.receipt) !== ascii(selected.launch.receipt)) fail()
    if (bridge) validateBridgeView(value.bridge_evidence, bridge, launch, knownPage)
    if (dynamic) {
      validatePropagation(value.propagation, dynamic, selected)
      if (knownPage && ascii(value.propagation) !== ascii(knownPage.propagation)) fail()
    }
    if (reddit) {
      validateRedditPage(value, launch, selected.preparation, knownPage)
      return value
    }
    const restored = [2, 3].includes(launch.schema_version)
    await validateOutputManifest(value.manifest, launch.request.platforms, restored, launch.receipt.evidence_sha256)
    integer(value.total_records, 10000)
    if (value.offset > value.total_records || !Array.isArray(value.records) || value.records.length !== Math.min(value.limit, value.total_records - value.offset)) fail()
    const next = value.offset + value.records.length
    if (value.next_offset !== (next < value.total_records ? next : null)) fail()
    fields(value.counts, 'event_records action_records successful_action_records failed_action_records')
    Object.values(value.counts).forEach(n => integer(n, value.total_records))
    if (value.counts.successful_action_records + value.counts.failed_action_records > value.counts.action_records) fail()
    const pageCounts = { event_records: 0, action_records: 0, successful_action_records: 0, failed_action_records: 0 }
    for (const [i, record] of value.records.entries()) {
      fields(record, 'index record_sha256 raw_json'); integer(record.index, 9999); hash(record.record_sha256)
      if (record.index !== value.offset + i) fail()
      const parsed = parseObservationRecord(record.raw_json)
      if (await sha256(encoder.encode(record.raw_json)) !== record.record_sha256) fail()
      if (typeof parsed.event_type === 'string') pageCounts.event_records++
      if (typeof parsed.action_type === 'string') { pageCounts.action_records++; if (parsed.success === true) pageCounts.successful_action_records++; if (parsed.success === false) pageCounts.failed_action_records++ }
    }
    for (const key of Object.keys(pageCounts)) {
      // The undisplayed records must be able to account for the remaining count.
      if (value.counts[key] < pageCounts[key] || value.counts[key] - pageCounts[key] > value.total_records - value.records.length) fail()
    }
    const logName = restored ? 'actions.jsonl' : value.platform + '/actions.jsonl'
    const log = value.manifest.files.find(f => f.name === logName)
    // Every undisplayed object needs at least two bytes ({}), and adjacent
    // physical records need a one-byte LF separator. Known raw lengths replace
    // that two-byte floor; optional CRLF/final newline can only add bytes.
    const minimumLogSize = value.total_records === 0 ? 0 : 3 * value.total_records - 1 + value.records.reduce((n, r) => n + encoder.encode(r.raw_json).length - 2, 0)
    if (value.total_records === 0 && log.size !== 0 || value.total_records > 0 && log.size < minimumLogSize) fail()
    if (knownPage && (knownPage.platform !== value.platform || ascii(knownPage.manifest) !== ascii(value.manifest) || knownPage.total_records !== value.total_records || ascii(knownPage.counts) !== ascii(value.counts) || ascii(knownPage.launch.receipt) !== ascii(value.launch.receipt))) fail()
    if (knownPage && launch.schema_version === PAIRED_VERSION) {
      if (knownPage.schema_version !== PAIRED_VERSION ||
          ascii(nativeLaunchIdentity(knownPage.launch)) !== ascii(nativeLaunchIdentity(launch)) ||
          ascii(knownPage.launch.workflow) !== ascii(launch.workflow) || !Array.isArray(knownPage.records)) fail()
      for (const record of value.records) {
        const prior = knownPage.records.find(item => item?.index === record.index)
        if (prior && prior.record_sha256 !== record.record_sha256) fail()
      }
    }
    return value
  } catch { fail() }
}

const eventSelector = 'schema_version launch_id launch_sha256 platform record_index record_sha256'
const EVENT_STATUS_VERSION = 3
const EVENT_TIMING_VERSION = 4
const uuidPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const canonicalUuid = value => typeof value === 'string' && uuidPattern.test(value)

export function nativeObservationEventLocator(page, record, version = EVENT_STATUS_VERSION) {
  const launch = page?.launch
  if (![EVENT_STATUS_VERSION, EVENT_TIMING_VERSION].includes(version)
      || page?.schema_version !== 2 || launch?.schema_version !== 2
      || launch.checkpoint?.mode !== 'continue' || page.platform !== 'twitter'
      || !record || record.index !== page.total_records - 2
      || record.index < 1 || record.index > 9998) return null

  const action = parseObservationRecord(record.raw_json)
  if (action.action_type !== 'CREATE_POST' || action.success !== true) return null
  return {
    schema_version: version,
    launch_id: launch.request.run_id,
    launch_sha256: launch.launch_sha256,
    platform: 'twitter',
    record_index: record.index,
    record_sha256: record.record_sha256,
  }
}

function eventStatusPayload(value) {
  try {
    fields(value, eventSelector)
    if (![EVENT_STATUS_VERSION, EVENT_TIMING_VERSION].includes(value.schema_version)
        || value.platform !== 'twitter' || !canonicalUuid(value.launch_id)) fail()
    integer(value.record_index, 9998, 1)
    hash(value.launch_sha256)
    hash(value.record_sha256)
    const raw = JSON.stringify(value)
    if (encoder.encode(raw).length > 4096) fail()
    return raw
  } catch { fail('invalid_request') }
}

async function eventUuid(namespace, name) {
  if (!canonicalUuid(namespace)) fail()
  const label = encoder.encode(name)
  const input = new Uint8Array(16 + label.length)
  input.set(namespace.replaceAll('-', '').match(/../g).map(pair => Number.parseInt(pair, 16)))
  input.set(label, 16)
  // UUID version 5, matching the server's operation and evidence identifiers.
  const bytes = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-1', input)).subarray(0, 16)
  bytes[6] = (bytes[6] & 0x0f) | 0x50
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

const utcMicros = /^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})\.([0-9]{6})\+00:00$/
const recordedUtc = /^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,6}))?(?:Z|\+00:00)$/

function utcMicroseconds(value, pattern = utcMicros) {
  const match = typeof value === 'string' && pattern.exec(value)
  if (!match || match[0] !== value || match[1].startsWith('0000')) fail()
  const wholeSecond = match[1] + '.000Z'
  const instant = new Date(wholeSecond)
  if (!Number.isFinite(instant.getTime()) || instant.toISOString() !== wholeSecond) fail()
  return BigInt(instant.getTime()) * 1000n + BigInt((match[2] ?? '').padEnd(6, '0'))
}

function completedTimingReasonMatches(reason, recordedAt) {
  if (recordedAt == null) return reason === 'offset_missing'
  try {
    utcMicroseconds(recordedAt, recordedUtc)
  } catch {
    return reason === 'invalid_event_time'
  }
  return reason === 'completion_time_unavailable' || reason === 'lag_out_of_range'
}

function validateEventTiming(timing, completed, recordedAt) {
  if (timing?.status === 'unavailable') {
    fields(timing, 'status reason')
    if (completed ? !completedTimingReasonMatches(timing.reason, recordedAt) : timing.reason !== 'completion_pending') fail()
    return
  }
  fields(timing, 'status event_at completed_at lag_microseconds')
  if (!completed || timing.status !== 'measured') fail()
  const lag = timing.lag_microseconds
  integer(lag, Number.MAX_SAFE_INTEGER)
  const event = utcMicroseconds(timing.event_at)
  if (event !== utcMicroseconds(recordedAt, recordedUtc)) fail()
  const delta = utcMicroseconds(timing.completed_at) - event
  if (delta < 0n || delta !== BigInt(lag)) fail()
}

async function validateEventStatusResult(value, payload, selection, recordedAt) {
  try {
    value = detach(value)
    const timingRequested = payload.schema_version === EVENT_TIMING_VERSION
    fields(value, eventSelector + ' scope operation_id fingerprint state attempt_id completion_barrier_open receipt'
      + (timingRequested ? ' timing' : ''))
    if (eventSelector.split(' ').some(key => value[key] !== payload[key])) fail()
    const scope = { ...selection.launch.scope, layer: 'simulation', run_id: payload.launch_id }
    if (ascii(value.scope) !== ascii(scope)) fail()
    const operation = await eventUuid(payload.launch_id, 'mirofish:restored-twitter-action:v1:' + payload.record_index)
    if (value.operation_id !== operation) fail()
    hash(value.fingerprint)
    if (!['pending', 'running', 'uncertain', 'completed'].includes(value.state)) fail()
    if (value.state === 'pending' ? value.attempt_id !== null : !canonicalUuid(value.attempt_id)) fail()

    const completed = value.state === 'completed'
    if (value.completion_barrier_open !== completed) fail()
    if (timingRequested) validateEventTiming(value.timing, completed, recordedAt)
    if (!completed) {
      if (value.receipt !== null) fail()
      return value
    }
    const receipt = value.receipt
    fields(receipt, 'group_id episode_id fingerprint evidence_ids')
    const groupScope = { ...scope }
    delete groupScope.schema_version
    const group = 'mf1_' + await sha256(encoder.encode(ascii(groupScope)))
    const episode = await eventUuid('6ba7b811-9dad-11d1-80b4-00c04fd430c8',
      'mirofish:episode:v1:' + group + ':' + operation)
    const evidence = await eventUuid(operation, 'mirofish:restored-twitter-action-evidence:v1')
    if (receipt.group_id !== group || receipt.episode_id !== episode || receipt.fingerprint !== value.fingerprint
        || !Array.isArray(receipt.evidence_ids) || receipt.evidence_ids.length !== 1
        || receipt.evidence_ids[0] !== evidence) fail()
    return value
  } catch { fail() }
}

export function createNativeObservationsChannel({ fetchImpl, deadlineMs, connection, denied, plans }) {
  let epoch = 0, active = null
  function clear() { epoch++; active?.abort(); active = null }
  async function read(operation, payload, selection, knownPage) {
    const event = operation === 'event-status'
    const lab = ['recording', 'compare', 'experiment-report'].includes(operation)
    const current = connection()
    if (!current) fail('disconnected')
    // A separate finite epoch covers both transport and asynchronous hashes.
    clear()
    const life = epoch, controller = new AbortController(); active = controller
    let timedOut = false, reader, responseBody
    const timer = setTimeout(() => { timedOut = true; controller.abort() }, deadlineMs)
    const owned = () => { if (life !== epoch || controller.signal.aborted) fail(timedOut ? 'deadline' : 'cancelled') }
    const guarded = promise => new Promise((resolve, reject) => {
      const aborted = () => reject(new WorkbenchError(timedOut ? 'deadline' : 'cancelled'))
      if (controller.signal.aborted) { aborted(); return }
      controller.signal.addEventListener('abort', aborted, { once: true })
      Promise.resolve(promise).then(value => {
        if (controller.signal.aborted && value?.body?.cancel) { try { void value.body.cancel().catch(() => {}) } catch { /* discarded */ } }
        resolve(value)
      }, reject).finally(() => controller.signal.removeEventListener('abort', aborted))
    })
    try {
      let readPlans = plans
      if (lab && !readPlans) {
        // An opened Recent operation can authorize this recording read only.
        // Keep it out of the plan registry used by Start and Cancel.
        if (operation !== 'recording') fail('invalid_request')
        const { launch } = await guarded(nativeObservationSelection(selection, current.graph)); owned()
        if (launch.schema_version !== 1) fail('invalid_request')
        readPlans = new Map([[launch.request.run_id, { plan: launch }]])
      }
      const raw = lab ? labRequest(operation, payload, readPlans, current.graph) :
        event ? eventStatusPayload(payload) : nativeObservationsPayload(payload)
      payload = JSON.parse(raw)
      let admitted
      if (!lab) {
        selection = detach(selection); if (knownPage) knownPage = detach(knownPage)
        admitted = await guarded(nativeObservationSelection(selection, current.graph)); owned()
      }
      let recordedAt
      if (event) {
        if (!knownPage || [REDDIT_VERSION, PAIRED_VERSION].includes(admitted.launch.schema_version)) fail('invalid_request')
        const pagePayload = { ...nativeLaunchIdentity(admitted.launch), platform: 'twitter',
          offset: knownPage.offset, limit: knownPage.limit }
        const page = await guarded(validateNativeObservationsResult(knownPage, {
          graph: current.graph, payload: pagePayload, selection: admitted,
        })); owned()
        const record = page.records.find(item => item.index === payload.record_index)
        if (ascii(nativeObservationEventLocator(page, record, payload.schema_version)) !== ascii(payload)) fail('invalid_request')
        if (payload.schema_version === EVENT_TIMING_VERSION) recordedAt = parseObservationRecord(record.raw_json).recorded_at_utc
      } else if (!lab && (payload.schema_version !== admitted.launch.schema_version
          || payload.launch_id !== admitted.launch.request.run_id || payload.launch_sha256 !== admitted.launch.launch_sha256
          || !admitted.launch.request.platforms.includes(payload.platform))) fail('invalid_request')
      const response = await guarded(fetchImpl(`${current.origin}/api/native-observations/${operation}/${current.graph}`, { method: 'POST', headers: { Authorization: `Bearer ${current.token}`, 'Content-Type': 'application/json' }, body: raw, signal: controller.signal, redirect: 'error', credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer' }))
      responseBody = response.body; owned()
      if ([401, 403].includes(response.status)) { denied(); fail(response.status === 401 ? 'unauthorized' : 'origin_denied') }
      if ([404, 501, 503].includes(response.status) && !/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || '')) fail('observations_unavailable')
      if (response.redirected || response.type === 'opaqueredirect' || !/^application\/json(?:\s*;|$)/i.test(response.headers.get('content-type') || '') || !response.body?.getReader) fail()
      const cap = lab ? 2 * 1024 * 1024 : 262272, length = response.headers.get('content-length')
      if (length && (!/^\d+$/.test(length) || Number(length) > cap)) fail('result_too_large')
      reader = response.body.getReader(); const decoder = new TextDecoder('utf-8', { fatal: true }); let size = 0, body = ''
      while (true) {
        const chunk = await guarded(reader.read()); owned(); if (chunk.done) break
        size += chunk.value.byteLength; if (size > cap) fail('result_too_large')
        body += decoder.decode(chunk.value, { stream: true })
      }
      body += decoder.decode(); owned()
      const value = uniqueJson(body)
      if (!response.ok || value?.success !== true) {
        fields(value, 'success error'); fields(value.error, 'code')
        if (value.success !== false || OBSERVATION_ERROR_STATUS[value.error.code] !== response.status) fail()
        if (event && response.status === 404 && value.error.code === 'not_found') return null
        fail(value.error.code)
      }
      fields(value, 'success data')
      if (lab) {
        if (response.status !== 200) fail()
        const reply = validateLabReply(operation, value.data, payload, readPlans, current.graph)
        await guarded(verifyLabWire(operation, reply, body, payload)); owned()
        return reply
      }
      const reddit = !event && payload.schema_version === REDDIT_VERSION
      const paired = !event && payload.schema_version === PAIRED_VERSION
      const dynamic = !event && Object.hasOwn(admitted.preparation.options, 'dynamic_bridge')
      if ((event || reddit || paired || dynamic) && response.status !== 200) fail()
      // Numeric wire checks leave the original action-log strings untouched.
      if (dynamic) checkNumberTokens(body, token => /^(0|[1-9][0-9]*)$/.test(token))
      else if (reddit || paired) checkNumberTokens(body, token => !/[.eE]/.test(token))
      // Timing also uses integers only, including the exact nonnegative lag.
      if (event && payload.schema_version === EVENT_TIMING_VERSION) checkNumberTokens(body, token => /^(0|[1-9][0-9]*)$/.test(token))
      const result = await guarded(event
        ? validateEventStatusResult(value.data, payload, admitted, recordedAt)
        : validateNativeObservationsResult(value.data, { graph: current.graph, payload, selection: admitted, knownPage }))
      owned()
      return result
    } catch (e) {
      if (e instanceof WorkbenchError && ['unauthorized', 'origin_denied'].includes(e.code)) throw e
      owned()
      if (e instanceof WorkbenchError) throw e
      if (e instanceof SyntaxError || e instanceof TypeError && reader) fail()
      fail('transport_failure')
    } finally {
      clearTimeout(timer); controller.abort()
      if (reader) { try { void reader.cancel().catch(() => {}) } catch { /* discarded */ } reader.releaseLock() }
      else if (responseBody) { try { void responseBody.cancel().catch(() => {}) } catch { /* discarded */ } }
      if (active === controller) active = null
    }
  }
  return {
    page: (payload, selection, knownPage) => read('page', payload, selection, knownPage),
    eventStatus: (payload, selection, knownPage) => read('event-status', payload, selection, knownPage),
    recording: (payload, selection) => read('recording', payload, selection),
    compare: payload => read('compare', payload),
    report: payload => read('experiment-report', payload),
    clear,
  }
}
