<script setup>
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { nativeLaunchIdentity, newNativeLaunchId, validateNativeForkPreviewResult } from '../../api/nativeLaunch.js'
import { alignOutcomes, comparisonJson, loadRecording, occurrence, verifyComparisonFile } from '../../api/experimentLab.js'
import { nativeLaunchCopyFor } from '../../i18n/nativeLaunch.js'
import { describeChange, labCopy } from '../../i18n/experimentLab.js'
import { activityCopyFor } from '../../i18n/runActivity.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver } from '../../api/access14.js'

const props = defineProps({
  record: { type: Object, required: true }, control: Object, fork: Object, boundary: Object,
  methods: { type: Object, required: true }, locale: { type: String, default: 'en' }, eligible: Boolean, locked: Boolean
})
const emit = defineEmits(['continue', 'fork', 'open', 'close'])
const t = computed(() => labCopy(props.locale))
const run = computed(() => nativeLaunchCopyFor(props.locale))
const activity = computed(() => activityCopyFor(props.locale))
const term = key => Object.hasOwn(activity.value, key) ? activity.value[key] : key
const label = key => Object.hasOwn(t.value, key) ? t.value[key] : key
const launch = computed(() => props.record.value)
const capture = computed(() => launch.value.checkpoint?.mode === 'capture')
const ready = computed(() => props.record.preparation)
const version = computed(() => launch.value.schema_version)
const identity = computed(() => nativeLaunchIdentity(launch.value))
const actors = computed(() => ready.value.actors)
const original = computed(() => ready.value.options.seed % actors.value.length)
const saved = shallowRef(null), comparison = shallowRef(null), arms = shallowRef(null), aligned = shallowRef([])
const journals = shallowRef({}), report = shallowRef(null), summary = shallowRef(null)
const outputLanguage = ref(draftLanguage(props.locale))
const output = computed(() => outputCopy(props.locale))
const canFollow = computed(() => summary.value?.language === outputLanguage.value)
function clearReport() { report.value = summary.value = null }
const cut = computed(() => props.boundary?.completed_round ?? saved.value?.cut)
const canCompare = computed(() => [props.control, props.fork].every(child =>
  child?.value.state === 'completed' && child.value.receipt && !child.value.cancel_requested))
const busy = ref(false), progress = ref(''), problem = ref(''), shared = ref(true), stage = ref(null)
const failedArm = ref('')
const locked = computed(() => busy.value || props.locked)
const preview = shallowRef(null), selected = shallowRef(null), target = ref(version.value === 4 && original.value === 0 ? 1 : 0)
const trusted = ref(''), offlineResult = ref(''), offlineError = ref(false)
let fileEpoch = 0
function forgetFile() {
  fileEpoch++
  offlineResult.value = ''
  offlineError.value = false
}
watch(trusted, forgetFile, { flush: 'sync' })
async function verifyFile(input) {
  forgetFile()
  const id = fileEpoch
  const file = input.files[0]
  input.value = ''
  if (!file) return
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error()
    const raw = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    const markdown = await verifyComparisonFile(raw, trusted.value)
    if (id === fileEpoch) offlineResult.value = markdown
  } catch { if (id === fileEpoch) offlineError.value = true }
}
const platform = ref(launch.value.request.platforms[0])
const change = computed(() => {
  if (version.value === 2) return { kind: 'swap_active_actor_v1' }
  return {
    kind: version.value === 4 ? 'replace_commenter_v1' : 'withhold_turn_v1', actor_id: target.value,
    ...(version.value === 5 ? { platform: platform.value, round: cut.value + 1 } : {}),
    ...(selected.value ? { selected_event: occurrence(selected.value) } : {})
  }
})
watch(change, () => { preview.value = null }, { flush: 'sync' })
const filter = ref(''), actor = ref(''), position = ref(0), speed = ref(1), playing = ref(false)
const suffix = computed(() => !!comparison.value && !shared.value)
const rows = computed(() => (suffix.value ? aligned.value : saved.value?.events ?? []).filter(e =>
  (!filter.value || e.platform === filter.value) && (actor.value === '' || e.actor_id === actor.value)))
