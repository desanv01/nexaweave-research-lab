// Test composition root for the two authenticated, socket-confined journeys.
// No hosted verification is claimed. The actual hosts still check admission,
// reserve against the test account and produce the independently checked receipts.
import { computed, provide, ref } from 'vue'
import { allowanceGate, provideAllowance as provideLedger } from '../src/components/workbench/AllowanceReview.js'
export { default } from '../src/components/workbench/AllowanceReview.js'

const binding = __NW_SCRIPTED_BINDING__
const labels = new Map(binding.followup
  ? [['followup', ['scripted offline inherited followup']]]
  : [['ingestion', [null]], ['preparation', [null]],
      ['native', ['scripted', 'scripted paired checkpoint', 'scripted Reddit checkpoint']],
      ['report', ['scripted offline inherited report']]])

export function provideAllowance(...args) {
  // Only the follow-up fixture supplies the real accounting endpoints.
  const ledger = binding.followup ? provideLedger(...args) : null
  const bound = ref(false)
  const refresh = () => ledger?.refresh()
  provide(allowanceGate, (kind, model) => {
    const ready = computed(() => bound.value && labels.get(kind)?.includes(model()) === true)
    return { ready, refresh, verify: async () => ready.value && !document.hidden }
  })
  return {
    notice: ledger?.notice ?? ref('Offline fixture · scripted responses'),
    refresh,
    clear() { bound.value = false; ledger?.clear() },
    bind(credentials, graph) {
      bound.value = window.location.origin === 'http://127.0.0.1:4317' &&
        credentials.origin === binding.origin && graph === binding.graph &&
        credentials.graph === graph && !!credentials.token
      if (bound.value) ledger?.bind(credentials, graph)
      else ledger?.clear()
    },
  }
}
