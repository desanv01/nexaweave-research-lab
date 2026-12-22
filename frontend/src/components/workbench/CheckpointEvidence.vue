<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { exportCheckpointEvidence, phaseOf } from '../../api/checkpointEvidence.js'
import { checkpointCopyFor } from '../../i18n/checkpointEvidence.js'
import { mayDeliver } from '../../api/access14.js'

const props = defineProps({
  report: { type: Object, required: true },
  locale: { type: String, required: true },
  offline: Boolean, locked: Boolean,
  platform: String, offset: Number,
  stalePlatforms: { type: Array, default: () => [] },
})
defineEmits(['inspect', 'close'])
const copy = computed(() => checkpointCopyFor(props.locale))
const blocked = computed(() => props.locked || props.stalePlatforms.length > 0)
const windows = ref({})
const saving = ref(false), failure = ref(false)
let epoch = 0
function invalidate() {
  epoch++
  saving.value = false
  failure.value = false
}
onBeforeUnmount(invalidate)
watch(() => props.report, (report, previous) => {
  invalidate()
  if (report.run_id !== previous?.run_id) windows.value = {}
}, { flush: 'sync' })
watch(blocked, invalidate, { flush: 'sync' })
watch(() => [props.platform, props.offset], ([name, offset]) => {
  if (name && offset !== undefined) windows.value[name] = offset
}, { immediate: true })
function range(part) {
  return part.records.length ? '#' + part.offset + '–' + (part.offset + part.records.length - 1) : '—'
}
const lanes = computed(() => props.report.lanes.map(lane => {
  const part = lane.windows.find(w => w.offset === windows.value[lane.platform]) ?? lane.windows[0]
  const totals = { inherited: 0, resumed: 0, unknown: 0 }
  for (const window of lane.windows) {
    for (const row of window.records) totals[phaseOf(lane, row.index)]++
  }
  return { ...lane, part, totals }
}))
async function save() {
  if (props.offline || saving.value || blocked.value || !props.report.files) return
  const life = ++epoch
  saving.value = true
  failure.value = false
  try {
    const raw = await exportCheckpointEvidence(props.report)
    if (life !== epoch || blocked.value) return
    if (!await mayDeliver() || life !== epoch || blocked.value || props.offline) return
    const url = URL.createObjectURL(new Blob([raw], { type: 'application/json' }))
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = 'NexaWeave-checkpoint-evidence-' + props.report.run_id + '.json'
      link.click()
    } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
  } catch {
    if (life === epoch) failure.value = true
  } finally {
    if (life === epoch) saving.value = false
  }
}
</script>

