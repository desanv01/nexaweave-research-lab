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

// The original action log has no journal kind. Delayed copies can arrive
// after round zero. An action label, actor name or post text alone is insufficient.
export function logOrigin(raw, record) {
  if (['bridge_feed', 'propagation_feed'].includes(record.event_type)) return 'exposure'
  if (record.event_type != null || typeof record.action_type !== 'string') return ''
  const { action_type: action, action_args: args, round, success } = record
  if (success === false) return 'unsuccessful'
  if (success !== true || !args || typeof args !== 'object' || Array.isArray(args)) return 'unknown'
  if (Object.hasOwn(args, 'seed_transfer') || Object.hasOwn(args, 'propagation')) return 'transfer'
  if (reads.includes(action)) return 'exposure'
  if (action === 'DO_NOTHING') return 'abstained'
  if (!Number.isSafeInteger(round) || round < 0 || !changes.includes(action)) return 'unknown'
  // Reject numeric spellings that could round or underflow to a different round.
  const checked = JSON.parse(raw, (key, value, context) =>
    key === 'round' && context?.source !== String(round) ? null : value)
  if (checked.round !== round) return 'unknown'
  if (round > 0) return 'later'
  if (action === 'CREATE_POST' && typeof args.content === 'string') return 'seed'
  if (action === 'FOLLOW') return 'initial_follow'
  return 'unknown'
}

// A report can also cite sources and graph passages containing JSON examples.
// Only interpret the literal native excerpt associated with this exact citation.
export function reviewOrigin(ref) {
  if (ref.kind !== 'simulation' || typeof ref.raw_json !== 'string' || ref.raw_json !== ref.text ||
      ref.id !== ref.reference || ref.reference !== `[[native:${ref.platform}:${ref.index}:${ref.record_sha256}]]`) return ''
  try {
    const record = uniqueJson(ref.raw_json)
    if (record.event && Array.isArray(record.dependencies)) return activityOrigin(record.event)
    return logOrigin(ref.raw_json, record)
  } catch {
    return 'unknown'
  }
}
