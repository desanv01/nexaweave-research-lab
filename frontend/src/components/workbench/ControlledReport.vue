<script setup>
import { outputCopy } from '../../i18n/outputLanguage.js'
import { nativeObservationsCopyFor } from '../../i18n/nativeObservations.js'
import { activityCopyFor } from '../../i18n/runActivity.js'
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { controlledCopy } from '../../i18n/controlledExperiments.js'

const props = defineProps({ report: { type: Object, required: true }, locale: String })
const t = computed(() => controlledCopy(props.locale))
const transfers = computed(() => nativeObservationsCopyFor(props.locale).propagation)
const activity = computed(() => activityCopyFor(props.locale))
const platform = ref(props.report.platforms[0])
const windowMode = ref('shared')
const rows = computed(() => props.report.metrics.filter(r => r.platform === platform.value))
const extensions = computed(() => props.report.extensions.filter(r => r.platform === platform.value))
const sides = ['left', 'right']
const active = shallowRef(null), returnTo = shallowRef(null), drawer = ref(null)
const round = ref('all')
const formatter = computed(() => new Intl.NumberFormat(props.locale, { maximumFractionDigits: 9 }))
const value = (n, reason = null, signed = false) => n == null ? reasonLabel(reason) :
  (signed && n > 0 ? '+' : '') + formatter.value.format(n)
function reasonLabel(reason) {
  if (!reason) return '—'
  const state = t.value.native.states
  return Object.hasOwn(state, reason) ? state[reason] : Object.hasOwn(t.value, reason) ? t.value[reason] : reason
}
const metric = key => Object.hasOwn(t.value, key) ? t.value[key] : key
const unit = key => key === 'percentage_points' ? t.value.percentagePoints : key === 'percent' ? '%' : metric(key)
const inspect = async (row, event) => {
  if (active.value === row) return close()
  returnTo.value = event.currentTarget
  round.value = 'all'
  active.value = row
  await nextTick()
  drawer.value?.focus()
}
function close() {
  active.value = null
  returnTo.value?.focus({ preventScroll: true })
}
watch([platform, windowMode], () => { active.value = null })
const references = side => active.value[side + '_citations'].filter(key => {
  const occurrence = props.report.citations[key]
  return round.value === 'all' || occurrence.round === round.value || occurrence.stream === 'inventory'
})
const groups = computed(() => [...props.report.distributions, ...props.report.pairs].filter(g => g.platform === platform.value))
</script>

