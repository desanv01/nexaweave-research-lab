import { computed, defineAsyncComponent, h, inject, onBeforeUnmount, provide, ref, shallowRef, watch } from 'vue'
import { createRecentOperationsChannel } from '../../api/recentOperations.js'
import { displayUSD, projection, reviewState } from '../../api/allowance.js'
import { allowanceCopy } from '../../i18n/allowance.js'

const Breakdown = defineAsyncComponent(() => import('./AllowanceBreakdown.vue'))
const projectAllowance = Symbol('project allowance')
export const allowanceGate = Symbol('verified spending route')
const freshness = 60000

// Each request has its own channel. A targeted read can neither overwrite
// the project nor abort recovery, status polling or another operation read.
export function provideAllowance(locale, denied, fetchImpl) {
  const project = shallowRef(null), pending = ref(false), error = ref(''), stale = ref(false)
  const jobs = new Map(), focused = new Map()
  let session, expiry

  function clear() {
    session = null
    clearTimeout(expiry)
    window.removeEventListener('online', visibility)
    document.removeEventListener('visibilitychange', visibility)
    for (const job of jobs.values()) job.channel.clear()
    jobs.clear()
    for (const reset of focused.values()) reset()
    project.value = null
    pending.value = stale.value = false
    error.value = ''
  }
  function visibility() {
    if (document.hidden) {
      stale.value = true
      for (const reset of focused.values()) reset()
    } else refresh()
  }
  function fetchSnapshot(id, key, force = false) {
    if (!session) return Promise.resolve(null)
    const prior = jobs.get(key)
    if (prior && !force) return prior.promise
    prior?.channel.clear()
    const channel = createRecentOperationsChannel({ denied, fetchImpl })
    channel.bind(session.credentials, session.graph)
    const job = { channel }
    jobs.set(key, job)
    const current = () => jobs.get(key) === job
    job.promise = (async () => {
      try {
        let data
        try { data = await channel.allowance(id) }
        catch (e) {
          // Only this idempotent, authorized totals read can retry.
          if (id || e.code !== 'allowance_unavailable' || !current()) throw e
          await new Promise(resolve => setTimeout(resolve, 350))
          if (!current()) return null
          data = await channel.allowance()
        }
        if (!current()) return null
        if (data.schema_version === 2) {
          const binding = data.project_id + '/' + data.grant_revision
          if (session.binding && session.binding !== binding) {
            clear()
            denied('source_denied')
            return null
          }
          session.binding = binding
          if (data.project_revision < session.revision) return { error: 'stale' }
          if (data.project_revision > session.revision) {
            session.revision = data.project_revision
            if (project.value) stale.value = true
            for (const [owner, reset] of focused) if (owner !== key) reset()
          }
        }
        return { operationId: id, data, time: data.observed_at ? Date.parse(data.observed_at) : Date.now() }
      } catch (e) {
        return current() ? { error: id && e.code === 'not_found' ? 'missing' : 'error' } : null
      } finally {
        if (current()) jobs.delete(key)
        channel.clear()
      }
    })()
    return job.promise
  }
  async function check(force = false) {
    if (!session) return null
    const owner = session
    pending.value = true
    error.value = ''
    const result = await fetchSnapshot(null, project, force)
    if (!result || session !== owner || jobs.has(project)) return null
    pending.value = false
    stale.value = document.hidden
    project.value = result.error ? null : result
    error.value = result.error || ''
    clearTimeout(expiry)
    if (project.value) {
      const ttl = freshness - Math.max(0, Date.now() - result.time)
      if (ttl <= 0) stale.value = true
      else expiry = setTimeout(() => { stale.value = true }, ttl)
    }
    return project.value
  }
  function refresh() {
    for (const reset of focused.values()) reset()
    return check(true)
  }
  function gate(kind, model) {
    const ready = computed(() => !pending.value && !stale.value &&
      reviewState(project.value?.data, kind, model()) === 'verified')
    async function verify() {
      if (!ready.value || document.hidden) return false
      const prior = project.value.data
      const latest = await check(true)
      return !!latest && latest === project.value && ready.value && !document.hidden &&
        prior.project_revision === latest.data.project_revision &&
        (kind !== 'ingestion' || prior.ingestion_initial === latest.data.ingestion_initial) &&
        JSON.stringify(prior.capabilities[kind]) === JSON.stringify(latest.data.capabilities[kind])
    }
    return { ready, verify, refresh }
  }
  provide(allowanceGate, gate)
  provide(projectAllowance, { locale, project, pending, error, stale, check, fetchSnapshot, focused,
    cancel(key) { jobs.get(key)?.channel.clear(); jobs.delete(key) } })
  onBeforeUnmount(clear)
  const notice = computed(() => {
    const c = allowanceCopy(locale.value)
    if (pending.value) return c.waiting
    if (error.value) return c[error.value]
    const routes = Object.values(project.value?.data.capabilities || {})
    if (stale.value) return routes.length && routes.every(entry => entry.state === 'disabled') ? c.lastDisabled : c.stale
    if (!routes.length) return c.unverified
    if (routes.every(entry => entry.state === 'disabled')) return c.disabled
    return routes.some(entry => entry.state === 'verified') ? '' : c.unverified
  })
  return { clear, refresh, notice, bind(credentials, graph) {
    clear()
    session = { credentials: { ...credentials }, graph, revision: 0 }
    window.addEventListener('online', visibility)
    document.addEventListener('visibilitychange', visibility)
    void check()
  } }
}

