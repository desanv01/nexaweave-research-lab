<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { nativeObservationEventLocator, nativeObservationSelection, nativeObservationsPayload,
  parseObservationRecord, validateNativeObservationsResult, bridgeReport, compareBridgeReport } from '../../api/nativeObservations.js'
import { nativeObservationsCopyFor, nativeObservationsError } from '../../i18n/nativeObservations.js'
const props = defineProps({ methods: { type: Object, required: true }, selection: { type: Object, default: null }, connected: Boolean, busy: Boolean, displayGraphId: { type: String, default: '' }, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' } })
const copy = computed(() => nativeObservationsCopyFor(props.locale))
const selected = ref(null), platform = ref(''), page = ref(null), pending = ref(false), error = ref(''), stale = ref(false), feedback = ref(null)
let epoch = 0
const eventPending = ref(false), eventStatus = ref(null), eventAbsent = ref(false)
const timingRequested = ref(false)
const redditTrace = computed(() => selected.value?.launch.schema_version === 4)
const pairedContinuation = computed(() => selected.value?.launch.schema_version === 5)
const bridge = computed(() => page.value?.bridge_evidence)
const comparison = ref(null)
const bridgeStatus = evidence => evidence.delivery.delivered === true
  ? copy.value.bridge.delivered : evidence.delivery.delivered === false ? copy.value.bridge.disabled : copy.value.bridge.unknown
watch(page, () => { comparison.value = null }, { flush: 'sync' })
function exportBridge() {
  if (locked.value || stale.value || !bridge.value) return
  const report = bridgeReport(selected.value, page.value)
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'NexaWeave-transfer-' + report.run_id + '.json'
  try { link.click() } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
async function compareBridge(event) {
  const file = event.target.files?.[0], current = page.value
  event.target.value = ''
  if (!file || locked.value || stale.value || !bridge.value) return
  try {
    if (file.size > 65536) throw new Error()
    const raw = await file.text()
    if (page.value === current && !stale.value) comparison.value = compareBridgeReport(raw, selected.value, current)
  } catch {
    if (page.value === current) comparison.value = false
  }
}
const evidenceFiles = computed(() => {
  if (!page.value) return []
  return redditTrace.value ? [page.value.evidence.file] : page.value.manifest.files
})
const locked = computed(() => !props.connected || props.busy || pending.value || eventPending.value || !selected.value)
const redditTargetFields = { SEARCH_USER: 'query', LIKE_COMMENT: 'comment_id', DISLIKE_COMMENT: 'comment_id' }
function isExactCommentId(raw, value) {
  if (!Number.isSafeInteger(value) || value < 0) return false
  const token = String(value)
  // The strict parser has admitted this record. Check the original spelling
  // so a rounded Number cannot appear as a recorded integer.
  const checked = JSON.parse(raw, (key, decoded, context) => {
    if (key === 'comment_id' && typeof decoded === 'number' && context?.source !== token) return null
    return decoded
  })
  return checked.action_args?.comment_id === value
}

function recordView(record, isReddit) {
  const { action_type: action, event_type: event, action_args: args } = parseObservationRecord(record.raw_json)
  const label = typeof action === 'string' ? action : typeof event === 'string' ? event : null
  if (!isReddit || typeof action !== 'string' || !Object.hasOwn(redditTargetFields, action)) return { record, label }

  const field = redditTargetFields[action]
  const value = args && Object.getPrototypeOf(args) === Object.prototype && Object.hasOwn(args, field) ? args[field] : undefined
  const isQuery = field === 'query'
  const valid = isQuery ? typeof value === 'string' : isExactCommentId(record.raw_json, value)
  return { record, label, redditAction: action, target: valid ? { key: isQuery ? 'searchQuery' : 'commentId', value } : null }
}
const recordViews = computed(() => {
  const admitted = page.value
  return admitted ? admitted.records.map(record => redditTrace.value
    ? { record }
    : recordView(record, admitted.platform === 'reddit')) : []
})
function clearEventStatus() {
  eventPending.value = false
  timingRequested.value = false
  eventStatus.value = null
  eventAbsent.value = false
}
function clear() {
  epoch++; props.methods.clear?.(); clearEventStatus()
  selected.value = null; platform.value = ''; page.value = null
  pending.value = false; error.value = ''; stale.value = false
}
async function announce() { await nextTick(); feedback.value?.focus() }
async function select(value) {
  clear()
  if (!value || !props.connected) return
  const life = epoch
  try {
    const admitted = await nativeObservationSelection(value, props.displayGraphId)
    if (life !== epoch || !props.connected) return
    selected.value = admitted; platform.value = admitted.launch.request.platforms[0]
  } catch (e) { if (life === epoch) { error.value = e?.code || 'invalid_reply'; await announce() } }
}
watch(() => props.selection, select, { deep: true, immediate: true, flush: 'sync' })
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.connected, value => { if (!value) clear() }, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
onBeforeUnmount(clear)
function changePlatform(event) {
  if (locked.value || !selected.value.launch.request.platforms.includes(event.target.value)) return
  clearEventStatus()
  epoch++; props.methods.clear?.(); platform.value = event.target.value; page.value = null; error.value = ''; stale.value = false
}
async function load(offset = 0) {
  if (locked.value) return
  clearEventStatus()
  const life = epoch, selection = JSON.parse(JSON.stringify(selected.value)), knownPage = page.value ? JSON.parse(JSON.stringify(page.value)) : null
  const payload = { schema_version: selection.launch.schema_version, launch_id: selection.launch.request.run_id, launch_sha256: selection.launch.launch_sha256, platform: platform.value, offset, limit: redditTrace.value ? 3 : 20 }
  nativeObservationsPayload(payload)
  pending.value = true; error.value = ''; stale.value = false
  try {
    const value = await props.methods.page(JSON.parse(JSON.stringify(payload)), selection, knownPage)
    const admitted = await validateNativeObservationsResult(value, { graph: props.displayGraphId, payload, selection, knownPage })
    if (life !== epoch) return
    page.value = admitted
  } catch (e) {
    if (life !== epoch) return
    if (['unauthorized', 'origin_denied', 'disconnected', 'tombstoned'].includes(e?.code)) { clear(); error.value = e.code; await announce() }
    else stale.value = !!page.value
    error.value = e?.code || 'invalid_reply'
  } finally { if (life === epoch) { pending.value = false; await announce() } }
}
async function readEventStatus(record, version = 3) {
  if (locked.value || stale.value || typeof props.methods.eventStatus !== 'function') return
  const currentPage = page.value
  const payload = nativeObservationEventLocator(currentPage, record, version)
  if (!payload) return
  const life = epoch
  const owns = () => life === epoch && page.value === currentPage && props.connected
  clearEventStatus()
  timingRequested.value = version === 4
  eventPending.value = true
  error.value = ''
  try {
    const value = await props.methods.eventStatus(payload, selected.value, currentPage)
    if (!owns()) return
    eventAbsent.value = value === null
    eventStatus.value = value
  } catch (e) {
    if (!owns()) return
    if (['unauthorized', 'origin_denied', 'disconnected', 'tombstoned'].includes(e?.code)) {
      clear()
      error.value = e.code
      await announce()
    } else {
      error.value = e?.code || 'invalid_reply'
    }
  } finally {
    if (owns()) {
      eventPending.value = false
      await announce()
    }
  }
}
</script>
<template>
  <section class="native-observations" :lang="locale" aria-labelledby="native-observations-title" :aria-busy="pending || eventPending">
    <h2 id="native-observations-title">{{ copy.title }}</h2><p>{{ pairedContinuation ? copy.pairedIntro : copy.intro }}</p>
    <p v-if="!selected">{{ copy.missing }}</p>
    <template v-if="selected">
      <dl class="provenance"><dt>{{ copy.run }}</dt><dd class="mono">{{ selected.launch.request.run_id }}</dd><dt>{{ copy.source }}</dt><dd>{{ selected.preparation.source.source_name }}<br><span class="mono">{{ selected.preparation.source.source_revision }}<br>{{ selected.preparation.source.source_sha256 }}</span></dd><dt>{{ copy.evidence }}</dt><dd class="mono">{{ selected.launch.receipt.evidence_sha256 }}</dd></dl>
      <label for="observations-platform">{{ copy.platform }}<select id="observations-platform" :value="platform" :disabled="locked" @change="changePlatform"><option v-for="name in selected.launch.request.platforms" :key="name" :value="name">{{ name }}</option></select></label>
      <div class="actions"><button class="load" type="button" :disabled="locked" @click="load(0)">{{ copy.load }}</button><button class="refresh" type="button" :disabled="locked || !page" @click="load(0)">{{ copy.refresh }}</button></div>
    </template>
    <p ref="feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1">
      <span v-if="pending">{{ redditTrace ? copy.redditTrace.pending : copy.pending }}</span>
      <span v-else-if="error">{{ nativeObservationsError(copy, error) }}</span>
      <span v-else-if="eventPending">{{ timingRequested ? copy.eventTiming.loading : copy.eventReceipt.loading }}</span>
      <span v-else-if="eventAbsent">{{ copy.eventReceipt.absent }}</span>
      <span v-else-if="eventStatus">{{ copy.eventReceipt.states[eventStatus.state] }}</span>
      <span v-else-if="page">{{ redditTrace ? copy.redditTrace.ready : copy.ready }}</span>
      <span v-else-if="selected">{{ copy.unloaded }}</span>
      <span v-if="eventStatus?.timing"> {{ eventStatus.timing.status === 'measured' ? copy.eventTiming.measured : copy.eventTiming.reasons[eventStatus.timing.reason] }}</span>
      <span v-if="stale"> {{ redditTrace ? copy.redditTrace.stale : copy.stale }}</span>
    </p>
    <template v-if="page">
      <section v-if="bridge" class="bridge-evidence" aria-labelledby="bridge-title">
        <h3 id="bridge-title">{{ copy.bridge.title }}</h3>
        <p>{{ copy.bridge.item }} {{ bridge.information_bridge.seed_index + 1 }} · {{ copy.bridge.actor }} {{ bridge.agent_id }}</p>
        <p><strong>{{ bridge.information_bridge.source }} → {{ bridge.destination_platform }}</strong> · {{ bridgeStatus(bridge) }}</p>
        <dl class="provenance">
          <dt>{{ copy.bridge.initial }}</dt><dd>{{ bridge.information_bridge.distribution === 'shared' ? copy.bridge.shared : copy.bridge.only }}</dd>
          <dt>{{ copy.bridge.round }}</dt><dd>{{ bridge.delivery.round ?? '—' }}</dd>
          <dt>{{ copy.bridge.eligible }}</dt><dd>{{ bridge.eligible_from_round ?? '—' }}</dd>
          <dt>{{ copy.bridge.observed }}</dt>
          <dd v-if="bridge.observed_exposure">
            {{ copy.feeds(bridge.observed_exposure) }}
            <span v-if="bridge.observed_exposure.first"> · {{ copy.bridge.actor }} {{ bridge.observed_exposure.first.agent_id }}
              · {{ copy.bridge.round }} {{ bridge.observed_exposure.first.round }} · {{ copy.bridge.trace }} {{ bridge.observed_exposure.first.trace_id }}</span>
          </dd>
          <dd v-else>{{ copy.bridge.noExposure }}</dd>
          <dt>{{ copy.bridge.later }}</dt><dd>{{ bridge.subsequent_actions?.count ?? '—' }}</dd>
          <template v-for="name in [bridge.information_bridge.source, bridge.destination_platform]" :key="name">
            <dt>{{ name }}</dt><dd>{{ copy.bridge.initial }} · {{ copy.bridge.post }} {{ bridge.initial_availability[name].post_id ?? '—' }}
              <span v-if="bridge.provenance"> / {{ copy.bridge.post }} {{ bridge.provenance[name + '_post_id'] }} · {{ copy.bridge.trace }} {{ bridge.provenance[name + '_trace_id'] }}</span>
            </dd>
          </template>
        </dl>
        <div class="actions">
          <button type="button" :disabled="locked || stale" @click="exportBridge">{{ copy.bridge.export }}</button>
          <label>{{ copy.bridge.compare }}<input type="file" accept=".json" :disabled="locked || stale" @change="compareBridge"></label>
        </div>
        <p v-if="comparison === false" role="alert">{{ copy.bridge.badPair }}</p>
        <p v-if="comparison && !stale" role="status">{{ copy.bridge.imported }} · {{ comparison.run_id }}
          · {{ bridgeStatus(comparison.projection) }} · {{ copy.bridge.round }} {{ comparison.projection.delivery.round ?? '—' }}
          · {{ copy.bridge.later }} {{ comparison.projection.subsequent_actions?.count ?? '—' }}
        </p>
      </section>
      <dl class="counts"><dt>{{ redditTrace ? copy.redditTrace.total : copy.total }}</dt><dd>{{ page.total_records }}</dd><template v-for="(count, key) in page.counts" :key="key"><dt>{{ copy[key] }}</dt><dd>{{ count }}</dd></template></dl>
      <p v-if="!page.total_records" class="empty">{{ copy.empty }}</p>
      <p v-else-if="page.records.length" class="range">{{ copy.range }}: {{ page.offset }}–{{ page.offset + page.records.length - 1 }}</p>
      <p v-if="page.records.length < page.total_records">{{ redditTrace ? copy.redditTrace.partial : copy.partial }}</p>
      <ol class="records" :start="page.offset + 1">
        <li v-for="{ record, label, redditAction, target } in recordViews" :key="record.index" :data-index="record.index">
          <template v-if="redditTrace">
            <p class="event-label">{{ copy.redditTrace.actions[record.action] }}</p>
            <dl class="event-target">
              <dt>{{ copy.redditTrace.traceId }}</dt><dd>{{ record.trace_id }}</dd>
              <dt>{{ copy.redditTrace.actorId }}</dt><dd>{{ record.actor_id }}</dd>
              <dt>{{ copy.redditTrace.simulatedAt }}</dt>
              <dd><time :datetime="record.simulated_at.replace(' ', 'T')">{{ record.simulated_at }}</time></dd>
              <template v-if="record.action !== 'sign_up'">
                <dt>{{ record.action === 'create_post' ? copy.redditTrace.postId : copy.commentId }}</dt>
                <dd>{{ record.action === 'create_post' ? record.data.post_id : record.data.comment_id }}</dd>
                <dt>{{ copy.redditTrace.content }}</dt><dd><pre>{{ record.data.content }}</pre></dd>
              </template>
            </dl>
          </template>
          <template v-else>
            <p class="event-label">{{ redditAction ? copy.redditActions[redditAction] : (label ?? copy.unknown) }}</p>
            <dl v-if="target" class="event-target">
              <dt>{{ copy[target.key] }}</dt><dd><pre>{{ target.value }}</pre></dd>
            </dl>
            <details><summary>{{ copy.literal }}</summary><pre>{{ record.raw_json }}</pre><p>{{ copy.recordHash }}<br><span class="mono">{{ record.record_sha256 }}</span></p></details>
            <template v-if="methods.eventStatus && nativeObservationEventLocator(page, record)">
              <button class="event-status-read" type="button" :disabled="locked || stale" @click="readEventStatus(record)">{{ copy.eventReceipt.read }}</button>
              <button class="event-timing-read" type="button" :disabled="locked || stale" @click="readEventStatus(record, 4)">{{ copy.eventTiming.read }}</button>
            </template>
          </template>
        </li>
      </ol>
      <dl v-if="eventStatus" class="provenance event-status-result">
        <dt>{{ copy.eventReceipt.operation }}</dt><dd class="mono">{{ eventStatus.operation_id }}</dd>
        <dt>{{ copy.eventReceipt.fingerprint }}</dt><dd class="mono">{{ eventStatus.fingerprint }}</dd>
        <template v-if="eventStatus.receipt">
          <dt>{{ copy.eventReceipt.episode }}</dt><dd class="mono">{{ eventStatus.receipt.episode_id }}</dd>
          <dt>{{ copy.eventReceipt.evidence }}</dt><dd class="mono">{{ eventStatus.receipt.evidence_ids[0] }}</dd>
        </template>
      </dl>
      <dl v-if="eventStatus?.timing?.status === 'measured'" class="provenance event-timing-result">
        <dt>{{ copy.eventTiming.lag }}</dt><dd class="mono">{{ eventStatus.timing.lag_microseconds }}</dd>
        <dt>{{ copy.eventTiming.eventAt }}</dt><dd class="mono"><time :datetime="eventStatus.timing.event_at">{{ eventStatus.timing.event_at }}</time></dd>
        <dt>{{ copy.eventTiming.completedAt }}</dt><dd class="mono"><time :datetime="eventStatus.timing.completed_at">{{ eventStatus.timing.completed_at }}</time></dd>
      </dl>
      <nav class="actions" :aria-label="copy.title"><button class="previous" type="button" :disabled="locked || page.offset === 0" @click="load(Math.max(0, page.offset - page.limit))">{{ copy.previous }}</button><button class="next" type="button" :disabled="locked || page.next_offset === null" @click="load(page.next_offset)">{{ copy.next }}</button></nav>
      <details class="manifest"><summary>{{ redditTrace ? copy.redditTrace.files : copy.files }}</summary><ul><li v-for="file in evidenceFiles" :key="file.name">{{ file.name }} · {{ copy.size }}: {{ file.size }}<br><span class="mono">{{ file.sha256 }}</span></li></ul></details>
    </template>
    <p class="limitations">{{ redditTrace ? copy.redditTrace.distinction : copy.distinction }}</p><p class="limitations">{{ redditTrace ? copy.redditTrace.bounds : copy.bounds }}</p>
    <div class="actions"><button class="clear" type="button" @click="clear">{{ copy.clear }}</button></div>
  </section>
</template>
<style scoped>
.bridge-evidence{margin-block:1rem;padding:1rem;border:1px solid var(--border,#b9c4d2);border-radius:.5rem;overflow-wrap:anywhere}.bridge-evidence h3{margin:0}.bridge-evidence input{display:block;max-width:100%}
.native-observations{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere}.native-observations h2{font-size:24px;margin:0 0 12px}.native-observations p{line-height:1.6}.actions{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.native-observations button,.native-observations select{font:inherit;min-height:44px;max-width:100%;padding:10px 14px;border:1px solid var(--border,#b9c4d2);border-radius:4px;background:var(--surface,#fff);color:inherit;white-space:normal;overflow-wrap:anywhere}.native-observations button{cursor:pointer}.native-observations button:disabled,.native-observations select:disabled{opacity:.6;cursor:not-allowed}.native-observations :focus-visible,.feedback:focus{outline:3px solid var(--accent,#2563eb);outline-offset:3px;scroll-margin:24px}.native-observations label{display:flex;flex-wrap:wrap;align-items:center;gap:12px}.provenance,.counts{display:grid;grid-template-columns:minmax(120px,1fr) minmax(0,3fr);gap:8px 16px}.native-observations dd{margin:0;min-width:0}.mono{font-family:monospace;overflow-wrap:anywhere}.feedback{min-height:24px}.limitations{color:var(--muted,#46566b);font-size:14px}.records{padding-left:28px}.records li{padding:12px 0;border-top:1px solid var(--border,#b9c4d2);min-width:0}.event-label{font-weight:600}.native-observations summary{cursor:pointer;min-height:44px;display:list-item;align-content:center;line-height:1.5}.native-observations pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;max-width:100%;min-width:0}.manifest ul{padding-left:20px}.manifest li{margin:12px 0}@media(max-width:600px){.native-observations{padding:16px}.provenance,.counts{grid-template-columns:minmax(0,1fr)}.native-observations dd{margin-bottom:8px}.actions button{flex:1 1 140px}}
</style>
