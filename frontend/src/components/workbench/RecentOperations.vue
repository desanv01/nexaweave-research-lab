<script setup>
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { filters, allowsVisit, validOperationId, sameOperation } from '../../api/recentOperations.js'
import { workspaceCopyFor } from '../../i18n/workspace.js'
import { theme, themes, saveTheme } from '../../store/workspaceTheme.js'
import { observableNativeLaunch } from '../../api/nativeLaunch.js'
import { operationsCopyFor } from '../../i18n/recentOperations.js'

const props = defineProps({
  active: { type: Boolean, default: true },
  graph: { type: String, required: true }, methods: { type: Object, required: true },
  locale: { type: String, default: 'en' }, busy: Boolean, resetVersion: Number, context: Object,
})
const emit = defineEmits(['close', 'preparation', 'run'])
const ui = computed(() => workspaceCopyFor(props.locale))
const refreshed = ref(null)
const pagingSelections = new Map()
function focusRecord() {
  if (pending.value || needsRefresh) heading.value?.focus()
  else if (detail.value && selected.value) inspector.value?.focus()
  else (panel.value?.querySelector('.operation-row[aria-current=true]') || heading.value)?.focus()
}
defineExpose({ focusRecord })
const copy = computed(() => operationsCopyFor(props.locale))
const rows = shallowRef([]), chosen = shallowRef(null), proof = shallowRef(null)
const filter = ref('all'), search = ref(''), order = ref('newest'), manual = ref(false), lookup = ref(''), exactId = ref('')
const cursors = ref([null]), next = ref(null), pending = ref(false), error = ref(''), message = ref(''), stale = ref(false)
const slowRead = ref(false)
const progress = computed(() => slowRead.value ? copy.value.slow : copy.value.loading)
const detail = ref(false), returned = ref(false), width = ref(40)
const panel = ref(null), heading = ref(null), inspector = ref(null), idField = ref(null), feedback = ref(null)
const dialog = ref(null), confirmTarget = shallowRef(null)
const nativeDialog = ref(null), nativeTarget = shallowRef(null)
let resolveNative = null, reviewingNative = false
const locked = computed(() => pending.value || props.busy)
const fields = ['work', 'delivery', 'charge', 'cleanup']
const icons = {
  ingestion: 'M8 6a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M22 6a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M15 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M8 6h8M6.5 9l4 6M17.5 9l-4 6',
  source: 'M5 3h9l5 5v13H5z M14 3v6h5 M8 13h8M8 17h6',
  preparation: 'M3 6h6m4 0h8M3 18h10m4 0h4M3 12h2m4 0h12M9 4h4v4H9zM5 10h4v4H5zM13 16h4v4h-4z',
  native: 'M3 4h18v16H3zM3 10h18M10 10v10',
  report: 'M3 4q5-2 9 1 4-3 9-1v15q-5-2-9 1-4-3-9-1zM12 5v15',
  followup: 'M3 4h18v13H9l-5 4v-4H3zM7 9h10M7 13h6',
}
const keyOf = row => row.kind + '-' + row.operation_id
const date = computed(() => new Intl.DateTimeFormat(props.locale, { dateStyle: 'medium', timeStyle: 'short' }))
const stamp = row => row.updated_at ? date.value.format(new Date(row.updated_at)) : copy.value.states.unknown
const visible = computed(() => {
  const term = search.value.trim().toLowerCase()
  return rows.value.filter(row => [row.operation_id, copy.value.kinds[row.kind], row.kind,
    ...fields.map(key => copy.value.states[row[key]])].some(text => text.toLowerCase().includes(term)))
    .sort((a, b) => !a.updated_at ? Number(!!b.updated_at) : !b.updated_at ? -1 :
      (Date.parse(b.updated_at) - Date.parse(a.updated_at)) * (order.value === 'oldest' ? -1 : 1))
})
const selected = computed(() => visible.value.find(row => sameOperation(row, chosen.value)))
const tone = state => ['completed', 'verified', 'closed', 'settled', 'released', 'ready'].includes(state) ? 'ok'
  : state === 'failed' ? 'bad' : ['unknown', 'reply_missing', 'held', 'pending', 'cancel_requested', 'stopping'].includes(state) ? 'warn' : 'normal'