<template>
  <section class="cx-report" :aria-label="t.summary" :data-digest="report.digest">
    <h3>{{ t[report.question] }} · #{{ report.left }} → #{{ report.right }}</h3>
    <p>{{ t.language }} · {{ outputCopy(locale)[report.language] }}</p>
    <p><strong>{{ t.logged_actions }} · {{ t[report.direction] }}</strong></p>
    <p class="answer" :lang="report.language">{{ report.answer }}</p>
    <p>SHA-256 <code>{{ report.digest }}</code></p>
    <p v-if="report.parent_revision">{{ t.summary }} <code>{{ report.parent_revision }}</code></p>
    <details>
      <summary>{{ t.roster }} · {{ report.roster.length }}</summary>
      <details v-for="m in report.roster" :key="m.ordinal">
        <summary>#{{ m.ordinal }} · {{ t.seed }} {{ m.seed }} · {{ t.native.states[m.state] }} · {{ reasonLabel(m.reason) }}</summary>
        <p>{{ t.native.run }} <code>{{ m.launch_id }}</code></p>
        <p>{{ t.native.evidence }} <code>{{ m.recording_revision || t.unavailable }}</code></p>
        <pre>{{ JSON.stringify(m, null, 2) }}</pre>
      </details>
    </details>
    <h4>{{ t.coverage }}</h4>
    <ul :lang="report.language"><li v-for="(line, i) in report.limits" :key="i">{{ line }}</li></ul>
    <div class="tools">
      <label>{{ t.platform }}<select v-model="platform" class="cx-platform">
        <option v-for="p in report.platforms" :key="p">{{ p }}</option>
      </select></label>
      <label>{{ t.round }}<select v-model="windowMode" class="cx-window">
        <option value="shared">{{ t.sharedWindow }}</option>
        <option v-if="report.extensions.length" value="extra">{{ t.extended }}</option>
      </select></label>
    </div>
    <template v-if="windowMode === 'shared'">
      <table role="table">
        <caption>{{ platform }} · {{ t.sharedWindow }} {{ rows[0]?.first_round }}–{{ rows[0]?.last_round }}</caption>
        <thead role="rowgroup"><tr role="row">
          <th scope="col" role="columnheader">{{ t.metric }}</th>
          <th scope="col" role="columnheader">{{ t.baseline }} #{{ report.left }}</th>
          <th scope="col" role="columnheader">{{ t.alternative }} #{{ report.right }}</th>
          <th scope="col" role="columnheader">{{ t.change }}</th>
        </tr></thead>
        <tbody role="rowgroup">
          <template v-for="row in rows" :key="row.metric">
            <tr role="row" :data-metric="row.metric">
              <th class="measure" role="rowheader" scope="row">
                <button type="button" class="cx-inspect" :aria-expanded="active === row" @click="inspect(row, $event)">
                  {{ metric(row.metric) }} · {{ unit(row.unit) }}
                </button>
              </th>
              <td v-for="side in sides" :key="side" role="cell">
                <span class="compact">{{ side === 'left' ? t.baseline : t.alternative }} #{{ report[side] }} · </span>
                {{ value(row[side], row[side + '_reason']) }}
              </td>
              <td role="cell" class="cx-delta">
                <span class="compact">{{ t.change }} · </span>{{ value(row.delta, row.delta_reason, true) }}
                <small v-if="row.delta_unit === 'percentage_points'">{{ t.percentagePoints }}</small>
              </td>
            </tr>
            <tr v-if="active === row" role="row"><td colspan="4" role="cell">
              <section :ref="el => { if (el) drawer = el }" class="drawer" tabindex="-1" @keydown.esc.prevent="close">
                <h4>{{ t.details }} · {{ metric(row.metric) }}</h4>
                <p v-if="row.delta != null">{{ value(row.right) }} − {{ value(row.left) }} = {{ value(row.delta, null, true) }} {{ unit(row.delta_unit) }}</p>
                <div class="tools">
                  <label>{{ t.round }}<select v-model="round">
                    <option value="all">{{ t.all }}</option><option v-for="n in row.last_round" :key="n" :value="n">{{ n }}</option>
                  </select></label>
                  <button type="button" class="cx-close" @click="close">{{ t.close }}</button>
                </div>
                <div class="operands">
                  <section v-for="side in sides" :key="side" tabindex="0" :aria-label="side === 'left' ? t.baseline : t.alternative">
                    <h5>{{ side === 'left' ? t.baseline : t.alternative }} #{{ report[side] }} · {{ value(row[side], row[side + '_reason']) }}</h5>
                    <p v-if="row[side + '_denominator'] != null">{{ value(row[side + '_numerator']) }} / {{ value(row[side + '_denominator']) }}</p>
                    <p v-if="row[side + '_omitted']">{{ t.omitted }} · {{ row[side + '_omitted'] }} <code>{{ row[side + '_occurrence_sha256'] }}</code></p>
                    <p v-if="!references(side).length">{{ t.empty }}</p>
                    <details v-for="key in references(side)" :key="key" :data-citation="key">
                      <summary>{{ key }} · {{ activity[report.citations[key].kind] ?? metric(report.citations[key].kind) }} · {{ t.round }} {{ report.citations[key].round ?? '—' }} · {{ t.actor }} {{ report.citations[key].actor_id ?? '—' }}</summary>
                      <code>{{ report.roster[report[side] - 1].recording_revision }}</code>
                      <pre>{{ JSON.stringify(report.citations[key], null, 2) }}</pre>
                    </details>
                  </section>
                </div>
              </section>
            </td></tr>
          </template>
        </tbody>
      </table>
    </template>
    <template v-else>
      <details v-for="extra in extensions" :key="extra.ordinal" open>
        <summary>#{{ extra.ordinal }} · {{ t.extended }} {{ extra.first_round }}–{{ extra.last_round }}</summary>
        <p>{{ t.logged_actions }} · {{ value(extra.logged_actions, extra.reason) }} · {{ t.committed }} · {{ value(extra.committed, extra.committed_reason) }}</p>
        <details v-for="key in extra.citations" :key="key">
          <summary>{{ key }}</summary><pre>{{ JSON.stringify(report.citations[key], null, 2) }}</pre>
        </details>
      </details>
    </template>
    <h4>{{ t.distribution }} · {{ platform }} · {{ t.sharedWindow }} 1–{{ report.series_last_round }}</h4>
    <details v-for="(g, i) in groups" :key="i" class="group">
      <summary>{{ metric(g.metric) }} · {{ g.group ?? t.paired }} · {{ t.observed }} {{ g.observed }}/{{ g.values.length }}</summary>
      <p>{{ t.missing }} {{ g.missing }} · {{ t.range }} {{ value(g.min) }}–{{ value(g.max) }} · {{ t.mean }} {{ value(g.mean) }} · {{ t.median }} {{ value(g.median) }} · {{ t.sd }} {{ value(g.population_sd) }}</p>
      <p v-if="g.distinct_seeds != null">{{ t.seeds }} {{ g.distinct_seeds }}</p>
      <p v-if="g.pooled_denominator != null">{{ t.pooled }} · {{ g.pooled_numerator }}/{{ g.pooled_denominator }} · {{ value(g.pooled_rate) }}%
        <span v-if="g.planned_mean_min != null"> · {{ t.bounds }} {{ value(g.planned_mean_min) }}–{{ value(g.planned_mean_max) }}%</span>
      </p>
      <p v-if="g.ties != null">{{ g.left_level }} → {{ g.right_level }} · {{ t.increase }} {{ g.increases }} · {{ t.decrease }} {{ g.decreases }} · {{ t.tie }} {{ g.ties }}
        · {{ t.bounds }} (Δ &gt; 0) {{ value(g.positive_share_min) }}–{{ value(g.positive_share_max) }}</p>
      <ul>
        <li v-for="(item, j) in g.values" :key="j">
          {{ t.seed }} {{ item.seed }} ·
          <template v-if="item.ordinal != null">#{{ item.ordinal }} · {{ value(item.value, item.reason) }}</template>
          <template v-else>#{{ item.left ?? '—' }} → #{{ item.right ?? '—' }} · {{ value(item.delta, item.left_reason || item.right_reason, true) }}</template>
          <details><summary>{{ t.evidence }}</summary><pre>{{ JSON.stringify(item, null, 2) }}</pre></details>
        </li>
      </ul>
    </details>
    <details v-if="report.transfers.length">
      <summary>{{ t.transfers }} · {{ report.transfers.length }}</summary>
      <details v-for="(entry, i) in report.transfers" :key="i">
        <summary>#{{ entry.ordinal }} · {{ transfers.source[entry.source] }} → {{ transfers.source[entry.destination] }} · {{ transfers.status[entry.status] ?? reasonLabel(entry.status) }} · {{ t.exposures }} {{ entry.exposure_count ?? '—' }}</summary>
        <pre>{{ JSON.stringify(entry, null, 2) }}</pre>
      </details>
    </details>
    <details><summary>{{ t.evidence }} · {{ Object.keys(report.citations).length }}</summary>
      <pre>{{ JSON.stringify(report.citations, null, 2) }}</pre>
    </details>
  </section>
</template>

<style scoped>
.cx-report { container-type: inline-size; min-width: 0; }
.answer { white-space: pre-line; line-height: 1.6; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td, caption { text-align: start; padding: 8px; border-bottom: 1px solid var(--border, #b9c4d2); vertical-align: middle; }
th:first-child { width: 34%; }
.compact { display: none; }
.cx-inspect { width: 100%; text-align: start; }
.cx-delta, caption { font-weight: 650; }
small { display: block; }
.drawer { padding: 12px; background: var(--surface, #fff); }
.operands { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.operands section, pre { max-height: 24rem; overflow: auto; }
h5 { margin: 8px 0; font-size: 1rem; }
.group { border-top: 1px solid var(--border, #b9c4d2); }
@container (max-width: 44rem) {
  .operands { grid-template-columns: minmax(0, 1fr); }
  table, tbody, tr, th, td, caption { display: block; }
  th:first-child { width: auto; }
  .compact { display: inline; }
  thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
}
</style>
