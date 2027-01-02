<script setup>
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { newNativeLaunchId } from '../../api/nativeLaunch.js'
import { factors, nextMember, terminal, validDesign, verifyControlledFile } from '../../api/controlledExperiments.js'
import { controlledCopy } from '../../i18n/controlledExperiments.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver } from '../../api/access14.js'
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'
import ControlledReport from './ControlledReport.vue'

const props = defineProps({
  request: { type: Function, required: true },
  ready: Object, source: Object, connected: Boolean, busy: Boolean,
  resetVersion: Number, displayGraphId: String, locale: String
})
const t = computed(() => controlledCopy(props.locale))
const output = computed(() => outputCopy(props.locale))
const saved = shallowRef(null), plan = shallowRef(null), report = shallowRef(null), summary = shallowRef(null)
const title = ref(''), factor = ref('seed'), draft = ref([])
const left = ref(1), right = ref(2), language = ref('en')
const notice = ref(''), pending = shallowRef(null), status = ref(null)
const feedback = computed(() => {
  const key = notice.value
  if (!key) return ''
  return Object.hasOwn(t.value.native.errors, key) ? t.value.native.errors[key] : t.value[key]
})
const canFollow = computed(() => summary.value?.language === language.value)
const file = shallowRef(null), trusted = ref(''), fileResult = ref('')
const offset = ref(0)
const next = computed(() => plan.value && nextMember(plan.value.members))
const locked = computed(() => props.busy || !!pending.value || !props.connected)
const eligible = computed(() => {
  const { ready, source, displayGraphId } = props
  return !!(ready?.state === 'ready' && ready.receipt && ready.model_calls_started &&
    ready.actors.length >= 2 && ready.display_graph_id === displayGraphId && source &&
    ready.scope.project_id === source.project_id && ready.source.source_revision === source.source_revision &&
    ready.source.source_sha256 === source.text_sha256)
})
const actorCounts = computed(() => Array.from({ length: Math.min(props.ready.actors.length, 8) - 1 }, (_, i) => 2 + i))
const available = f => f === 'population' ? props.ready.actors.length > 2 :
  f === 'horizon' ? props.ready.options.max_rounds > 1 : true
const base = computed(() => draft.value[0])
const legal = computed(() => eligible.value && validDesign(factor.value, draft.value, props.ready, saved.value?.models))
const compatible = computed(() => plan.value && left.value !== right.value && (plan.value.factor !== 'population' ||
  plan.value.members[left.value - 1]?.seed === plan.value.members[right.value - 1]?.seed))
const label = m => '#' + m.ordinal + ' · ' + t.value.seed + ' ' + m.seed + ' · ' + m.actors + ' ' +
  t.value.actors + ' · ' + m.rounds + ' ' + t.value.round + ' · ' + m.model
