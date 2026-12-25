<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { displayUSD, parseUSD, projection } from '../../api/allowance.js'
import { allowanceCopy } from '../../i18n/allowance.js'
import { mayDeliver } from '../../api/access14.js'

const props = defineProps({ snapshot: { type: Object, required: true }, locale: String })
const copy = computed(() => allowanceCopy(props.locale))
const money = v => displayUSD(v, props.locale) ?? copy.value.unknown
const data = computed(() => props.snapshot.data)
const input = ref(''), amount = computed(() => parseUSD(input.value))
const costFields = ['confirmed', 'calculated']
let url = null
function revoke() {
  if (url) URL.revokeObjectURL(url)
  url = null
}
watch(() => props.snapshot, revoke, { flush: 'sync' })
onBeforeUnmount(revoke)
async function save(op) {
  const selected = props.snapshot
  if (!await mayDeliver() || props.snapshot !== selected) return
  revoke()
  // Only validated cost fields. No parent content or project context.
  const receipt = { schema_version: 1, currency: 'USD', unit: 'microUSD', checked_at: new Date(props.snapshot.time).toISOString(), operation: op }
  url = URL.createObjectURL(new Blob([JSON.stringify(receipt, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'cost-' + op.operation_id + '.json'
  link.click()
  revoke()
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
    </template>
    <p v-if="data.uncertain !== '0'">{{ copy.pending }}</p>
    <p>{{ copy.limit }}</p>
    <p v-if="!data.operations.length">{{ copy.missing }}</p>
    <details v-for="op in data.operations" :key="op.operation_id" :open="!!snapshot.operationId" :data-cost-operation="op.operation_id">
      <summary>{{ copy.operation }} · {{ op.operation_id }} · {{ copy.states[op.state] }}</summary>
      <dl>
        <div><dt>{{ copy.maximum }}</dt><dd>{{ money(op.ceiling) }}</dd></div>
        <div v-for="key in costFields" :key="key"><dt>{{ copy[key] }}</dt><dd>{{ money(op[key]) }}</dd></div>
      </dl>
      <button type="button" class="allowance-export" @click="save(op)">{{ copy.save }}</button>
      <p v-if="!op.requests.length">{{ copy.empty }}</p>
      <ol v-else>
        <li v-for="call in op.requests" :key="call.call_id">
          <strong>{{ copy[call.role] }} · {{ call.model }} · {{ copy.states[call.state] }}</strong>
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
dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
summary{cursor:pointer;padding:12px 0;min-height:44px;font-weight:600}
details{border-top:1px solid var(--border);margin-top:12px}
button,input{font:inherit;color:inherit;background:transparent;border:1px solid currentColor;border-radius:5px;min-height:44px;padding:8px 12px;max-width:100%}
button{cursor:pointer}
input{display:block;margin-top:4px}
:is(button,input,summary):focus-visible{outline:3px solid currentColor;outline-offset:3px}
ol{padding-inline-start:1.5rem}
</style>
