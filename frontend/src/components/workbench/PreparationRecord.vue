<script setup>
import { computed, onMounted, ref } from 'vue'
import { preparationCopyFor } from '../../i18n/simulationPreparation.js'
import { workspaceCopyFor } from '../../i18n/workspace.js'

// This reader never receives transport methods, an authorization or a Start callback.
const props = defineProps({ record: { type: Object, required: true }, locale: String, draft: Object, inspected: Object })
defineEmits(['draft'])
const title = ref(null)
onMounted(() => title.value?.focus())
const copy = computed(() => preparationCopyFor(props.locale))
const ui = computed(() => workspaceCopyFor(props.locale))
const editions = computed(() => props.record.sources || [props.record.source])
const matches = computed(() => props.inspected?.source_revision === props.record.source.source_revision &&
  props.inspected?.text_sha256 === props.record.source.source_sha256 && props.inspected?.project_id === props.record.scope.project_id)
const fields = ['platforms', 'max_agents', 'max_rounds', 'seed', 'simulation_requirement']
const labels = computed(() => [copy.value.platforms, copy.value.maximum, copy.value.rounds, copy.value.seed, copy.value.requirement])
const value = item => Array.isArray(item) ? item.join(', ') || '—' : item || item === 0 ? item : '—'
</script>

<template>
  <section class="saved-preparation" aria-labelledby="saved-preparation-title">
    <header>
      <h2 ref="title" id="saved-preparation-title" tabindex="-1">{{ ui.saved }} · {{ record.operation_id.slice(0, 8) }}</h2>
      <button type="button" @click="$emit('draft')">{{ ui.back }}</button>
    </header>
    <p class="notice">{{ copy.states.ready }} · {{ ui.viewOnly }}</p>
    <p class="goal">{{ record.options.simulation_requirement }}</p>
    <dl class="inputs">
      <div v-for="(field, index) in fields.slice(0, 4)" :key="field">
        <dt>{{ labels[index] }}</dt><dd>{{ value(record.options[field]) }}</dd>
      </div>
    </dl>
    <details class="reuse">
      <summary>{{ ui.reuse }}</summary>
      <p>{{ ui.review }}</p>
      <p>{{ matches ? ui.same : ui.other }}</p>
      <div class="comparison">
        <strong>{{ ui.saved }}</strong><strong>{{ ui.draft }}</strong>
        <template v-for="(field, index) in fields" :key="field">
          <h4>{{ labels[index] }}</h4>
          <p>{{ value(record.options[field]) }}</p><p>{{ value(draft?.[field]) }}</p>
        </template>
      </div>
    </details>
    <h3>{{ copy.frozenSources }} · {{ editions.length }}</h3>
    <details v-for="edition in editions" :key="edition.source_revision">
      <summary>{{ edition.source_name }} · {{ edition.source_revision.slice(0, 8) }}</summary>
      <code>{{ edition.source_revision }}<br>{{ edition.source_sha256 }}</code>
    </details>
    <details>
      <summary>{{ copy.actors }} · {{ record.actors.length }}</summary>
      <ol><li v-for="actor in record.actors" :key="actor.source_entity_uuid">{{ actor.name }} · {{ actor.labels.join(', ') }}</li></ol>
    </details>
    <details>
      <summary>{{ ui.exact }}</summary>
      <dl>
        <dt>{{ copy.operation }}</dt><dd>{{ record.operation_id }}</dd>
        <dt>{{ copy.project }}</dt><dd>{{ record.scope.project_id }} · {{ record.project_revision }}</dd>
        <dt>{{ copy.digest }}</dt><dd>{{ record.plan_sha256 }}</dd>
        <dt>{{ copy.artifact }}</dt><dd>{{ record.receipt.artifact_sha256 }}</dd>
      </dl>
      <pre tabindex="0">{{ JSON.stringify({ options: record.options, actors: record.actors, receipt: record.receipt }, null, 2) }}</pre>
    </details>
  </section>
</template>

<style scoped>
.saved-preparation { max-width: 75ch; margin-inline: auto; line-height: 1.6; overflow-wrap: anywhere }
header { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between }
h3,.goal { margin-block: 24px 12px }
.goal { font-size: 1.125rem; white-space: pre-wrap }
.notice,.reuse { padding: 12px 16px; margin-block: 16px; background: var(--tint); border-inline-start: 3px solid var(--primary) }
.inputs { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,9rem),1fr)); gap: 12px }
dt { color: var(--muted); font-size: .94rem }
dd { font-weight: 600; font-variant-numeric: tabular-nums }
details { border-top: 1px solid var(--border); padding-block: 4px }
summary { cursor: pointer; padding-block: 10px; font-weight: 600; color: var(--primary) }
.comparison { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px 16px; margin-block: 16px }
.comparison h4 { grid-column: 1 / -1; padding-top: 8px; border-top: 1px solid var(--control-border); font-size: .94rem }
button { font: inherit; min-height: 44px; padding: 8px 16px; cursor: pointer; color: var(--surface); background: var(--primary); border: 1px solid var(--primary); border-radius: 8px }
ol { padding-inline-start: 24px }
code,pre { font: .9rem/1.6 var(--identifier); white-space: pre-wrap; overflow-wrap: anywhere }
</style>
