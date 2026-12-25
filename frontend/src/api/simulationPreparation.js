// Public preparation contract only; no credentials, storage or model access.
import { WorkbenchError, awareTimestamp } from './workbench.js'
import { sha256 } from './sourceLibrary.js'
const enc = new TextEncoder()
const bad = (code = 'invalid_reply') => { throw new WorkbenchError(code) }
const fields = (v, keys) => { if (!v || typeof v !== 'object' || Array.isArray(v) || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).sort().join('|') !== keys.split(' ').sort().join('|')) bad() }
const uuid = v => { if (typeof v !== 'string' || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(v)) bad() }
const hash = v => { if (typeof v !== 'string' || !/^[0-9a-f]{64}$/.test(v)) bad() }
const int = (v, max, min = 0) => { if (!Number.isSafeInteger(v) || v < min || v > max) bad() }
const text = (v, cap, min = 0) => { if (typeof v !== 'string' || v.includes('\0') || v.length > cap * 2 || [...v].length < min || [...v].length > cap || /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(v)) bad() }
const pythonWhitespace = /^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$/u
const nonblank = (v, cap) => { text(v, cap, 1); if (pythonWhitespace.test(v)) bad() }
const label = v => { if (typeof v !== 'string' || !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(v) || ['Entity', 'Node'].includes(v)) bad() }
const list = (v, max, each, min = 0) => { if (!Array.isArray(v) || v.length > max || v.length < min) bad(); for (let i = 0; i < v.length; i++) each(v[i], i) }
export const PREPARATION_CODES = new Set('invalid_request not_found unauthorized origin_denied conflict busy tombstoned empty_selection result_too_large preparation_unavailable model_calls_disabled budget_denied preparation_failed preparation_cancelled preparation_uncertain timeout transport_failure invalid_reply internal_error'.split(' '))
const canonical = v => Array.isArray(v) ? v.map(canonical) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map(k => [k, canonical(v[k])])) : v
// Python ensure_ascii=True escapes each UTF16 unit, including both emoji surrogates.
const canonicalAscii = v => JSON.stringify(canonical(v)).replace(/[\u007f-\uffff]/g, unit => '\\u' + unit.charCodeAt(0).toString(16).padStart(4, '0'))
const equal = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b))
function detach(v, depth = 0) {
  if (depth > 16) bad()
  if (v === null || typeof v === 'boolean') return v
  if (typeof v === 'number') { if (!Number.isFinite(v)) bad(); return v }
  if (typeof v === 'string') { text(v, 262144); return v }
  if (Array.isArray(v)) { if (v.length > 10000) bad(); return Array.from(v, item => detach(item, depth + 1)) }
  if (!v || typeof v !== 'object' || Object.getPrototypeOf(v) !== Object.prototype || Object.keys(v).length > 1000) bad()
  return Object.fromEntries(Object.entries(v).map(([key, item]) => { text(key, 256); return [key, detach(item, depth + 1)] }))
}
export function redditCheckpointText(value) {
  nonblank(value, 512)
  if (enc.encode(value).length > 512 || /[\u0000-\u001f\u007f]/u.test(value)) bad()
  return value
}
export const MAX_SELECTED_PREPARATION_EVIDENCE = 100
function selectedContext(value, revisions) {
  fields(value, 'schema_version kind sources')
  if (value.schema_version !== 1 || value.kind !== 'selected_passages') bad()
  const seenSources = new Set(), seenEvidence = new Set()
  list(value.sources, MAX_SELECTED_PREPARATION_EVIDENCE, source => {
    fields(source, 'source_revision evidence_ids')
    uuid(source.source_revision)
    if (seenSources.has(source.source_revision)) bad()
    seenSources.add(source.source_revision)
    list(source.evidence_ids, MAX_SELECTED_PREPARATION_EVIDENCE, id => {
      uuid(id)
      if (seenEvidence.has(id)) bad()
      seenEvidence.add(id)
    }, 1)
  }, 1)
  if (seenEvidence.size > MAX_SELECTED_PREPARATION_EVIDENCE ||
      revisions && !equal([...seenSources], revisions)) bad()
}
export const LIVE_EVENTS = Object.freeze(['CREATE_POST', 'CREATE_COMMENT', 'QUOTE_POST', 'REPOST'])
const liveTransforms = ['verbatim', 'quote', 'summary', 'paraphrase', 'commentary']
export function validateDynamicBridge(options, actorCount) {
  if (!equal(options.platforms, ['twitter', 'reddit']) ||
      ['information_bridge', 'twitter_to_reddit_seed_index', 'twitter_to_reddit_seed_delay_rounds', 'reddit_checkpoint']
        .some(key => Object.hasOwn(options, key))) bad()
  int(options.max_rounds, 24, 2)
  int(actorCount, 100, 1)
  const policy = options.dynamic_bridge
  fields(policy, 'enabled direction events actors delay_rounds max_per_round max_hops transform')
  if (typeof policy.enabled !== 'boolean' ||
      !['both', 'twitter_to_reddit', 'reddit_to_twitter'].includes(policy.direction) ||
      !liveTransforms.includes(policy.transform)) bad()
  let previous = -1
  list(policy.events, LIVE_EVENTS.length, event => {
    const index = LIVE_EVENTS.indexOf(event)
    if (index <= previous) bad()
    previous = index
  }, 1)
  if (policy.actors !== null) list(policy.actors, actorCount, (id, i) => {
    int(id, actorCount - 1)
    if (i && policy.actors[i - 1] >= id) bad()
  }, 1)
  int(policy.delay_rounds, options.max_rounds - 1, 1)
  int(policy.max_per_round, 8, 1)
  int(policy.max_hops, 8, 1)
}

