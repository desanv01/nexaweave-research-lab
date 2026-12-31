<script setup>
import { allowanceCopy } from '../../i18n/allowance.js'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { actorStates, audience, operationRef, slotKey, validQuestions } from '../../api/actorInteractions.js'
import { workspaceCopyFor } from '../../i18n/workspace.js'
import { actorCopyFor } from '../../i18n/actorInteractions.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver } from '../../api/access14.js'
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'

const props = defineProps({
  channel: { type: Object, required: true }, locale: { type: String, default: 'en' },
  selection: { type: Object, default: null },
})
const c = computed(() => actorCopyFor(props.locale))
const ui = computed(() => workspaceCopyFor(props.locale))
const rosterDrawer = ref(null)
async function editRecipients() {
  operation.value = null
  canStart.value = false
  await nextTick()
  if (rosterDrawer.value) {
    rosterDrawer.value.open = true
    const chosen = rosterDrawer.value.querySelector('input[name="actor-slot"]:checked') ||
      rosterDrawer.value.querySelector('input[type=search]')
    chosen?.focus()
  } else composer.value?.querySelector('textarea')?.focus()
}
function closeRoster() {
  if (!rosterDrawer.value) return
  rosterDrawer.value.open = false
  rosterDrawer.value.querySelector('summary')?.focus()
}
const output = computed(() => outputCopy(props.locale))
const heading = ref(null), feedback = ref(null), review = ref(null), composer = ref(null)
const busy = ref(false), error = ref(''), message = ref(''), pendingId = ref('')
const page = shallowRef(null), roster = shallowRef(null), operation = shallowRef(null), result = shallowRef(null)
const kind = ref('interview'), language = ref('en'), filter = ref(''), selected = ref([])
const questions = ref(['']), prompts = ref({}), addressed = ref(false), predecessor = shallowRef(null)
const gate = useAllowanceGate('actor', () => operation.value?.model)
const canStart = ref(false), starting = ref(false), checking = ref(false)
const recovery = shallowRef(props.channel.recovery?.())
const clock = shallowRef(null), remaining = ref(0), matched = ref(false)
const required = computed(() => clock.value ? clock.value.slot_ms * Math.max(1, rows.value.length) + clock.value.finalize_ms : 0)
const expired = computed(() => !!clock.value && remaining.value <= 0)
const feasible = computed(() => (operation.value || roster.value)?.mode !== 'live' ||
  !!clock.value && remaining.value >= required.value)
const warning = computed(() => expired.value ? 'session_closed' : !feasible.value ? 'short_window' :
  clock.value && remaining.value - required.value <= 10000 ? 'almost' : '')
const countdown = computed(() => c.value.timeLeft + ' ' + Math.floor(remaining.value / 1000) +
  ' s · ' + c.value.minimum + ' ' + required.value / 1000 + ' s')
let revision = 0, timer, release
function observe(data, sent = performance.now()) {
  clearInterval(timer)
  clock.value = data.timing
  if (!clock.value) return
  const until = sent + clock.value.remaining_ms
  const tick = () => {
    remaining.value = Math.max(0, until - performance.now())
    if (!remaining.value) clearInterval(timer)
  }
  timer = setInterval(tick, 250)
  tick()
}
const visible = computed(() => roster.value.roster.filter(row =>
  [row.name, slotKey(row)].join(' ').toLowerCase().includes(filter.value.toLowerCase())))
const wording = computed(() => {
  if (kind.value === 'batch' && addressed.value) return selected.value.map(row => prompts.value[slotKey(row)] || '')
  return kind.value === 'survey' ? questions.value : questions.value.slice(0, 1)
})
const cost = computed(() => selected.value.length * roster.value?.slot_ceiling_microusd)
const ready = computed(() => roster.value?.available && feasible.value && !busy.value &&
  validQuestions(kind.value, selected.value.length, wording.value) && (roster.value.remaining_microusd === null || cost.value <= roster.value.remaining_microusd))
