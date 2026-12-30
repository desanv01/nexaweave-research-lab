import { WorkbenchError } from './workbench.js'

const amount = value => typeof value === 'string' && /^(?:0|[1-9]\d{0,18})$/.test(value) &&
  BigInt(value) <= 9223372036854775807n
const id = value => typeof value === 'string' && value !== '00000000-0000-0000-0000-000000000000' &&
  /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)
const fields = (v, keys) => v && Object.getPrototypeOf(v) === Object.prototype &&
  Object.keys(v).length === keys.length && keys.every(k => Object.hasOwn(v, k))
const costs = v => ['confirmed', 'calculated'].every(k => v[k] === null || amount(v[k]))
const list = v => Array.isArray(v) && v.length <= 50
const model = v => typeof v === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/.test(v)
const reject = () => { throw new WorkbenchError('invalid_reply') }

export function allowanceRequest(operationId = null) {
  if (operationId !== null && !id(operationId)) throw new WorkbenchError('invalid_request')
  return JSON.stringify(operationId ? { operation_id: operationId } : {})
}

const kinds = ['ingestion', 'preparation', 'native', 'actor', 'report', 'followup']
const categories = ['source', 'ontology', 'instructions', 'profiles', 'conversation', 'question', 'memory', 'simulation', 'report', 'evidence']

function routeOK(route) {
  if (!fields(route, ['role', 'model', 'provider', 'destination', 'categories']) ||
      !list(route.categories) || !route.categories.length || !route.categories.every(k => categories.includes(k))) return false
  if (route.role === 'embedding') return route.destination === 'loopback' && route.provider === 'local' && route.model === 'qwen3-embedding-0.6b-q8'
  return route.role === 'generation' && (
    route.destination === 'hosted' && route.provider === 'deepseek' && route.model === 'deepseek-flash' ||
    route.destination === 'scripted' && route.provider === 'local' && route.model === 'scripted-actor-v1')
}

function validateReview(data, operationId) {
  if (!id(data.project_id) || !Number.isSafeInteger(data.project_revision) || data.project_revision < 1 ||
      !(data.grant_revision === null || typeof data.grant_revision === 'string' && /^[0-9a-f]{64}$/.test(data.grant_revision)) ||
      typeof data.observed_at !== 'string' || !Number.isFinite(Date.parse(data.observed_at)) ||
      !Number.isSafeInteger(data.operation_count) || data.operation_count < data.operations.length ||
      data.operations.length !== (operationId ? 1 : Math.min(50, data.operation_count)) ||
      !fields(data.capabilities, kinds) ||
      data.embedding !== null && (!routeOK(data.embedding) || data.embedding.role !== 'embedding')) reject()
  if (data.capabilities.ingestion?.state === 'verified'
    ? !amount(data.ingestion_initial) || data.ingestion_initial === '0'
    : data.ingestion_initial !== null) reject()
  for (const kind of kinds) {
    const entry = data.capabilities[kind]
    if (!fields(entry, ['state', 'routes']) || !list(entry.routes) ||
        !['verified', 'disabled', 'conflict', 'unverified'].includes(entry.state)) reject()
    const routes = entry.routes
    if (entry.state !== 'verified') {
      if (routes.length) reject()
    } else if (!routes.every(routeOK) || routes[0]?.role !== 'generation' ||
      (routes[0].destination === 'scripted' && kind !== 'actor') ||
      (kind === 'ingestion' ? routes.length !== 2 || routes[1].role !== 'embedding' : routes.length !== 1)) reject()
  }
}

function validateAmounts(op) {
  const amounts = ['accounted', 'reserved', 'uncertain', 'released']
  if (!(op.kind === null || kinds.includes(op.kind)) || typeof op.closed !== 'boolean' ||
      !Number.isSafeInteger(op.request_count) || op.requests.length !== Math.min(op.request_count, 50) ||
      !amounts.every(k => amount(op[k])) || amounts.reduce((sum, k) => sum + BigInt(op[k]), 0n) !== BigInt(op.ceiling) ||
      !(op.sent_maximum === null || amount(op.sent_maximum) && BigInt(op.sent_maximum) <= BigInt(op.ceiling)) ||
      !['fixed', 'derived', 'unknown'].includes(op.initial_source) || !list(op.changes) ||
      (op.initial_source === 'unknown' ? op.initial !== null : !amount(op.initial)) ||
      (op.initial_source === 'derived' ? op.kind !== 'ingestion' : op.changes.length > 0)) reject()
  let last = op.initial
  const seen = new Set()
  for (const step of op.changes) {
    if (!fields(step, ['call_id', 'before', 'after']) || step.before !== last || !amount(step.after) ||
        BigInt(step.after) <= BigInt(last) || seen.has(step.call_id) || !op.requests.some(c => c.call_id === step.call_id)) reject()
    seen.add(step.call_id)
    last = step.after
  }
  if (last !== null && last !== op.ceiling) reject()
  if (op.request_count === op.requests.length) {
    for (const key of ['confirmed', 'calculated']) {
      const values = op.requests.filter(c => c[key] !== null)
      if ((values.length ? String(values.reduce((sum, c) => sum + BigInt(c[key]), 0n)) : null) !== op[key]) reject()
    }
  }
}