// Only the form accepts unordered choices. Wire validation never repairs a reply.
export function liveBridgeDraft(draft, maximum, rounds) {
  const errors = {}
  const events = LIVE_EVENTS.filter(event => draft.events.includes(event))
  if (!events.length) errors.events = true
  let actors = null
  if (draft.actors.trim()) {
    try {
      const limit = preparationInteger(maximum, 100, 1)
      actors = draft.actors.split(',').map(id => preparationInteger(id.trim(), limit - 1)).sort((a, b) => a - b)
      if (new Set(actors).size !== actors.length) errors.actors = true
    } catch { errors.actors = true }
  }
  const policy = { enabled: draft.enabled, direction: draft.direction, events, actors, transform: draft.transform }
  for (const key of ['delay_rounds', 'max_per_round', 'max_hops']) {
    try {
      const limit = key === 'delay_rounds' ? preparationInteger(rounds, 24, 2) - 1 : 8
      policy[key] = preparationInteger(draft[key], limit, 1)
    } catch { errors[key] = true }
  }
  return { policy, errors }
}
// An explicit cut constrains the draft cap. Older plans qualify by actual roster.
export function pairedCheckpointRound(options, actorCount) {
  const rounds = options.max_rounds
  const selected = Object.hasOwn(options, 'paired_checkpoint_round')
  if (selected && (!Number.isSafeInteger(options.max_agents) || options.max_agents > 8)) return null
  if (!equal(options.platforms, ['twitter', 'reddit']) || !Number.isSafeInteger(rounds) ||
      rounds < 2 || rounds > 24 || options.max_agents < 2 ||
      actorCount !== undefined && (!Number.isSafeInteger(actorCount) || actorCount < 2 || actorCount > 8 || actorCount > options.max_agents) ||
      ['twitter_to_reddit_seed_index', 'twitter_to_reddit_seed_delay_rounds', 'information_bridge',
        'reddit_checkpoint', 'reddit_checkpoint_comment', 'execution_controls'].some(key => Object.hasOwn(options, key))) return null
  const cut = selected ? options.paired_checkpoint_round : 1
  return Number.isSafeInteger(cut) && cut >= 1 && cut < rounds ? cut : null
}
export function validateExecutionControls(c, platforms, count) {
  const floor = c != null && Object.hasOwn(c, 'positive_quota_floor')
  fields(c, 'schema_version ranked recommendation_presets initial_follows agent_activity' + (floor ? ' positive_quota_floor' : ''))
  if (floor && c.positive_quota_floor !== true) bad()
  if (c.schema_version !== 1 || typeof c.ranked !== 'boolean') bad()
  const presets = { twitter: ['balanced_random', 'following_only'], reddit: ['compact_popularity', 'broad_popularity'] }
  for (const obj of [c.recommendation_presets, c.initial_follows]) {
    if (!obj || Object.getPrototypeOf(obj) !== Object.prototype || Object.keys(obj).some(k => !platforms.includes(k))) bad()
  }
  for (const [p, preset] of Object.entries(c.recommendation_presets)) if (!presets[p].includes(preset)) bad()
  for (const edges of Object.values(c.initial_follows)) {
    const seen = new Set()
    list(edges, 1000, edge => {
      fields(edge, 'follower_agent_id followee_agent_id')
      const { follower_agent_id: from, followee_agent_id: to } = edge
      int(from, count - 1); int(to, count - 1)
      if (from === to || seen.has(from + '/' + to)) bad()
      seen.add(from + '/' + to)
    })
  }
  const seen = new Set()
  list(c.agent_activity, count, actor => {
    fields(actor, 'agent_id timezone_offset_minutes active_hours probability_percent')
    int(actor.agent_id, count - 1); int(actor.timezone_offset_minutes, 840, -720)
    int(actor.probability_percent, 100)
    list(actor.active_hours, 24, h => int(h, 23))
    if (seen.has(actor.agent_id) || new Set(actor.active_hours).size !== actor.active_hours.length) bad()
    seen.add(actor.agent_id)
  })
  return c
}

