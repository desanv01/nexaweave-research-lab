<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { mayDeliver, saveBytes } from '../../api/access14.js'
import { qualityCopy } from '../../i18n/quality.js'

const props = defineProps({
  locale: { type: String, required: true },
  read: { type: Function, required: true },
  reviewLabel: String,
  advanced: Boolean
})
const emit = defineEmits(['close', 'review'])
const t = computed(() => qualityCopy(props.locale))
const heading = ref(null), state = ref('loading'), file = ref(null), record = shallowRef(null)
const result = computed(() => record.value?.result)
const example = computed(() => result.value.attempts.find(row => row.evidence))
const completed = computed(() => result.value.attempts.filter(row => row.status === 'completed').length)
const support = computed(() => result.value.metrics.find(row => row.name === 'support_pct')?.candidate)
const longest = computed(() => result.value.attempts.reduce((best, row) =>
  row.elapsed_ms !== null && (!best || row.elapsed_ms > best.elapsed_ms) ? row : best, null))
const uncertain = computed(() => result.value.attempts.some(row => row.status === 'uncertain'))
const needsReview = computed(() => completed.value !== result.value.attempts.length ||
  result.value.metrics.some(row => !['improved', 'equivalent'].includes(row.status)))
const page = ref(0), pageSize = 20
const visible = computed(() => result.value.attempts.slice(page.value * pageSize, (page.value + 1) * pageSize))
const busy = computed(() => ['loading', 'saving'].includes(state.value))
const value = n => n ?? t.value.statuses.unavailable
function cost(name) {
  const n = result.value.metrics.find(row => row.name === name)?.candidate
  return n == null ? t.value.statuses.unavailable : n + ' USD'
}
function rankList(ranks) {
  return ranks?.length ? ranks.map(n => n || t.value.missing).join(', ') : t.value.statuses.unavailable
}

let pending
function close() {
  pending?.abort()
  pending = null
  emit('close')
}
async function load(format = null) {
  if (pending) return
  const controller = new AbortController()
  pending = controller
  const { signal } = controller
  const deadline = setTimeout(() => controller.abort(), 30000)
  file.value = null
  state.value = format ? 'saving' : 'loading'
  if (!format) {
    record.value = null
    page.value = 0
  }
  try {
    if (!await mayDeliver() || signal.aborted) throw new Error()
    const data = await props.read(signal, format, record.value?.digest, record.value?.markdown_sha256)
    if (signal.aborted || !await mayDeliver() || signal.aborted) throw new Error()
    if (format) {
      saveBytes(data.bytes, data.mime, data.filename)
      file.value = { name: data.filename, hash: data.checksum }
      state.value = 'saved'
    } else {
      record.value = data
      state.value = data ? 'ready' : 'empty'
    }
  } catch {
    if (pending !== controller) return
    record.value = null
    state.value = 'failed'
    if (format) nextTick(() => heading.value?.focus())
  } finally {
    clearTimeout(deadline)
    if (pending === controller) pending = null
  }
}
onMounted(() => { heading.value.focus(); load() })
onBeforeUnmount(() => { pending?.abort(); pending = null })
</script>

