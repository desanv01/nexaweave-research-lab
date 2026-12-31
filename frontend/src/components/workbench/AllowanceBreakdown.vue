<script setup>
import { computed, ref } from 'vue'
import { displayUSD, parseUSD, projection } from '../../api/allowance.js'
import { allowanceCopy } from '../../i18n/allowance.js'
import { mayDeliver, saveBytes } from '../../api/access14.js'

const props = defineProps({ snapshot: { type: Object, required: true }, locale: String, stale: Boolean })
const copy = computed(() => allowanceCopy(props.locale))
const money = v => displayUSD(v, props.locale) ?? copy.value.unknown
const data = computed(() => props.snapshot.data)
const input = ref(''), amount = computed(() => parseUSD(input.value))
const costFields = ['confirmed', 'calculated']
const fields = ['initial', 'ceiling', 'reserved', 'sent_maximum', 'calculated', 'uncertain', 'accounted', 'released', 'confirmed']
async function save(op = null) {
  const selected = props.snapshot
  if (props.stale || !await mayDeliver() || props.stale || props.snapshot !== selected) return
  // Include only validated, authorized evidence. No credentials, prompts or raw receipts.
  const { project_id, project_revision, grant_revision, observed_at, schema_version, currency } = selected.data
  const receipt = op ? { project_id, project_revision, grant_revision, observed_at, schema_version, currency, operation: op }
    : { ...selected.data, complete: selected.data.operations.length === selected.data.operation_count &&
        selected.data.operations.every(row => row.requests.length === row.request_count) }
  receipt.unit = 'microUSD'
  receipt.checked_at = new Date(selected.time).toISOString()
  saveBytes(JSON.stringify(receipt, null, 2), 'application/json', 'cost-' + (op?.operation_id || 'project') + '.json')
}
</script>

<template>
  <div class="allowance-breakdown">
    <template v-if="!snapshot.operationId">
      <dl>
        <div v-for="key in ['cap', 'accounted', 'reserved', 'uncertain', ...costFields]" :key="key">
          <dt>{{ copy[key] }}</dt><dd :data-cost-field="key">{{ key === 'cap' && data.cap === null ? copy.uncapped : money(data[key]) }}</dd>
        </div>
      </dl>
      <template v-if="data.cap !== null">
      <label>{{ copy.scenario }}
        <input v-model="input" type="text" inputmode="decimal" autocomplete="off" maxlength="40"
          :aria-invalid="!!input && amount === null" aria-describedby="allowance-hint allowance-projection">
      </label>
      <p id="allowance-hint">{{ copy.hint }}</p>
      <output id="allowance-projection">{{ !input ? '' : amount === null ? copy.invalid : projection(copy, locale, data.available, amount) }}</output>
      </template>
      <p>{{ copy.note }}</p>
      <template v-if="data.schema_version === 2">
        <p>{{ copy.operation }} · {{ data.operations.length }} / {{ data.operation_count }}</p>
        <button type="button" class="allowance-export-project" :disabled="stale" @click="save()">{{ copy.saveProject }}</button>
      </template>
    </template>
    <p v-if="data.uncertain !== '0'">{{ copy.pending }}</p>
    <p>{{ copy.limit }}</p>
    <p v-if="data.schema_version === 2">{{ copy.explanation }}</p>
    <p v-if="!data.operations.length">{{ copy.missing }}</p>
    <details v-for="op in data.operations" :key="op.operation_id" :open="!!snapshot.operationId" :data-cost-operation="op.operation_id">
      <summary>{{ copy.kinds[op.kind] || copy.operation }} · {{ op.operation_id }} · {{ copy.states[op.state] }}</summary>
      <template v-if="data.schema_version === 2">
        <p>{{ copy.request }} · {{ op.requests.length }} / {{ op.request_count }} · {{ op.closed ? copy.closed : copy.open }}</p>
        <dl>
          <div v-for="key in fields" :key="key">
            <dt>{{ copy[key] }}</dt><dd :data-operation-field="key">{{ money(op[key]) }}</dd>
          </div>
        </dl>
        <p v-if="op.initial_source === 'derived'">{{ copy.derived }}</p>
        <p v-else-if="op.initial_source === 'unknown'">{{ copy.incomplete }}</p>
        <ol v-if="op.changes.length">
          <li v-for="step in op.changes" :key="step.call_id">
            {{ money(step.before) }} → {{ money(step.after) }} · {{ copy.request }} · {{ step.call_id }}
          </li>
        </ol>
      </template>
      <dl v-else>
        <div><dt>{{ copy.maximum }}</dt><dd>{{ money(op.ceiling) }}</dd></div>
        <div v-for="key in costFields" :key="key"><dt>{{ copy[key] }}</dt><dd>{{ money(op[key]) }}</dd></div>
      </dl>
      <button type="button" class="allowance-export" :disabled="stale" @click="save(op)">{{ copy.save }}</button>
      <p v-if="!op.requests.length">{{ copy.empty }}</p>
      <ol v-else>
        <li v-for="call in op.requests" :key="call.call_id">
          <strong>{{ copy[call.role] }} · {{ call.model }} · {{ copy.states[call.state] }}</strong>
          <p v-if="call.destination">{{ copy.historical }} · {{ call.provider === 'deepseek' ? 'DeepSeek' : call.provider === 'local' ? copy.local : copy.unknown }} · {{ copy[call.destination] }}</p>
          <p>{{ copy.request }} · {{ call.call_id }}</p>
          <dl>
            <div><dt>{{ copy.maximum }}</dt><dd>{{ money(call.maximum) }}</dd></div>
            <div v-for="key in costFields" :key="key"><dt>{{ copy[key] }}</dt><dd>{{ money(call[key]) }}</dd></div>
          </dl>
        </li>
      </ol>
    </details>
  </div>
</template>

<style scoped>
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr));gap:12px}
dl>div,dd{min-width:0;overflow-wrap:anywhere}
dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
summary{cursor:pointer;padding:12px 0;min-height:44px;font-weight:600}
details{border-top:1px solid var(--border);margin-top:12px}
button,input{font:inherit;color:inherit;background:transparent;border:1px solid currentColor;border-radius:5px;min-height:44px;padding:8px 12px;max-width:100%}
button{cursor:pointer}
input{display:block;margin-top:4px}
:is(button,input,summary):focus-visible{outline:3px solid currentColor;outline-offset:3px}
ol{padding-inline-start:1.5rem}
</style>