export function preparationOptions(v, version = 1, revisions) {
  const checkpoint = version === 2 && v && Object.hasOwn(v, 'reddit_checkpoint')
  const selected = version === 2 && v && Object.hasOwn(v, 'source_context')
  const seedTransfer = v && Object.hasOwn(v, 'twitter_to_reddit_seed_index')
  const seedDelay = v && Object.hasOwn(v, 'twitter_to_reddit_seed_delay_rounds')
  const controlled = v && Object.hasOwn(v, 'information_bridge')
  const live = v && Object.hasOwn(v, 'dynamic_bridge')
  const pairedCut = v && Object.hasOwn(v, 'paired_checkpoint_round')
  fields(v, 'types max_agents seed platforms max_rounds simulation_requirement' + (checkpoint ? ' reddit_checkpoint' : '') +
    (selected ? ' source_context' : '') + (seedTransfer ? ' twitter_to_reddit_seed_index' : '') +
    (seedDelay ? ' twitter_to_reddit_seed_delay_rounds' : '') + (controlled ? ' information_bridge' : '') +
    (live ? ' dynamic_bridge' : '') + (pairedCut ? ' paired_checkpoint_round' : '') +
    (Object.hasOwn(v, 'execution_controls') ? ' execution_controls' : ''))
  if (selected) selectedContext(v.source_context, revisions)
  if (v.types !== null) { list(v.types, 50, label); if (new Set(v.types).size !== v.types.length) bad() }
  int(v.max_agents, 100, 1); int(v.seed, 4294967295); int(v.max_rounds, 24, 1)
  if (![['twitter'], ['reddit'], ['twitter', 'reddit']].some(p => equal(p, v.platforms))) bad()
  if (live) validateDynamicBridge(v, v.max_agents)
  if (Object.hasOwn(v, 'execution_controls')) {
    if (pairedCut || checkpoint) bad()
    validateExecutionControls(v.execution_controls, v.platforms, v.max_agents)
  }
  if (pairedCut && pairedCheckpointRound(v) === null) bad()
  if (controlled) {
    if (checkpoint || seedTransfer || seedDelay || !equal(v.platforms, ['twitter', 'reddit'])) bad()
    const bridge = v.information_bridge
    fields(bridge, 'source distribution seed_index enabled delay_rounds transform')
    if (!['twitter', 'reddit'].includes(bridge.source) ||
        !['shared', 'source_only'].includes(bridge.distribution) ||
        !['verbatim', 'quote'].includes(bridge.transform) || typeof bridge.enabled !== 'boolean') bad()
    int(bridge.seed_index, Number.MAX_SAFE_INTEGER - 1)
    int(bridge.delay_rounds, bridge.enabled ? v.max_rounds - 1 : 0)
  }
  if (seedTransfer) {
    if (!equal(v.platforms, ['twitter', 'reddit'])) bad()
    int(v.twitter_to_reddit_seed_index, Number.MAX_SAFE_INTEGER - 1)
  }
  if (seedDelay) {
    if (!seedTransfer) bad()
    int(v.twitter_to_reddit_seed_delay_rounds, Math.min(23, v.max_rounds - 1), 1)
  }
  if (checkpoint) {
    if (!equal(v.platforms, ['reddit']) || v.max_rounds !== 1) bad()
    int(v.max_agents, 8, 2)
    fields(v.reddit_checkpoint, 'comment seed_post')
    const { comment, seed_post: post } = v.reddit_checkpoint
    fields(post, 'poster_agent_id content')
    int(post.poster_agent_id, v.max_agents - 1)
    redditCheckpointText(post.content); redditCheckpointText(comment)
  }
  text(v.simulation_requirement, 8192, 1)
  if (pythonWhitespace.test(v.simulation_requirement) || enc.encode(v.simulation_requirement).length > 32768) bad()
  return JSON.parse(JSON.stringify(v))
}
export function preparationPayload(v, planning = false) {
  try {
    const multiple = planning && v?.schema_version === 2
    fields(v, planning ? 'schema_version operation_id source_revision options' + (multiple ? ' source_revisions' : '') : 'schema_version operation_id plan_sha256')
    if (v.schema_version !== 1 && !multiple) bad()
    uuid(v.operation_id)
    if (planning) uuid(v.source_revision)
    else hash(v.plan_sha256)
    if (multiple) {
      list(v.source_revisions, 100, uuid, 1)
      if (v.source_revisions[0] !== v.source_revision || new Set(v.source_revisions).size !== v.source_revisions.length) bad()
    }
    if (planning) preparationOptions(v.options, v.schema_version, v.source_revisions)
    const raw = JSON.stringify(v)
    if (enc.encode(raw).length > 65536) bad()
    return raw
  } catch { bad('invalid_request') }
}
export function preparationIdentity(plan) { return { schema_version: 1, operation_id: plan.operation_id, plan_sha256: plan.plan_sha256 } }
const configurationSelectorFields = 'schema_version operation_id plan_sha256 source_revision artifact_sha256'
export function configurationIdentity(ready) {
  return { ...preparationIdentity(ready), source_revision: ready.source.source_revision, artifact_sha256: ready.receipt.artifact_sha256 }
}
export function configurationPayload(value) {
  try {
    fields(value, configurationSelectorFields)
    if (value.schema_version !== 1) bad()
    uuid(value.operation_id); uuid(value.source_revision); hash(value.plan_sha256); hash(value.artifact_sha256)
    return JSON.stringify(value)
  } catch { bad('invalid_request') }
}
const timeLimits = { total_simulation_hours: 8760, minutes_per_round: 1440, agents_per_hour_min: 100, agents_per_hour_max: 100 }
const periods = ['peak', 'off_peak', 'morning', 'work']
// Mirror the native round clock and period precedence. This upper bound says
// nothing about which actors pass their schedules or probability draws.
export function allRoundQuotasZero(configuration, controls) {
  const time = configuration?.time_activity
  if (!time) return false
  const rounds = Math.min(configuration.effective_controls.max_rounds,
    Math.floor(time.total_simulation_hours * 60 / time.minutes_per_round))
  const activePeriods = controls?.ranked === true ? periods : periods.slice(0, 2)
  for (let i = 0; i < rounds; i++) {
    const hour = Math.floor(i * time.minutes_per_round / 60) % 24
    const period = activePeriods.find(name => time[name + '_hours'].includes(hour))
    const maximum = time.agents_per_hour_max * (period ? time[period + '_activity_multiplier'] : 1)
    if (maximum >= 1 || (maximum > 0 && controls?.positive_quota_floor === true)) return false
  }
  return rounds > 0
}
const weights = ['recency_weight', 'popularity_weight', 'relevance_weight', 'echo_chamber_strength']
function boundedNumber(value, max) {
  if (!Number.isFinite(value) || value < 0 || value > max) bad()
}
function validateTimeActivity(value) {
  fields(value, [...Object.keys(timeLimits), ...periods.flatMap(period => [period + '_hours', period + '_activity_multiplier'])].join(' '))
  for (const [key, max] of Object.entries(timeLimits)) int(value[key], max, 1)
  if (value.agents_per_hour_min > value.agents_per_hour_max) bad()
  for (const period of periods) {
    const hours = value[period + '_hours']
    list(hours, 24, hour => int(hour, 23))
    if (new Set(hours).size !== hours.length) bad()
    boundedNumber(value[period + '_activity_multiplier'], 10)
  }
}
export function validateConfigurationResult(value, graph, ready, selector) {
  const policy = ready.options.information_bridge
  fields(value, configurationSelectorFields + ' display_graph_id scope project_revision goal time_activity hot_topics hot_topics_omitted platform_controls effective_controls' + (policy ? ' bridge_preview' : ''))
  if (policy) {
    const preview = value.bridge_preview
    fields(preview, 'index actor_id content total')
    int(preview.total, 2097152, 1)
    int(preview.index, preview.total - 1)
    int(preview.actor_id, ready.actors.length - 1)
    text(preview.content, 262144)
    if (preview.index !== policy.seed_index) bad()
  }
  fields(value.scope, 'schema_version workspace_id project_id graph_id run_id branch_id layer')
  if (ready.state !== 'ready' || graph !== ready.display_graph_id || value.display_graph_id !== graph ||
      Object.keys(value.scope).some(key => value.scope[key] !== ready.scope[key]) ||
      value.project_revision !== ready.project_revision ||
      value.goal !== ready.options.simulation_requirement) bad()
  int(value.project_revision, 2147483647, 1)
  const identity = configurationIdentity(ready)
  for (const key of Object.keys(identity)) {
    if (selector[key] !== identity[key] || value[key] !== identity[key]) bad()
  }
  const effective = value.effective_controls
  fields(effective, 'platforms seed max_rounds')
  if (!equal(effective.platforms, ready.options.platforms) ||
      effective.seed !== ready.options.seed || effective.max_rounds !== ready.options.max_rounds) bad()
  if (value.time_activity !== null) validateTimeActivity(value.time_activity)
  if (value.platform_controls !== null) {
    list(value.platform_controls, effective.platforms.length, (control, index) => {
      fields(control, 'platform viral_threshold ' + weights.join(' '))
      if (control.platform !== effective.platforms[index]) bad()
      int(control.viral_threshold, 1000000, 1)
      for (const key of weights) boundedNumber(control[key], 1)
    }, effective.platforms.length)
  }
  list(value.hot_topics, 64, topic => nonblank(topic, 256))
  if (value.hot_topics_omitted === null) {
    if (value.hot_topics.length) bad()
  } else int(value.hot_topics_omitted, 2097152 - value.hot_topics.length)
  if (enc.encode(JSON.stringify(value)).length > 262144) bad()
  return value
}
export function newPreparationId() { if (!globalThis.crypto?.randomUUID) bad('invalid_request'); return globalThis.crypto.randomUUID() }
export function preparationInteger(v, max, min = 0) {
  if (typeof v !== 'string' || !/^(0|[1-9][0-9]*)$/.test(v)) bad('invalid_request')
  const number = Number(v)
  try { int(number, max, min); return number } catch { bad('invalid_request') }
}
export function preparationSource(v, selected = false) {
  fields(v, 'project_id source_revision source_name text_sha256 byte_length codepoint_length recorded_at')
  uuid(v.project_id); uuid(v.source_revision); nonblank(v.source_name, 256); hash(v.text_sha256)
  int(v.byte_length, 1048576, 1); int(v.codepoint_length, selected === true ? 1048576 : 32768, 1)
  if (v.byte_length < v.codepoint_length || v.byte_length > 4 * v.codepoint_length) bad()
  awareTimestamp(v.recorded_at)
  return JSON.parse(JSON.stringify(v))
}
export function preparationSources(value, payload) {
  try {
    if (payload?.schema_version !== 2) bad()
    preparationPayload(payload, true)
    const selected = !!payload.options.source_context
    const sources = [], seen = new Set()
    let codepoints = 0
    list(value, 100, (v, index) => {
      const source = preparationSource(v, selected)
      if (source.source_revision !== payload.source_revisions[index] || seen.has(source.source_revision)
          || index && source.project_id !== sources[0].project_id) bad()
      seen.add(source.source_revision); codepoints += source.codepoint_length
      if (!selected && codepoints > 32768) bad()
      sources.push(source)
    }, 1)
    if (sources.length !== payload.source_revisions.length) bad()
    return sources
  } catch { bad('invalid_request') }
}
function publicSource(v) {
  fields(v, 'source_revision source_name source_sha256')
  uuid(v.source_revision); nonblank(v.source_name, 256); hash(v.source_sha256)
}
function preparationScope(v) {
  fields(v, 'schema_version workspace_id project_id graph_id run_id branch_id layer')
  if (v.schema_version !== 1 || v.layer !== 'source' || v.run_id !== null || v.branch_id !== null) bad()
  for (const k of ['workspace_id', 'project_id', 'graph_id']) uuid(v[k])
}