const current = computed(() => rows.value[position.value])
const rounds = computed(() => [...new Set(rows.value.map(e => e.round).filter(n => n !== null))].sort((a, b) => a - b))
const tableStart = computed(() => Math.floor(position.value / 8) * 8)
const lanes = computed(() => suffix.value ? ['control', 'fork'] : ['recording'])
const laneEvent = (row, arm) => arm === 'recording' ? row : row?.[arm]
const laneTitle = arm => arm === 'recording' ? (capture.value ? t.value.shared : t.value.replay) : t.value[arm]
const laneId = arm => arm === 'recording' ? identity.value.launch_id : props[arm].value.request.run_id
const snapshots = computed(() => suffix.value ? arms.value : { recording: saved.value })
const signed = n => n === null ? t.value.unknown : new Intl.NumberFormat(props.locale, { signDisplay: 'exceptZero', maximumFractionDigits: 8 }).format(n)
const ceiling = computed(() => {
  const raw = launch.value.ceiling_microusd
  if (!raw) return t.value.unknown
  if (!Number.isSafeInteger(Number(raw))) return raw + ' µUSD'
  return new Intl.NumberFormat(props.locale, { style: 'currency', currency: 'USD', maximumFractionDigits: 6 }).format(Number(raw) / 1e6)
})
const describe = e => e ? [e.platform + ' #' + e.index, t.value.round + ' ' + (e.round ?? '—'),
  t.value.actor + ' ' + (e.actor_id ?? '—'), term(e.kind)].join(' · ') : t.value.unmatched
function timestamp(event) {
  const utc = event?.record.recorded_at_utc
  if (typeof utc !== 'string' || !/(Z|[+-]\d\d:\d\d)$/.test(utc) || !Number.isFinite(Date.parse(utc))) return ''
  return new Date(utc).toLocaleString(props.locale, { dateStyle: 'medium', timeStyle: 'long' })
}

let timer, epoch = 0
function pause() {
  clearInterval(timer)
  playing.value = false
}
function play() {
  if (playing.value) return pause()
  if (position.value === rows.value.length - 1) position.value = 0
  playing.value = true
  timer = setInterval(() => {
    if (document.hidden || position.value >= rows.value.length - 1) return pause()
    position.value++
    if (position.value >= rows.value.length - 1) pause()
  }, 1600 / speed.value)
}
function seek(index) {
  pause()
  position.value = Math.max(0, Math.min(rows.value.length - 1, index))
}
function switchHistory(prefix) {
  shared.value = prefix
  filter.value = actor.value = ''
  seek(0)
}
watch([filter, actor], () => seek(0), { flush: 'sync' })
watch(speed, pause)
watch(() => props.locked, pause)
const detail = shallowRef(null), dialog = ref(null)
let trigger
async function show(e, arm) {
  if (!e) return
  pause()
  trigger = document.activeElement
  detail.value = { event: e, arm }
  await nextTick()
  dialog.value?.showModal()
}
function dismiss() {
  detail.value = null
  if (trigger?.isConnected) trigger.focus()
}
function firstDifference() {
  const first = comparison.value.first_difference
  switchHistory(false)
  const index = rows.value.findIndex(row => ['control', 'fork'].some(arm =>
    first[arm] && row[arm]?.platform === first.platform && row[arm]?.index === first[arm].index))
  if (index >= 0) seek(index)
  stage.value?.focus()
}
function reset() {
  pause()
  journals.value = {}
  clearReport()
  forgetFile()
  dialog.value?.close?.()
  comparison.value = saved.value = arms.value = selected.value = preview.value = null
  aligned.value = []
  switchHistory(true)
}
function fail(e, arm = '') {
  reset()
  problem.value = ['unauthorized', 'origin_denied', 'source_denied', 'not_found', 'disconnected', 'tombstoned'].includes(e?.code)
    ? 'denied' : ['conflict', 'invalid_reply', 'evidence_invalid'].includes(e?.code) ? 'conflict'
      : e?.code === 'result_too_large' ? 'tooLarge' : 'error'
  failedArm.value = problem.value === 'denied' ? '' : arm
}
function cancel() {
  epoch++
  props.methods.clearLab?.()
  busy.value = false
  progress.value = ''
  pause()
}
onBeforeUnmount(cancel)
const pageSize = 5
const journalLabel = row => ['#' + row.seq, row.platform, t.value.round + ' ' + row.round,
  t.value.actor + ' ' + (row.actor_id ?? '—'), term(row.kind), term(row.action), term(row.outcome)].filter(Boolean).join(' · ')
