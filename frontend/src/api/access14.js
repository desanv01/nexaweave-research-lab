// Only the loopback research client owns these credentials. Never persist them.
import { nextTick, ref } from 'vue'
import { WorkbenchError, displayId, localOrigin, uniqueJson } from './workbench.js'

const fingerprint = /^[0-9a-f]{64}$/
const projectId = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/
const fail = code => { throw new WorkbenchError(code) }

async function resolve({ origin, token, signal, revision }, create) {
  localOrigin(origin)
  if (typeof token !== 'string' || !/^[\x21-\x7e]{1,505}$/.test(token) ||
      (create && !fingerprint.test(revision))) fail('invalid_connection')
  const controller = new AbortController()
  const cancel = () => controller.abort()
  if (signal?.aborted) fail('cancelled')
  signal?.addEventListener('abort', cancel, { once: true })
  const timeout = setTimeout(cancel, 15000)
  try {
    const reply = await globalThis.fetch(origin + '/api/projects/' + (create ? 'initialize' : 'binding'), {
      headers: { Authorization: 'Bearer ' + token, ...(create ? { 'Content-Type': 'application/json' } : {}) },
      method: create ? 'POST' : 'GET', body: create ? JSON.stringify({ revision }) : undefined,
      credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer', signal: controller.signal
    })
    if (!reply.ok) {
      await reply.body?.cancel()
      fail(({ 401: 'unauthorized', 403: 'source_denied', 409: 'conflict', 410: 'tombstoned' })[reply.status] || 'evidence_unavailable')
    }
    if (!/^application\/json(?:;|$)/i.test(reply.headers.get('content-type')) || !reply.body) fail('invalid_reply')
    const reader = reply.body.getReader()
    const decoder = new TextDecoder('utf-8', { fatal: true })
    let bytes = 0, raw = ''
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      bytes += value.byteLength
      if (bytes > 2048) { await reader.cancel(); fail('invalid_reply') }
      raw += decoder.decode(value, { stream: true })
    }
    const result = uniqueJson(raw + decoder.decode())
    const data = result?.data
    if (result?.success !== true || !data || Object.keys(data).sort().join() !== 'can_initialize,graph_id,mode,project_id,revision' ||
        !['graphiti_readonly', 'research_local'].includes(data.mode) ||
        !projectId.test(data.project_id) || !fingerprint.test(data.revision) ||
        data.revision !== reply.headers.get('X-Project-Revision') ||
        typeof data.can_initialize !== 'boolean' || (data.can_initialize && data.mode !== 'research_local') ||
        (create && (data.revision !== revision || data.can_initialize))) fail('invalid_reply')
    displayId(data.graph_id)
    if (controller.signal.aborted) fail('cancelled')
    return data
  } catch (error) {
    if (error instanceof WorkbenchError) throw error
    fail(signal?.aborted ? 'cancelled' : controller.signal.aborted ? 'timeout' : 'evidence_unavailable')
  } finally {
    clearTimeout(timeout)
    signal?.removeEventListener('abort', cancel)
  }
}

export const discoverProject = options => resolve(options, false)
export const initializeProject = options => resolve(options, true)

// There is one mounted Workbench. Retiring its session invalidates any pending
// download, even if a different project has been opened in the meantime.
let active = null
export function saveBytes(bytes, mime, filename) {
  const url = URL.createObjectURL(new Blob([bytes], { type: mime }))
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.click()
  } finally { setTimeout(() => URL.revokeObjectURL(url), 0) }
}

export async function mayDeliver() {
  const owner = active
  if (!owner) return false
  return await owner.check() && owner === active
}