function reason(row) {
  if (['failed', 'cancelled'].includes(row.work)) return row.work
  if (row.delivery === 'reply_missing') return 'lost'
  if (row.work === 'cancel_requested') return 'cancelling'
  if (row.charge === 'held') return 'held'
  if (['pending', 'stopping'].includes(row.cleanup)) return 'cleanup'
  if (fields.some(key => row[key] === 'unknown')) return 'unknown'
  return ['running', 'queued', 'starting'].includes(row.work) ? 'active' : 'done'
}
const actions = computed(() => selected.value ? Object.keys(copy.value.actions).filter(action =>
  selected.value.actions.includes(action) && (action === 'check' || (!stale.value && allowsVisit(selected.value, action)))) : [])
let owner = null
let readingList = false, slowTimer
function finishRead() {
  readingList = false
  clearTimeout(slowTimer)
  slowRead.value = false
}
function retire() {
  finishRead()
  owner?.abort()
  reviewingNative = false
  dismissNative()
  owner = null
  pending.value = false
  confirmTarget.value = null
  if (dialog.value?.open) dialog.value.close()
  proof.value = null
  returned.value = false
}
let needsRefresh = true
function reset() {
  needsRefresh = true
  retire()
  rows.value = []
  refreshed.value = null
  pagingSelections.clear()
  chosen.value = next.value = null
  cursors.value = [null]
  filter.value = 'all'
  lookup.value = exactId.value = search.value = message.value = error.value = ''
  stale.value = manual.value = detail.value = false
}
function refreshIfNeeded() {
  if (!needsRefresh || !props.active || locked.value || document.visibilityState === 'hidden') return
  needsRefresh = false
  void load(cursors.value, filter.value, exactId.value, true)
}
// History stays mounted between stages. Only a list request may be
// resumed. An Open action can itself hide this panel to deliver a record.
watch(() => props.active, active => {
  if (active || !readingList) return
  needsRefresh = true
  retire()
  stale.value = true
  message.value = 'interrupted'
}, { flush: 'sync' })
watch([() => props.graph, () => props.context, () => props.resetVersion], () => {
  reset()
  nextTick(refreshIfNeeded)
}, { flush: 'sync' })
watch([() => props.active, locked], refreshIfNeeded, { flush: 'post' })
watch(() => props.busy, busy => {
  if (busy && reviewingNative) {
    retire()
    stale.value = true
    message.value = ''
    error.value = 'cancelUnconfirmed'
  }
}, { flush: 'sync' })
function hidePrivateHistory() {
  if (document.visibilityState === 'hidden') {
    reset()
    message.value = 'stale'
  } else refreshIfNeeded()
}
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', hidePrivateHistory)
  reset()
  needsRefresh = false
})
onMounted(() => {
  document.addEventListener('visibilitychange', hidePrivateHistory)
  if (props.active) heading.value?.focus()
  refreshIfNeeded()
})
function select(row, expanded = true) {
  if (pending.value) return
  proof.value = null
  chosen.value = row
  detail.value = !!row && expanded
  returned.value = false
  if (detail.value) nextTick(() => inspector.value?.focus())
}
watch(search, () => {
  if (!selected.value) select(visible.value[0] || null, false)
}, { flush: 'sync' })
async function back() {
  detail.value = false
  returned.value = false
  await nextTick()
  const node = panel.value?.querySelector('.operation-row[aria-current=true]') || heading.value
  node?.focus()
}
function failure(code) {
  if (code === 'cancel_unconfirmed') return 'cancelUnconfirmed'
  if (['unauthorized', 'origin_denied', 'disconnected'].includes(code)) return 'denied'
  if (['conflict', 'tombstoned'].includes(code)) return 'conflict'
  if (code === 'cancelled') return 'interrupted'
  if (['deadline', 'timeout'].includes(code)) return 'timedOut'
  if (code === 'transport_failure') return 'offline'
  if (code === 'not_found') return 'missing'
  if (code === 'unsupported') return code
  if (['busy', 'invalid_request', 'unavailable'].includes(code)) return 'unavailable'
  return 'invalidReply'
}
const spending = useAllowanceGate('native')
async function run(task, { refreshCosts = false, list = false } = {}) {
  if (locked.value) return
  retire()
  const controller = new AbortController()
  owner = controller
  const current = () => owner === controller && !controller.signal.aborted
  error.value = message.value = ''
  pending.value = true
  if (list) {
    readingList = true
    slowTimer = setTimeout(() => { if (current()) slowRead.value = true }, 3000)
  }
  try {
    await task(controller.signal, current)
  } catch (e) {
    if (!current()) return
    error.value = failure(e?.code)
    proof.value = null
    stale.value = true
    if (!['offline', 'timedOut', 'interrupted', 'unavailable', 'unconfirmed', 'cancelUnconfirmed'].includes(error.value)) {
      rows.value = []; next.value = chosen.value = null; detail.value = false
      refreshed.value = null
      pagingSelections.clear()
    }
  } finally {
    if (current()) {
      finishRead()
      pending.value = false
      if (refreshCosts) spending.refresh()
      await nextTick()
      if (current() && props.active && (error.value || document.activeElement === document.body)) feedback.value?.focus()
    }
  }
}
function load(stack = [null], scope = filter.value, id = '', preserve = false) {
  if (!props.active || locked.value || document.visibilityState === 'hidden') return
  const cursor = stack.at(-1)
  const paging = !id && !exactId.value && scope === filter.value
  if (paging && selected.value) pagingSelections.set(cursors.value.at(-1), selected.value)
  const prior = preserve ? selected.value : paging && pagingSelections.get(cursor)
  const query = id ? { operation_id: id } : { filter: scope, limit: 20, ...(cursor ? { cursor } : {}) }
  return run(async (signal, current) => {
    const data = await props.methods.recent(query, { signal })
    if (!current()) return
    if (data.next_cursor && stack.includes(data.next_cursor)) throw { code: 'invalid_reply' }
    filter.value = scope
    cursors.value = stack
    exactId.value = id
    next.value = data.next_cursor
    rows.value = data.items
    refreshed.value = new Date()
    if (!paging) pagingSelections.clear()
    if (!preserve && !paging) search.value = ''
    const match = prior && visible.value.find(item => sameOperation(item, prior))
    chosen.value = match || (preserve && prior ? null : visible.value[0] || null)
    detail.value = !!(match && detail.value || id && chosen.value && data.items.length === 1)
    stale.value = false
    message.value = preserve && prior && !match ? 'missing' : id && !data.items.length ? 'missing' : 'loaded'
    if (id && detail.value) {
      await nextTick()
      if (current()) inspector.value?.focus()
    }
  }, { list: true })
}
function find() {
  const id = lookup.value.trim()
  if (!validOperationId(id)) { idField.value?.focus(); error.value = 'invalid'; return }
  return load([null], 'all', id)
}
async function toggleLookup() {
  manual.value = !manual.value
  await nextTick()
  if (manual.value) idField.value?.focus()
}
function replace(row) {
  rows.value = rows.value.map(old => sameOperation(old, row) ? row : old)
  chosen.value = row
  stale.value = false
}
function perform(action, target = selected.value) {
  if (!target || !sameOperation(target, selected.value) || !actions.value.includes(action)) return
  return run(async (signal, current) => {
    const row = await props.methods.verify(target, action, signal)
    if (!current()) return
    replace(row)
    message.value = 'checked'
    if (action === 'check') return
    if (action === 'retry_cleanup') {
      try {
        const updated = await props.methods.cleanup(row, signal)
        if (current()) { replace(updated); message.value = 'cleaned' }
      } catch (e) {
        if (current() && !['denied', 'conflict', 'missing'].includes(failure(e?.code))) {
          stale.value = true; error.value = 'unconfirmed'; return
        }
        throw e
      }
      return
    }
    if (row.kind === 'native' && action === 'cancel') {
      if (props.busy || !sameOperation(row, selected.value)) throw { code: 'conflict' }
      reviewingNative = true
      try {
        const updated = await props.methods.cancelNative(row, signal, async review => {
          if (!current() || props.busy || !sameOperation(row, selected.value) ||
              review.operation_id !== row.operation_id || review.fingerprint !== row.fingerprint) return false
          nativeTarget.value = review
          await nextTick()
          if (!current() || !nativeDialog.value) return false
          nativeDialog.value.showModal()
          return new Promise(resolve => { resolveNative = resolve })
        })
        if (current() && updated) {
          replace(updated)
          message.value = updated.work === 'cancelled' ? 'cancelledRun' : 'cancelSent'
        }
      } finally {
        if (current()) {
          reviewingNative = false
          dismissNative()
          await nextTick()
          if (current()) feedback.value?.focus()
        }
      }
      return
    }
    if (['preparation', 'native'].includes(row.kind)) {
      const value = await props.methods.status(row, action, signal)
      if (!current()) return
      if (action === 'open') {
        proof.value = value
        message.value = 'opened'
        if (row.kind === 'preparation') emit('preparation', value.preparation)
        else emit('run')
        return
      }
    } else {
      const visited = await props.methods.visit(row, action, current, null, signal)
      if (!current()) return
      if (!visited) throw { code: 'unavailable' }
      returned.value = true
      message.value = 'opened'
    }
    if (['reconcile', 'verify_graph'].includes(action)) {
      const updated = await props.methods.verify(row, 'check', signal)
      if (current()) replace(updated)
    }
  }, { refreshCosts: target.kind !== 'source' && ['check', 'cancel', 'reconcile', 'verify_graph'].includes(action) })
}
function inspect() {
  const row = selected.value, selection = proof.value
  if (!row || !selection?.launch || !observableNativeLaunch(selection.launch)) return
  return run(async (signal, current) => {
    const verified = await props.methods.verify(row, 'open', signal)
    if (!current()) return
    replace(verified)
    if (!await props.methods.visit(verified, 'open', current, selection)) throw { code: 'unavailable' }
    if (current()) { message.value = 'opened'; returned.value = true }
  })
}
function confirmCleanup() {
  if (!actions.value.includes('retry_cleanup') || locked.value) return
  confirmTarget.value = selected.value
  dialog.value?.showModal()
}
function dismissNative(confirmed = false) {
  const resolve = resolveNative
  resolveNative = null
  const target = nativeTarget.value
  nativeTarget.value = null
  if (nativeDialog.value?.open) nativeDialog.value.close()
  if (resolve) resolve(confirmed === true && !props.busy && !!target &&
    selected.value?.kind === 'native' && target.operation_id === selected.value.operation_id &&
    target.fingerprint === selected.value.fingerprint && actions.value.includes('cancel'))
}
function dismissCleanup(confirmed = false) {
  const target = confirmTarget.value
  if (dialog.value?.open) dialog.value.close()
  confirmTarget.value = null
  if (confirmed && target) void perform('retry_cleanup', target)
  else panel.value?.querySelector('[data-action=retry_cleanup]')?.focus()
}
async function returnToRecord() {
  returned.value = false
  detail.value = true
  await nextTick()
  inspector.value?.focus()
}
function escape(event) {
  if (dialog.value?.open || nativeDialog.value?.open) return
  event.preventDefault()
  if (detail.value) void back()
  else emit('close')
}
</script>
<template>
  <section ref="panel" class="recent-operations" :lang="locale" :data-theme="theme" :class="{ 'show-detail': detail && selected }"
    aria-labelledby="operations-title" @keydown.esc="escape" :style="{ '--history-width': width + '%' }">
    <header class="op-header">
      <div>
        <h2 id="operations-title" ref="heading" tabindex="-1">{{ copy.title }}</h2>
        <p class="sub">{{ copy.graph }} · <bdi>{{ graph }}</bdi> · {{ copy.time }}</p>
      </div>
      <div class="tools">
        <button type="button" class="find-toggle" :aria-expanded="manual" aria-controls="operation-lookup" @click="toggleLookup">
          <svg class="glyph" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/></svg>
          {{ copy.manual }}
        </button>
        <details class="appearance">
          <summary>{{ copy.options }}</summary>
          <div class="display-controls">
            <label for="operation-theme">{{ copy.theme }}
              <select id="operation-theme" v-model="theme" @change="saveTheme">
                <option v-for="mode in themes" :key="mode" :value="mode">{{ copy[mode] }}</option>
              </select>
            </label>
            <label class="resize" for="operation-width">{{ copy.width }} · {{ width }}%
              <input id="operation-width" type="range" v-model.number="width" min="32" max="58" step="2">
            </label>
          </div>
        </details>
      </div>
    </header>
    <form id="operation-lookup" v-show="manual" @submit.prevent="find">
      <label for="operation-id">{{ copy.id }}
        <input id="operation-id" ref="idField" v-model="lookup" autocomplete="off" spellcheck="false" autocapitalize="off"
          :aria-invalid="error === 'invalid' || undefined" aria-describedby="operation-feedback" :disabled="pending">
      </label>
      <button class="primary" type="submit" :disabled="locked">{{ copy.find }}</button>
    </form>
    <div class="op-toolbar">
      <label for="operation-filter">{{ copy.filter }}
        <select id="operation-filter" :value="filter" :disabled="locked" @change="load([null], $event.target.value)">
          <option v-for="key in filters" :key="key" :value="key">{{ copy.filters[key] }}</option>
        </select>
      </label>
      <label for="operation-search">{{ copy.search }}
        <input id="operation-search" v-model="search" maxlength="128" type="search" autocomplete="off" :disabled="pending"
          :placeholder="copy.hint">
      </label>
      <label for="operation-sort">{{ copy.sort }}
        <select id="operation-sort" v-model="order" :disabled="pending"><option value="newest">{{ copy.newest }}</option><option value="oldest">{{ copy.oldest }}</option></select>
      </label>
      <button type="button" class="history-refresh" :disabled="locked" @click="load(cursors, filter, exactId, true)">
        <svg class="glyph" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 10a8 8 0 1 1 1 7M4 4v6h6"/></svg>
        {{ copy.refresh }}
      </button>
    </div>
    <button v-if="exactId" class="link" type="button" :disabled="locked" @click="load([null], 'all')">← {{ copy.list }}</button>
    <p id="operation-feedback" ref="feedback" tabindex="-1" role="status" aria-live="polite" aria-atomic="true"
      :class="{ problem: error, waiting: pending, delayed: slowRead }">
      {{ pending ? progress : error ? copy[error] : message ? copy[message] : '' }}
      <span v-if="!pending && stale && rows.length">{{ copy.stale }}</span>
    </p>
    <p class="sub refresh-time">{{ ui.counts }} <span v-if="refreshed">{{ ui.recent }} · <time :datetime="refreshed.toISOString()">{{ refreshed.toLocaleString(locale) }}</time></span></p>
    <div class="op-panes" :aria-busy="pending">
      <section class="op-history" aria-labelledby="operation-list-title">
        <header><h3 id="operation-list-title">{{ copy.history }}</h3><span class="count">{{ visible.length }} / {{ rows.length }}</span></header>
        <ul v-if="visible.length">
          <li v-for="row in visible" :key="keyOf(row)">
            <button class="operation-row" type="button" :disabled="pending" :aria-current="row === selected ? 'true' : undefined"
              :aria-label="[copy.kinds[row.kind], row.operation_id, copy.states[row.work], stamp(row)].join(' · ')" @click="select(row)">
              <span class="symbol"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path :d="icons[row.kind]"/></svg></span>
              <span class="row-text"><strong>{{ copy.kinds[row.kind] }}</strong><small>{{ row.operation_id.slice(0, 8) }} · {{ stamp(row) }}</small></span>
              <span class="badge" :data-tone="tone(row.work)">{{ copy.states[row.work] }}</span>
            </button>
          </li>
        </ul>
        <p v-else-if="!pending && !error && message !== 'stale'" class="empty">{{ rows.length || next ? copy.noMatch : copy.empty }}</p>
        <nav v-if="next || cursors.length > 1" :aria-label="copy.history">
          <button class="prev" type="button" :disabled="locked || cursors.length === 1" @click="load(cursors.slice(0, -1))">{{ copy.previous }}</button>
          <span>{{ copy.page }} {{ cursors.length }}</span>
          <button class="next" type="button" :disabled="locked || !next" @click="load([...cursors, next])">{{ copy.next }}</button>
        </nav>
      </section>
      <section class="op-inspector" aria-labelledby="operation-detail-title">
        <button type="button" class="link op-back" @click="back">← {{ copy.back }}</button>
        <header><h3 ref="inspector" tabindex="-1" id="operation-detail-title">{{ copy.details }}</h3>
          <small v-if="selected">{{ copy.updated }} · {{ stamp(selected) }}</small>
        </header>
        <div v-if="selected" class="op-body">
          <h4>{{ copy.kinds[selected.kind] }}</h4>
          <p class="pin">{{ selected.operation_id }}</p>
          <dl class="facts">
            <div v-for="field in fields" :key="field" :data-field="field" :data-tone="tone(selected[field])">
              <dt>{{ copy.fields[field] }}</dt>
              <dd><span aria-hidden="true">{{ { ok: '✓', bad: '×', warn: '!', normal: '·' }[tone(selected[field])] }}</span>{{ copy.states[selected[field]] }}</dd>
            </div>
          </dl>
          <p class="guidance" :data-tone="reason(selected) === 'done' ? 'ok' : reason(selected) === 'failed' ? 'bad' : 'warn'">
            {{ copy.notices[reason(selected)] }}
          </p>
          <div class="tools">
            <template v-for="action in actions" :key="action">
              <button v-if="action === 'retry_cleanup'" type="button" data-action="retry_cleanup"
                :disabled="locked" @click="confirmCleanup">{{ copy.actions.retry_cleanup }}</button>
              <button v-else type="button" :class="{ primary: action === (actions.includes('open') ? 'open' : 'check') }" :data-action="action" :disabled="locked"
                @click="perform(action)">{{ selected.kind === 'preparation' && action === 'open' ? ui.view : copy.actions[action] }}</button>
            </template>
            <p v-if="!actions.length" class="sub">{{ copy.noAction }}</p>
          </div>
          <section v-if="proof" class="proof">
            <h4>{{ copy.ref }}</h4>
            <p>{{ copy.artifact }}</p><p class="pin">{{ proof.preparation.receipt.artifact_sha256 }}</p>
            <template v-if="proof.launch">
              <p>{{ copy.output }}</p><p class="pin">{{ proof.launch.receipt.evidence_sha256 }}</p>
              <button v-if="observableNativeLaunch(proof.launch)" type="button" :disabled="locked" @click="inspect">{{ copy.inspect }}</button>
            </template>
            <template v-else>
              <p>{{ copy.files }}</p>
              <ul><li v-for="file in proof.preparation.receipt.files" :key="file.name">{{ file.name }}<p class="pin">{{ file.sha256 }}</p></li></ul>
            </template>
          </section>
          <AllowanceReview v-if="selected.kind !== 'source'" :operation-id="selected.operation_id" />
          <details class="identifiers"><summary>{{ copy.evidence }}</summary>
            <p>{{ copy.fingerprint }} · v{{ selected.schema_version }}</p><p class="pin">{{ selected.fingerprint || copy.states.unknown }}</p>
          </details>
        </div>
        <p v-else class="empty">{{ copy.select }}</p>
      </section>
    </div>
    <button v-if="returned" type="button" class="return primary" @click="returnToRecord">↑ {{ copy.return }}</button>
    <dialog ref="dialog" aria-labelledby="cleanup-title" aria-describedby="cleanup-help" @cancel.prevent="dismissCleanup()">
      <h3 id="cleanup-title">{{ copy.confirm }}</h3>
      <p class="pin">{{ confirmTarget?.operation_id }}</p>
      <p id="cleanup-help">{{ copy.cleanupHelp }}</p>
      <div class="tools"><button type="button" autofocus @click="dismissCleanup()">{{ copy.keep }}</button>
        <button type="button" class="primary" :disabled="locked" @click="dismissCleanup(true)">{{ copy.actions.retry_cleanup }}</button>
      </div>
    </dialog>
    <dialog ref="nativeDialog" class="native-cancel" aria-labelledby="native-cancel-title"
      aria-describedby="native-cancel-help" @cancel.prevent="dismissNative()">
      <h3 id="native-cancel-title">{{ copy.cancelTitle }}</h3>
      <template v-if="nativeTarget">
        <p>{{ copy.graph }} · <bdi>{{ graph }}</bdi></p>
        <p>{{ copy.kinds.native }} · {{ copy.states[nativeTarget.state] }}</p>
        <p class="pin">{{ nativeTarget.operation_id }}</p>
        <p>{{ copy.kinds.preparation }}</p><p class="pin">{{ nativeTarget.preparation_id }}</p>
        <p>{{ copy.fingerprint }}</p><p class="pin">{{ nativeTarget.fingerprint }}</p>
      </template>
      <p id="native-cancel-help">{{ copy.cancelHelp }}</p>
      <div class="tools">
        <button type="button" autofocus @click="dismissNative()">{{ copy.keep }}</button>
        <button type="button" class="primary" :disabled="busy || !nativeTarget" @click="dismissNative(true)">{{ copy.cancelRun }}</button>
      </div>
    </dialog>
  </section>
