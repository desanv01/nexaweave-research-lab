import { uniqueJson } from '../api/workbench.js'

const reads = ['REFRESH', 'SEARCH_POSTS', 'SEARCH_USER', 'TREND']
const changes = ['CREATE_POST', 'CREATE_COMMENT', 'LIKE_POST', 'DISLIKE_POST', 'LIKE_COMMENT',
  'DISLIKE_COMMENT', 'QUOTE_POST', 'REPOST', 'FOLLOW', 'MUTE']

// Interpret the selected journal event only. Dependencies can include a seed
// even when the selected event is a later reply to it.
export function activityOrigin(row) {
  if (['failed', 'rejected', 'uncertain'].includes(row.outcome)) return 'unsuccessful'
  if (row.kind === 'exposure') return 'exposure'
  if (row.kind === 'action' && row.outcome === 'abstained') return 'abstained'
  if (row.outcome !== 'committed') return ''
  if (['seed', 'initial_follow', 'transfer'].includes(row.kind)) return row.kind
  if (row.kind !== 'action') return ''
  if (reads.includes(row.action)) return 'exposure'
  if (changes.includes(row.action) && row.data?.origin === 'explicit') return 'explicit'
  return 'unknown'
}

// JSON.parse can round a fraction to an integer or underflow to zero. Only
// use literal, safe integer tokens for native coordinates and identifiers.
const numericKeys = ['round', 'agent_id', 'post_id', 'reposted_id', 'new_post_id']
function nativeJson(raw) {
  return JSON.parse(raw, (key, value, context) => {
    if (!numericKeys.includes(key)) return value
    return Number.isSafeInteger(value) && context?.source === String(value) ? value : null
  })
}

// The original action log has no journal kind. Delayed copies can arrive
// after round zero. An action label, actor name or post text alone is insufficient.
function actionOrigin(record) {
  if (['bridge_feed', 'propagation_feed'].includes(record.event_type)) return 'exposure'
  if (record.event_type != null || typeof record.action_type !== 'string') return ''
  const { action_type: action, action_args: args, round, success } = record
  if (success === false) return 'unsuccessful'
  if (success !== true || !args || typeof args !== 'object' || Array.isArray(args)) return 'unknown'
  if (Object.hasOwn(args, 'seed_transfer') || Object.hasOwn(args, 'propagation')) return 'transfer'
  if (reads.includes(action)) return 'exposure'
  if (action === 'DO_NOTHING') return 'abstained'
  if (!Number.isSafeInteger(round) || round < 0 || !changes.includes(action)) return 'unknown'
  if (round > 0) return 'later'
  if (action === 'CREATE_POST' && typeof args.content === 'string') return 'seed'
  if (action === 'FOLLOW') return 'initial_follow'
  return 'unknown'
}

export function logOrigin(raw, record) {
  try {
    const checked = nativeJson(raw)
    return checked.round === record.round ? actionOrigin(checked) : 'unknown'
  } catch {
    return 'unknown'
  }
}

function postFacts(record, origin) {
  const { agent_id, action_type, action_args, result } = record
  if (!Number.isSafeInteger(agent_id) || agent_id < 0 || Object.hasOwn(record, 'event_type')) return
  if (origin === 'seed' && typeof result === 'string') {
    uniqueJson(result)
    const receipt = nativeJson(result)
    if (receipt?.success === true && receipt.post_id > 0) return { created: receipt.post_id }
  }
  if (origin === 'later' && action_type === 'REPOST' && result === null) {
    const { reposted_id, new_post_id } = action_args
    if (reposted_id > 0 && new_post_id > 0 && reposted_id !== new_post_id) {
      return { reposted: reposted_id, created: new_post_id }
    }
  }
}

// A report can also cite sources and graph passages containing JSON examples.
// The backend verifies the digest on lookup. Keep every displayed fact local
// to that occurrence, without joining on text, matching IDs or record offsets.
export function reviewDetails(ref) {
  if (ref.kind !== 'simulation' || typeof ref.raw_json !== 'string' || ref.raw_json !== ref.text ||
      !['twitter', 'reddit'].includes(ref.platform) || !Number.isSafeInteger(ref.index) ||
      Object.is(ref.index, -0) || ref.index < 0 || ref.index > 9999 ||
      typeof ref.record_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(ref.record_sha256) ||
      ref.id !== ref.reference || ref.reference !== `[[native:${ref.platform}:${ref.index}:${ref.record_sha256}]]`) return
  try {
    uniqueJson(ref.raw_json)
    const record = nativeJson(ref.raw_json)
    if (Object.hasOwn(record, 'platform') && record.platform !== ref.platform) return { origin: 'unknown' }
    if (Object.hasOwn(record, 'event') || Object.hasOwn(record, 'dependencies')) {
      if (!record.event || !Array.isArray(record.dependencies) || Object.hasOwn(record, 'action_type') ||
          (Object.hasOwn(record.event, 'platform') && record.event.platform !== ref.platform)) return { origin: 'unknown' }
      return { origin: activityOrigin(record.event) }
    }
    const origin = actionOrigin(record)
    return { origin, posts: postFacts(record, origin) }
  } catch {
    return { origin: 'unknown' }
  }
}

export function reviewOrigin(ref) {
  return reviewDetails(ref)?.origin ?? ''
}