export function restoredPreparationPins(value, inspectedSource) {
  try {
    const pins = detach(value)
    fields(pins, 'artifact_sha256 provenance_sha256 source_revision source_sha256 scope')
    preparationScope(pins.scope)
    hash(pins.artifact_sha256); hash(pins.provenance_sha256)
    uuid(pins.source_revision); hash(pins.source_sha256)
    const source = preparationSource(inspectedSource, true)
    if (source.project_id !== pins.scope.project_id || source.source_revision !== pins.source_revision ||
        source.text_sha256 !== pins.source_sha256) bad()
    return pins
  } catch { bad('invalid_request') }
}

const immutable = 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256 plan_sha256 graph_snapshot_atomic simulation_executed'.split(' ')
const fingerprintFields = 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256'.split(' ')
export async function validatePreparationResult(value, context) {
  return validatePreparationReply(value, context)
}

// Only the dedicated read-only Status path may admit this portable receipt.
export async function validateRestoredPreparationResult(value, { graph, payload, pins, inspected }) {
  try {
    const expected = restoredPreparationPins(pins, inspected.source)
    const sourceName = inspected.source.source_name
    const evidenceIds = new Set(inspected.passages.map(passage => passage.evidence_id))
    return await validatePreparationReply(value, { graph, payload }, { expected, sourceName, evidenceIds })
  } catch { bad() }
}