</template>
<style scoped>
.refresh-time { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 12px; margin-bottom: 12px; font-variant-numeric: tabular-nums }
.recent-operations {
  --paper:#f5f9fa; --card:#fff; --text:#142b39; --sub:#506474; --rule:#d5e0e4; --line:#748993;
  --blue:#086960; --selected:#d8f4ee; --green:#146342; --good-bg:#def5e8; --on-green:#fff;
  --amber:#834702; --warn-bg:#fff0d4; --red:#a12b32; --bad-bg:#ffe8e9;
  color-scheme:light; color:var(--text); background:var(--card); border:1px solid var(--rule); border-radius:15px;
  padding:clamp(14px,1.7vw,28px); font:1rem/1.5 "Segoe UI Variable Text","Segoe UI","Microsoft YaHei",system-ui,sans-serif; overflow-wrap:anywhere;
  container:operations / inline-size; --pad:clamp(14px,1.55vw,22px); scroll-margin:16px;
  accent-color:var(--blue);
  font-variant-numeric:tabular-nums;
}
.recent-operations[data-theme=dark] {
  color-scheme:dark; --paper:#10212c; --card:#152633; --text:#f0f7fa; --sub:#b1c5cf; --rule:#344e5d; --line:#869faa;
  --blue:#80e3cf; --selected:#174440; --green:#98e6bd; --on-green:#102f28; --good-bg:#163d36;
  --amber:#fac677; --warn-bg:#3f2e15; --red:#ffaaa7; --bad-bg:#492129;
}
@media(prefers-color-scheme:dark) {
  .recent-operations[data-theme=system] {
    color-scheme:dark; --paper:#10212c; --card:#152633; --text:#f0f7fa; --sub:#b1c5cf; --rule:#344e5d; --line:#869faa;
    --blue:#80e3cf; --selected:#174440; --green:#98e6bd; --on-green:#102f28; --good-bg:#163d36;
    --amber:#fac677; --warn-bg:#3f2e15; --red:#ffaaa7; --bad-bg:#492129;
  }
}
*{box-sizing:border-box;min-width:0}
h2,h3,h4,p,ul,li,dl,dd{margin:0;padding:0}
h2{font:600 clamp(1.42rem,2.12vw,1.88rem)/1.2 var(--heading,system-ui,sans-serif);letter-spacing:-.025em}
#operations-title{width:fit-content;max-width:100%;border-radius:4px}
.op-header bdi{font: .83rem/1.6 var(--identifier,Consolas,monospace);user-select:all}
.op-header .sub{margin-top:7px}
h3{font-size:1rem;font-weight:650}h4{font-size:1.22rem;line-height:1.3;font-weight:650}
button,input,select,summary{font:inherit;min-height:44px;max-width:100%;color:var(--text)}
button,input:not([type=range]),select,.appearance summary{border:1px solid var(--line);background:var(--card);border-radius:8px;padding:9px 13px}
button,select,summary,input[type=range]{cursor:pointer}
button{display:inline-flex;align-items:center;justify-content:center;gap:8px;font-weight:600;text-align:center;line-height:1.35;overflow-wrap:anywhere}
.find-toggle,.history-refresh,.appearance summary{font-size:.93rem;font-weight:600;color:var(--blue)}
.find-toggle[aria-expanded=true],.appearance[open] summary{background:var(--selected);border-color:var(--blue)}
.history-refresh{background:var(--blue);color:var(--card);border-color:var(--blue)}
button.primary{background:var(--green);border-color:var(--green);color:var(--on-green)}
button.link{color:var(--blue);padding-inline:4px;background:transparent;border:0}
button:disabled,select:disabled{opacity:.6;cursor:default}
button:hover:not(:disabled),summary:hover{text-decoration:underline;text-underline-offset:3px}
:focus-visible,[tabindex="-1"]:focus{outline:3px solid var(--blue);outline-offset:3px;scroll-margin-block:24px}
label{display:grid;gap:5px;color:var(--sub);font-size:.875rem;font-weight:550}
input,select{width:100%;font-size:1rem;font-weight:400;accent-color:var(--blue)}
.glyph{width:19px;height:19px;fill:none;stroke:currentColor;stroke-width:1.65;stroke-linecap:round;stroke-linejoin:round;flex-shrink:0}
.op-header,.tools,form,nav,.op-panes header{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.op-header,nav,.op-panes header{justify-content:space-between}
.sub,small,.empty,.count,.pin,dt,#operation-feedback,nav{color:var(--sub)}
.sub,small,.pin{display:block;margin-top:5px;font-size:.875rem}
.pin,dt,.count{font-family:ui-monospace,monospace;font-variant-numeric:tabular-nums}
.appearance summary{display:list-item}
.op-header .tools:has(.appearance[open]){flex-basis:100%;align-items:start}
.appearance[open]{flex:1 1 20rem}
.display-controls{padding:14px;border-radius:8px;background:var(--paper);border:1px solid var(--rule);margin-top:8px}
.resize{margin-top:10px}
form{margin-top:16px;align-items:end}form label{flex:1 1 20rem}
.op-toolbar{margin-top:18px;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr) minmax(0,1fr) minmax(0,max-content);gap:12px;align-items:end}
.op-toolbar label{font-weight:600}
.op-toolbar input::placeholder{color:var(--sub);opacity:1}
#operation-feedback{font-size:.9rem;min-height:1.5em;margin:10px 0}
#operation-feedback.problem,#operation-feedback.waiting {
  padding:10px 14px;
  color:var(--red);
  border-inline-start:3px solid currentColor;
  background:var(--bad-bg);
  border-radius:0 6px 6px 0;
}
#operation-feedback.waiting { color:var(--blue); background:var(--paper) }
#operation-feedback.delayed { color:var(--amber); background:var(--warn-bg) }
.op-panes{display:grid;grid-template-columns:var(--history-width) minmax(0,1fr);align-items:start;gap:18px}
.op-panes>section,dialog{background:var(--card);border-radius:12px;border:1px solid var(--rule);color:var(--text)}
.op-panes header{padding:14px var(--pad);border-bottom:1px solid var(--rule);background:var(--paper);border-radius:11px 11px 0 0}
.op-panes h3{font:600 1.1rem/1.4 var(--heading,system-ui,sans-serif)}
.op-panes .count{color:var(--blue);font-weight:600}
.op-history ul{scrollbar-color:var(--line) var(--paper)}
.op-history .operation-row:hover:not(:disabled){background:var(--paper)}
.op-history .operation-row[aria-current=true]:hover{background:var(--selected)}
.op-history{overflow:hidden}.op-history ul{max-height:34rem;overflow:auto;list-style:none}
.operation-row{border:0;border-radius:0;border-inline-start:4px solid transparent;display:flex;gap:12px;text-align:start;justify-content:flex-start;width:100%;padding:16px;min-height:80px}
.operation-row:focus-visible{outline-offset:-4px}
.operation-row[aria-current=true]{border-inline-start-color:var(--blue);background:var(--selected);color:var(--blue)}
.symbol{border-radius:10px;display:grid;place-items:center;width:38px;height:38px;flex-shrink:0;background:var(--paper)}
[aria-current=true] .symbol{background:var(--card)}
.row-text{flex:1}.row-text strong{font-weight:600}.row-text small{font-weight:400;font-size:.8rem}
.op-history li+li,nav{border-top:1px solid var(--rule)}
nav{font-size:.875rem;padding:10px 14px}
[data-tone]{--fg:var(--blue);--bg:var(--selected)}
[data-tone=ok]{--fg:var(--green);--bg:var(--good-bg)}
[data-tone=warn]{--fg:var(--amber);--bg:var(--warn-bg)}
[data-tone=bad]{--fg:var(--red);--bg:var(--bad-bg)}
.badge,.guidance{color:var(--fg);background:var(--bg);border-radius:6px}
.badge{font-size:.8rem;padding:5px 8px;max-width:38%}
.empty,.op-body{padding:var(--pad)}
.facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 20px;margin:22px 0}
.facts div{border-block-start:1px solid var(--rule);padding:14px 0}
dt,.count{font-size:.775rem;text-transform:uppercase;letter-spacing:.045em}
dd{display:flex;align-items:baseline;gap:8px;font-weight:550;color:var(--fg);margin-top:5px}
dd span{display:inline-grid;place-items:center;width:1.25rem;height:1.25rem;border:1px solid;border-radius:50%;line-height:1;flex-shrink:0;font-size:.82rem}
.guidance{padding:14px 16px;margin-bottom:18px;border-inline-start:3px solid var(--fg);font-size:.94rem}
.identifiers,.proof{margin-top:16px;border-top:1px solid var(--rule);padding-top:12px}
.identifiers summary{font-size:.92rem;color:var(--blue);padding-block:10px}
.proof p,.proof ul,.proof button{margin-top:8px}.proof ul{padding-inline-start:18px}
dialog{max-width:min(92vw,30rem);padding:24px}dialog::backdrop{background:#0e1d2d85}dialog p,dialog .tools{margin-top:16px}
.op-back{display:none}.return{margin-top:16px}
@container operations (max-width:900px) {
  .op-toolbar{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.operation-row{flex-wrap:wrap}.symbol{display:none}
}
@container operations (max-width:700px) {
  .op-panes{display:block}.resize,.op-inspector,.show-detail .op-history,.show-detail .op-toolbar{display:none}
  .show-detail .op-inspector{display:block}button.op-back{display:inline-flex;margin-inline-start:12px}
  .op-history ul{max-height:60vh}.appearance[open]{flex-basis:100%}
}
@container operations (max-width:440px) {
  .op-header .tools{width:100%}.tools .find-toggle,.tools .appearance:not([open]){flex:1 1 auto}
  .tools .appearance summary{text-align:center}
  .op-toolbar,.facts{grid-template-columns:1fr}.tools{gap:6px}.op-panes header{padding:12px}
  .operation-row{padding:12px;gap:8px}.op-body{padding:14px}.badge{max-width:44%}
}
@media(max-height:36rem){.op-history ul{max-height:none}}
@media(forced-colors:active){.operation-row[aria-current=true]{outline:2px solid Highlight;outline-offset:-3px}}
</style>
