import { defineAsyncComponent, h, inject, onBeforeUnmount, provide, ref, shallowRef, watch } from 'vue'
import { createRecentOperationsChannel } from '../../api/recentOperations.js'
import { displayUSD, projection } from '../../api/allowance.js'
import { allowanceCopy } from '../../i18n/allowance.js'

const Breakdown = defineAsyncComponent(() => import('./AllowanceBreakdown.vue'))
const projectAllowance = Symbol('project allowance')

// The channel has independent cancellation so inspecting a hold never interrupts recovery.
// Keep a single authenticated snapshot. A focused lookup cannot fill a project-wide list.
export function provideAllowance(locale, denied, fetchImpl) {
  const channel = createRecentOperationsChannel({ denied, fetchImpl })
  const snapshot = shallowRef(null), pending = shallowRef(null), failed = shallowRef(null)
  function clear() {
    channel.clear()
    snapshot.value = pending.value = failed.value = null
  }
  async function check(operationId, owner) {
    if (pending.value) return
    const controller = new AbortController()
    pending.value = { controller, owner }
    snapshot.value = failed.value = null
    try {
      const data = await channel.allowance(operationId, { signal: controller.signal })
      if (pending.value?.controller === controller) snapshot.value = { data, operationId, time: Date.now() }
    } catch (error) {
      if (pending.value?.controller === controller) failed.value = {
        owner, message: operationId && error?.code === 'not_found' ? 'missing' : 'error',
      }
    } finally {
      if (pending.value?.controller === controller) pending.value = null
    }
  }
  function cancel(owner) {
    if (pending.value?.owner === owner) {
      pending.value.controller.abort()
      pending.value = null
    }
    if (failed.value?.owner === owner) failed.value = null
  }
  provide(projectAllowance, { locale, check, snapshot, failed, pending, cancel })
  return { clear, bind(credentials, graph) { clear(); channel.bind(credentials, graph) } }
}

export default {
  name: 'AllowanceReview',
  props: { header: Boolean, operationId: String, ceiling: [Number, String, BigInt], kind: String, model: String },
  setup(props) {
    const context = inject(projectAllowance, null)
    if (!context) return () => null
    const { snapshot, pending, failed, locale } = context
    const owner = Symbol('allowance read'), open = ref(false)
    const reset = () => { context.cancel(owner); open.value = false }
    watch(() => props.operationId, reset, { flush: 'sync' })
    onBeforeUnmount(reset)
    return () => {
      const c = allowanceCopy(locale.value), view = snapshot.value, data = view?.data
      const operationId = props.operationId || null
      const focused = view && view.operationId === operationId
      const routing = ['report', 'followup'].includes(props.kind) ? data?.routing : null
      const money = value => displayUSD(value, locale.value) ?? c.unknown
      const controls = [
        h('button', { type: 'button', class: 'allowance-check', disabled: !!pending.value,
          onClick: () => { open.value = !!operationId; context.check(operationId, owner) } },
        operationId ? c.inspect : data ? c.refresh : c.check),
      ]
      if (focused && (props.header || operationId)) {
        controls.push(h('button', { type: 'button', class: 'allowance-detail', 'aria-expanded': open.value,
          onClick: () => { open.value = !open.value } }, c.detail))
      }
      const status = pending.value?.owner === owner ? c.waiting : failed.value?.owner === owner ? c[failed.value.message] :
        data && (!operationId || focused) ? c.checked + ' · ' + new Date(view.time).toLocaleString(locale.value) : ''
      return h('div', { class: ['allowance', { 'allowance-header': props.header }] }, [
        props.header && h('h2', c.title),
        props.kind && h('p', [h('strong', c.generation), ' · ' + c.model + ' · ' + (props.model || c.unknown),
          ' · ' + c.routing + ' · ' + (c[routing?.destination] || c.unknown) +
          (routing?.model && routing.model !== props.model ? ' · ' + routing.model : '')]),
        props.kind && h('p', c.warning + ' ' + c[props.kind]),
        props.kind && h('p', c.estimate + ' · ' + c.unknown + ' · ' + (data?.cap === null ? c.technical : c.maximum) + ' · ' + money(props.ceiling)),
        !operationId && h('div', { class: 'allowance-metrics' }, [
          h('strong', data?.cap === null ? c.uncapped : c.available + ' · ' + money(data?.available)),
          h('span', c.held + ' · ' + money(data ? BigInt(data.reserved) + BigInt(data.uncertain) : null)),
          props.kind && data?.cap !== null && h('span', projection(c, locale.value, data?.available, props.ceiling)),
        ]),
        h('div', { class: 'allowance-buttons' }, controls),
        h('div', { role: 'status', 'aria-atomic': 'true' }, status),
        open.value && focused && h(Breakdown, { snapshot: view, locale: locale.value }),
      ])
    }
  },
}
