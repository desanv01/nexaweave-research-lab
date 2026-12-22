import { WorkbenchError, uniqueJson } from './workbench.js'
import { canonicalReportJson } from './experimentLab.js'

const check = (ok, code = 'invalid_reply') => { if (!ok) throw new WorkbenchError(code) }
const object = v => v && Object.getPrototypeOf(v) === Object.prototype
const fields = (v, keys) => object(v) && Object.keys(v).length === keys.length && keys.every(k => Object.hasOwn(v, k))
const hash = v => typeof v === 'string' && /^[0-9a-f]{64}$/.test(v)
const uuid = v => typeof v === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(v)
const amount = v => typeof v === 'string' && /^(0|[1-9]\d{0,19})$/.test(v)
const label = v => typeof v === 'string' && !!v && v === v.trim() && [...v].length <= 120 && !/[\x00-\x1f\x7f-\x9f]/.test(v)
const count = (v, lo, hi) => Number.isSafeInteger(v) && v >= lo && v <= hi
const platforms = ['twitter', 'reddit']
const spec = ['seed', 'actors', 'rounds', 'model']
const same = (a, b, keys) => a && b && keys.every(k => a[k] === b[k])
const distinct = entries => new Set(entries).size === entries.length
const options = ['left', 'right', 'language', 'question', 'parent_revision']
export const factors = ['seed', 'population', 'horizon']
export const terminal = m => ['completed', 'failed', 'cancelled'].includes(m.state)
export const nextMember = members => members.find(m => !terminal(m) || m.cleanup_pending ||
  ['reserved', 'held', 'unknown'].includes(m.charge))

export function validDesign(factor, members, ready, models) {
  if (!factors.includes(factor) || !Array.isArray(members) || !count(members.length, 2, 16) ||
      !members.every(m => fields(m, spec) && count(m.seed, 0, 4294967295) &&
        count(m.actors, 2, Math.min(8, ready?.actors?.length)) && count(m.rounds, 1, ready?.options?.max_rounds) &&
        models?.includes(m.model))) return false
  const variable = { seed: ['seed'], population: ['actors', 'seed'], horizon: ['rounds'] }[factor]
  const fixed = spec.filter(key => !variable.includes(key))
  if (!members.every(m => same(m, members[0], fixed))) return false
  const levels = new Set(members.map(m => m[variable[0]]))
  if (factor === 'population') {
    const blocks = new Map()
    for (const m of members) {
      if (!blocks.has(m.seed)) blocks.set(m.seed, [])
      blocks.get(m.seed).push(m.actors)
    }
    if (new Set([...blocks.values()].map(group => group.sort().join())).size !== 1) return false
  }
  return factor === 'seed' || levels.size >= 2
}

function selection(query, members) {
  const { left, right, language, question, parent_revision } = query
  return count(left, 1, members.length) && count(right, 1, members.length) && left !== right &&
    ['en', 'zh', 'ms'].includes(language) && (question === 'summary' ? parent_revision === null :
      ['challenge', 'followup'].includes(question) && hash(parent_revision))
}