let declaration
function design() {
  declaration = null
  draft.value = []
  if (!eligible.value || !saved.value?.models.length) return
  const { actors, options } = props.ready
  const first = { seed: options.seed, rounds: options.max_rounds, actors: Math.min(8, actors.length), model: saved.value.models[0] }
  const second = { ...first }
  if (factor.value === 'population') first.actors = 2
  if (factor.value === 'seed') second.seed = (first.seed + 1) % 4294967296
  if (factor.value === 'horizon') first.rounds--
  draft.value = [first, second]
}
function variable(key) {
  return ({ seed: ['seed'], population: ['seed', 'actors'], horizon: ['rounds'] })[factor.value].includes(key)
}
function propagate(key) {
  if (!variable(key)) for (const row of draft.value.slice(1)) row[key] = base.value[key]
}
function clearReport() {
  report.value = summary.value = null
}
function clearPlan() {
  clearReport()
  plan.value = null
  left.value = 1
  right.value = 2
  language.value = draftLanguage(props.locale)
}
function reset() {
  pending.value?.abort()
  pending.value = null
  clearPlan()
  offset.value = 0
  saved.value = file.value = null
  notice.value = title.value = fileResult.value = trusted.value = ''
  factor.value = 'seed'
  design()
}
watch(() => [props.connected, props.displayGraphId, props.source, props.ready, props.resetVersion], reset, { immediate: true, flush: 'sync' })
onBeforeUnmount(() => pending.value?.abort())
function saveFile(data, format) {
  const link = document.createElement('a')
  const json = format === 'json'
  const url = URL.createObjectURL(new Blob([json ? data.json : data.report.markdown],
    { type: json ? 'application/json' : 'text/markdown;charset=utf-8' }))
  try {
    link.href = url
    link.download = 'experiment-' + data.report.digest + '.' + format
    link.click()
  } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
const gate = useAllowanceGate('native', () => next.value?.model)
async function run(query, context = {}, format) {
  if (locked.value) return
  if (query.action === 'advance' && (!await gate.verify() || locked.value ||
      plan.value !== context.plan || next.value?.ordinal !== query.ordinal)) return
  const owner = new AbortController()
  pending.value = owner
  notice.value = ''
  const trigger = document.activeElement
  try {
    const data = await props.request(query, context, owner.signal)
    if (owner !== pending.value || owner.signal.aborted) return
    if (query.action === 'list') {
      clearPlan()
      offset.value = query.offset ?? 0
      saved.value = data
      factor.value = 'seed'
      design()
    } else if (format) {
      if (!await mayDeliver() || owner !== pending.value || owner.signal.aborted || report.value?.digest !== query.digest) return
      saveFile(data, format)
    } else if (['read', 'report'].includes(query.action)) {
      const r = data.report
      left.value = r.left
      right.value = r.right
      language.value = r.language
      summary.value = r.question === 'summary' ? r : null
      report.value = r
      if (!plan.value.reports.some(item => item.digest === r.digest)) {
        const { digest, left, right, language, question, parent_revision } = r
        plan.value = { ...plan.value, reports: [...plan.value.reports, { digest, left, right, language, question, parent_revision }] }
      }
    } else {
      if (plan.value?.experiment_id !== data.experiment_id) {
        clearPlan()
        if (data.factor === 'population') {
          const match = data.members.find(m => m.seed === data.members[0].seed && m.actors !== data.members[0].actors)
          if (match) right.value = match.ordinal
        }
      }
      clearReport()
      plan.value = data
      if (query.action === 'plan') {
        const { experiment_id, title, revision } = data
        saved.value = { ...saved.value, plans: [{ experiment_id, title, revision }, ...saved.value.plans.filter(p => p.experiment_id !== experiment_id)] }
        declaration = null
      }
    }
    notice.value = format ? 'verified' : query.action === 'list' && !saved.value.plans.length ? 'noPlans' : 'loaded'
  } catch (error) {
    if (owner !== pending.value) return
    clearPlan()
    if (['not_found', 'tombstoned', 'source_denied', 'unauthorized', 'origin_denied', 'invalid_reply'].includes(error?.code)) saved.value = null
    notice.value = error?.code === 'cancelled' ? 'stoppedRead' :
      ['conflict', 'deadline', 'transport_failure'].includes(error?.code) ? 'stale' :
      Object.hasOwn(t.value.native.errors, error?.code) ? error.code : 'error'
  } finally {
    if (pending.value === owner) {
      pending.value = null
      if (['advance', 'cancel', 'open'].includes(query.action)) gate.refresh()
      await nextTick()
      if (!pending.value && (document.activeElement === document.body || document.activeElement === trigger)) status.value?.focus()
    }
  }
}
function save() {
  if (!legal.value || !title.value.trim() || locked.value) return
  const { operation_id, plan_sha256 } = props.ready
  const payload = { action: 'plan', title: title.value.trim(), factor: factor.value,
    preparation: { operation_id, plan_sha256 }, members: draft.value }
  const body = JSON.stringify(payload)
  if (declaration?.body !== body) declaration = { body, id: newNativeLaunchId() }
  return run({ ...payload, experiment_id: declaration.id }, { ready: props.ready, models: saved.value.models })
}
function open(item, refresh = false) {
  return run({ action: 'open', experiment_id: item.experiment_id }, { expected: item, plan: refresh ? plan.value : null })
}
function update(action, args) {
  const { experiment_id, revision } = plan.value
  return run({ action, experiment_id, revision, ...args }, { plan: plan.value, summary: summary.value })
}
function compare(question = 'summary') {
  if (!compatible.value || question !== 'summary' && !canFollow.value) return
  return update('report', { left: left.value, right: right.value, language: language.value, question,
    parent_revision: question === 'summary' ? null : summary.value.digest })
}
function read(item, format) {
  return run({ action: 'read', experiment_id: plan.value.experiment_id, digest: item.digest }, { plan: plan.value }, format)
}
function swap() {
  clearReport()
  const before = left.value
  left.value = right.value
  right.value = before
}
async function verify() {
  const selected = file.value, digest = trusted.value
  fileResult.value = ''
  try {
    if (!selected || selected.size > 2097152) throw new Error()
    await verifyControlledFile(new Uint8Array(await selected.arrayBuffer()), digest)
    if (file.value === selected && trusted.value === digest) fileResult.value = 'matched'
  } catch {
    if (file.value === selected && trusted.value === digest) fileResult.value = 'failed'
  }
}
</script>

<template>
  <section class="cx" :aria-label="t.title" :lang="locale">
    <p>{{ connected ? t.intro : t.connect }}</p>
    <div class="tools">
      <button type="button" class="cx-list" :disabled="locked" @click="run({ action: 'list' })">{{ t.list }}</button>
      <button v-if="plan" type="button" :disabled="locked" @click="clearPlan(); title = ''; design()">{{ t.newPlan }}</button>
      <button v-if="pending" type="button" class="cx-stop" @click="pending.abort()">{{ t.cancel }}</button>
    </div>
    <p ref="status" role="status" aria-live="polite" tabindex="-1" class="cx-status">{{ pending ? t.native.pending : feedback }}</p>
    <template v-if="saved">
      <div v-if="saved.more || offset" class="tools">
        <button type="button" :disabled="locked || !offset" @click="run({ action: 'list', offset: offset - 50 })">{{ t.prevPage }}</button>
        <button type="button" :disabled="locked || !saved.more || offset >= 1000000" @click="run({ action: 'list', offset: offset + 50 })">{{ t.nextPage }}</button>
      </div>
      <section v-if="saved.plans.length">
        <h3>{{ t.history }}</h3>
        <div class="tools">
          <button v-for="item in saved.plans" :key="item.experiment_id" type="button" class="cx-open" :disabled="locked"
            :data-id="item.experiment_id" :aria-pressed="plan?.experiment_id === item.experiment_id"
            @click="open(item)">{{ item.title }} · {{ item.experiment_id }}</button>
        </div>
      </section>
      <template v-if="!plan">
        <h3>{{ t.newPlan }}</h3>
        <p>{{ t.models }} · {{ saved.models.join(', ') || t.none }}</p>
        <p v-if="!eligible">{{ t.native.missing }}</p>
        <form v-else-if="base" @submit.prevent="save">
          <p>{{ t.setup }} {{ t.constraints }}</p>
          <details><summary>{{ t.fixed }} · {{ ready.source.source_name }} · {{ ready.options.platforms.join(' + ') }}</summary>
            <p>{{ t.native.revision }} {{ ready.project_revision }} · {{ t.native.artifact }} <code>{{ ready.receipt.artifact_sha256 }}</code></p>
            <pre>{{ JSON.stringify(ready.options, null, 2) }}</pre>
          </details>
          <div class="grid">
            <label>{{ t.name }}<input class="cx-title" v-model="title" required maxlength="120" :disabled="locked"></label>
            <label>{{ t.factor }}<select class="cx-factor" v-model="factor" :disabled="locked" @change="design">
              <option v-for="f in factors" :key="f" :value="f" :disabled="!available(f)">{{ t[f] }}</option>
            </select></label>
          </div>
          <p v-if="factor === 'population'">{{ t.blocks }}</p>
          <fieldset v-for="(m, i) in draft" :key="i" :data-draft="i + 1" :disabled="locked">
            <legend>{{ t.member }} {{ i + 1 }}</legend>
            <div class="grid">
              <label>{{ t.seed }}<input v-model.number="m.seed" class="cx-seed" type="number" min="0" max="4294967295" required
                :disabled="i > 0 && !variable('seed')" @input="propagate('seed')"></label>
              <label>{{ t.actors }}<select v-model="m.actors" class="cx-actors" :disabled="i > 0 && !variable('actors')" @change="propagate('actors')">
                <option v-for="n in actorCounts" :key="n" :value="n">{{ n }}</option>
              </select></label>
              <label>{{ t.horizon }}<input v-model.number="m.rounds" class="cx-rounds" type="number" min="1" :max="ready.options.max_rounds" required
                :disabled="i > 0 && !variable('rounds')" @input="propagate('rounds')"></label>
              <span>{{ t.model }} · {{ m.model }}</span>
              <button v-if="draft.length > 2" type="button" :aria-label="t.remove + ' ' + (i + 1)" @click="draft.splice(i, 1)">{{ t.remove }}</button>
            </div>
          </fieldset>
          <p v-if="!legal">{{ t.invalid }}</p>
          <div class="tools">
            <button type="button" class="cx-add" :disabled="locked || draft.length >= 16" @click="draft.push({ ...base })">{{ t.add }}</button>
            <button type="submit" class="cx-plan primary" :disabled="locked || !legal || !title.trim()">{{ t.save }}</button>
          </div>
        </form>
      </template>
      <template v-else>
        <h3>{{ plan.title }} · {{ t[plan.factor] }}</h3>
        <p v-if="!plan.members.some(member => member.state === 'completed')">{{ t.noRuns }}</p>
        <p>{{ plan.platforms.join(' + ') }} · {{ t.native.revision }} {{ plan.project_revision }}</p>
        <p>{{ t.planRevision }} <code>{{ plan.revision }}</code></p>
        <strong>{{ t.native.ceiling }} · {{ plan.ceiling_microusd }}</strong>
        <p v-if="plan.available_microusd != null">{{ t.available }} · {{ plan.available_microusd }} · {{ t.held }} · {{ plan.held_microusd }}
          · {{ t.reserved }} · {{ plan.reserved_microusd }} · {{ t.confirmedCost }} · {{ plan.confirmed_microusd ?? t.unknown }}</p>
        <details><summary>{{ t.fixed }}</summary>
          <p>{{ t.native.project }} <code>{{ plan.project_id }}</code></p>
          <p>{{ t.native.runtime }} <code>{{ plan.runtime_sha256 }}</code></p>
          <p>{{ t.native.source }} <code>{{ plan.source_sha256 }}</code></p>
          <pre>{{ JSON.stringify({ preparation: plan.preparation, limits: plan.limits }, null, 2) }}</pre>
        </details>
        <AllowanceReview kind="native" :ceiling="plan.ceiling_microusd" :model="[...new Set(plan.members.map(m => m.model))].join(', ')" />
        <h3>{{ t.runs }} · {{ plan.members.filter(terminal).length }}/{{ plan.members.length }}</h3>
        <p>{{ t.sequential }}</p>
        <div class="tools">
          <button type="button" class="cx-refresh" :disabled="locked" @click="open(plan, true)">{{ t.native.refresh }}</button>
          <button type="button" class="cx-cancel-remaining" :disabled="locked || plan.members.every(terminal)" @click="update('cancel', { ordinal: 0 })">{{ t.remaining }}</button>
        </div>
        <article v-for="m in plan.members" :key="m.launch_id" :data-ordinal="m.ordinal">
          <h4>{{ label(m) }} · {{ t.replicate }} {{ m.replicate }}</h4>
          <p><strong>{{ t.native.states[m.state] }}</strong> · {{ t.graphReceipt }} · {{ t[m.graph] }} · {{ t.charge }} · {{ t[m.charge] }}</p>
          <p v-for="(position, platform) in m.progress" :key="platform">
            {{ platform }} · {{ t.graphReceipt }} {{ position.verified }}/{{ position.latest }}
            · {{ t.blocked }} {{ position.blocked }} · {{ t.pending }} {{ position.pending }}
          </p>
          <p v-if="m.cancel_requested">{{ t.native.cancellation }}</p>
          <p v-if="m.cleanup_pending">{{ t.native.pendingCleanup }}</p>
          <details><summary>{{ t.native.ceiling }} · {{ m.ceiling_microusd }}</summary>
            <code>{{ m.launch_id }}</code>
            <p>{{ t.native.digest }} <code>{{ m.launch_sha256 }}</code></p>
            <p>{{ t.native.artifact }} <code>{{ m.artifact_sha256 }}</code></p>
            <AllowanceReview v-if="m.state === 'planned'" kind="native" :ceiling="m.ceiling_microusd" :model="m.model" />
            <AllowanceReview v-else :operation-id="m.launch_id" />
          </details>
          <div v-if="!terminal(m) && !m.cancel_requested" class="tools">
            <button v-if="m.state === 'planned'" type="button" class="cx-start primary" :disabled="locked || !gate.ready.value || next !== m"
              @click="update('advance', { ordinal: m.ordinal })">{{ t.native.start }}</button>
            <button type="button" class="cx-cancel" :disabled="locked" @click="update('cancel', { ordinal: m.ordinal })">{{ t.cancelOne }}</button>
          </div>
        </article>
        <h3>{{ t.compare }}</h3>
        <p>{{ t.change }} · {{ t.readOnly }}</p>
        <div class="grid">
          <label>{{ t.baseline }}<select v-model="left" class="cx-left" :disabled="locked" @change="clearReport">
            <option v-for="m in plan.members" :key="m.ordinal" :value="m.ordinal">{{ label(m) }}</option>
          </select></label>
          <label>{{ t.alternative }}<select v-model="right" class="cx-right" :disabled="locked" @change="clearReport">
            <option v-for="m in plan.members" :key="m.ordinal" :value="m.ordinal">{{ label(m) }}</option>
          </select></label>
          <label>{{ t.language }}<select v-model="language" class="cx-language" :disabled="locked"
            :aria-describedby="summary && !canFollow ? 'cx-new-summary' : undefined">
            <option v-for="(name, key) in outputLanguages" :key="key" :lang="key" :value="key">{{ name }}</option>
          </select></label>
        </div>
        <p v-if="summary && !canFollow" id="cx-new-summary" role="status">{{ output.newSummary }}</p>
        <p v-if="!compatible">{{ t.mismatch }}</p>
        <div class="tools">
          <button type="button" class="cx-swap" :disabled="locked" @click="swap">{{ t.swap }}</button>
          <button type="button" class="cx-compare primary" :disabled="locked || !compatible" @click="compare()">{{ t.compare }}</button>
        </div>
        <p v-if="!plan.reports.length">{{ t.noReports }}</p>
        <section v-if="plan.reports.length">
          <h4>{{ t.historyReports }}</h4>
          <div v-if="plan.more_reports">
            <p>{{ t.moreReports }}</p>
            <label>{{ t.trusted }}<input v-model.trim="trusted" maxlength="64" spellcheck="false" @input="fileResult = ''"></label>
            <button type="button" :disabled="locked || !/^[a-f0-9]{64}$/.test(trusted)" @click="read({ digest: trusted })">{{ t.reopen }}</button>
          </div>
          <div class="tools">
            <button v-for="r in plan.reports" :key="r.digest" type="button" class="cx-read" :data-digest="r.digest" :disabled="locked"
              @click="read(r)">{{ t.reopen }} · #{{ r.left }} → #{{ r.right }} · {{ output[r.language] }} · {{ t[r.question] }} · {{ r.digest.slice(0, 12) }}</button>
          </div>
        </section>
        <template v-if="report">
          <div class="tools">
            <button v-if="summary" type="button" class="cx-followup" :disabled="locked || !canFollow" @click="compare('followup')">{{ t.followup }}</button>
            <button v-if="summary" type="button" class="cx-challenge" :disabled="locked || !canFollow" @click="compare('challenge')">{{ t.challenge }}</button>
            <button type="button" class="cx-json" :disabled="locked" @click="read(report, 'json')">{{ t.export }} JSON</button>
            <button type="button" class="cx-markdown" :disabled="locked" @click="read(report, 'md')">{{ t.export }} Markdown</button>
          </div>
          <p>{{ t.offline }}</p>
          <ControlledReport :key="report.digest" :report="report" :locale="locale" />
        </template>
      </template>
    </template>
    <details class="cx-file">
      <summary>{{ t.file }}</summary>
      <label>{{ t.trusted }}<input class="cx-trusted" v-model.trim="trusted" maxlength="64" spellcheck="false" @input="fileResult = ''"></label>
      <label>JSON<input type="file" accept=".json" @change="file = $event.target.files[0]; fileResult = ''"></label>
      <button type="button" class="cx-verify" :disabled="!file || !trusted" @click="verify">{{ t.verify }}</button>
      <p role="status">{{ fileResult ? t[fileResult] : '' }}</p>
    </details>
  </section>
</template>

<style scoped>
.cx { color: var(--ink, #172638); font-variant-numeric: tabular-nums; min-width: 0; overflow-wrap: anywhere; }
.cx :deep(:is(button, input, select)) { box-sizing: border-box; max-width: 100%; min-width: 0; min-height: 44px; border: 1px solid var(--control-border, #7b8797); background: var(--surface, #fff); color: inherit; padding: 8px 10px; font: inherit; border-radius: 5px; }
.cx :deep(button) { cursor: pointer; color: var(--primary, #174d96); white-space: normal; }
.cx :deep(button.primary), .cx :deep(button[aria-pressed="true"]) { background: var(--primary, #174d96); color: #fff; }
.cx :deep(:disabled) { cursor: default; opacity: .67; }
.cx :deep(:focus-visible) { outline: 3px solid var(--primary, #174d96); outline-offset: 2px; }
.cx :deep(summary) { cursor: pointer; padding-block: 12px; }
.cx :deep(pre) { white-space: pre-wrap; overflow-wrap: anywhere; }
.cx :deep(label) { display: grid; min-width: 0; gap: 6px; font-weight: 550; }
.cx :deep(.tools) { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 12px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: 12px; margin-block: 12px; align-items: end; }
fieldset, article { min-width: 0; margin: 12px 0; padding: 12px; border-radius: 6px; border: 1px solid var(--border, #b9c4d2); }
legend, h4 { margin: 0; font-weight: 650; }
.cx-status:not(:empty) { border-inline-start: 3px solid var(--primary, #174d96); padding: 8px; }
p { margin: 10px 0; }
</style>