<template>
  <section class="quality" aria-labelledby="quality-title" @keydown.esc.stop.prevent="close">
    <div class="tools">
      <h2 id="quality-title" ref="heading" tabindex="-1">{{ t.title }}</h2>
      <button type="button" :aria-disabled="busy" @click="load()">{{ t.reload }}</button>
      <button type="button" @click="close">{{ t.close }}</button>
    </div>
    <p v-if="state === 'failed'" role="alert">{{ t.failed }}</p>
    <p v-else role="status" aria-atomic="true">{{ t[state] }}
      <template v-if="file"> · {{ file.name }} · SHA-256 <code>{{ file.hash }}</code></template>
    </p>
    <template v-if="result">
      <h3>{{ t.synthetic }} · {{ t[result.profile] }}</h3>
      <dl class="summary">
        <div><dt>{{ t.summary }}</dt><dd>{{ completed }} / {{ result.attempts.length }}</dd></div>
        <div><dt>{{ t.support }}</dt><dd>{{ support == null ? t.statuses.unavailable : support + '%' }}</dd></div>
        <div><dt>{{ t.hits }}</dt><dd>{{ result.sample.complete_support }} / {{ result.sample.positive }}</dd></div>
        <div><dt>{{ t.longest }}</dt><dd v-if="longest">{{ t.operations[longest.operation] }} · {{ longest.elapsed_ms }} ms</dd>
          <dd v-else>{{ t.statuses.unavailable }}</dd></div>
        <div><dt>{{ t.estimated }}</dt><dd>{{ cost('estimated_usd') }}</dd></div>
        <div><dt>{{ t.held }}</dt><dd>{{ cost('held_usd') }}</dd></div>
      </dl>
      <p>{{ t.note }}</p>
      <p v-if="uncertain"><strong>{{ t.uncertain }}</strong></p>
      <p v-if="needsReview">{{ t.check }}</p>
      <p>{{ t.private }}</p>
      <template v-if="example && !advanced">
        <h3>{{ t.operations[example.operation] }} · {{ t.attempt }} {{ example.attempt }}</h3>
        <dl class="inputs">
          <div v-for="key in ['report', 'decisive', 'opposing']" :key="key">
            <dt>{{ t[key] }} · SHA-256</dt><dd><code>{{ value(example.evidence[key]) }}</code></dd>
          </div>
        </dl>
      </template>
      <button v-if="example && reviewLabel" type="button" data-review :disabled="busy"
        @click="emit('review')">{{ reviewLabel }}</button>
      <div class="tools">
        <button type="button" data-export="json" :aria-disabled="busy" @click="load('json')">{{ t.save }} JSON</button>
        <button type="button" data-export="markdown" :aria-disabled="busy" @click="load('markdown')">{{ t.save }} Markdown</button>
      </div>
      <p>{{ t.digest }} <code>{{ record.digest }}</code></p>
      <template v-if="advanced">
        <h3>{{ t.inputs }}</h3>
        <dl class="inputs">
          <div><dt>{{ t.profile }}</dt><dd>{{ t[result.profile] }}</dd></div>
          <div><dt>{{ t.model }}</dt><dd>{{ value(result.model) }}</dd></div>
          <div v-for="key in ['workload', 'hardware', 'baseline', 'candidate']" :key="key">
            <dt>{{ t[key] }}</dt><dd><code>{{ result[key] }}</code></dd>
          </div>
        </dl>
        <div class="scroll" role="region" tabindex="0" aria-labelledby="quality-measures">
          <table>
            <caption id="quality-measures">{{ t.measures }}</caption>
            <thead><tr><th scope="col">{{ t.metric }}</th><th scope="col">{{ t.baseline }}</th>
              <th scope="col">{{ t.candidate }}</th><th scope="col">{{ t.comparison }}</th></tr></thead>
            <tbody><tr v-for="row in result.metrics" :key="row.name">
              <th scope="row">{{ t.metrics[row.name] }}</th>
              <td>{{ value(row.baseline) }}</td><td>{{ value(row.candidate) }}</td>
              <td :class="{ warning: row.status === 'regressed' }">{{ t.statuses[row.status] }}</td>
            </tr></tbody>
          </table>
        </div>
        <h3>{{ t.attempts }}</h3>
        <div v-if="result.attempts.length > pageSize" class="tools">
          <button type="button" :aria-disabled="!page" @click="page && page--">{{ t.previous }}</button>
          <span role="status">{{ page * pageSize + 1 }}–{{ page * pageSize + visible.length }} / {{ result.attempts.length }}</span>
          <button type="button" :aria-disabled="(page + 1) * pageSize >= result.attempts.length"
            @click="(page + 1) * pageSize < result.attempts.length && page++">{{ t.next }}</button>
        </div>
        <article v-for="row in visible" :key="row.operation + row.attempt">
          <h4>{{ t.operations[row.operation] }} · {{ t.attempt }} {{ row.attempt }} · {{ t.statuses[row.status] }}</h4>
          <p>{{ t.duration }} · {{ row.elapsed_ms === null ? t.statuses.unavailable : row.elapsed_ms + ' ms' }}</p>
          <p>{{ t.receipt }} <code>{{ value(row.receipt) }}</code></p>
          <dl v-if="row.evidence" class="inputs">
            <div v-for="key in ['report', 'decisive', 'opposing']" :key="key">
              <dt>{{ t[key] }} · SHA-256</dt><dd><code>{{ value(row.evidence[key]) }}</code></dd>
            </div>
          </dl>
          <template v-if="row.ranks">
            <h5>{{ t.ranks }}</h5>
            <dl class="inputs">
              <div v-for="key in ['lexical', 'embedding', 'graph', 'hybrid']" :key="key">
                <dt>{{ t[key] }}</dt><dd>{{ rankList(row.ranks[key]) }}</dd>
              </div>
            </dl>
          </template>
        </article>
      </template>
    </template>
  </section>
</template>

<style scoped>
.quality { min-width: 0; margin: 12px 0; padding: clamp(12px, 2vw, 24px); border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--ink); overflow-wrap: anywhere; font-variant-numeric: tabular-nums }
.tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-block: 12px }
.tools:first-child { margin-top: 0 }
h2 { margin: 0 auto 0 0; font-size: 1.35rem }
h3, h4, h5, p { margin: 8px 0 }
h3 { margin-top: 24px }
h5 { font-size: 1rem }
button { font: inherit; color: var(--primary); font-weight: 600; background: var(--surface); padding: 8px 14px; min-height: 44px; max-width: 100%; border: 1px solid var(--control-border); border-radius: 6px; cursor: pointer }
button[aria-disabled=true] { color: var(--muted); cursor: default; border-style: dashed }
button:hover:not([aria-disabled=true]) { background: var(--canvas) }
.quality :focus-visible { outline: 3px solid currentColor; outline-offset: 2px }
dl { display: grid; gap: 12px; margin: 12px 0; grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr)) }
.summary { grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); padding: 16px; background: var(--canvas); border-inline-start: 4px solid var(--primary) }
dt, [role=status] { color: var(--muted); font-size: .94rem }
dd { margin: 2px 0 0 }
.summary dd { font-size: 1.2rem; font-weight: 650 }
code { font-size: .91rem }
.scroll { overflow: auto; margin-block: 18px }
table { border-collapse: collapse; width: 100%; min-width: 33rem }
caption { font-size: 1.15rem; font-weight: 650; text-align: start; padding-bottom: 8px }
th, td { padding: 9px; text-align: start; border-bottom: 1px solid var(--border) }
thead { background: var(--canvas) }
.warning, [role=alert] { color: var(--accent); font-weight: 700 }
article { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 6px }
</style>