const rows = computed(() => operation.value?.recipients || selected.value)
const counts = computed(() => audience(rows.value))
const active = computed(() => ['running', 'queued'].includes(operation.value?.state))
const finished = item => item && !['planned', 'running', 'queued'].includes(item.state)
const outcomes = computed(() => operation.value?.outcomes || result.value?.slots.map(row => row.state))
const money = n => Number.isSafeInteger(n) ? 'USD ' + (n / 1000000).toFixed(6) : '—'
const label = row => row.name + ' · ' + row.platform + ' #' + row.agent_id
const limit = 10
const reason = code => {
  if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(code)) return 'denied'
  if (['invalid_reply', 'result_too_large', 'budget_denied', 'busy', 'model_calls_disabled'].includes(code)) return code
  if (['conflict', 'stale'].includes(code)) return 'conflict'
  if (['deadline', 'transport_failure', 'cancelled'].includes(code)) return 'lost'
  return 'disabled'
}
function invalidate() {
  revision++
  props.channel.cancel()
  clearInterval(timer)
  clock.value = null
  release?.()
  release = null
  busy.value = false
  matched.value = checking.value = starting.value = false
  canStart.value = false
}
function reset() {
  invalidate()
  page.value = roster.value = operation.value = result.value = predecessor.value = null
  selected.value = []
  filter.value = error.value = message.value = pendingId.value = ''
  prompts.value = {}
  questions.value = ['']
  kind.value = 'interview'
  addressed.value = false
  language.value = draftLanguage(props.locale)
}
onBeforeUnmount(invalidate)
async function perform(action, input, accept, focus = null) {
  const parallel = starting.value && ['status', 'cancel'].includes(action)
  if (checking.value || (busy.value && !parallel)) return
  const id = parallel ? revision : ++revision
  if (parallel) checking.value = true
  else busy.value = true
  error.value = message.value = ''
  try {
    if (action === 'start') {
      canStart.value = false
      const approved = await gate.verify()
      if (id !== revision || operation.value !== input) return
      if (!approved) { canStart.value = true; return }
      const before = performance.now()
      const current = await props.channel.request('status', input)
      if (id !== revision || operation.value !== input) return
      observe(current, before)
      operation.value = current
      if (current.state !== 'planned' || current.cancel_requested || !feasible.value) {
        canStart.value = current.state === 'planned' && !current.cancel_requested
        gate.refresh()
        return
      }
      starting.value = true
    }
    let data, sent = performance.now()
    try {
      data = await props.channel.request(action, input)
    } catch (failure) {
      if (revision !== id || action !== 'start' || ['unauthorized', 'origin_denied', 'conflict', 'tombstoned', 'not_found'].includes(failure.code)) throw failure
      // Exactly one read of the original reference. Never repeat a Start.
      message.value = 'lost'
      if (checking.value || finished(operation.value)) return
      sent = performance.now()
      data = await props.channel.request('status', input)
    }
    if (revision !== id) return
    await accept(data, sent)
  } catch (e) {
    if (revision !== id) return
    if (action === 'plan') pendingId.value = ''
    error.value = e?.code === 'native_launch_unavailable' && input.mode === 'live' ? 'liveUnavailable' : reason(e?.code)
    if (error.value === 'denied' || ['not_found', 'conflict'].includes(e?.code)) {
      reset()
      error.value = reason(e.code)
      return
    }
  } finally {
    if (revision === id) {
      if (parallel) checking.value = false
      else busy.value = starting.value = false
      recovery.value = props.channel.recovery?.()
      await nextTick()
      if (revision === id) (error.value ? feedback : focus)?.value?.focus()
    }
  }
}
function list(type, offset = 0) {
  reset()
  return perform(type, { offset, limit }, data => { page.value = { ...data, type, offset } }, heading)
}
function discover(item, previous = null) {
  reset()
  return perform('roster', item, (data, sent) => {
    roster.value = data
    observe(data, sent)
    if (previous && data.available) {
      const actor = data.roster.find(row => slotKey(row) === slotKey(previous.recipients[0]))
      if (!actor || previous.context_sha256 !== data.context_sha256 || previous.round !== data.round) {
        roster.value = null
        error.value = 'conflict'
        return
      }
      selected.value = [actor]
      language.value = previous.language
      predecessor.value = previous
    }
  }, composer)
}
watch(() => props.selection, item => {
  if (item?.source) discover(item)
  else list(item?.history ? 'history' : 'sources')
  nextTick(() => heading.value?.focus())
}, { immediate: true })
function toggle(row) {
  const i = selected.value.findIndex(item => slotKey(item) === slotKey(row))
  if (kind.value === 'interview') selected.value = [row]
  else if (i < 0) selected.value.push(row)
  else selected.value.splice(i, 1)
}
function plan(repeat = false) {
  if (!ready.value || pendingId.value) return
  const { mode, source, context_sha256, round, model, remaining_microusd } = roster.value
  const operation_id = globalThis.crypto.randomUUID()
  pendingId.value = operation_id
  return perform('plan', {
    repeat_of: repeat ? operationRef(operation.value) : undefined,
    source, mode, context_sha256, operation_id, kind: kind.value, language: language.value,
    recipients: rows.value, questions: wording.value, predecessor_sha256: predecessor.value?.artifact_sha256 ?? null,
  }, (data, sent) => {
    pendingId.value = ''
    if (data.language !== language.value || data.model !== model || data.round !== round || data.ceiling_microusd !== cost.value || (remaining_microusd !== null && data.ceiling_microusd > remaining_microusd)) {
      error.value = 'conflict'
      return
    }
    result.value = null
    operation.value = data
    matched.value = operation_id !== data.operation_id
    if (matched.value) message.value = 'existing'
    observe(data, sent)
    gate.refresh()
    canStart.value = data.state === 'planned' && !data.cancel_requested
  }, review)
}
function refresh(action, item = operation.value, focus = review) {
  if (action === 'start' && (!canStart.value || !feasible.value || !gate.ready.value)) return
  if ((busy.value && !starting.value) || checking.value) return
  result.value = null
  return perform(action, item, (data, sent) => {
    const current = operation.value
    if (current && (finished(current) && !finished(data) || current.cancel_requested && !data.cancel_requested ||
        current.answered > data.answered || active.value && data.state === 'planned')) return
    operation.value = data
    observe(data, sent)
    canStart.value = data.state === 'planned' && !data.cancel_requested && (!starting.value || action === 'start')
    gate.refresh()
  }, focus)
}
function onReturn() {
  if (document.hidden || !clock.value || finished(operation.value)) return
  if (operation.value) return refresh('status', operation.value, null)
  if (busy.value || !roster.value) return
  remaining.value = 0
  clearInterval(timer)
  return perform('roster', roster.value, (data, sent) => {
    if (data.context_sha256 !== roster.value.context_sha256) { reset(); error.value = 'conflict'; return }
    roster.value = data
    observe(data, sent)
  })
}
document.addEventListener('visibilitychange', onReturn)
onBeforeUnmount(() => document.removeEventListener('visibilitychange', onReturn))
function reopen(item) {
  reset()
  return refresh('status', item)
}
function read() {
  result.value = null
  return perform('read', operation.value, data => { result.value = data }, review)
}
function download() {
  const current = operation.value
  return perform('download', current, async bytes => {
    const id = revision
    if (!await mayDeliver() || id !== revision || current !== operation.value) return
    release?.()
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/json' }))
    const link = document.createElement('a')
    link.download = 'nexaweave-' + operation.value.operation_id + '.json'
    link.href = url
    const timer = setTimeout(() => release?.(), 1000)
    release = () => { clearTimeout(timer); URL.revokeObjectURL(url); release = null }
    try { document.body.append(link); link.click() } finally { link.remove() }
  })
}
function finish() {
  return perform('finish', roster.value, () => {
    clearInterval(timer)
    remaining.value = 0
    message.value = 'ended'
  }, feedback)
}
</script>