export function controlledPayload(query, context = {}, ready, graph) {
  const { action, experiment_id } = query ?? {}
  const { plan, models, summary } = context
  const keys = ['action', 'experiment_id']
  const admit = ok => check(ok, 'invalid_request')
  if (action === 'list') admit(fields(query, ['action']) ||
    fields(query, ['action', 'offset']) && count(query.offset, 0, 1000000))
  else {
    admit(uuid(experiment_id))
    if (action === 'plan') {
      admit(fields(query, [...keys, 'title', 'factor', 'preparation', 'members']) && label(query.title) &&
        fields(query.preparation, ['operation_id', 'plan_sha256']) && ready?.state === 'ready' &&
        ready.display_graph_id === graph && same(ready, query.preparation, ['operation_id', 'plan_sha256']) &&
        validDesign(query.factor, query.members, ready, models))
    } else if (action === 'open') admit(fields(query, keys))
    else {
      admit(plan?.experiment_id === experiment_id)
      if (action === 'read') {
        admit(fields(query, [...keys, 'digest']) && hash(query.digest) &&
          (plan.more_reports === true || plan.reports.some(r => r.digest === query.digest)))
      } else {
        admit(hash(query.revision) && query.revision === plan.revision)
        if (action === 'report') {
          admit(fields(query, [...keys, 'revision', ...options]) && selection(query, plan.members))
          if (query.parent_revision !== null) admit(summary?.question === 'summary' && summary.digest === query.parent_revision &&
            same(summary, query, ['experiment_id', 'left', 'right', 'language']) && summary.plan_revision === plan.revision)
        } else {
          admit(['advance', 'cancel'].includes(action) && fields(query, [...keys, 'revision', 'ordinal']) &&
            count(query.ordinal, action === 'advance' ? 1 : 0, plan.members.length))
          if (action === 'advance') {
            const m = nextMember(plan.members)
            admit(m?.ordinal === query.ordinal && m.state === 'planned' && !m.cancel_requested)
          }
        }
      }
    }
  }
  return JSON.parse(JSON.stringify(query))
}

function planHeader(p) {
  return uuid(p?.experiment_id) && hash(p.revision) && label(p.title)
}

function checkPlan(data, query, { plan, ready, expected }) {
  check(data?.version === 1 && planHeader(data) && data.experiment_id === query.experiment_id && uuid(data.project_id) &&
    count(data.project_revision, 1, Number.MAX_SAFE_INTEGER) && factors.includes(data.factor) &&
    Array.isArray(data.platforms) && data.platforms.length && distinct(data.platforms) &&
    data.platforms.every(v => platforms.includes(v)) && amount(data.ceiling_microusd) &&
    Array.isArray(data.members) && count(data.members.length, 2, 16) && Array.isArray(data.reports))
  if (expected) check(same(expected, data, ['experiment_id', 'title', 'revision']))
  if (query.action === 'plan') {
    check(same(query, data, ['title', 'factor']) && ready.scope.project_id === data.project_id &&
      same(query.preparation, data.preparation, ['operation_id', 'plan_sha256']) &&
      ready.options.platforms.join() === data.platforms.join() &&
      ready.project_revision === data.project_revision && query.members.length === data.members.length &&
      data.members.every((m, i) => same(m, query.members[i], spec)))
  } else if (plan) {
    check(same(plan, data, ['experiment_id', 'project_id', 'project_revision', 'title', 'factor', 'revision', 'ceiling_microusd']) &&
      plan.members.length === data.members.length && data.members.every((m, i) => same(m, plan.members[i],
        [...spec, 'launch_id', 'launch_sha256', 'artifact_sha256', 'replicate', 'ceiling_microusd'])) && plan.platforms.join() === data.platforms.join())
  }
  data.members.forEach((m, i) => {
    check(m?.ordinal === i + 1 && uuid(m.launch_id) && count(m.seed, 0, 4294967295) &&
      hash(m.launch_sha256) && hash(m.artifact_sha256) && count(m.actors, 2, 8) &&
      count(m.rounds, 1, 24) && label(m.model) && amount(m.ceiling_microusd) &&
      count(m.replicate, 1, 16) && typeof m.cancel_requested === 'boolean' && typeof m.cleanup_pending === 'boolean' &&
      ['none', 'unknown', 'reserved', 'held', 'settled', 'released'].includes(m.charge) &&
      ['unknown', 'unavailable', 'pending', 'verified', 'blocked'].includes(m.graph) &&
      (terminal(m) || ['planned', 'queued', 'starting', 'running', 'uncertain'].includes(m.state)))
  })
  check(data.members.reduce((sum, m) => sum + BigInt(m.ceiling_microusd), 0n) === BigInt(data.ceiling_microusd) &&
    distinct(data.members.map(m => m.launch_id)) && distinct(data.reports.map(r => r.digest)) &&
    data.reports.every(r => hash(r.digest) && selection(r, data.members)))
  return data
}