<template>
  <section class="checkpoint-evidence" :class="{ archive: offline }" :aria-label="offline ? copy.archive : copy.title">
    <header>
      <h3>{{ offline ? copy.archive : copy.title }}</h3>
      <button v-if="offline" type="button" @click="$emit('close')">{{ copy.close }}</button>
      <button v-else class="export-checkpoint" type="button" :disabled="blocked || saving || !report.files" @click="save">
        {{ saving ? copy.saving : copy.export }}
      </button>
    </header>
    <p v-if="offline" role="status">{{ copy.local }}</p>
    <p v-if="failure" role="alert">{{ copy.failed }}</p>
    <p v-if="stalePlatforms.length" role="alert">{{ copy.stale(stalePlatforms.join(', ')) }}</p>
    <div class="lineage">
      <div><strong>{{ copy.parent }}</strong><code>{{ report.source_run_id }}</code></div>
      <span aria-hidden="true">→</span>
      <div><strong>{{ copy.child }}</strong><code>{{ report.run_id }}</code></div>
    </div>
    <p>V{{ report.profile }} · {{ copy.conditions(report) }}</p>
    <p v-if="report.profile === 4">{{ copy.reddit }}</p>
    <p v-else>{{ copy.planned }} {{ report.planned_round }} · {{ copy.actual }}
      <strong>{{ report.completed_round ?? copy.unknown }}</strong></p>
    <details class="checkpoint-pins">
      <summary>{{ copy.receipts }}</summary>
      <dl>
        <template v-for="(label, key) in copy.pins" :key="key">
          <dt>{{ label }}</dt><dd><code>{{ report[key] }}</code></dd>
        </template>
        <template v-for="file in report.files" :key="file.name">
          <dt>{{ file.name }}</dt><dd><code>{{ file.sha256 }}</code></dd>
        </template>
      </dl>
    </details>
    <p class="note">{{ copy.frozen }}</p>
    <details v-if="report.propagation" class="transfer-summary">
      <summary>{{ copy.transfers }} · {{ report.propagation.enabled ? copy.coverage(report.propagation.total, report.propagation.omitted) : copy.disabled }}</summary>
      <dl>
        <template v-for="(name, key) in copy.status" :key="key">
          <template v-if="key !== 'feed'"><dt>{{ name }}</dt><dd>{{ report.propagation[key] }}</dd></template>
        </template>
      </dl>
    </details>
    <p v-if="!offline">{{ copy.how }}</p>
    <div class="histories">
      <article v-for="lane in lanes" :key="lane.platform" :data-lane="lane.platform">
        <h4>{{ lane.platform === 'twitter' ? 'Twitter' : 'Reddit' }}</h4>
        <p class="boundary">{{ copy.boundary }} {{ lane.prefix_records ?? copy.unknown }}</p>
        <p v-if="!lane.part">{{ copy.unread }}</p>
        <template v-else>
          <p class="coverage">{{ copy.coverage(lane.total_records, lane.omitted) }}</p>
          <p v-if="lane.counts">{{ copy.counts(lane.counts) }}</p>
          <p class="phase-counts">{{ copy.loaded }} ·
            <template v-if="lane.prefix_records !== null">{{ copy.inherited }} {{ lane.totals.inherited }} · {{ copy.resumed }} {{ lane.totals.resumed }}</template>
            <template v-else>{{ copy.unknown }} {{ lane.totals.unknown }}</template>
          </p>
          <label v-if="lane.windows.length > 1">{{ copy.window }}
            <select :value="lane.part.offset" @change="windows[lane.platform] = Number($event.target.value)">
              <option v-for="part in lane.windows" :key="part.offset" :value="part.offset">{{ range(part) }}</option>
            </select>
          </label>
          <p v-else>{{ copy.window }} {{ range(lane.part) }}</p>
          <ol class="citations">
            <li v-for="row in lane.part.records" :key="row.index" :data-phase="phaseOf(lane, row.index)">
              <details>
                <summary>
                  <span>#{{ row.index }} · {{ copy[phaseOf(lane, row.index)] }}</span>
                  <strong>{{ copy.kinds[row.kind] ?? row.kind }}</strong>
                  <span v-if="row.round != null"> · {{ copy.round }} {{ row.round }}</span>
                  <span v-if="row.actor_id !== null"> · {{ copy.actor }} {{ row.actor_id }}</span>
                  <span v-if="row.success != null"> · {{ row.success ? copy.success : copy.failure }}</span>
                  <span v-if="row.transfer"> · {{ copy.status[row.transfer] }}</span>
                </summary>
                <p v-if="row.simulated_at || row.simulated_hour != null">{{ copy.clock }} {{ row.simulated_at ?? row.simulated_hour }}</p>
                <p v-if="row.object_id !== null">{{ copy.object }} {{ row.object_id }}</p>
                <p v-if="row.trace_id !== null">{{ copy.trace }} {{ row.trace_id }}</p>
                <p>{{ copy.citation }} <code>{{ report.run_id }} / {{ lane.platform }} / #{{ row.index }}</code></p>
                <code>{{ row.record_sha256 ?? report.evidence_sha256 }}</code>
                <button v-if="!offline" type="button" class="inspect-citation" :disabled="blocked"
                  @click="$emit('inspect', lane.platform, row.index)">{{ copy.inspect }}</button>
              </details>
            </li>
          </ol>
        </template>
      </article>
    </div>
    <p class="note">{{ copy.limits }}</p>
  </section>
</template>

<style scoped>
.checkpoint-evidence { margin-block: 1.25rem; padding: 1rem; border: 1px solid var(--border, #b9c4d2); border-radius: .5rem; overflow-wrap: anywhere; container-type: inline-size }
.archive { border-style: dashed }
header, .lineage { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .75rem }
h3, h4, p { margin: 0; line-height: 1.5 }
h3 { font-size: 1.125rem }
h4 { font-size: 1rem }
p, .lineage, .histories, button, select { margin-block-start: .625rem }
.lineage > div { flex: 1 1 12rem; min-width: 0 }
code, strong { display: block }
code { white-space: normal; font-size: .875rem; line-height: 1.55; overflow-wrap: anywhere }
.note { color: var(--muted, #46566b); font-size: .9rem }
.histories { display: grid; gap: .875rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr)) }
article { min-width: 0; padding: .875rem; background: var(--canvas, #f4f6f9); border-radius: .375rem }
dl { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: .5rem }
dd { margin: 0 }
ol { padding: 0; list-style: none; margin-block-end: 0 }
li { border-top: 1px solid var(--border, #b9c4d2); padding-block: .25rem }
li[data-phase="resumed"] { border-inline-start: 3px solid var(--primary, #174d96); padding-inline-start: .5rem }
summary { cursor: pointer; padding-block: .5rem; min-height: 44px; line-height: 1.55 }
button, select { font: inherit; min-height: 44px; max-width: 100%; border: 1px solid var(--control-border, #7b8797); color: inherit; background: var(--surface, #fff); padding: .5rem .75rem; border-radius: .25rem; white-space: normal }
button:enabled { cursor: pointer }
button:disabled { opacity: .6 }
:focus-visible { outline: 3px solid var(--primary, #174d96); outline-offset: 3px; scroll-margin: 1.5rem }
@container (max-width: 30rem) {
  .lineage { flex-direction: column; align-items: start }
  .lineage > div { flex-basis: auto }
  .lineage > span { transform: rotate(90deg) }
  dl { grid-template-columns: minmax(0, 1fr) }
}
</style>