<template>
  <section class="actors" :lang="locale" aria-labelledby="actors-title">
    <h2 id="actors-title" ref="heading" tabindex="-1">{{ c.open }}</h2>
    <p>{{ c.intro }}</p>
    <div class="buttons">
      <button type="button" class="actor-sources" @click="list('sources')">{{ c.sources }}</button>
      <button type="button" class="actor-history" @click="list('history')">{{ c.history }}</button>
      <button v-if="recovery && recovery.operation_id !== operation?.operation_id" type="button" class="actor-recover"
        :disabled="busy" @click="reopen(recovery)">{{ c.recover }}</button>
      <button v-if="roster?.mode === 'live' && roster.available && !expired && !active" type="button" :disabled="busy" @click="finish">{{ c.finish }}</button>
    </div>
    <p ref="feedback" tabindex="-1" role="status" aria-live="polite" aria-atomic="true">
      {{ busy ? c.request : error ? c[error] : message ? c[message] : '' }}
      <span v-if="pendingId">{{ c.operation }} · {{ pendingId }}</span>
    </p>
    <template v-if="page">
      <h3>{{ c[page.type] }}</h3>
      <p v-if="!page.items.length">{{ page.type === 'sources' ? c.noSource : c.empty }}</p>
      <ol class="records">
        <li v-for="item in page.items" :key="item.operation_id || item.source.launch_id">
          <strong>{{ c[item.mode] }} · {{ c.round }} {{ item.round ?? c.unknown }}</strong>
          <span v-if="item.kind"> · {{ c[item.kind] }} · {{ c[item.state] }} · {{ item.answered }}/{{ item.requested }} {{ c.answered }}</span>
          <div>{{ c.run }} · <code>{{ item.source.launch_id }}</code></div>
          <template v-if="item.operation_id">
            <div>{{ item.created_at }} · <code>{{ item.operation_id }}</code></div>
            <button type="button" class="actor-reopen" @click="reopen(item)">{{ c.inspect }}</button>
          </template>
          <template v-else>
            <span v-if="!item.available">{{ c.unavailable }} · </span>
            <button type="button" class="actor-roster" @click="discover(item)">{{ c.inspect }}</button>
          </template>
        </li>
      </ol>
      <div class="buttons">
        <button type="button" :disabled="!page.offset" @click="list(page.type, page.offset - limit)">{{ c.previous }}</button>
        <button type="button" :disabled="!page.more" @click="list(page.type, page.offset + limit)">{{ c.next }}</button>
      </div>
    </template>

    <div v-if="roster || operation" ref="composer" tabindex="-1" class="actor-workspace">
      <h3>{{ result ? c.recorded + ' · ' : '' }}{{ c[(operation || roster).mode] }} · {{ c.round }} {{ (operation || roster).round }}</h3>
      <details class="actor-run">
        <summary>{{ c.run }} · {{ (operation || roster).source.launch_id.slice(0, 8) }}</summary>
        <code>{{ (operation || roster).source.launch_id }}</code>
      </details>
      <p v-if="!result && (operation || roster).mode === 'restored'">{{ c.restoredInfo }}</p>
      <p v-if="clock?.expires_at && !finished(operation)">{{ c.expires }} · {{ clock.expires_at }}</p>
      <p role="status" aria-atomic="true">{{ !operation && warning ? c[warning] : '' }}</p>
      <p v-if="!result">{{ c.contextNote }}</p>
      <p v-if="!operation && roster?.hosted">{{ c.disclosure }}</p>
      <p v-if="!operation && kind === 'interview' && !predecessor">{{ c.historyNote }}</p>
      <p v-if="roster && !roster.available" role="status">{{ c[reason(roster.reason)] }}</p>
      <div :class="{ 'actor-grid': roster?.available && !operation && !predecessor }">
      <template v-if="roster?.available && !operation">
        <fieldset class="actor-format" :disabled="busy || !!pendingId">
          <legend>{{ c.kind }}</legend>
          <div class="buttons">
            <label v-for="value in ['interview', 'batch', 'survey']" :key="value">
              <input v-model="kind" type="radio" name="actor-kind" :value="value" :disabled="!!predecessor" @change="selected = []">
              {{ c[value] }}
            </label>
          </div>
          <label>{{ c.language }}
            <select id="actor-language" v-model="language" :disabled="!!predecessor"
              :aria-describedby="predecessor ? 'actor-language-inherited' : undefined">
              <option v-for="(name, key) in outputLanguages" :key="key" :lang="key" :value="key">{{ name }}</option>
            </select>
          </label>
          <p v-if="predecessor" id="actor-language-inherited">{{ output.inherited }}</p>
        </fieldset>
        <details v-if="!predecessor" class="actor-roster-panel" ref="rosterDrawer" open @keydown.esc.prevent.stop="closeRoster">
          <summary>{{ c.participants }} · {{ selected.length }} / {{ roster.roster.length }}</summary>
          <fieldset :disabled="busy || !!pendingId" :aria-label="c.participants">
          <label>{{ c.filter }}<input v-model="filter" type="search"></label>
          <div class="buttons">
            <button v-if="kind !== 'interview'" type="button" @click="selected = [...roster.roster]">{{ c.selectAll }}</button>
            <button type="button" @click="selected = []">{{ c.clear }}</button>
          </div>
          <div class="picker">
            <label v-for="row in visible" :key="slotKey(row)">
              <input :type="kind === 'interview' ? 'radio' : 'checkbox'" name="actor-slot" :value="slotKey(row)"
                :checked="selected.some(item => slotKey(item) === slotKey(row))" @change="toggle(row)">
              <span>{{ label(row) }}<br><code>{{ row.entity_id }}</code></span>
            </label>
          </div>
          </fieldset>
        </details>
        <p v-else>{{ c.previousAnswer }} · {{ predecessor.questions[0] }}<br><span :lang="predecessor.language" dir="auto">{{ predecessor.slots[0].answer }}</span></p>
      </template>
      <div class="actor-message">
      <p class="totals" role="status" aria-atomic="true"><strong>{{ c.requested }} {{ rows.length }} · {{ c.unique }} {{ counts.unique }}</strong> · Twitter {{ counts.twitter }} · Reddit {{ counts.reddit }}</p>
      <p v-if="counts.unique < rows.length">{{ c.twin }}</p>
      <details v-if="!operation && rows.length" class="recipients">
        <summary>{{ c.participants }} · {{ rows.length }}</summary>
        <ol><li v-for="row in rows" :key="slotKey(row)">{{ label(row) }}</li></ol>
      </details>
      <template v-if="roster?.available && !operation">
        <p>{{ c.model }} · {{ roster.model }}<br>{{ c.remaining }} · {{ roster.remaining_microusd === null ? allowanceCopy(locale).uncapped : money(roster.remaining_microusd) }}<br>{{ c.perSlot }} · {{ money(roster.slot_ceiling_microusd) }}</p>
        <p>{{ c.ceiling }} · {{ money(cost) }}</p>
      </template>
      <fieldset v-if="roster?.available && !operation" :disabled="busy || !!pendingId">
        <legend>{{ c.question }}</legend>
        <p>{{ c.limit }}</p>
        <label v-if="kind === 'batch'"><input type="checkbox" v-model="addressed">{{ c.addressed }}</label>
        <template v-if="kind === 'batch' && addressed">
          <label v-for="row in rows" :key="slotKey(row)">{{ label(row) }}<textarea v-model="prompts[slotKey(row)]" rows="3"></textarea></label>
        </template>
        <template v-else>
          <div v-for="(q, i) in wording" :key="i">
            <label>{{ c.question }} {{ i+1 }} · {{ [...q].length }}/400<textarea v-model="questions[i]" rows="3"></textarea></label>
            <div v-if="kind === 'survey'" class="buttons">
              <button v-if="i" type="button" :aria-label="c.up + ' ' + (i+1)" @click="questions.splice(i-1, 2, q, questions[i-1])">{{ c.up }}</button>
              <button v-if="questions.length > 1" type="button" :aria-label="c.remove + ' ' + (i+1)" @click="questions.splice(i, 1)">{{ c.remove }}</button>
            </div>
          </div>
          <button v-if="kind === 'survey'" type="button" :disabled="questions.length >= 10" @click="questions.push('')">{{ c.add }}</button>
        </template>
        <p v-if="roster.remaining_microusd !== null && cost > roster.remaining_microusd" role="alert">{{ c.budget_denied }}</p>
        <p v-if="clock" class="totals" role="timer" aria-live="off">{{ countdown }}</p>
        <p id="recipient-guidance" v-if="!ready && !busy && feasible">
          {{ !rows.length ? ui.choosePeople : !validQuestions(kind, rows.length, wording) ? ui.checkQuestions : c.budget_denied }}
        </p>
        <button type="button" class="primary actor-plan" :disabled="!ready || !!pendingId"
          :aria-describedby="!ready && !busy && feasible ? 'recipient-guidance' : undefined" @click="plan()">{{ ui.reviewPeople }}</button>
      </fieldset>
      </div>
      </div>
    </div>
    <article v-if="operation" ref="review" tabindex="-1">
      <h3>{{ c[operation.kind] }} · {{ c[operation.state] }} · {{ output[operation.language] }}</h3>
      <p role="status" aria-live="polite">
        {{ c.answered }} {{ operation.answered }}/{{ operation.requested }}
        <span v-if="active"> · {{ c.awaiting }} {{ outcomes ? outcomes.filter(state => !state).length : operation.requested - operation.answered }}</span>
        <template v-if="outcomes"><span v-for="state in actorStates.slice(1)" :key="state"> · {{ c[state] }} {{ outcomes.filter(value => value === state).length }}</span></template>
        <span v-if="operation.cancel_requested"> · {{ c.cancelling }}</span>
      </p>
      <p>{{ c.model }} · {{ operation.model }}<br>{{ c.ceiling }} · {{ money(operation.ceiling_microusd) }}<br>{{ c.held }} · {{ money(operation.held_microusd) }}</p>
      <p>{{ c.billing }}</p>
      <p>{{ operation.hosted ? c.hosted : c.scripted }} · {{ c.perSlot }} {{ money(operation.slot_ceiling_microusd) }}</p>
      <p v-if="operation.omitted_history">{{ c.omitted }}</p>
      <AllowanceReview v-if="operation.state === 'planned'" kind="actor" :model="operation.model" :ceiling="operation.ceiling_microusd" />
      <AllowanceReview v-else-if="operation.attempt_id" :operation-id="operation.operation_id" />
      <details>
        <summary>{{ c.references }}</summary>
        <p>{{ c.operation }} · <code>{{ operation.operation_id }}</code></p>
        <p v-if="operation.attempt_id">{{ c.attempt }} · <code>{{ operation.attempt_id }}</code></p>
        <p>{{ c.run }} · <code>{{ operation.source.launch_sha256 }}</code></p>
        <p v-if="roster?.checkpoint_sha256 || result?.checkpoint_sha256">{{ c.checkpoint }} · <code>{{ roster?.checkpoint_sha256 || result?.checkpoint_sha256 }}</code></p>
        <p>{{ c.context }} · <code>{{ operation.context_sha256 }}</code></p>
        <p>{{ c.digest }} · <code>{{ operation.plan_sha256 }}</code></p>
        <p v-if="operation.predecessor_sha256">{{ c.previousAnswer }} · <code>{{ operation.predecessor_sha256 }}</code></p>
        <p v-if="operation.artifact_sha256">{{ c.artifact }} · <code>{{ operation.artifact_sha256 }}</code></p>
      </details>
      <ol v-if="operation.kind !== 'batch' || operation.questions.length === 1">
        <li class="verbatim" v-for="(q, i) in operation.questions" :key="i">{{ q }}</li>
      </ol>
      <table>
        <caption>{{ c.requested }} · {{ operation.requested }}</caption>
        <thead><tr><th scope="col">{{ c.participants }}</th><th scope="col">{{ c.stage }} · {{ c.answered }}</th></tr></thead>
        <tbody>
          <tr v-for="(row, i) in rows" :key="slotKey(row)">
            <th scope="row">{{ i+1 }}. {{ label(row) }}<br><code>{{ row.entity_id }}</code></th>
            <td>
              <p v-if="operation.kind === 'batch' && operation.questions.length > 1" class="verbatim">{{ operation.questions[i] }}</p>
              <strong v-if="outcomes?.[i]">{{ c[outcomes[i]] }}</strong>
              <p v-if="outcomes?.[i]">{{ c['help_' + outcomes[i]] }}</p>
              <p v-if="operation.stages?.[i]">{{ c.stage }} · {{ c[operation.stages[i].stage] }} · <time>{{ operation.stages[i].at }}</time></p>
              <p v-if="outcomes?.[i] === 'uncertain' && operation.response_evidence?.[i]">
                {{ operation.response_evidence[i].after_close ? c.lateUsage : c.savedUsage }}
                <time>{{ operation.response_evidence[i].at }}</time>
                <br><code>{{ operation.response_evidence[i].request_reference }}</code>
              </p>
              <template v-if="result">
                <p v-if="result.slots[i].reason === 'short_window'">{{ c.short_window }}</p>
                <details v-if="result.slots[i].command_id">
                  <summary>{{ c.references }}</summary>
                  <p>{{ c.command }} · <code>{{ result.slots[i].command_id }}</code></p>
                  <p v-if="result.slots[i].request_reference">{{ c.requestRef }} · <code>{{ result.slots[i].request_reference }}</code></p>
                  <p v-for="step in result.slots[i].progress" :key="step.stage">{{ c[step.stage] }} · <time>{{ step.at }}</time></p>
                </details>
                <time v-if="result.slots[i].at"> · {{ result.slots[i].at }}</time>
                <p v-if="result.slots[i].answer" class="verbatim" :lang="operation.language" dir="auto">{{ result.slots[i].answer }}</p>
                <p v-if="operation.kind === 'survey'">{{ c.coverage }} ·
                  <template v-if="result.slots[i].coverage">
                    <span v-for="(covered, j) in result.slots[i].coverage" :key="j">{{ j+1 }} {{ covered ? c.answered : c.missing }} · </span>
                  </template>
                  <span v-else>{{ c.unknown }}</span>
                </p>
                <details v-if="result.slots[i].trace_sha256">
                  <summary>{{ c.trace }}</summary>
                  <code>{{ result.slots[i].trace_sha256 }}</code>
                </details>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="canStart && operation.hosted">{{ c.disclosure }}</p>
      <p v-if="clock && (canStart || starting || active)" class="totals" role="timer" aria-live="off">{{ countdown }}</p>
      <p role="status" aria-atomic="true">{{ canStart && warning ? c[warning] : '' }}</p>
      <div class="buttons">
        <button v-if="canStart" class="primary actor-start" type="button" :disabled="busy || checking || !feasible || !gate.ready.value" @click="refresh('start')">{{ c.start }}</button>
        <button v-if="canStart && roster" type="button" :disabled="busy" @click="editRecipients">{{ c.edit }}</button>
        <button v-if="matched && finished(operation) && roster" type="button" :disabled="!ready" @click="plan(true)">{{ c.repeat }}</button>
        <button v-if="!canStart" type="button" class="actor-status" :disabled="checking || (busy && !starting)" @click="refresh('status')">{{ c.status }}</button>
        <button v-if="(canStart || starting || active) && !operation.cancel_requested && !finished(operation)" type="button" :disabled="checking || (busy && !starting)" @click="refresh('cancel')">{{ c.cancel }}</button>
        <button v-if="operation.artifact_sha256" class="actor-read" type="button" :disabled="busy" @click="read">{{ c.read }}</button>
        <button v-if="result" class="actor-download" type="button" :disabled="busy" @click="download">{{ c.download }}</button>
        <button v-if="result?.kind === 'interview' && result.slots[0].state === 'answered'" type="button" :disabled="busy" @click="discover(operation, result)">{{ c.follow }}</button>
      </div>
    </article>
  </section>