async function validatePreparationReply(value, { graph, payload, source, known, planning = false } = {}, restored) {
  try {
    // Freeze caller-owned replies before the asynchronous native manifest digest.
    value = detach(value)
    if (known) known = detach(known)
    payload = detach(payload)
    if (source) source = planning && payload.schema_version === 2 ? preparationSources(source, payload) : detach(source)
    if (enc.encode(JSON.stringify(value)).length > 262144) bad()
    const multiple = value.schema_version === 2
    fields(value, 'schema_version display_graph_id scope project_revision operation_id source options actors projection_sha256 plan_sha256 state progress error_code authorization receipt graph_snapshot_atomic model_calls_started simulation_executed' + (multiple ? ' sources' : '') + (restored ? ' ready_origin' : ''))
    if (typeof graph !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(graph) || value.display_graph_id !== graph || ![1, 2].includes(value.schema_version) || value.graph_snapshot_atomic !== false || value.simulation_executed !== false || typeof value.model_calls_started !== 'boolean') bad()
    preparationScope(value.scope)
    int(value.project_revision, Number.MAX_SAFE_INTEGER, 1); uuid(value.operation_id)
    publicSource(value.source)
    if (multiple) {
      list(value.sources, 100, publicSource, 1)
      if (!equal(value.sources[0], value.source) || new Set(value.sources.map(s => s.source_revision)).size !== value.sources.length) bad()
    }
    preparationOptions(value.options, value.schema_version, value.sources?.map(item => item.source_revision))
    if (restored) {
      const { expected, sourceName, evidenceIds } = restored
      fields(value.ready_origin, 'kind provenance_sha256')
      if (!multiple || value.sources.length !== 1 || value.state !== 'ready' || value.ready_origin.kind !== 'portable_restore' ||
          value.ready_origin.provenance_sha256 !== expected.provenance_sha256 ||
          !equal(value.scope, expected.scope) || value.authorization?.model_calls_enabled !== false ||
          value.authorization.ceiling_microusd !== null || value.receipt?.artifact_sha256 !== expected.artifact_sha256) bad()
      const context = value.options.source_context
      const bound = value.source
      if (bound.source_revision !== expected.source_revision || bound.source_sha256 !== expected.source_sha256 ||
          bound.source_name !== sourceName) bad()
      if (context) {
        const selected = context.sources.find(group => group.source_revision === expected.source_revision)
        if (!selected || selected.evidence_ids.some(id => !evidenceIds.has(id))) bad()
      }
    }
    hash(value.projection_sha256); hash(value.plan_sha256)
    const actorIds = new Set()
    list(value.actors, value.options.max_agents, (actor, index) => {
      fields(actor, 'source_entity_uuid name labels'); uuid(actor.source_entity_uuid); nonblank(actor.name, 1024)
      list(actor.labels, 50, label, 1)
      if (actorIds.has(actor.source_entity_uuid) || new Set(actor.labels).size !== actor.labels.length ||
          !restored && index && value.actors[index - 1].source_entity_uuid >= actor.source_entity_uuid ||
          value.options.types?.length && !actor.labels.some(l => value.options.types.includes(l))) bad()
      actorIds.add(actor.source_entity_uuid)
    }, 1)
    if (value.options.dynamic_bridge) validateDynamicBridge(value.options, value.actors.length)
    if (value.options.execution_controls) validateExecutionControls(value.options.execution_controls, value.options.platforms, value.actors.length)
    if (Object.hasOwn(value.options, 'paired_checkpoint_round') &&
        pairedCheckpointRound(value.options, value.actors.length) === null) bad()
    if (value.options.reddit_checkpoint && (value.actors.length < 2 ||
        value.options.reddit_checkpoint.seed_post.poster_agent_id >= value.actors.length)) bad()
    const stages = { planned: ['planned'], queued: ['queued'], preparing: ['reading', 'generating_profiles', 'generating_config', 'publishing'], ready: ['ready'], failed: ['failed'], cancelled: ['cancelled'], uncertain: ['uncertain'] }
    fields(value.progress, 'stage completed total'); int(value.progress.completed, 100)
    if (value.progress.total !== 100 || !Object.hasOwn(stages, value.state) || !stages[value.state].includes(value.progress.stage)) bad()
    if (['planned', 'queued'].includes(value.state) && (value.model_calls_started || value.progress.completed !== 0)) bad()
    if (['generating_config', 'publishing'].includes(value.progress.stage) && !value.model_calls_started) bad()
    if (['failed', 'cancelled', 'uncertain'].includes(value.state)) { if (!PREPARATION_CODES.has(value.error_code)) bad() } else if (value.error_code !== null) bad()
    fields(value.authorization, 'model_calls_enabled ceiling_microusd')
    const ceiling = value.authorization.ceiling_microusd
    if (typeof value.authorization.model_calls_enabled !== 'boolean' || ceiling !== null && (typeof ceiling !== 'string' || !/^[1-9][0-9]{0,18}$/.test(ceiling) || ceiling.length === 19 && ceiling > '9223372036854775807') || value.authorization.model_calls_enabled && ceiling === null) bad()
    if (value.state === 'ready') {
      if (value.progress.completed !== 100 || value.model_calls_started === !!restored) bad()
      fields(value.receipt, 'simulation_id artifact_sha256 files')
      if (value.receipt.simulation_id !== 'sim_' + value.operation_id.replaceAll('-', '')) bad()
      hash(value.receipt.artifact_sha256)
      const names = ['state.json', 'simulation_config.json', 'source_grounding.json', ...(value.options.platforms.includes('twitter') ? ['twitter_profiles.csv'] : []), ...(value.options.platforms.includes('reddit') ? ['reddit_profiles.json'] : [])]
      list(value.receipt.files, names.length, (file, i) => { fields(file, 'name sha256 size'); if (file.name !== names[i]) bad(); hash(file.sha256); int(file.size, 2097152, 1) }, names.length)
      // Native manifest uses canonical JSON, sorted object keys and compact separators.
      const digest = await sha256(enc.encode(JSON.stringify(canonical({ schema_version: 1, files: value.receipt.files }))))
      if (value.receipt.artifact_sha256 !== digest) bad()
    } else if (value.receipt !== null) bad()
    const identity = Object.fromEntries([...fingerprintFields, ...(multiple ? ['sources'] : [])].map(key => [key, value[key]]))
    if (value.plan_sha256 !== await sha256(enc.encode(canonicalAscii(identity)))) bad()
    preparationPayload(payload, planning)
    if (value.operation_id !== payload.operation_id) bad()
    if (planning) {
      if (value.schema_version !== payload.schema_version || !equal(value.options, payload.options) || value.state !== 'planned') bad()
      if (multiple) {
        const selected = preparationSources(source, payload)
        if (value.scope.project_id !== selected[0].project_id || !equal(value.sources, selected.map(s => ({ source_revision: s.source_revision, source_name: s.source_name, source_sha256: s.text_sha256 })))) bad()
      } else {
        preparationSource(source)
        if (value.scope.project_id !== source.project_id || value.source.source_revision !== source.source_revision || value.source.source_revision !== payload.source_revision || value.source.source_sha256 !== source.text_sha256 || value.source.source_name !== source.source_name) bad()
      }
    } else if ((!restored && !known) || value.plan_sha256 !== payload.plan_sha256) bad()
    if (known && [...immutable, ...(multiple ? ['sources'] : [])].some(k => !equal(value[k], known[k]))) bad()
    if (known?.model_calls_started && !value.model_calls_started || known?.receipt && (value.state !== 'ready' || !equal(value.receipt, known.receipt))) bad()
    if (enc.encode(JSON.stringify(value)).length > 262144) bad()
    return JSON.parse(JSON.stringify(value))
  } catch { bad('invalid_reply') }
}