function showDecision(row, arm) {
  return show({ ...row, index: row.platform_index, record: row, decision: true }, arm)
}
async function readJournal(arm, offset = 0, citation = null) {
  if (locked.value) return
  const life = ++epoch
  const source = arm === 'recording' ? saved.value : arms.value[arm]
  const target = arm === 'recording' ? launch.value : props[arm].value
  pause()
  busy.value = true
  progress.value = problem.value = ''
  try {
    const page = await props.methods.recording({ ...nativeLaunchIdentity(target), stream: 'journal', offset, limit: pageSize })
    if (life !== epoch) return
    if (page.revision !== source.revision || page.total !== source.journal_count ||
        page.launch_id !== source.launch_id) return fail({ code: 'conflict' })
    journals.value = { ...journals.value, [arm]: { ...page, offset } }
    if (citation) {
      const event = page.events.find(row => row.event_id === citation.event_id && row.platform === citation.platform &&
        row.seq === citation.seq && row.platform_index === citation.index &&
        row.sha256 === citation.sha256 && row.actor_id === citation.actor_id && row.round === citation.round)
      if (!event) return fail({ code: 'conflict' })
      await showDecision(event, arm)
    }
  } catch (e) {
    if (life === epoch) fail(e)
  } finally {
    if (life === epoch) busy.value = false
  }
}
function saveReceipt(value, format, name, hash) {
  const markdown = format === 'md'
  const link = document.createElement('a')
  link.download = name + '-' + hash + '.' + format
  link.href = URL.createObjectURL(new Blob([markdown ? value.markdown : comparisonJson(value)],
    { type: markdown ? 'text/markdown;charset=utf-8' : 'application/json' }))
  try { link.click() } finally { setTimeout(() => URL.revokeObjectURL(link.href), 1000) }
}
async function getReport(question, format = '') {
  if (!comparison.value || locked.value || !canCompare.value) return
  if (format ? report.value?.question !== question : question !== 'summary' && !canFollow.value) return
  const life = ++epoch
  const query = { control: nativeLaunchIdentity(props.control.value), fork: nativeLaunchIdentity(props.fork.value),
    language: format ? report.value.language : outputLanguage.value, digest: comparison.value.digest, question,
    parent_revision: question === 'summary' ? null : summary.value.revision }
  pause()
  busy.value = true
  progress.value = problem.value = ''
  try {
    const fresh = await props.methods.report(query)
    if (life !== epoch) return
    if (fresh.language !== query.language || fresh.cut !== comparison.value.cut || ![saved.value, arms.value.control, arms.value.fork].every((source, i) =>
      source.launch_id === fresh.sources[i].run_id && source.revision === fresh.sources[i].recording_revision)) {
      return fail({ code: 'conflict' })
    }
    if (format) {
      if (fresh.revision !== report.value?.revision) return fail({ code: 'conflict' })
      if (!await mayDeliver() || life !== epoch || fresh.revision !== report.value?.revision) return
      saveReceipt(fresh, format, 'experiment-report', fresh.revision)
    } else {
      if (question === 'summary') summary.value = fresh
      report.value = fresh
    }
  } catch (e) {
    if (life === epoch) fail(e)
  } finally {
    if (life === epoch) busy.value = false
  }
}
function openCitation(item) {
  if (locked.value || !report.value || !report.value.evidence.includes(item)) return
  const source = arms.value[item.arm]
  if (source.launch_id !== item.run_id) return fail({ code: 'conflict' })
  switchHistory(false)
  if (item.stream === 'journal') return readJournal(item.arm, Math.floor((item.seq - 1) / pageSize) * pageSize, item)
  const event = source.events.find(e => e.platform === item.platform && e.index === item.index &&
    e.sha256 === item.sha256 && e.actor_id === item.actor_id && e.round === item.round)
  if (!event) return fail({ code: 'conflict' })
  const index = aligned.value.findIndex(row => row[item.arm] === event)
  if (index >= 0) seek(index)
  show(event, item.arm)
}
async function read(compare = false, format = '') {
  if (locked.value || compare && !canCompare.value) return
  const life = ++epoch, active = () => epoch === life
  busy.value = true
  problem.value = progress.value = ''
  const old = comparison.value?.digest
  let reading = ''
  const load = row => loadRecording(props.methods.recording, row.value, active,
    (done, total) => { progress.value = done + ' / ' + total })
  try {
    pause()
    if (!format) reset()
    const pair = compare ? { control: nativeLaunchIdentity(props.control.value), fork: nativeLaunchIdentity(props.fork.value) } : null
    if (format) {
      const fresh = await props.methods.compare(pair)
      if (!active()) return
      if (!old || fresh.digest !== old) return fail({ code: 'conflict' })
      if (!await mayDeliver() || !active() || old !== comparison.value?.digest) return
      saveReceipt(fresh, format, 'comparison', fresh.digest)
      return
    }
    reading = compare ? 'shared' : ''
    const parent = await load(props.record)
    if (!active()) return
    if (capture.value && props.boundary && parent.cut !== props.boundary.completed_round) return fail({ code: 'conflict' })
    if (compare) {
      reading = 'control'
      const control = await load(props.control)
      if (!active()) return
      reading = 'fork'
      const fork = await load(props.fork)
      if (!active()) return
      reading = ''
      const result = await props.methods.compare(pair)
      if (!active()) return
      if (result.cut !== parent.cut || result.parent_id !== identity.value.launch_id ||
          result.checkpoint_sha256 !== launch.value.receipt.evidence_sha256) return fail({ code: 'conflict' })
      aligned.value = alignOutcomes(parent, control, fork, result)
      arms.value = { control, fork }
      comparison.value = result
      switchHistory(false)
    }
    saved.value = parent
  } catch (e) {
    if (active()) fail(e, reading)
  } finally {
    if (active()) busy.value = false
  }
}
async function previewFork() {
  if (locked.value || !props.eligible || props.fork || cut.value == null) return
  pause()
  const life = ++epoch
  preview.value = null
  busy.value = true
  problem.value = progress.value = ''
  try {
    const selector = { ...identity.value, fork_launch_id: newNativeLaunchId(),
      ...(version.value === 2 ? {} : { intervention: change.value }) }
    const reply = await props.methods.forkPreview(selector)
    if (life !== epoch) return
    const payload = validateNativeForkPreviewResult(reply, selector, launch.value)
    preview.value = { selector, payload }
  } catch (e) {
    if (life === epoch) fail(e)
  } finally {
    if (life === epoch) busy.value = false
  }
}
</script>
<template>
  <section class="experiment-lab" :aria-label="t.title" :lang="locale">
    <header class="bar">
      <h3>{{ t.title }}</h3>
      <button type="button" @click="emit('close')">{{ t.close }}</button>
    </header>
    <p>{{ t.readOnly }}</p>
    <code>{{ identity.launch_id }}</code>
    <p v-if="cut != null">{{ t.boundary }} <strong>{{ cut }} / {{ launch.request.max_rounds }}</strong></p>
    <p v-else-if="capture">{{ t.wait }}</p>
    <div class="bar">
      <button type="button" class="replay accent" :disabled="locked" @click="read()">{{ t.replay }}</button>
      <template v-if="capture">
        <button v-if="eligible && !control" type="button" :disabled="locked || cut == null" @click="emit('continue')">{{ t.plan }}</button>
        <button v-for="arm in [control, fork].filter(Boolean)" :key="arm.value.request.run_id" type="button" :disabled="locked" @click="emit('open', arm)">
          {{ arm.value.checkpoint.mode === 'fork' ? t.fork : t.control }} · {{ run.states[arm.value.state] }}
        </button>
        <button type="button" class="compare" :disabled="locked || !canCompare" @click="read(true)">{{ t.compare }}</button>
      </template>
    </div>
    <p v-if="capture && !canCompare">{{ t.requires }}</p>
    <p role="status" aria-atomic="true">
      <template v-if="busy">{{ t.busy }} {{ progress }}</template>
      <strong v-else-if="problem"><template v-if="failedArm">{{ t[failedArm] }} · </template>{{ t[problem] }}</strong>
      <template v-else-if="saved">{{ t.event }} · {{ saved.total }} · {{ t.journal }} · {{ saved.journal_count }}</template>
    </p>
    <button v-if="busy && !props.locked" type="button" @click="cancel">{{ t.cancel }}</button>
    <div v-if="saved" class="player">
      <div v-if="comparison">
        <p>{{ t.caution }}</p>
        <strong>{{ describeChange(comparison.intervention, locale) }} · {{ label(comparison.application) }}</strong>
        <div v-if="comparison.receipt" class="application-receipt">
          <p>{{ t.natural }} · {{ comparison.receipt.data.natural_selection.join(', ') || '—' }}<br>
            {{ t.effective }} · {{ comparison.receipt.data.effective_selection.join(', ') || '—' }}</p>
          <details><summary>{{ run.receipt }}</summary><pre>{{ JSON.stringify(comparison.receipt, null, 2).slice(0, 16384) }}</pre></details>
          <button type="button" @click="showDecision(comparison.receipt, 'fork')">{{ run.intervention }} · {{ t.evidence }}</button>
        </div>
        <section v-if="comparison.first_decision" class="first-decision">
          <h4>{{ t.firstDecision }}</h4>
          <div v-for="arm in ['control', 'fork']" :key="arm" class="bar">
            <strong>{{ laneTitle(arm) }}</strong>
            <button v-if="comparison.first_decision[arm]" type="button" @click="showDecision(comparison.first_decision[arm], arm)">
              {{ journalLabel(comparison.first_decision[arm]) }}
            </button>
            <span v-else>{{ t.unmatched }}</span>
          </div>
        </section>
        <p v-else-if="comparison.first_decision === null">{{ t.noDecision }}</p>
        <p v-if="comparison.coverage.length">{{ comparison.coverage.map(label).join(' · ') }}</p>
        <div class="bar">
          <button type="button" :aria-pressed="shared" @click="switchHistory(true)">{{ t.shared }}</button>
          <button type="button" :aria-pressed="!shared" @click="switchHistory(false)">{{ t.control }} / {{ t.fork }}</button>
          <button v-if="comparison.first_difference" type="button" class="first-difference" @click="firstDifference">{{ t.first }}</button>
          <span v-else>{{ t.none }}</span>
        </div>
      </div>
      <div class="bar filters">
        <label>{{ t.platform }}<select v-model="filter"><option value="">{{ t.all }}</option>
          <option v-for="p in launch.request.platforms" :key="p">{{ p }}</option>
        </select></label>
        <label>{{ t.actor }}<select v-model="actor"><option value="">{{ t.all }}</option>
          <option v-for="(a, i) in actors" :key="i" :value="i">{{ i }} · {{ a.name }}</option>
        </select></label>
        <label>{{ t.round }}<select :value="current?.round ?? ''" @change="seek(rows.findIndex(e => e.round === Number($event.target.value)))">
          <option disabled value="">—</option>
          <option v-for="r in rounds" :value="r" :key="r">{{ r }}</option>
        </select></label>
      </div>
      <div v-if="rows.length" class="bar transport">
        <button type="button" :disabled="!position" @click="seek(position-1)">{{ t.previous }}</button>
        <button type="button" :disabled="rows.length < 2" @click="play">{{ playing ? t.pause : t.play }}</button>
        <button type="button" :disabled="position >= rows.length - 1" @click="seek(position+1)">{{ t.next }}</button>
        <label>{{ t.speed }}<select v-model="speed"><option v-for="n in [0.5, 1, 2, 4]" :key="n" :value="n">{{ n }}×</option></select></label>
        <label class="range">{{ t.position }} {{ position+1 }} / {{ rows.length }}
          <input type="range" :min="0" :max="rows.length-1" :value="position" @input="seek(Number($event.target.value))">
        </label>
      </div>
      <p v-else>{{ t.empty }}</p>
      <p>{{ t.keys }}</p>
      <div ref="stage" class="lanes" tabindex="0" role="group" :aria-label="t.position + ' · ' + t.keys"
        @keydown.left.self.prevent="seek(position-1)" @keydown.right.self.prevent="seek(position+1)"
        @keydown.enter.self.prevent="show(laneEvent(current, lanes[0]) ?? current?.fork, laneEvent(current, lanes[0]) ? lanes[0] : 'fork')">
        <section v-for="arm in lanes" :key="arm" :data-arm="arm">
          <h4>{{ laneTitle(arm) }} · {{ t.round }} {{ current?.round ?? '—' }}</h4>
          <code>{{ laneId(arm) }}</code>
          <template v-if="laneEvent(current, arm)">
            <p>{{ describe(laneEvent(current, arm)) }}</p>
            <p>{{ t.result }} · {{ laneEvent(current, arm).success === null ? t.unknown : laneEvent(current, arm).success ? t.success : t.failure }}</p>
            <p v-if="timestamp(laneEvent(current, arm))">{{ t.recorded }} · {{ timestamp(laneEvent(current, arm)) }}</p>
            <button type="button" class="evidence" @click="show(laneEvent(current, arm), arm)">{{ t.evidence }}</button>
            <button v-if="capture && !fork && !suffix" type="button" :disabled="locked" @click="pause(); selected = current">{{ t.select }}</button>
          </template>
          <p v-else>{{ t.unmatched }}</p>
          <p>{{ activity.graph }} · <strong>{{ label(snapshots[arm].graph.state) }}</strong></p>
          <div class="decision-journal">
            <button v-if="snapshots[arm].journal_count" class="open-journal" type="button"
              :disabled="locked" @click="readJournal(arm)">{{ t.decisions }} · {{ snapshots[arm].journal_count }}</button>
            <span v-else>{{ t.journal_unavailable }}</span>
            <template v-if="journals[arm]">
              <p role="status">{{ activity.records }} {{ journals[arm].offset + 1 }}–{{ journals[arm].offset + journals[arm].events.length }} / {{ journals[arm].total }}</p>
              <div v-for="entry in journals[arm].events" :key="entry.event_id" class="decision">
                <button type="button" @click="showDecision(entry, arm)">{{ journalLabel(entry) }}</button>
                <small>{{ t.graphReceipt }} · {{ term(entry.graph_state) }}</small>
              </div>
              <div class="bar">
                <button type="button" :disabled="locked || !journals[arm].offset"
                  @click="readJournal(arm, journals[arm].offset - pageSize)">{{ activity.previous }}</button>
                <button type="button" :disabled="locked || journals[arm].next == null"
                  @click="readJournal(arm, journals[arm].next)">{{ activity.next }}</button>
              </div>
            </template>
          </div>
          <details>
            <summary>{{ t.coverage }}</summary>
            <p>{{ t.graphReceipt }} · {{ snapshots[arm].graph.verified }} / {{ snapshots[arm].graph.total }} · {{ label(snapshots[arm].graph.state) }}</p>
            <p>{{ snapshots[arm].coverage.map(label).join(' · ') }}</p>
            <p v-if="snapshots[arm].intervention">{{ describeChange(snapshots[arm].intervention, locale) }} · {{ label(snapshots[arm].application) }}</p>
            <p v-for="(totals, p) of snapshots[arm].counts" :key="p">
              <strong>{{ p }}</strong> · {{ t.actions }} {{ totals.actions }} · {{ t.successes }} {{ totals.successes }} · {{ t.failures }} {{ totals.failures }} · {{ t.actors }} {{ totals.actors }}
            </p>
            <code>SHA-256 · {{ snapshots[arm].revision }}</code>
            <details v-if="snapshots[arm].manifest"><summary>{{ t.inventory }}</summary>
              <pre>{{ JSON.stringify(snapshots[arm].manifest, null, 2).slice(0, 16384) }}</pre>
            </details>
          </details>
        </section>
      </div>
      <details v-if="rows.length">
        <summary>{{ t.table }} · {{ tableStart + 1 }}–{{ Math.min(tableStart + 8, rows.length) }} / {{ rows.length }}</summary>
        <div class="table-scroll" tabindex="0" role="region" :aria-label="t.table">
        <table>
          <thead><tr><th scope="col">#</th><th v-for="arm in lanes" :key="arm" scope="col">{{ laneTitle(arm) }}</th></tr></thead>
          <tbody><tr v-for="(row, index) in rows.slice(tableStart, tableStart + 8)" :key="tableStart + index" :aria-current="tableStart + index === position">
            <th scope="row">{{ tableStart + index + 1 }}</th>
            <td v-for="arm in lanes" :key="arm"><button v-if="laneEvent(row, arm)" type="button" @click="seek(tableStart + index); show(laneEvent(row, arm), arm)">{{ describe(laneEvent(row, arm)) }}</button>
              <span v-else>{{ t.unmatched }}</span></td>
          </tr></tbody>
        </table>
        </div>
        <div class="bar">
          <button type="button" :disabled="!tableStart" :aria-label="t.position + ' −8'" @click="seek(tableStart - 8)">−8</button>
          <button type="button" :disabled="tableStart + 8 >= rows.length" :aria-label="t.position + ' +8'" @click="seek(tableStart + 8)">+8</button>
        </div>
      </details>
      <template v-if="comparison">
        <div class="table-scroll" tabindex="0" role="region" :aria-label="t.difference">
        <table class="metrics">
          <caption>{{ t.difference }}</caption>
          <thead><tr><th scope="col">{{ t.platform }}</th><th scope="col">{{ t.control }}</th><th scope="col">{{ t.fork }}</th><th scope="col">Δ</th></tr></thead>
          <tbody><tr v-for="(m, i) in comparison.metrics" :key="i">
            <th scope="row">{{ m.platform }} · {{ m.metric === 'selected' ? t.selectedActors : label(m.metric) }}</th>
            <td>{{ m.control ?? t.unknown }}</td><td>{{ m.fork ?? t.unknown }}</td><td>{{ signed(m.delta) }}</td>
          </tr></tbody>
        </table>
        </div>
        <p>{{ t.offline }}</p><code>SHA-256 · {{ comparison.digest }}</code>
        <div class="bar">
          <button type="button" :disabled="locked" @click="read(true, 'json')">{{ t.export }} JSON</button>
          <button type="button" :disabled="locked" @click="read(true, 'md')">{{ t.export }} Markdown</button>
        </div>
        <section v-if="methods.report" class="lab-report">
          <h4>{{ t.summary }}</h4>
          <p>{{ t.reportsHint }}</p>
          <label for="lab-output-language">{{ output.language }}
            <select id="lab-output-language" v-model="outputLanguage" :disabled="locked"
              :aria-describedby="summary && !canFollow ? 'lab-new-summary' : undefined">
              <option v-for="(name, key) in outputLanguages" :key="key" :lang="key" :value="key">{{ name }}</option>
            </select>
          </label>
          <p v-if="summary && !canFollow" id="lab-new-summary" role="status">{{ output.newSummary }}</p>
          <div class="bar">
            <button v-for="question of ['summary', 'challenge', 'followup']" :key="question" type="button"
              :data-question="question" :disabled="locked || question !== 'summary' && !canFollow"
              @click="getReport(question)">{{ t[question] }}</button>
          </div>
          <template v-if="report">
            <strong role="status">{{ t[report.question] }} · {{ t.verified }} · {{ output[report.language] }}</strong>
            <code>SHA-256 · {{ report.revision }}</code>
            <pre tabindex="0" :lang="report.language" dir="auto">{{ report.markdown }}</pre>
            <div v-if="report.evidence.length" class="bar">
              <strong>{{ t.citations }}</strong>
              <button v-for="item in report.evidence" :key="item.id" class="report-citation" type="button"
                :disabled="locked" @click="openCitation(item)">
                {{ item.id }} · {{ laneTitle(item.arm) }} · {{ item.platform }} · {{ item.stream === 'journal' ? t.decisions : t.event }} #{{ item.seq ?? item.index }}
              </button>
            </div>
            <div class="bar">
              <button type="button" :disabled="locked" @click="getReport(report.question, 'json')">{{ t.export }} JSON</button>
              <button type="button" :disabled="locked" @click="getReport(report.question, 'md')">{{ t.export }} Markdown</button>
            </div>
          </template>
        </section>
      </template>
      <dialog ref="dialog" @close="dismiss" :aria-label="t.evidence">
        <template v-if="detail">
          <button type="button" autofocus @click="dialog.close()">{{ t.close }}</button>
          <h4>{{ laneTitle(detail.arm) }} · {{ detail.event.decision ? journalLabel(detail.event) : describe(detail.event) }}</h4>
          <code>{{ laneId(detail.arm) }} · SHA-256 {{ detail.event.sha256 }}</code>
          <pre>{{ JSON.stringify(detail.event.record, null, 2).slice(0, 16384) }}{{ JSON.stringify(detail.event.record, null, 2).length > 16384 ? '…' : '' }}</pre>
        </template>
      </dialog>
    </div>
    <template v-if="capture">
      <details>
        <summary>{{ t.fixed }}</summary>
        <p>{{ ready.source.source_name }} · {{ run.revision }} {{ launch.request.project_revision }} · {{ run.seed }} {{ launch.request.seed }}</p>
        <p>{{ run.model }} · {{ launch.model_label }} · {{ launch.request.platforms.join(' / ') }}</p>
        <p v-for="(a, i) in actors" :key="i">{{ t.actor }} {{ i }} · {{ a.name }}</p>
        <code>{{ run.lineage }} · {{ launch.receipt.evidence_sha256 }}</code>
        <pre>{{ JSON.stringify(ready.options, null, 2).slice(0, 8192) }}</pre>
      </details>
      <p>{{ t.cost }} · {{ ceiling }}</p>
      <p>{{ t.start }}</p>
      <fieldset v-if="eligible && !fork && cut != null" :disabled="locked">
        <legend>{{ run.intervention }}</legend>
        <p v-if="selected">{{ t.selected }} · {{ describe(selected) }} · <code>{{ selected.sha256 }}</code></p>
        <div class="bar">
          <label v-if="version === 5">{{ t.platform }}
            <select v-model="platform"><option v-for="p in launch.request.platforms" :key="p">{{ p }}</option></select>
          </label>
          <label v-if="version !== 2">{{ t.actor }}
            <select v-model="target"><option v-for="(a, i) in actors" :key="i" :disabled="version === 4 && i === original" :value="i">{{ i }} · {{ a.name }}</option></select>
          </label>
        </div>
        <p>{{ describeChange(change, locale) }}</p>
        <p v-if="version === 5">{{ t.conditional }}</p>
        <button type="button" class="preview-fork" @click="previewFork">{{ t.preview }}</button>
        <div v-if="preview">
          <p>{{ t.boundary }} {{ cut }} · {{ describeChange(preview.payload.checkpoint.intervention, locale) }}</p>
          <code>{{ preview.payload.launch_id }} · {{ preview.payload.checkpoint.checkpoint_sha256 }}</code>
          <button type="button" class="confirm-fork accent" @click="emit('fork', preview)">{{ t.confirm }}</button>
        </div>
      </fieldset>
    </template>
    <details class="offline">
      <summary>{{ t.checkFile }}</summary>
      <label>{{ t.trusted }}<input v-model.trim="trusted" maxlength="64" autocomplete="off" spellcheck="false"></label>
      <label>{{ t.file }}<input type="file" accept=".json,application/json" :disabled="trusted.length !== 64" @change="verifyFile($event.target)"></label>
      <p role="status">{{ offlineError ? t.mismatch : offlineResult ? t.verified : '' }}</p>
      <pre v-if="offlineResult">{{ offlineResult.slice(0, 32768) }}</pre>
    </details>
  </section>