</template>

<style scoped>
.actors{font:1rem/1.55 system-ui,sans-serif;background:var(--surface,#fff);color:var(--ink,#182938);border:1px solid var(--border,#bccbd4);padding:clamp(12px,3vw,24px);border-radius:8px;min-width:0;overflow-wrap:anywhere;container-type:inline-size}
.actors *{box-sizing:border-box;min-width:0;max-width:100%}
h2,h3{margin:0 0 .75rem;font-size:1.25rem}
p,ol{margin-block:.65rem}
ol{padding-inline-start:1.5rem}
label{display:block;padding:.4rem 0}
.buttons,.picker label{display:flex;align-items:center;gap:.625rem}
.buttons{flex-wrap:wrap;margin-block:.5rem}
fieldset{border:0;padding:0;margin:1.25rem 0}
legend,caption{font-weight:650;text-align:start}
caption{line-height:1.5}
textarea,input[type=search]{display:block;width:100%;resize:vertical;margin:.5rem 0}
button,select,textarea,input[type=search]{background:var(--surface,#fff);color:inherit;font:inherit;border:1px solid #8295a5;border-radius:5px;padding:.6rem .8rem;min-height:44px}
button,summary{cursor:pointer}
button{margin:.2rem .25rem .2rem 0;white-space:normal}
button.primary{color:#fff;background:#114d85;border-color:#114d85}
button:disabled{opacity:.6;cursor:default}
button:hover:not(:disabled){text-decoration:underline}
input:is([type=checkbox],[type=radio]){width:1.15rem;height:1.15rem;flex-shrink:0;vertical-align:middle}
:focus-visible{outline:3px solid #227ace;outline-offset:3px}
.picker{max-height:19rem;overflow:auto;padding:.25rem}
.picker label,.records li,tr{border-block-end:1px solid var(--border,#bccbd4)}
.records li{padding-block:.75rem}
.totals{padding:.65rem .9rem;border-inline-start:3px solid #287b80;background:rgba(51,145,139,.1)}
table{table-layout:fixed;width:100%;border-collapse:collapse;text-align:start}
th,td{vertical-align:top;text-align:start;padding:.75rem .5rem}
th{width:36%}
code{font: .85rem/1.45 ui-monospace,monospace}
.verbatim{white-space:pre-wrap;user-select:text}
@container(max-width:540px){table,caption,tbody,tr,th,td{display:block;width:100%}td:empty{display:none}th,td{padding:.45rem 0}}
.actor-workspace { margin-block: 16px; border-block: 1px solid var(--border); padding-block: 16px }
.actor-workspace summary, .actors article summary { font-weight: 600; color: var(--primary); padding-block: 10px; min-height: 44px }
.actor-format .buttons label { display: flex; align-items: center; gap: 8px; min-height: 44px; padding: 8px 12px; border: 1px solid var(--border); border-radius: 8px }
.actor-format .buttons label:has(:checked), .picker label:has(:checked) { background: var(--tint, #deefed); border-color: var(--primary) }
.actor-roster-panel { background: var(--canvas); border-radius: 8px; padding-inline: 16px; border: 1px solid var(--border) }
.actor-roster-panel fieldset { margin-block: 0 12px }
.actor-roster-panel .picker { background: var(--surface); padding: 4px }
.actor-roster-panel .picker label { cursor: pointer; padding: 10px; min-height: 44px }
.actor-message textarea { min-height: 8rem; line-height: 1.6 }
.actor-message .totals { margin-top: 0; font-variant-numeric: tabular-nums }
.recipients ol { max-height: 14rem; overflow: auto }
#recipient-guidance { color: var(--accent); font-weight: 600 }
thead th { background: var(--canvas) }
thead th + th { width: 64% }
tbody tr:focus-within { background: var(--canvas) }
article .verbatim { line-height: 1.6; max-width: 70ch }
@container (min-width: 52rem) {
  .actor-grid { display: grid; grid-template-columns: minmax(16rem, .85fr) minmax(0, 1.45fr); gap: 16px 24px; align-items: start }
  .actor-format { display: flex; flex-wrap: wrap; gap: 8px 24px; align-items: center; grid-column: 1 / -1; margin: 12px 0 }
  .actor-roster-panel { position: sticky; top: 16px; max-height: calc(100dvh - 32px); overflow: auto }
  .actor-roster-panel .picker { max-height: none }
}
@container (max-width: 540px) {
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%) }
}
</style>