export function reviewState(data, kind, modelLabel) {
  const entry = data?.capabilities?.[kind]
  if (!entry || !data.grant_revision) return 'unverified'
  if (entry.state !== 'verified') return entry.state
  return modelLabel && entry.routes[0].model !== modelLabel ? 'conflict' : 'verified'
}

export function validateAllowance(value, operationId = null) {
  const totals = ['cap', 'available', 'accounted', 'reserved', 'uncertain']
  const keys = ['schema_version', 'currency', ...totals, 'confirmed', 'calculated', 'operations']
  const detailed = value?.schema_version === 2
  if (detailed) keys.push('ingestion_initial', 'project_id', 'grant_revision', 'project_revision', 'observed_at', 'operation_count', 'capabilities', 'embedding')
  if (!detailed && value && Object.hasOwn(value, 'routing')) {
    const route = value.routing
    if (!fields(route, ['destination', 'model']) ||
        !['hosted', 'loopback', 'mixed', 'unknown'].includes(route.destination) ||
        !(route.model === null || model(route.model))) reject()
    keys.push('routing')
  }
  if (!fields(value, keys) ||
      !detailed && value.schema_version !== 1 || value.currency !== 'USD' || !costs(value) || !list(value.operations) ||
      !totals.slice(2).every(k => amount(value[k]))) reject()
  if (value.cap !== null || value.available !== null) {
    if (!amount(value.cap) || !amount(value.available) ||
        totals.slice(1).reduce((sum, k) => sum + BigInt(value[k]), 0n) !== BigInt(value.cap)) reject()
  }
  if (detailed) validateReview(value, operationId)
  const extra = detailed ? ['kind', 'closed', 'initial', 'initial_source', 'changes', 'sent_maximum', 'request_count', 'accounted', 'reserved', 'uncertain', 'released'] : []
  const operations = new Set(), calls = new Set()
  for (const op of value.operations) {
    if (!fields(op, ['operation_id', 'ceiling', 'state', 'confirmed', 'calculated', 'requests', ...extra]) ||
        !id(op.operation_id) || operations.has(op.operation_id) ||
        operationId !== null && op.operation_id !== operationId ||
        !['reserved', 'started', 'uncertain', 'released', 'settled'].includes(op.state) ||
        !amount(op.ceiling) || !costs(op) || !list(op.requests)) reject()
    operations.add(op.operation_id)
    for (const call of op.requests) {
      if (!fields(call, ['call_id', 'role', 'model', 'state', 'maximum', 'confirmed', 'calculated', ...(detailed ? ['provider', 'destination'] : [])]) ||
          !id(call.call_id) || calls.has(call.call_id) || !amount(call.maximum) || !costs(call) ||
          !['generation', 'embedding', 'reranking', 'vision'].includes(call.role) ||
          !model(call.model) ||
          !['reserved', 'possible', 'sent', 'uncertain', 'charged', 'released', 'settled'].includes(call.state)) reject()
      if (detailed && !(call.destination === 'unknown' && call.provider === null ||
        call.destination === 'loopback' && call.provider === 'local' && call.role === 'embedding' && call.model === 'qwen3-embedding-0.6b-q8' ||
        call.destination === 'scripted' && call.provider === 'local' && call.role === 'generation' && call.model === 'scripted-actor-v1' ||
        call.destination === 'hosted' && call.provider === 'deepseek' && call.model === 'deepseek-flash' && call.role === 'generation')) reject()
      calls.add(call.call_id)
    }
    if (detailed) validateAmounts(op)
  }
  if (detailed && !operationId && value.operation_count === value.operations.length) {
    for (const k of ['accounted', 'reserved', 'uncertain', 'confirmed', 'calculated']) {
      if (value.operations.reduce((sum, op) => sum + BigInt(op[k] || 0), 0n) !== BigInt(value[k] || 0)) reject()
    }
  }
  return value
}

// Keep the six fractional digits exact even above Number.MAX_SAFE_INTEGER.
export function displayUSD(micro, locale) {
  if (micro == null || typeof micro === 'number' && !Number.isSafeInteger(micro) || !amount(String(micro))) return null
  const n = BigInt(micro)
  return new Intl.NumberFormat(locale, { style: 'currency', currency: 'USD', currencyDisplay: 'code',
    minimumFractionDigits: 6, maximumFractionDigits: 6 }).formatToParts(n / 1000000n)
    .map(p => p.type === 'fraction' ? String(n % 1000000n).padStart(6, '0') : p.value).join('')
}

// A local what-if only. The server alone authorizes or changes an allowance.
export function parseUSD(value) {
  if (typeof value !== 'string' || !/^(?:0|[1-9]\d{0,12})(?:\.\d{1,6})?$/.test(value)) return null
  const [whole, fraction = ''] = value.split('.')
  const micro = String(BigInt(whole) * 1000000n + BigInt(fraction.padEnd(6, '0')))
  return amount(micro) ? micro : null
}

export function projection(copy, locale, available, value) {
  if (available == null || displayUSD(value, locale) === null) return copy.after + ' · ' + copy.unknown
  const remaining = BigInt(available) - BigInt(value)
  return (remaining < 0n ? copy.short : copy.after) + ' · ' + displayUSD(remaining < 0n ? -remaining : remaining, locale)
}