</template>
<style scoped>
.experiment-lab { color:var(--ink,#172638); background:var(--surface,#fff); border-block:2px solid var(--accent,#356b63); padding-block:1rem; overflow-wrap:anywhere; container-type:inline-size }
.bar,.lanes { display:flex; flex-wrap:wrap; align-items:center; gap:.65rem; margin-block:.65rem }
header.bar { justify-content:space-between }
h3,h4,p { margin:.5rem 0 }
code,pre { font: .875rem/1.6 ui-monospace,monospace; white-space:pre-wrap; overflow-wrap:anywhere }
code { display:block; margin-block:.6rem }
button,select,summary,input { font:inherit; color:var(--primary,#174d96); max-width:100%; min-height:44px; cursor:pointer; touch-action:manipulation }
button,select { padding:.5rem .75rem; border-radius:5px; background:var(--surface,#fff); border:1px solid var(--border,#8996a7); overflow-wrap:anywhere }
button.accent,button[aria-pressed=true] { background:var(--primary,#174d96); color:white }
button:disabled { opacity:.68; cursor:default }
button:hover:enabled,summary:hover { text-decoration:underline }
summary { padding-block:.5rem; font-weight:600 }
label { display:grid; gap:.3rem; min-width:0; max-width:100% }
.range { flex:1 1 100% }
input[type=range] { width:100%; margin:0 }
fieldset,details,.player,.lanes>section { min-width:0 }
fieldset,.lanes>section { padding:.75rem; border:1px solid var(--border,#b9c4d2); border-radius:6px; margin:0 }
.lanes { align-items:stretch }
.lanes>section { flex:1 1 17rem; border-top:3px solid var(--accent,#356b63) }
.lanes>[data-arm=fork] { border-top-color:var(--primary,#174d96) }
.decision { display:grid; gap:.2rem; margin-block:.75rem }
.decision button { text-align:start }
.first-decision,.application-receipt,.lab-report { margin-block:1rem; padding-inline-start:.8rem; border-inline-start:3px solid var(--accent,#356b63) }
.application-receipt { border-color:var(--primary,#174d96) }
.lab-report pre { max-height:26rem; overflow:auto }
.table-scroll { max-width:100%; overflow:auto }
.table-scroll table { min-width:22rem }
.lab-report select { box-sizing:border-box; width:fit-content }
.lanes h4 { position:sticky; top:0; background:var(--surface,#fff); padding-block:.45rem; margin:0 }
table { width:100%; border-collapse:collapse; margin-block:.75rem; font-size:.9rem }
th,td { text-align:start; vertical-align:top; border-bottom:1px solid var(--border,#b9c4d2); padding:.4rem }
tr[aria-current=true] { border-inline-start:4px solid var(--primary,#174d96) }
caption { text-align:start; font-weight:bold }
dialog { max-width:min(42rem,92vw); max-height:85dvh; background:var(--surface,#fff); color:inherit; border:1px solid var(--border,#b9c4d2); border-radius:8px }
dialog::backdrop { background:#0e162c80 }
:focus-visible { outline:3px solid var(--primary,#174d96); outline-offset:3px }
@container (max-width: 28rem) {
  .bar>label,.bar>button { flex:1 1 100% }
  .lanes>section { padding:.5rem }
  th,td,td button { padding:.2rem }
}
</style>
