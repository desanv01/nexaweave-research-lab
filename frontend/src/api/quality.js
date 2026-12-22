import { WorkbenchError, localOrigin, uniqueJson } from './workbench.js'
import { sha256 } from './sourceLibrary.js'

const metrics = new Set([
  'support_pct', 'contradictions', 'unsupported_claims', 'abstentions', 'recall_pct', 'mrr', 'precision_pct',
  'usable_ms', 'completion_ms', 'delivery_ms', 'peak_mib', 'disk_mib', 'graph_lag_ms', 'connections',
  'calls', 'input_tokens', 'output_tokens', 'estimated_usd', 'held_usd', 'confirmed_usd'
])
const comparisons = new Set(['improved', 'regressed', 'equivalent', 'insufficient', 'unavailable', 'incomplete', 'unsupported'])
const operations = new Set(['search', 'import', 'graph', 'report', 'followup', 'save', 'recovery', 'question', 'replay', 'native'])
const outcomes = new Set(['completed', 'refused', 'failed', 'cancelled', 'timeout', 'uncertain', 'skipped'])
const hash = s => typeof s === 'string' && /^[0-9a-f]{64}$/.test(s)
const revision = s => typeof s === 'string' && /^[0-9a-f]{40}$/.test(s)
const number = (n, max = Number.MAX_SAFE_INTEGER) => n === null || (Number.isFinite(n) && n >= 0 && n <= max)
const requireValid = ok => { if (!ok) throw new WorkbenchError('invalid_reply') }
function exact(item, fields) {
  const keys = fields.split(' ')
  requireValid(item && typeof item === 'object' && !Array.isArray(item) &&
    Object.keys(item).length === keys.length && keys.every(k => Object.hasOwn(item, k)))
}

async function parseSummary(bytes) {
  const envelope = uniqueJson(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
  exact(envelope, 'success data')
  requireValid(envelope.success === true)
  if (envelope.data === null) return null
  exact(envelope.data, 'digest encoded markdown_sha256')
  const { digest, encoded, markdown_sha256 } = envelope.data
  requireValid(typeof encoded === 'string' && hash(markdown_sha256) &&
    await sha256(new TextEncoder().encode(encoded)) === digest)
  const result = uniqueJson(encoded)
  exact(result, 'version workload baseline candidate hardware model profile metrics attempts sample')
  exact(result.sample, 'positive complete_support')
  requireValid(Array.isArray(result.attempts) &&
    Object.values(result.sample).every(n => Number.isSafeInteger(n) && n >= 0 && n <= result.attempts.length) &&
    result.sample.complete_support <= result.sample.positive)
  requireValid(hash(digest) && result.version === 1 && hash(result.workload) && hash(result.hardware) &&
    revision(result.baseline) && revision(result.candidate) &&
    ((result.profile === 'local' && result.model === null) || (result.profile === 'hosted' && result.model === 'deepseek-flash')) &&
    Array.isArray(result.metrics) && result.metrics.length && Array.isArray(result.attempts) &&
    result.attempts.length && result.attempts.length <= 5000)
  const names = new Set()
  for (const row of result.metrics) {
    exact(row, 'name baseline candidate status')
    requireValid(metrics.has(row.name) && !names.has(row.name) && comparisons.has(row.status))
    const max = row.name.endsWith('_pct') ? 100 : row.name === 'mrr' ? 1 : Number.MAX_SAFE_INTEGER
    requireValid(number(row.baseline, max) && number(row.candidate, max))
    if (['improved', 'regressed', 'equivalent'].includes(row.status)) {
      requireValid(row.baseline !== null && row.candidate !== null)
    }
    names.add(row.name)
  }
  const attempts = new Set()
  for (const row of result.attempts) {
    const fields = 'operation attempt status elapsed_ms receipt ranks'
    exact(row, row?.evidence ? fields + ' evidence' : fields)
    if (row.evidence) {
      exact(row.evidence, 'report decisive opposing')
      requireValid(hash(row.evidence.report) && [row.evidence.decisive, row.evidence.opposing].every(v => v === null || hash(v)))
    }
    requireValid(operations.has(row.operation) && outcomes.has(row.status) &&
      Number.isSafeInteger(row.attempt) && row.attempt > 0 && row.attempt <= 2147483647 && number(row.elapsed_ms) &&
      (row.receipt === null || hash(row.receipt)))
    const id = row.operation + '/' + row.attempt
    requireValid(!attempts.has(id))
    attempts.add(id)
    if (row.ranks === null) continue
    exact(row.ranks, 'lexical embedding graph hybrid')
    for (const ranks of Object.values(row.ranks)) {
      requireValid(ranks === null || (Array.isArray(ranks) && ranks.length <= 100 &&
        ranks.every(n => Number.isSafeInteger(n) && n >= 0 && n <= 1000000)))
    }
  }
  return { result, digest, markdown_sha256 }
}

async function readBytes(response) {
  const reader = response.body.getReader()
  const chunks = []
  let length = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    length += value.byteLength
    if (length > 2 * 1024 * 1024) {
      await reader.cancel()
      throw new WorkbenchError('result_too_large')
    }
    chunks.push(value)
  }
  requireValid(length > 0)
  const bytes = new Uint8Array(length)
  let offset = 0
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length }
  return bytes
}

// Keep credentials in the bound reader. The access guard pins the project
// revision and the caller rechecks the active session just before delivery.
export function createQualityReader({ origin, token }, guardedFetch) {
  const url = localOrigin(origin) + '/api/projects/quality'
  return async (signal, format = null, digest = null, markdownHash = null) => {
    requireValid(format === null || (['json', 'markdown'].includes(format) && hash(digest)))
    const mime = format === 'markdown' ? 'text/markdown' : 'application/json'
    const response = await guardedFetch(format ? url + '/' + digest + '/' + format : url, {
      method: 'GET', headers: { Authorization: 'Bearer ' + token, Accept: mime }, signal,
      cache: 'no-store', credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer'
    })
    const headers = response.headers
    if (response.status !== 200 || response.redirected || !hash(headers.get('X-Project-Revision')) ||
        headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== mime || !response.body) {
      await response.body?.cancel()
      throw new WorkbenchError('evidence_unavailable')
    }
    const bytes = await readBytes(response)
    if (!format) return parseSummary(bytes)
    const filename = format === 'markdown' ? 'quality.md' : 'quality.json'
    const disposition = headers.get('Content-Disposition') || ''
    const match = /^attachment;\s*filename=(?:"([^"]+)"|([^\s;]+))$/i.exec(disposition)
    requireValid(match && (match[1] || match[2]) === filename)
    const checksum = headers.get('X-Content-SHA256')
    requireValid(hash(checksum) && checksum === (format === 'json' ? digest : markdownHash) &&
      await sha256(bytes) === checksum)
    if (format === 'markdown') {
      const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
      requireValid(text.includes('\nResult SHA-256: ' + digest + '\n'))
    }
    return { bytes, mime, filename, checksum }
  }
}
