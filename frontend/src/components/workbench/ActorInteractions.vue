<script setup>
import { allowanceCopy } from '../../i18n/allowance.js'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { actorStates, audience, slotKey, validQuestions } from '../../api/actorInteractions.js'
import { actorCopyFor } from '../../i18n/actorInteractions.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver } from '../../api/access14.js'
import AllowanceReview from './AllowanceReview.js'

const props = defineProps({
  channel: { type: Object, required: true }, locale: { type: String, default: 'en' },
  selection: { type: Object, default: null },
})
const c = computed(() => actorCopyFor(props.locale))
const output = computed(() => outputCopy(props.locale))
const heading = ref(null), feedback = ref(null), review = ref(null), composer = ref(null)
const busy = ref(false), error = ref(''), message = ref(''), pendingId = ref('')
const page = shallowRef(null), roster = shallowRef(null), operation = shallowRef(null), result = shallowRef(null)
const kind = ref('interview'), language = ref('en'), filter = ref(''), selected = ref([])
const questions = ref(['']), prompts = ref({}), addressed = ref(false), predecessor = shallowRef(null)
const canStart = ref(false), expired = ref(false), starting = ref(false)
let revision = 0, timer, release
const visible = computed(() => roster.value.roster.filter(row =>
  [row.name, slotKey(row)].join(' ').toLowerCase().includes(filter.value.toLowerCase())))
const wording = computed(() => {
  if (kind.value === 'batch' && addressed.value) return selected.value.map(row => prompts.value[slotKey(row)] || '')
  return kind.value === 'survey' ? questions.value : questions.value.slice(0, 1)
})
const cost = computed(() => selected.value.length * roster.value?.slot_ceiling_microusd)
const ready = computed(() => roster.value?.available && !expired.value && !busy.value &&
  validQuestions(kind.value, selected.value.length, wording.value) && (roster.value.remaining_microusd === null || cost.value <= roster.value.remaining_microusd))
