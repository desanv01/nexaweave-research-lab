<script setup>
import { mayDeliver } from '../../api/access14.js'
import { logOrigin } from '../../utils/nativeOrigin.js'
import { nativeOriginCopy } from '../../i18n/nativeOrigin.js'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { CHECKPOINT_EVIDENCE_BYTES, checkpointReport, includeCheckpointPage, openCheckpointEvidence,
  phaseOf } from '../../api/checkpointEvidence.js'
import { checkpointCopyFor } from '../../i18n/checkpointEvidence.js'
import { nativeObservationEventLocator, nativeObservationSelection, nativeObservationsPayload,
  parseObservationRecord, validateNativeObservationsResult, bridgeReport, compareBridgeReport,
  propagationReport, comparePropagationReport, PROPAGATION_FILE_BYTES } from '../../api/nativeObservations.js'
import { nativeObservationsCopyFor, nativeObservationsError } from '../../i18n/nativeObservations.js'
const props = defineProps({ methods: { type: Object, required: true }, selection: { type: Object, default: null }, connected: Boolean, busy: Boolean, displayGraphId: { type: String, default: '' }, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' } })
const copy = computed(() => nativeObservationsCopyFor(props.locale))
const CheckpointEvidence = defineAsyncComponent(() => import('./CheckpointEvidence.vue'))
const checkpointCopy = computed(() => checkpointCopyFor(props.locale))
const report = shallowRef(null), offline = shallowRef(null), openError = ref(false), opening = ref(false)
const staleLanes = ref(new Set())
const recordList = ref(null), archivePicker = ref(null)
let openEpoch = 0
function closeArchive() {
  openEpoch++
  offline.value = null
  openError.value = false
  opening.value = false
}
function dismissArchive() {
  closeArchive()
  archivePicker.value?.focus()
}
async function reopen(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || props.busy || pending.value || eventPending.value) return
  closeArchive()
  const life = openEpoch
  opening.value = true
  try {
    if (file.size > CHECKPOINT_EVIDENCE_BYTES) throw new Error()
    const bytes = await file.arrayBuffer()
    if (life !== openEpoch) return
    const value = await openCheckpointEvidence(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
    if (life === openEpoch) offline.value = value
  } catch {
    if (life === openEpoch) openError.value = true
  } finally {
    if (life === openEpoch) opening.value = false
  }
}
const currentLane = computed(() => report.value?.lanes.find(lane => lane.platform === platform.value))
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
const propagation = computed(() => page.value?.propagation)
const timeline = computed(() => copy.value.propagation)
const lanes = ['twitter', 'reddit']
const emptyFilters = () => ({ source: '', source_round: '', actor_id: '', kind: '', status: '' })
const filters = ref(emptyFilters())
const transfer = ref(null), imported = ref(null), fileError = ref('')
let fileEpoch = 0
const transfers = computed(() => (propagation.value?.records ?? []).map((record, index) => ({
  ...record, number: index + 1,
})))
const filterOptions = computed(() => {
  const options = {}
  for (const key of Object.keys(filters.value)) {
    const values = [...new Set(transfers.value.map(item => item[key]))]
    if (typeof values[0] === 'number') values.sort((a, b) => a - b)
    options[key] = values
  }
  return options
})
const filtered = computed(() => transfers.value.filter(item =>
  Object.entries(filters.value).every(([key, value]) => value === '' || item[key] === value)))
const activeTransfer = computed(() => filtered.value.find(item => item.id === transfer.value) ?? filtered.value[0])
const timelineRows = computed(() => {
  const rounds = new Map()
  function add(round, platform, item, arrival) {
    if (!rounds.has(round)) rounds.set(round, { round, twitter: [], reddit: [] })
    rounds.get(round)[platform].push({ item, arrival })
  }
  for (const item of filtered.value) {
    add(item.source_round, item.source, item, false)
    if (item.status === 'delivered') add(item.delivery_round, item.destination, item, true)
  }
  return [...rounds.values()].sort((a, b) => a.round - b.round)
})
const path = computed(() => {
  const result = []
  let item = activeTransfer.value
  while (item) {
    result.unshift(item)
    item = transfers.value.find(other => other.id === item.parent)
  }
  return result
})
const detailTitle = ref(null), laneTable = ref(null)
function returnToTransfer() {
  laneTable.value?.querySelector('[aria-pressed="true"]')?.focus()
}
async function inspectTransfer(id) {
  transfer.value = id
  await nextTick()
  detailTitle.value?.focus()
}
function showAncestor(id) {
  filters.value = emptyFilters()
  inspectTransfer(id)
}
watch(page, () => {
  fileEpoch++
  comparison.value = null
  imported.value = null
  fileError.value = ''
  filters.value = emptyFilters()
  transfer.value = null
}, { flush: 'sync' })
function transferCounts(view) {
  const delivered = view.records.filter(record => record.status === 'delivered')
  const observed = delivered.filter(item => item.appearances !== null)
  return {
    total: view.total, omitted: view.omitted,
    twitter_to_reddit: delivered.filter(item => item.source === 'twitter').length,
    reddit_to_twitter: delivered.filter(item => item.source === 'reddit').length,
    appearances: observed.length ? observed.reduce((count, item) => count + item.appearances, 0) : '—',
    unknown: delivered.length - observed.length,
    subsequent_actions: delivered.reduce((count, item) => count + item.subsequent_actions, 0),
  }
}
const currentCounts = computed(() => propagation.value && transferCounts(propagation.value))
const importedCounts = computed(() => imported.value && transferCounts(imported.value.projection))
async function handleTrace(event) {
  const file = event?.target.files?.[0]
  if (event) event.target.value = ''
  if ((event && !file) || locked.value || stale.value || !propagation.value) return
  const life = ++fileEpoch
  const owns = () => life === fileEpoch && !locked.value && !stale.value
  fileError.value = ''
  if (file) imported.value = null
  try {
    if (file) {
      if (file.size > PROPAGATION_FILE_BYTES) throw new Error()
      const raw = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
      if (!owns()) return
      const report = await comparePropagationReport(raw, selected.value, page.value)
      if (owns()) imported.value = report
      return
    }
    const report = await propagationReport(selected.value, page.value)
    if (!owns()) return
    if (!await mayDeliver() || !owns()) return
    const blob = new Blob([JSON.stringify(report)], { type: 'application/json' })
    if (blob.size > PROPAGATION_FILE_BYTES) throw new Error()
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = 'NexaWeave-propagation-' + report.run_id + '.json'
      link.click()
    } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
  } catch {
    if (owns()) fileError.value = file ? 'badPair' : 'exportFailed'
  }
}
async function exportBridge() {
  if (locked.value || stale.value || !bridge.value) return
  const life = ++fileEpoch
  if (!await mayDeliver() || life !== fileEpoch || locked.value || stale.value || !bridge.value) return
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
  const parsed = parseObservationRecord(record.raw_json)
  const { action_type: action, event_type: event, action_args: args } = parsed
  const origin = logOrigin(record.raw_json, parsed)
  const label = typeof action === 'string' ? action : typeof event === 'string' ? event : null
  if (!isReddit || typeof action !== 'string' || !Object.hasOwn(redditTargetFields, action)) return { record, label, origin }

  const field = redditTargetFields[action]
  const value = args && Object.getPrototypeOf(args) === Object.prototype && Object.hasOwn(args, field) ? args[field] : undefined
  const isQuery = field === 'query'
  const valid = isQuery ? typeof value === 'string' : isExactCommentId(record.raw_json, value)
  return { record, label, origin, redditAction: action, target: valid ? { key: isQuery ? 'searchQuery' : 'commentId', value } : null }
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
  closeArchive()
  report.value = null
  staleLanes.value.clear()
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
    report.value = checkpointReport(admitted)
    selected.value = admitted; platform.value = admitted.launch.request.platforms[0]
  } catch (e) { if (life === epoch) { error.value = e?.code || 'invalid_reply'; await announce() } }
}
watch(() => props.selection, select, { deep: true, immediate: true, flush: 'sync' })
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.connected, value => { if (!value) clear() }, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
onBeforeUnmount(clear)
function selectPlatform(name) {
  if (locked.value || !selected.value.launch.request.platforms.includes(name)) return
  clearEventStatus()
  epoch++; props.methods.clear?.(); platform.value = name; page.value = null; error.value = ''; stale.value = false
}
async function inspectCitation(name, index) {
  if (locked.value || !report.value || staleLanes.value.size) return
  const lane = report.value.lanes.find(item => item.platform === name)
  const part = lane?.windows.find(item => item.records.some(record => record.index === index))
  if (!part) return
  if (name !== platform.value) selectPlatform(name)
  const life = epoch
  if (page.value?.offset !== part.offset) await load(part.offset)
  await nextTick()
  if (life !== epoch || stale.value || page.value?.offset !== part.offset) return
  const row = recordList.value?.querySelector('[data-index="' + index + '"]')
  const details = row?.querySelector('details')
  if (details) details.open = true
  row?.focus()
}
function permissionLost(code) {
  return ['unauthorized', 'origin_denied', 'disconnected', 'tombstoned'].includes(code) ||
    (report.value && ['not_found', 'conflict'].includes(code))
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
    if (report.value) {
      report.value = includeCheckpointPage(report.value, admitted)
      staleLanes.value.delete(admitted.platform)
    }
    page.value = admitted
  } catch (e) {
    if (life !== epoch) return
    if (permissionLost(e?.code)) { clear(); error.value = e.code; await announce() }
    else {
      stale.value = !!page.value
      if (currentLane.value?.windows.length) staleLanes.value.add(platform.value)
    }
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
    if (permissionLost(e?.code)) {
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
      <label for="observations-platform">{{ copy.platform }}<select id="observations-platform" :value="platform" :disabled="locked" @change="selectPlatform($event.target.value)"><option v-for="name in selected.launch.request.platforms" :key="name" :value="name">{{ name }}</option></select></label>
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
    <CheckpointEvidence v-if="report" :report="report" :locale="locale" :locked="locked"
      :stale-platforms="[...staleLanes]" :platform="platform" :offset="page?.offset" @inspect="inspectCitation" />
    <template v-if="page">
      <section v-if="propagation" class="propagation" aria-labelledby="propagation-title">
        <h3 id="propagation-title">{{ timeline.title }}</h3>
        <p class="policy">
          <strong>{{ propagation.dynamic_bridge.enabled ? timeline.enabled : copy.bridge.disabled }}</strong>
          · {{ timeline.routes[propagation.dynamic_bridge.direction] }} · {{ timeline.transforms[propagation.dynamic_bridge.transform] }}
          · {{ timeline.policy(propagation.dynamic_bridge) }}
        </p>
        <p>{{ propagation.dynamic_bridge.events.map(kind => timeline.kind[kind]).join(' · ') }}
          · {{ timeline.actors }} {{ propagation.dynamic_bridge.actors?.join(', ') ?? timeline.all }}
        </p>
        <p class="limitations">{{ timeline.limits }}</p>
        <template v-if="transfers.length">
          <div class="timeline-filters">
            <label v-for="(values, key) in filterOptions" :key="key">{{ timeline.filters[key] }}
              <select :class="'filter-' + key" v-model="filters[key]" :disabled="locked || stale">
                <option value="">{{ timeline.all }}</option>
                <option v-for="value in values" :key="value" :value="value">{{ timeline[key]?.[value] ?? value }}</option>
              </select>
            </label>
            <button type="button" :disabled="locked || stale" @click="filters = emptyFilters()">{{ timeline.reset }}</button>
          </div>
          <p role="status">{{ timeline.coverage(filtered.length, propagation.total, propagation.omitted) }}</p>
          <p v-if="!filtered.length">{{ timeline.noMatch }}</p>
          <table v-else ref="laneTable" class="lanes">
            <caption>{{ timeline.legend }}</caption>
            <thead><tr><th scope="col">{{ copy.bridge.round }}</th>
              <th v-for="lane in lanes" :key="lane" scope="col">{{ timeline.source[lane] }}</th>
            </tr></thead>
            <tbody>
              <tr v-for="row in timelineRows" :key="row.round">
                <th scope="row">{{ row.round }}</th>
                <td v-for="lane in lanes" :key="lane">
                  <button v-for="{ item, arrival } in row[lane]" :key="item.id" type="button"
                    :class="{ arrival }" :aria-pressed="activeTransfer.id === item.id"
                    :disabled="locked || stale" aria-controls="transfer-detail" @click="inspectTransfer(item.id)">
                    <strong>#{{ item.number }} {{ item.source === 'twitter' ? '→' : '←' }}
                      {{ arrival ? timeline.arrival : timeline.kind[item.kind] }}</strong>
                    <span>{{ copy.bridge.actor }} {{ item.actor_id }} · {{ timeline.status[item.status] }}</span>
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
          <article v-if="activeTransfer" id="transfer-detail" aria-labelledby="transfer-heading">
            <h4 id="transfer-heading" ref="detailTitle" tabindex="-1">
              #{{ activeTransfer.number }} · {{ timeline.source[activeTransfer.source] }} → {{ timeline.source[activeTransfer.destination] }}
              · {{ timeline.status[activeTransfer.status] }}
            </h4>
            <p>{{ timeline.kind[activeTransfer.kind] }} · {{ copy.bridge.actor }} {{ activeTransfer.actor_id }}
              · {{ timeline.hop }} {{ activeTransfer.hop }} · {{ timeline.transforms[activeTransfer.transform] }}</p>
            <div class="trace-preview">
              <div><strong>{{ timeline.original }}</strong><pre>{{ activeTransfer.original || '—' }}</pre></div>
              <div><strong>{{ timeline.derived }}</strong><pre>{{ activeTransfer.content || '—' }}</pre></div>
            </div>
            <dl class="provenance">
              <dt>{{ timeline.rounds }}</dt>
              <dd>{{ activeTransfer.source_round }} → {{ activeTransfer.due_round }} → {{ activeTransfer.delivery_round ?? '—' }}</dd>
              <dt>{{ timeline.origin }}</dt><dd>{{ activeTransfer.kind === 'CREATE_COMMENT' ? copy.commentId : copy.bridge.post }}
                {{ activeTransfer.source_object_id }} · {{ copy.bridge.trace }} {{ activeTransfer.source_trace_id }}</dd>
              <dt>{{ timeline.destination }}</dt>
              <dd v-if="activeTransfer.status === 'delivered'">{{ copy.bridge.post }} {{ activeTransfer.post_id }}
                · {{ copy.bridge.trace }} {{ activeTransfer.trace_id }}</dd><dd v-else>—</dd>
              <dt>{{ timeline.appearances }}</dt>
              <dd>{{ activeTransfer.status === 'delivered' ? (activeTransfer.appearances ?? copy.bridge.unknown) : '—' }}
                <span v-if="activeTransfer.first_actor !== null"> · {{ timeline.first }} {{ activeTransfer.first_actor }}</span></dd>
              <dt>{{ copy.bridge.later }}</dt><dd>{{ activeTransfer.status === 'delivered' ? activeTransfer.subsequent_actions : '—' }}</dd>
              <dt>{{ timeline.path }}</dt>
              <dd class="lineage"><template v-for="item in path" :key="item.id">
                <button v-if="item.id !== activeTransfer.id" :disabled="locked || stale" type="button" @click="showAncestor(item.id)">
                  #{{ item.number }} {{ timeline.source[item.source] }} · {{ copy.bridge.round }} {{ item.source_round }}
                </button>
                <span v-else>#{{ item.number }} {{ timeline.source[item.source] }} · {{ copy.bridge.round }} {{ item.source_round }}</span>
              </template></dd>
              <dt>{{ timeline.eventId }}</dt><dd class="mono">{{ activeTransfer.id }}</dd>
              <dt>{{ timeline.root }}</dt><dd class="mono">{{ activeTransfer.root }}</dd>
              <dt>{{ timeline.parent }}</dt><dd class="mono">{{ activeTransfer.parent ?? '—' }}</dd>
            </dl>
            <button type="button" :disabled="locked || stale" @click="returnToTransfer">
              {{ timeline.back }}
            </button>
          </article>
        </template>
        <p v-else>{{ propagation.dynamic_bridge.enabled ? timeline.none : timeline.off }}</p>
        <div class="actions">
          <button class="export-trace" type="button" :disabled="locked || stale" @click="handleTrace()">{{ timeline.export }}</button>
          <label>{{ copy.bridge.compare }}<input type="file" accept=".json" :disabled="locked || stale" @change="handleTrace"></label>
        </div>
        <p class="limitations">{{ timeline.match }}</p>
        <p v-if="fileError" role="alert">{{ timeline[fileError] }}</p>
        <template v-if="imported && !stale">
          <p role="status">{{ copy.bridge.imported }} · {{ imported.run_id }}<br>
            {{ copy.evidence }} <span class="mono">{{ imported.evidence_sha256 }}</span></p>
          <table class="comparison">
            <caption>{{ timeline.comparison }}</caption>
            <thead><tr><th scope="col">{{ timeline.metric }}</th>
              <th scope="col">{{ timeline.current }} · {{ propagation.dynamic_bridge.enabled ? timeline.enabled : copy.bridge.disabled }}</th>
              <th scope="col">{{ timeline.saved }} · {{ imported.projection.dynamic_bridge.enabled ? timeline.enabled : copy.bridge.disabled }}</th>
            </tr></thead>
            <tbody><tr v-for="(count, key) in currentCounts" :key="key">
              <th scope="row">{{ timeline.metrics[key] }}</th><td>{{ count }}</td><td>{{ importedCounts[key] }}</td>
            </tr></tbody>
          </table>
        </template>
      </section>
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
      <p v-if="page.records.length">{{ nativeOriginCopy(locale).guide }}</p>
      <ol ref="recordList" class="records" :start="page.offset + 1">
        <li v-for="{ record, label, origin, redditAction, target } in recordViews" :key="record.index" :data-index="record.index" tabindex="-1">
          <span v-if="currentLane" class="record-phase">{{ checkpointCopy[phaseOf(currentLane, record.index)] }} · {{ platform }} #{{ record.index }}</span>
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
            <strong v-if="origin" class="native-origin">{{ nativeOriginCopy(locale)[origin] }}</strong>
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
    <label class="reopen-evidence">{{ checkpointCopy.open }}
      <input ref="archivePicker" type="file" accept=".json" :disabled="busy || pending || eventPending || opening" @change="reopen">
    </label>
    <p v-if="opening" role="status">{{ checkpointCopy.opening }}</p>
    <p v-if="openError" role="alert">{{ checkpointCopy.invalid }}</p>
    <CheckpointEvidence v-if="offline" :report="offline" :locale="locale" offline @close="dismissArchive" />
  </section>
</template>
<style scoped>
.reopen-evidence input { min-width: 0; max-width: 100%; min-height: 44px; padding-block: .625rem }
.record-phase { font-size: .875rem; color: var(--muted, #46566b) }
.propagation {
  margin-block: 1rem 2rem;
  border-block: 1px solid var(--border, #b9c4d2);
  padding-block: 1rem;
}
.propagation h3, .propagation h4 { margin: 0; font-size: 1.125rem; line-height: 1.45 }
.propagation .policy { margin-bottom: 0 }
.propagation .policy + p { margin-top: .25rem }
.propagation input { max-width: 100%; min-width: 0 }
.timeline-filters, .lineage { display: flex; flex-wrap: wrap; align-items: end; gap: .75rem }
.timeline-filters label { display: grid; gap: .25rem; min-width: 0; flex: 1 1 8rem }
.timeline-filters select { width: 100% }
.propagation table { width: 100%; table-layout: fixed; border-collapse: collapse }
.propagation caption { text-align: start; line-height: 1.5; margin-bottom: .75rem }
.propagation th, .propagation td { padding: .5rem; border-bottom: 1px solid var(--border, #b9c4d2); vertical-align: top }
.propagation th { text-align: start }
.lanes th:first-child { width: 16%; text-align: center }
.lanes td + td { border-inline-start: 1px solid var(--border, #b9c4d2) }
.lanes td button { display: grid; gap: .3rem; text-align: start; width: 100%; padding: .625rem }
.lanes td button + button { margin-top: .5rem }
.lanes td button.arrival { border-style: dashed }
.lanes td button[aria-pressed="true"] {
  border-color: var(--accent, #2563eb);
  box-shadow: inset 3px 0 var(--accent, #2563eb);
  background: color-mix(in srgb, var(--accent, #2563eb) 8%, var(--surface, #fff));
}
.lanes td span { font-size: .875rem; line-height: 1.45 }
#transfer-detail { padding-block: 1rem }
.trace-preview { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem }
.trace-preview > div { border-inline-start: 3px solid var(--border, #b9c4d2); padding-inline: .75rem }
.trace-preview pre { font-family: inherit; line-height: 1.5; margin: .5rem 0 0 }
.lineage { align-items: center }
.comparison th:first-child { width: 44% }
.comparison td { font-variant-numeric: tabular-nums }
@media (max-width: 600px) {
  .trace-preview { grid-template-columns: minmax(0, 1fr) }
  .propagation th, .propagation td { padding: .35rem .15rem }
  .lanes th:first-child { width: 4.5rem; font-size: .875rem }
  .lanes td button { padding: .5rem .375rem }
  .timeline-filters label { flex-basis: 6.5rem }
}
.bridge-evidence{margin-block:1rem;padding:1rem;border:1px solid var(--border,#b9c4d2);border-radius:.5rem;overflow-wrap:anywhere}.bridge-evidence h3{margin:0}.bridge-evidence input{display:block;max-width:100%}
.native-observations{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere}.native-observations h2{font-size:24px;margin:0 0 12px}.native-observations p{line-height:1.6}.actions{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.native-observations button,.native-observations select{font:inherit;min-height:44px;max-width:100%;padding:10px 14px;border:1px solid var(--border,#b9c4d2);border-radius:4px;background:var(--surface,#fff);color:inherit;white-space:normal;overflow-wrap:anywhere}.native-observations button{cursor:pointer}.native-observations button:disabled,.native-observations select:disabled{opacity:.6;cursor:not-allowed}.native-observations :focus-visible,.feedback:focus{outline:3px solid var(--accent,#2563eb);outline-offset:3px;scroll-margin:24px}.native-observations label{display:flex;flex-wrap:wrap;align-items:center;gap:12px}.provenance,.counts{display:grid;grid-template-columns:minmax(120px,1fr) minmax(0,3fr);gap:8px 16px}.native-observations dd{margin:0;min-width:0}.mono{font-family:monospace;overflow-wrap:anywhere}.feedback{min-height:24px}.limitations{color:var(--muted,#46566b);font-size:14px}.records{padding-left:28px}.records li{padding:12px 0;border-top:1px solid var(--border,#b9c4d2);min-width:0}.event-label{font-weight:600}.native-observations summary{cursor:pointer;min-height:44px;display:list-item;align-content:center;line-height:1.5}.native-observations pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px;max-width:100%;min-width:0}.manifest ul{padding-left:20px}.manifest li{margin:12px 0}@media(max-width:600px){.native-observations{padding:16px}.provenance,.counts{grid-template-columns:minmax(0,1fr)}.native-observations dd{margin-bottom:8px}.actions button{flex:1 1 140px}}
</style>
