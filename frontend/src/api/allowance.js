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

export function validateAllowance(value, operationId = null) {
  const totals = ['cap', 'available', 'accounted', 'reserved', 'uncertain']
  const keys = ['schema_version', 'currency', ...totals, 'confirmed', 'calculated', 'operations']
  if (value && Object.hasOwn(value, 'routing')) {
    const route = value.routing
    if (!fields(route, ['destination', 'model']) ||
        !['hosted', 'loopback', 'mixed', 'unknown'].includes(route.destination) ||
        !(route.model === null || model(route.model))) reject()
    keys.push('routing')
  }
  if (!fields(value, keys) ||
      value.schema_version !== 1 || value.currency !== 'USD' || !costs(value) || !list(value.operations) ||
      !totals.slice(2).every(k => amount(value[k]))) reject()
  if (value.cap !== null || value.available !== null) {
    if (!amount(value.cap) || !amount(value.available) ||
        totals.slice(1).reduce((sum, k) => sum + BigInt(value[k]), 0n) !== BigInt(value.cap)) reject()
  }
  const operations = new Set(), calls = new Set()
  for (const op of value.operations) {
    if (!fields(op, ['operation_id', 'ceiling', 'state', 'confirmed', 'calculated', 'requests']) ||
        !id(op.operation_id) || operations.has(op.operation_id) ||
        operationId !== null && op.operation_id !== operationId ||
        !['reserved', 'started', 'uncertain', 'released', 'settled'].includes(op.state) ||
        !amount(op.ceiling) || !costs(op) || !list(op.requests)) reject()
    operations.add(op.operation_id)
    for (const call of op.requests) {
      if (!fields(call, ['call_id', 'role', 'model', 'state', 'maximum', 'confirmed', 'calculated']) ||
          !id(call.call_id) || calls.has(call.call_id) || !amount(call.maximum) || !costs(call) ||
          !['generation', 'embedding', 'reranking', 'vision'].includes(call.role) ||
          !model(call.model) ||
          !['reserved', 'possible', 'sent', 'uncertain', 'charged', 'released', 'settled'].includes(call.state)) reject()
      calls.add(call.call_id)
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