const rows = computed(() => operation.value?.recipients || selected.value)
const counts = computed(() => audience(rows.value))
const active = computed(() => ['running', 'queued'].includes(operation.value?.state))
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
  clearTimeout(timer)
  release?.()
  release = null
  busy.value = false
  starting.value = false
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
  addressed.value = expired.value = false
  language.value = draftLanguage(props.locale)
}
onBeforeUnmount(invalidate)
async function perform(action, input, accept, focus = null) {
  if (busy.value) return
  const id = ++revision
  busy.value = true
  starting.value = action === 'start'
  error.value = message.value = ''
  try {
    const data = await props.channel.request(action, input)
    if (revision !== id) return
    await accept(data)
  } catch (e) {
    if (revision !== id) return
    error.value = reason(e?.code)
    if (error.value === 'denied' || ['not_found', 'conflict'].includes(e?.code)) {
      reset()
      error.value = reason(e.code)
      return
    }
  } finally {
    if (revision === id) {
      busy.value = false
      starting.value = false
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
  return perform('roster', item, data => {
    roster.value = data
    if (data.expires_at) {
      const delay = Date.parse(data.expires_at) - Date.now()
      expired.value = delay <= 0
      if (!expired.value) timer = setTimeout(() => { expired.value = true }, delay)
    }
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
function plan() {
  if (!ready.value || pendingId.value) return
  const { mode, source, context_sha256, round, model, remaining_microusd } = roster.value
  const operation_id = globalThis.crypto.randomUUID()
  pendingId.value = operation_id
  return perform('plan', {
    source, mode, context_sha256, operation_id, kind: kind.value, language: language.value,
    recipients: rows.value, questions: wording.value, predecessor_sha256: predecessor.value?.artifact_sha256 ?? null,
  }, data => {
    if (data.language !== language.value || data.model !== model || data.round !== round || data.ceiling_microusd !== cost.value || (remaining_microusd !== null && data.ceiling_microusd > remaining_microusd)) {
      error.value = 'conflict'
      return
    }
    operation.value = data
    pendingId.value = ''
    canStart.value = data.state === 'planned' && !data.cancel_requested
  }, review)
}
function refresh(action, item = operation.value) {
  if (action === 'start' && (!canStart.value || expired.value)) return
  if (starting.value && ['status', 'cancel'].includes(action)) {
    revision++
    props.channel.cancel()
    busy.value = false
  }
  if (busy.value) return
  canStart.value = false
  result.value = null
  return perform(action, item, data => {
    operation.value = data
    canStart.value = action === 'status' && data.state === 'planned' && !data.cancel_requested
  }, review)
}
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
    clearTimeout(timer)
    expired.value = true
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

    <div v-if="roster || operation" ref="composer" tabindex="-1">
      <h3>{{ result ? c.recorded + ' · ' : '' }}{{ c[(operation || roster).mode] }} · {{ c.round }} {{ (operation || roster).round }}</h3>
      <p>{{ c.run }} · <code>{{ (operation || roster).source.launch_id }}</code></p>
      <p v-if="!result && (operation || roster).mode === 'restored'">{{ c.restoredInfo }}</p>
      <p v-if="roster?.expires_at">{{ c.expires }} · {{ roster.expires_at }}</p>
      <p v-if="!result">{{ c.contextNote }}</p>
      <p v-if="!result && (operation || roster).hosted">{{ c.disclosure }}</p>
      <p v-if="!operation && kind === 'interview' && !predecessor">{{ c.historyNote }}</p>
      <p v-if="roster && (!roster.available || expired)" role="status">{{ c[reason(roster.reason)] }}</p>
      <template v-if="roster?.available && !operation && !expired">
        <fieldset :disabled="busy || !!pendingId">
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
        <fieldset v-if="!predecessor" :disabled="busy || !!pendingId">
          <legend>{{ c.participants }}</legend>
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
        <p v-else>{{ c.previousAnswer }} · {{ predecessor.questions[0] }}<br><span :lang="predecessor.language" dir="auto">{{ predecessor.slots[0].answer }}</span></p>
      </template>
      <p class="totals"><strong>{{ c.requested }} {{ rows.length }} · {{ c.unique }} {{ counts.unique }}</strong> · Twitter {{ counts.twitter }} · Reddit {{ counts.reddit }}</p>
      <p v-if="counts.unique < rows.length">{{ c.twin }}</p>
      <ol v-if="!operation"><li v-for="row in rows" :key="slotKey(row)">{{ label(row) }}</li></ol>
      <template v-if="roster?.available">
        <p>{{ c.model }} · {{ roster.model }}<br>{{ c.remaining }} · {{ roster.remaining_microusd === null ? allowanceCopy(locale).uncapped : money(roster.remaining_microusd) }}<br>{{ c.perSlot }} · {{ money(roster.slot_ceiling_microusd) }}</p>
        <p v-if="!operation">{{ c.ceiling }} · {{ money(cost) }}</p>
      </template>
      <fieldset v-if="roster?.available && !operation && !expired" :disabled="busy || !!pendingId">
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
        <button type="button" class="primary actor-plan" :disabled="!ready" @click="plan">{{ c.plan }}</button>
      </fieldset>
    </div>
    <article v-if="operation" ref="review" tabindex="-1">
      <h3>{{ c[operation.kind] }} · {{ c[operation.state] }} · {{ output[operation.language] }}</h3>
      <p role="status" aria-live="polite">
        {{ c.answered }} {{ operation.answered }}/{{ operation.requested }}
        <span v-if="active"> · {{ c.awaiting }} {{ operation.requested - operation.answered }}</span>
        <template v-if="result"><span v-for="state in actorStates.slice(1)" :key="state"> · {{ c[state] }} {{ result.slots.filter(row => row.state === state).length }}</span></template>
        <span v-if="operation.cancel_requested"> · {{ c.cancelling }}</span>
      </p>
      <p>{{ c.model }} · {{ operation.model }}<br>{{ c.ceiling }} · {{ money(operation.ceiling_microusd) }}<br>{{ c.held }} · {{ money(operation.held_microusd) }}</p>
      <p>{{ c.billing }}</p>
      <p>{{ operation.hosted ? c.hosted : c.scripted }} · {{ c.perSlot }} {{ money(operation.slot_ceiling_microusd) }}</p>
      <p v-if="operation.omitted_history">{{ c.omitted }}</p>
      <AllowanceReview />
      <details>
        <summary>{{ c.references }}</summary>
        <p>{{ c.operation }} · <code>{{ operation.operation_id }}</code></p>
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
        <tbody>
          <tr v-for="(row, i) in rows" :key="slotKey(row)">
            <th scope="row">{{ i+1 }}. {{ label(row) }}<br><code>{{ row.entity_id }}</code></th>
            <td>
              <p v-if="operation.kind === 'batch' && operation.questions.length > 1" class="verbatim">{{ operation.questions[i] }}</p>
              <template v-if="result">
                <strong>{{ c[result.slots[i].state] }}</strong>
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
      <p v-if="canStart">{{ c.disclosure }}</p>
      <div class="buttons">
        <button v-if="canStart" class="primary actor-start" type="button" :disabled="busy || expired" @click="refresh('start')">{{ c.start }}</button>
        <button v-if="canStart" type="button" :disabled="busy" @click="operation = null; canStart = false">{{ c.edit }}</button>
        <button v-if="!canStart" type="button" class="actor-status" :disabled="busy && !starting" @click="refresh('status')">{{ c.status }}</button>
        <button v-if="(canStart || starting || active) && !operation.cancel_requested" type="button" :disabled="busy && !starting" @click="refresh('cancel')">{{ c.cancel }}</button>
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
@container(max-width:540px){table,tbody,tr,th,td{display:block;width:100%}td:empty{display:none}th,td{padding:.45rem 0}}
</style>
