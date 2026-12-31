import { h, nextTick, onBeforeUnmount, reactive, shallowRef } from 'vue'
import { readerCopy } from '../../i18n/evidenceReader.js'

import { sha256 as byteDigest } from '../../api/sourceLibrary.js'
export { byteDigest }

export function accessDenied(error) {
  return ['unauthorized', 'origin_denied', 'disconnected', 'tombstoned', 'source_denied'].includes(error?.code)
}

// Receipts contain metadata only. Elapsed times refer to local phases, not
// server internals. Stopping the timer never retries or dispatches a request.
export function useDelivery() {
  const receipt = shallowRef(null)
  let timer
  function reset() {
    clearInterval(timer)
    receipt.value = null
  }
  function begin(phase, name = '') {
    reset()
    const start = performance.now()
    const row = reactive({ phase, name, elapsed: 0, running: true, times: [] })
    receipt.value = row
    let last = start
    const sample = () => {
      const now = performance.now()
      row.elapsed = Math.round(now - start)
      return now
    }
    timer = setInterval(sample, 500)
    const current = () => row === receipt.value && row.running
    function step(next, end = false) {
      if (!current()) return
      const now = sample()
      row.times.push({ phase: row.phase, ms: Math.round(now - last) })
      last = now
      row.phase = next
      if (end) { row.running = false; clearInterval(timer) }
    }
    function finish(phase, file) {
      if (!current()) return
      if (file) Object.assign(row, { name: file.name, size: file.size, sha256: file.sha256 })
      if (phase === 'denied') row.name = ''
      step(phase, true)
    }
    return { current, step, finish, fail: e => finish(accessDenied(e) ? 'denied' : 'interrupted') }
  }
  onBeforeUnmount(reset)
  return { receipt, begin, reset }
}

// Native file selection is the only observation of bytes after a download
// request. Never trust the chosen name, open its contents, or send it back.
export const FileReceipt = {
  props: { row: Object, locale: String, cancellable: Boolean },
  emits: ['cancel'],
  setup(props, { emit }) {
    const verification = shallowRef(null)
    const status = shallowRef(null)
    async function cancel(event) {
      const button = event.currentTarget
      const doc = button.ownerDocument
      const focused = doc.activeElement === button
      emit('cancel')
      await nextTick()
      // The button disappears. Keep keyboard users at the result of their action.
      if (focused && !button.isConnected && doc.activeElement === doc.body) status.value?.focus()
    }
    async function compare(event) {
      const file = event.target.files?.[0]
      event.target.value = ''
      if (!file) return
      const row = props.row
      const job = { row, phase: 'checking' }
      verification.value = job
      let match = false
      try {
        match = file.size === row.size && await byteDigest(await file.arrayBuffer()) === row.sha256
      } catch { /* Unreadable files do not confirm delivery. */ }
      if (verification.value === job) {
        verification.value = { row, phase: match ? 'matching' : 'mismatch' }
      }
    }
    return () => {
      const r = props.row
      if (!r) return null
      const t = readerCopy(props.locale)
      return h('section', { class: 'file-receipt', 'aria-label': t.files,
        style: { marginBlock: '12px', borderInlineStart: '3px solid var(--primary)', paddingInline: '12px', overflowWrap: 'anywhere' } }, [
        h('strong', { ref: status, role: 'status', tabindex: -1 }, t[r.phase]),
        h('span', ' · ' + (r.elapsed / 1000).toFixed(1) + ' ' + t.seconds),
        r.running && h('progress', { 'aria-label': t[r.phase], style: { display: 'block', maxWidth: '100%' } }),
        r.running && r.elapsed >= 10000 && props.cancellable && h('div', [
          h('p', t.slow), h('button', { type: 'button', onClick: cancel }, t.cancel),
        ]),
        r.name && h('div', [r.name, r.size != null ? ' · ' + r.size + ' ' + t.bytes : '']),
        h('details', [h('summary', t.files), ...r.times.map(step => h('div', t[step.phase] + ' · ' + step.ms + ' ms')),
          r.sha256 && h('code', 'SHA-256 · ' + r.sha256)]),
        r.phase === 'requested' && r.sha256 && h('label', [t.verify,
          h('input', { type: 'file', style: { maxWidth: '100%' }, onChange: compare })]),
        verification.value?.row === r && h('p', { role: 'status' }, t[verification.value.phase]),
      ])
    }
  },
}