export function createAccessGuard({ denied }) {
  const hidden = ref(false)
  const mode = ref(null)
  let current, observed, channel, timer, listeners, checking, focus
  let sequence = 0
  function clear() {
    if (active === current) active = null
    sequence++
    current = checking = observed = focus = null
    mode.value = null
    listeners?.abort()
    clearTimeout(timer)
    channel?.close()
    channel = null
    hidden.value = false
  }
  function invalidate(owner, code, notify = true) {
    if (!owner || owner !== current) return
    if (notify) channel?.postMessage('recheck')
    clear()
    denied(code)
  }
  function schedule(owner) {
    clearTimeout(timer)
    if (document.hidden || current !== owner) return
    timer = setTimeout(() => {
      if (current !== owner) return
      const prior = checking
      refresh()
      // Only a scheduled renewal may supersede a pending delivery check.
      // Keep the workbench concealed until the fresh binding succeeds.
      if (prior && checking) owner.renewal = { prior, next: checking, ticket: sequence }
    }, 60000)
  }
  function conceal() {
    if (!current) return
    current.renewal = null
    if (!hidden.value && document.activeElement && document.activeElement !== document.body) {
      const element = document.activeElement
      focus = { element, start: element.selectionStart, end: element.selectionEnd }
    }
    sequence++
    checking = null
    hidden.value = true
    clearTimeout(timer)
  }
  function refresh() {
    if (!current) return
    conceal()
    if (!document.hidden) void current.check()
  }
  function bind({ origin, graph, token, revision, inspectOnly = false }) {
    const received = observed?.origin === origin && observed.graph === graph ? observed : null
    clear()
    listeners = new window.AbortController()
    mode.value = received?.mode
    const owner = { origin, graph, token, revision: revision || received?.revision, check, inspectOnly }
    current = active = owner
    // A standalone package preview only reads bytes supplied by its caller.
    // Promote to a checked session before the first store-backed operation.
    if (inspectOnly) return
    function listen(target, event, callback) {
      target.addEventListener(event, callback, { signal: listeners.signal })
    }
    listen(window, 'pagehide', conceal)
    // The browser can lose its connection while a server-side operation
    // is still running. Hide protected content until a fresh binding arrives.
    listen(window, 'offline', conceal)
    for (const name of ['pageshow', 'online', 'focus']) listen(window, name, refresh)
    listen(document, 'visibilitychange', refresh)
    try {
      channel = new window.BroadcastChannel('nexaweave-access')
      channel.onmessage = event => { if (event.data === 'recheck') refresh() }
    } catch { /* Focus and expiry checks remain active. */ }
    schedule(owner)
    function check() {
      if (current !== owner || document.hidden) return Promise.resolve(false)
      if (checking) return checking
      const ticket = ++sequence
      const request = discoverProject({ origin, token, signal: listeners.signal }).then(data => {
        if (owner !== current || document.hidden) return false
        if (sequence !== ticket) {
          const renewal = owner.renewal
          if (renewal?.prior !== request || renewal.ticket !== sequence ||
              data.graph_id !== graph || data.can_initialize || data.revision !== owner.revision) return false
          return renewal.next.then(ok => ok && owner === current && !document.hidden &&
            renewal === owner.renewal && renewal.ticket === sequence)
        }
        if (data.graph_id !== graph || data.can_initialize || (owner.revision && data.revision !== owner.revision)) {
          invalidate(owner, 'source_denied')
          return false
        }
        owner.revision = data.revision
        mode.value = data.mode
        if (document.hidden) return false
        hidden.value = false
        const saved = focus
        focus = null
        if (saved) nextTick(() => {
          if (owner !== current || hidden.value || !saved.element.isConnected ||
              document.activeElement !== document.body) return
          saved.element.focus({ preventScroll: true })
          if (saved.start != null) saved.element.setSelectionRange(saved.start, saved.end)
        })
        schedule(owner)
        return true
      }).catch(error => {
        if (sequence === ticket) invalidate(owner, error.code || 'evidence_unavailable')
        return false
      }).finally(() => { if (owner === current && sequence === ticket) checking = null })
      checking = request
      return request
    }
  }
  async function guardedFetch(url, options) {
    let owner = current
    if (owner?.inspectOnly && url !== owner.origin + '/api/transfer/inspect/' + owner.graph) {
      const grant = await discoverProject({ ...owner, signal: listeners.signal })
      if (owner !== current) fail('cancelled')
      if (grant.can_initialize || grant.mode !== 'research_local' || grant.graph_id !== owner.graph) {
        invalidate(owner, 'source_denied')
        fail('source_denied')
      }
      bind({ ...owner, inspectOnly: false, revision: grant.revision })
      owner = current
    }
    const headers = new Headers(options.headers)
    if (owner) {
      if (!url.startsWith(owner.origin + '/api/') || headers.get('Authorization') !== 'Bearer ' + owner.token) fail('invalid_connection')
      if (owner.revision) headers.set('X-Project-Revision', owner.revision)
    }
    const response = await globalThis.fetch(url, owner?.revision ? { ...options, headers } : options)
    const revision = response.headers?.get?.('X-Project-Revision')
    if (!owner) {
      const graph = url.match(/^(.*)\/api\/graph\/data\/([\w-]+)$/)
      if (graph && response.ok && fingerprint.test(revision)) {
        observed = { origin: graph[1], graph: graph[2], revision, mode: response.headers.get('X-Project-Mode') }
      }
      return response
    }
    // Only the bodyless project allowance query is safe to repeat here.
    // Never repeat an operation on a lost reply. Revalidate the exact
    // binding behind a concealed view before sending the read again.
    if (owner === current && owner.revision && response.status === 503 && !revision &&
        url === owner.origin + '/api/operations/' + owner.graph + '/allowance' &&
        options.method === 'POST' && options.body === '{}' && !options.signal?.aborted) {
      conceal()
      await response.body?.cancel()
      if (owner !== current || !await owner.check() || owner !== current ||
          hidden.value || options.signal?.aborted) fail('cancelled')
      const second = await globalThis.fetch(url, { ...options, headers })
      if (owner === current && second.headers.get('X-Project-Revision') === owner.revision &&
          ![401, 403, 410].includes(second.status)) return second
      await second.body?.cancel()
      invalidate(owner, second.status === 503 ? 'evidence_unavailable' : 'source_denied')
      fail('source_denied')
    }
    // A model-disabled 403 is an operation outcome. A successful admission
    // still carries its revision. Let the operation reconcile its own result.
    if (owner !== current || [401, 410].includes(response.status) ||
        (owner.revision && response.status === 403 && !revision) ||
        (owner.revision && (response.ok || revision) && revision !== owner.revision) ||
        (owner.revision && response.status === 503 && !revision)) {
      invalidate(owner, response.status === 401 ? 'unauthorized' : response.status === 403 && !owner.revision ? 'origin_denied' : 'source_denied')
      await response.body?.cancel()
      fail('source_denied')
    }
    return response
  }
  return { bind, clear, hidden, mode, fetch: guardedFetch }
}