const measured = n => n === null || Number.isFinite(n)
export function checkReport(data, query, plan) {
  const expected = query.action === 'read' ? plan.reports.find(r => r.digest === query.digest) : query
  check(data?.version === 3 && hash(data.digest) && (expected ? same(data, expected, options) : query.action === 'read' && plan.more_reports === true) &&
    same(data, plan, ['experiment_id', 'project_id', 'project_revision', 'factor', 'title']) &&
    data.plan_revision === plan.revision && (query.action !== 'read' || query.digest === data.digest) &&
    selection(data, plan.members) && typeof data.markdown === 'string' && typeof data.answer === 'string' &&
    Array.isArray(data.limits) && data.limits.every(v => typeof v === 'string') &&
    ['unknown', 'mixed', 'increase', 'decrease', 'tie'].includes(data.direction) &&
    Array.isArray(data.roster) && data.roster.length === plan.members.length &&
    data.roster.every((m, i) => same(m, plan.members[i], [...spec, 'ordinal', 'launch_id'])) &&
    object(data.citations) && Array.isArray(data.metrics) && Array.isArray(data.distributions) &&
    Array.isArray(data.platforms) && data.platforms.join() === plan.platforms.join() &&
    Array.isArray(data.pairs) && Array.isArray(data.extensions) && Array.isArray(data.transfers))
  for (const e of Object.values(data.citations)) {
    check(count(e.ordinal, 1, plan.members.length) && plan.platforms.includes(e.platform) &&
      ['inventory', 'recording', 'journal'].includes(e.stream) && hash(e.sha256))
  }
  function citations(ids, ordinal, platform) {
    check(Array.isArray(ids) && distinct(ids) && ids.every(id => typeof id === 'string' &&
      Object.hasOwn(data.citations, id) && data.citations[id].ordinal === ordinal && data.citations[id].platform === platform))
  }
  check(data.metrics.length > 0 && distinct(data.metrics.map(row => row.platform + ':' + row.metric)))
  for (const row of data.metrics) {
    check(plan.platforms.includes(row.platform) && label(row.metric) && label(row.unit) &&
      row.first_round === 1 && row.last_round === Math.min(data.roster[data.left - 1].rounds, data.roster[data.right - 1].rounds) &&
      [row.left, row.right, row.delta].every(measured))
    if (row.left === null || row.right === null || row.delta_reason) check(row.delta === null && label(row.delta_reason))
    else check(row.delta !== null && Math.abs(row.right - row.left - row.delta) <= 1e-9)
    citations(row.left_citations, data.left, row.platform)
    citations(row.right_citations, data.right, row.platform)
  }
  for (const transfer of data.transfers) {
    check(Array.isArray(transfer.occurrences) && transfer.occurrences.every(id =>
      Object.hasOwn(data.citations, id) && data.citations[id].ordinal === transfer.ordinal))
    if (transfer.omitted !== undefined) check(count(transfer.omitted, 1, 20000) && hash(transfer.occurrence_sha256))
  }
  for (const row of data.extensions) citations(row.citations, row.ordinal, row.platform)
  for (const group of [...data.distributions, ...data.pairs]) {
    check(plan.platforms.includes(group.platform) && label(group.metric) && Array.isArray(group.values))
  }
  return data
}

export async function controlledReply(data, query, context = {}, body) {
  if (query.action === 'list') {
    check(Array.isArray(data?.models) && distinct(data.models) && data.models.every(label) &&
      Array.isArray(data.plans) && data.plans.every(planHeader) && distinct(data.plans.map(p => p.experiment_id)))
    return data
  }
  if (!['report', 'read'].includes(query.action)) return checkPlan(data, query, context)
  const report = checkReport(data, query, context.plan)
  const json = await canonicalReportJson(body, report.digest, true)
  return { report, json }
}

export async function verifyControlledFile(bytes, trusted) {
  check(bytes instanceof Uint8Array && bytes.length <= 2097152)
  const raw = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
  const report = uniqueJson(raw)
  check(report.version === 3 && typeof report.markdown === 'string' && report.digest === trusted &&
    await canonicalReportJson(raw, trusted) === raw)
  return report.markdown
}