export function useAllowanceGate(kind, model = () => null) {
  const gate = inject(allowanceGate, null)
  return gate ? gate(kind, model) : { ready: ref(false), verify: async () => false, refresh() {} }
}

function routeLabel(c, route) {
  return [c[route.role], route.provider === 'deepseek' ? 'DeepSeek' : c.local,
    c.model, route.model, c.routing, c[route.destination]].join(' · ')
}

export default {
  name: 'AllowanceReview',
  props: { header: Boolean, operationId: String, ceiling: [Number, String, BigInt], kind: String, model: String },
  setup(props) {
    const context = inject(projectAllowance, null)
    if (!context) return () => null
    const { project, locale } = context
    const owner = Symbol(), open = ref(false), operation = shallowRef(null), working = ref(false), problem = ref('')
    let generation = 0, expiry
    const reset = () => {
      generation++
      clearTimeout(expiry)
      context.cancel(owner)
      operation.value = null
      open.value = working.value = false
      problem.value = ''
    }
    async function inspect() {
      reset()
      const key = generation
      working.value = true
      const result = await context.fetchSnapshot(props.operationId, owner)
      if (key !== generation) return
      working.value = false
      if (!result || result.error) problem.value = result?.error || 'error'
      else {
        operation.value = result
        open.value = true
        expiry = setTimeout(() => { reset(); problem.value = 'stale' }, freshness)
      }
    }
    context.focused.set(owner, () => { if (props.operationId) reset() })
    watch(() => props.operationId, reset, { flush: 'sync' })
    watch(() => [props.kind, props.model, props.ceiling], () => {
      if (props.kind) void context.check()
    }, { immediate: true })
    onBeforeUnmount(() => { context.focused.delete(owner); reset() })
    return () => {
      const c = allowanceCopy(locale.value), focused = !!props.operationId
      const view = focused ? operation.value : project.value, data = view?.data
      const busy = focused ? working.value : context.pending.value
      const problemKey = focused ? problem.value : context.error.value
      const stale = !focused && context.stale.value
      const state = reviewState(data, props.kind, props.model)
      const money = value => displayUSD(value, locale.value) ?? c.unknown
      const controls = [
        h('button', { type: 'button', class: 'allowance-check', disabled: busy,
          onClick: () => focused ? inspect() : context.check(true) },
        focused ? c.inspect : data ? c.refresh : c.check),
      ]
      if (data && (props.header || focused)) {
        controls.push(h('button', { type: 'button', class: 'allowance-detail', 'aria-expanded': open.value,
          onClick: () => { open.value = !open.value } }, c.detail))
      }
      const status = busy ? c.waiting : problemKey ? c[problemKey] : stale ? c.stale :
        data ? c.checked + ' · ' + new Date(view.time).toLocaleString(locale.value) +
          (data.project_revision ? ' · ' + c.revision + ' ' + data.project_revision : '') : ''
      const available = data && !busy && !stale
      const live = Object.values(data?.capabilities || {})
      const current = live.find(v => v.routes[0]?.destination === 'hosted')?.routes[0] ||
        live.find(v => v.routes.length)?.routes[0]
      return h('div', { class: ['allowance', { 'allowance-header': props.header }] }, [
        props.header && h('h2', c.title),
        props.header && available && h('p', c.current + ' · ' + (current ? routeLabel(c, current) :
          live.length && live.every(v => v.state === 'disabled') ? c.disabled : c.unverified)),
        props.header && available && data.embedding && h('p', routeLabel(c, data.embedding)),
        props.kind && available && state === 'verified' && data.capabilities[props.kind].routes.map(route =>
          h('p', [h('strong', c.proposed + ' · ' + routeLabel(c, route)), h('br'),
            route.categories.map(name => c.categories[name]).join(', ')])),
        props.kind && !busy && !stale && state !== 'verified' && h('p', { role: 'status' }, c[state]),
        props.kind && h('p', c.estimate + ' · ' + c.unknown + ' · ' +
          (props.kind === 'ingestion' ? c.initial : data?.cap === null ? c.technical : c.maximum) + ' · ' + money(props.ceiling ?? (props.kind === 'ingestion' ? data?.ingestion_initial : null))),
        props.kind === 'ingestion' && data?.cap === null && h('p', c.growth),
        !focused && available && h('div', { class: 'allowance-metrics' }, [
          h('strong', data.cap === null ? c.uncapped : c.available + ' · ' + money(data.available)),
          h('span', c.held + ' · ' + money(BigInt(data.reserved) + BigInt(data.uncertain))),
          props.kind && data.cap !== null && h('span', projection(c, locale.value, data.available, props.ceiling)),
        ]),
        h('div', { class: 'allowance-buttons' }, controls),
        h('div', { role: 'status', 'aria-atomic': 'true' }, status),
        open.value && data && h(Breakdown, { snapshot: view, locale: locale.value, stale: stale || busy }),
      ])
    }
  },
}
