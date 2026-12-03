<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { checkpointVersion, completedCapture, nativeLaunchIdentity, nativeReadyPreparation, newNativeLaunchId, observableNativeLaunch, validateNativeForkPreviewResult, validateNativeLaunchResult } from '../../api/nativeLaunch.js'
import { nativeLaunchCopyFor, nativeLaunchError } from '../../i18n/nativeLaunch.js'
import { startNativeLaunchMonitor } from './nativeLaunchMonitor.js'
const props = defineProps({ methods: { type: Object, required: true }, ready: { type: Object, default: null }, displayGraphId: { type: String, default: '' }, connected: Boolean, busy: Boolean, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' } })
const emit = defineEmits(['inspect', 'report', 'cleared'])
const copy = computed(() => nativeLaunchCopyFor(props.locale))
const readyCheckpointVersion = computed(() => checkpointVersion(props.ready))
const plan = ref(null), binding = ref(null), history = ref([]), pending = ref(false), attempted = ref(false), error = ref(''), notice = ref(''), feedback = ref(null)
const panel = ref(null), unconfirmedCancels = ref(new Set())
const cancelDenials = new Set(['invalid_request', 'not_found', 'tombstoned', 'model_calls_disabled', 'budget_denied'])
const started = new Set()
const monitor = ref(null), monitorPending = ref(false)
let stopWatching = null, monitorRequest = null
let declaration = null, forkDeclaration = null
let lifetime = 0, reviewEpoch = 0
const locked = computed(() => !props.connected || props.busy || pending.value)
const canStart = computed(() => !locked.value && !attempted.value && plan.value?.state === 'planned' && plan.value.authorization.model_calls_enabled && !!plan.value.ceiling_microusd)
function canCancel(value) {
  return !locked.value && !value.receipt && !value.cancel_requested && !unconfirmedCancels.value.has(value.request.run_id)
}
const records = computed(() => [plan.value && { key: 'plan', value: plan.value, preparation: binding.value }, ...history.value.filter(record => record.value.request.run_id !== plan.value?.request.run_id)].filter(Boolean))
function retain(value, preparation) {
  const entry = { key: 'durable', value, preparation }, index = history.value.findIndex(record => record.value.request.run_id === value.request.run_id)
  if (index < 0) history.value.push(entry); else history.value[index] = entry
}
function clear() { stopMonitoring(); lifetime++; reviewEpoch++; declaration = null; forkDeclaration = null; started.clear(); unconfirmedCancels.value.clear(); plan.value = null; binding.value = null; history.value = []; attempted.value = false; pending.value = false; error.value = ''; notice.value = ''; props.methods.clear?.(); emit('cleared') }
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.connected, value => { if (!value) clear() }, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
watch(() => props.ready, () => { stopMonitoring(); reviewEpoch++; emit('cleared'); declaration = null; forkDeclaration = null; if (history.value.length) notice.value = 'changed'; plan.value = null; binding.value = null; attempted.value = false; error.value = '' }, { deep: true, flush: 'sync' })
onMounted(() => document.addEventListener('visibilitychange', exposureChanged))
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', exposureChanged)
  clear()
})
const activeStates = ['queued', 'starting', 'running']
const exposureErrors = ['invalid_reply', 'not_found', 'tombstoned', 'conflict', 'native_launch_unavailable']
function monitorKey(value) {
  const { schema_version, launch_id, launch_sha256 } = nativeLaunchIdentity(value)
  return schema_version + '/' + launch_id + '/' + launch_sha256
}
function canFollow(value) {
  return started.has(value.request.run_id) && activeStates.includes(value.state) && !value.receipt
}
function following(value) {
  return monitor.value?.phase === 'following' && monitor.value.key === monitorKey(value)
}
function stopMonitoring(phase) {
  stopWatching?.()
  stopWatching = null
  monitorRequest?.abort()
  if (phase && monitor.value) monitor.value.phase = phase
  else monitor.value = null
}
async function stopAfterProgress(phase, runId) {
  const focused = document.activeElement, life = lifetime
  stopMonitoring(phase)
  if (focused?.id !== 'native-follow-' + runId) return
  await nextTick()
  if (life !== lifetime || focused.isConnected || document.activeElement !== document.body) return
  panel.value?.querySelector('#native-refresh-' + runId)?.focus()
}
function exposureChanged() {
  if (document.hidden && stopWatching) stopMonitoring('manual')
}
function toggleMonitoring(value) {
  if (following(value)) { stopMonitoring('manual'); return }
  if (locked.value || monitorPending.value || !canFollow(value) || document.hidden || typeof props.methods.monitorStatus !== 'function') return
  stopMonitoring()
  const key = monitorKey(value), runId = value.request.run_id
  monitor.value = { key, phase: 'following' }
  stopWatching = startNativeLaunchMonitor(
    current => readProgress(current, key),
    phase => stopAfterProgress(phase, runId),
  )
}
async function readProgress(current, key) {
  const record = records.value.find(row => monitorKey(row.value) === key)
  if (!record || locked.value || monitorPending.value || document.hidden) return 'manual'
  if (!canFollow(record.value)) return 'finished'
  const life = lifetime, graph = props.displayGraphId, ticket = new AbortController()
  const owns = () => current() && monitorRequest === ticket && !ticket.signal.aborted
    && life === lifetime && graph === props.displayGraphId && !document.hidden
  const known = JSON.parse(JSON.stringify(record.value)), ready = JSON.parse(JSON.stringify(record.preparation))
  const payload = nativeLaunchIdentity(known)
  monitorRequest = ticket
  monitorPending.value = true
  try {
    const value = await props.methods.monitorStatus({ ...payload }, { signal: ticket.signal })
    if (!owns()) return 'manual'
    const admitted = await validateNativeLaunchResult(value, { graph, payload, preparation: ready, known })
    if (!owns()) return 'manual'
    if (admitted.state === 'planned' || activeStates.includes(admitted.state)
        && activeStates.indexOf(admitted.state) < activeStates.indexOf(known.state)) return 'manual'
    unconfirmedCancels.value.delete(payload.launch_id)
    applyLaunch(admitted, ready)
    if (admitted.state === 'uncertain') return 'manual'
    return canFollow(admitted) ? 'following' : 'finished'
  } catch (e) {
    if (!owns()) return 'manual'
    if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) {
      clear()
      error.value = e.code
      return 'manual'
    }
    if (exposureErrors.includes(e?.code)) return 'manual'
    throw e
  } finally {
    if (monitorRequest === ticket) {
      monitorRequest = null
      monitorPending.value = false
    }
  }
}
async function announce(runId) {
  const life = lifetime
  await nextTick()
  if (life !== lifetime) return
  const refresh = unconfirmedCancels.value.has(runId) ? panel.value?.querySelector('#native-refresh-' + runId) : null
  if (refresh && !refresh.disabled) refresh.focus()
  else feedback.value?.focus()
}
function canContinue(record) {
  return completedCapture(record.value, readyCheckpointVersion.value)
    && record.value.display_graph_id === props.displayGraphId
    && record.preparation.operation_id === props.ready.operation_id
    && record.preparation.plan_sha256 === props.ready.plan_sha256
    && record.preparation.project_revision === props.ready.project_revision
    && record.preparation.receipt.artifact_sha256 === props.ready.receipt?.artifact_sha256
}
function checkpointLabel(launch) {
  const mode = launch.checkpoint.mode
  if (launch.schema_version === 5) return mode === 'capture' ? copy.value.pairedCaptureMode : copy.value.pairedContinueMode
  if (launch.schema_version === 4) return mode === 'capture' ? copy.value.redditCaptureMode : copy.value.redditContinueMode
  return mode === 'capture' ? copy.value.captureMode : mode === 'fork' ? copy.value.forkMode : copy.value.continueMode
}
function captureReviewLabel(version) {
  if (version === 5) return copy.value.reviewPairedCapture
  return version === 4 ? copy.value.reviewRedditCapture : copy.value.reviewCapture
}
function continuationReviewLabel(version) {
  if (version === 5) return copy.value.reviewPairedContinuation
  return version === 4 ? copy.value.reviewRedditContinuation : copy.value.reviewContinuation
}
async function inspect(record, event = 'inspect') {
  if (locked.value || !observableNativeLaunch(record.value) || event === 'report' && record.value.schema_version !== 1) return
  stopMonitoring()
  const life = lifetime, epoch = reviewEpoch, known = JSON.parse(JSON.stringify(record.value)), preparation = JSON.parse(JSON.stringify(record.preparation))
  pending.value = true; error.value = ''
  try {
    const launch = await validateNativeLaunchResult(known, { graph: props.displayGraphId, payload: nativeLaunchIdentity(known), preparation, known })
    if (life !== lifetime || epoch !== reviewEpoch) return
    emit(event, { launch, preparation })
  } catch (e) { if (life === lifetime && epoch === reviewEpoch) error.value = e?.code || 'invalid_reply' }
  finally { if (life === lifetime) { pending.value = false; await announce() } }
}
async function review(captureMode = false, producer = null) {
  const version = readyCheckpointVersion.value
  if (locked.value || !props.ready || captureMode && !version || producer && !canContinue(producer) ||
      version === 4 && !captureMode && !producer) return
  if (history.value.length >= 100) { error.value = 'busy'; await announce(); return }
  const life = lifetime, epoch = ++reviewEpoch
  stopMonitoring()
  pending.value = true; error.value = ''; notice.value = ''
  if (version === 5) {
    // An uncertain review must leave no older Start selection. Attempted runs remain in history.
    plan.value = null; binding.value = null; attempted.value = false
  }
  try {
    const ready = await nativeReadyPreparation(props.ready, props.displayGraphId)
    if (life !== lifetime || epoch !== reviewEpoch) return
    let capture = null, checkpoint = captureMode ? { mode: 'capture' } : null
    if (producer) {
      const known = JSON.parse(JSON.stringify(producer.value))
      capture = await validateNativeLaunchResult(known, { graph: props.displayGraphId, payload: nativeLaunchIdentity(known), preparation: ready, known })
      if (life !== lifetime || epoch !== reviewEpoch) return
      if (!completedCapture(capture, version)) { error.value = 'conflict'; return }
      checkpoint = { mode: 'continue', source_run_id: capture.request.run_id, checkpoint_sha256: capture.receipt.evidence_sha256 }
    }
    if (!declaration || JSON.stringify(declaration.checkpoint ?? null) !== JSON.stringify(checkpoint)) {
      declaration = { schema_version: checkpoint ? version : 1, launch_id: newNativeLaunchId(), preparation: { operation_id: ready.operation_id, plan_sha256: ready.plan_sha256 } }
      if (checkpoint) declaration.checkpoint = checkpoint
    }
    const payload = JSON.parse(JSON.stringify(declaration))
    const value = await props.methods.plan(JSON.parse(JSON.stringify(payload)), JSON.parse(JSON.stringify(ready)))
    const admitted = await validateNativeLaunchResult(value, { graph: props.displayGraphId, payload, preparation: ready, capture, planning: true })
    if (life !== lifetime || epoch !== reviewEpoch) return
    if (capture && (admitted.request.runtime_sha256 !== capture.request.runtime_sha256 || admitted.request.principal !== capture.request.principal)) { error.value = 'conflict'; return }
    binding.value = ready; plan.value = admitted; declaration = null; attempted.value = started.has(admitted.request.run_id)
  } catch (e) { if (life === lifetime && epoch === reviewEpoch) { if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) clear(); error.value = e?.code || 'invalid_reply' } }
  finally { if (life === lifetime) { pending.value = false; await announce() } }
}
async function reviewFork(record) {
  if (locked.value || readyCheckpointVersion.value !== 2 || !canContinue(record) || typeof props.methods.forkPreview !== 'function') return
  stopMonitoring()
  if (history.value.length >= 100) { error.value = 'busy'; await announce(); return }
  const life = lifetime, epoch = ++reviewEpoch, known = JSON.parse(JSON.stringify(record.value))
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const ready = await nativeReadyPreparation(props.ready, props.displayGraphId)
    if (life !== lifetime || epoch !== reviewEpoch) return
    const capture = await validateNativeLaunchResult(known, {
      graph: props.displayGraphId, payload: nativeLaunchIdentity(known), preparation: ready, known,
    })
    if (life !== lifetime || epoch !== reviewEpoch) return
    const parent = nativeLaunchIdentity(capture)
    if (!forkDeclaration || forkDeclaration.launch_id !== parent.launch_id ||
        forkDeclaration.launch_sha256 !== parent.launch_sha256) {
      forkDeclaration = { ...parent, fork_launch_id: newNativeLaunchId() }
    }
    const selector = { ...forkDeclaration }
    const preview = await props.methods.forkPreview({ ...selector })
    if (life !== lifetime || epoch !== reviewEpoch) return
    const payload = validateNativeForkPreviewResult(preview, selector, capture)
    const value = await props.methods.plan(JSON.parse(JSON.stringify(payload)), JSON.parse(JSON.stringify(ready)))
    if (life !== lifetime || epoch !== reviewEpoch) return
    const admitted = await validateNativeLaunchResult(value, {
      graph: props.displayGraphId, payload, preparation: ready, capture, planning: true,
    })
    if (life !== lifetime || epoch !== reviewEpoch) return
    binding.value = ready; plan.value = admitted; declaration = null; forkDeclaration = null
    attempted.value = started.has(admitted.request.run_id)
  } catch (e) { if (life === lifetime && epoch === reviewEpoch) { if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) clear(); error.value = e?.code || 'invalid_reply' } }
  finally { if (life === lifetime) { pending.value = false; await announce() } }
}
function applyLaunch(admitted, ready) {
  if (plan.value?.request.run_id === admitted.request.run_id) {
    plan.value = admitted
    if (admitted.state !== 'planned') attempted.value = true
  }
  if (started.has(admitted.request.run_id) || admitted.state !== 'planned') {
    started.add(admitted.request.run_id)
    retain(admitted, ready)
  }
}
async function request(method, record) {
  const target = record?.value || plan.value, targetBinding = record?.preparation || binding.value
  if (locked.value || !target || method === 'start' && (!canStart.value || target.request.run_id !== plan.value?.request.run_id) || method === 'cancel' && !canCancel(target)) return
  stopMonitoring()
  const life = lifetime, known = JSON.parse(JSON.stringify(target)), ready = JSON.parse(JSON.stringify(targetBinding)), payload = nativeLaunchIdentity(known)
  if (method === 'start' || method === 'cancel') { if (plan.value?.request.run_id === known.request.run_id) attempted.value = true; started.add(known.request.run_id); retain(known, ready) }
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const value = await props.methods[method](JSON.parse(JSON.stringify(payload)))
    const admitted = await validateNativeLaunchResult(value, { graph: props.displayGraphId, payload, preparation: ready, known })
    if (life !== lifetime) return
    if (method === 'cancel' && !admitted.cancel_requested) {
      error.value = 'invalid_reply'
      unconfirmedCancels.value.add(payload.launch_id)
      return
    }
    // The validated status belongs to this exact run and launch digest.
    if (method === 'status') unconfirmedCancels.value.delete(payload.launch_id)
    applyLaunch(admitted, ready)
  } catch (e) {
    if (life === lifetime) {
      if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) { clear(); error.value = e.code }
      else {
        error.value = e?.code || 'transport_failure'
        if (method === 'cancel' && !cancelDenials.has(error.value)) unconfirmedCancels.value.add(payload.launch_id)
        if (method === 'start' && ['deadline', 'timeout', 'cancelled', 'transport_failure', 'invalid_reply', 'native_launch_uncertain'].includes(error.value)) notice.value = 'lost'
      }
    }
  } finally { if (life === lifetime) { pending.value = false; await announce(payload.launch_id) } }
}
</script>
<template>
  <section ref="panel" class="native-launch" :lang="locale" aria-labelledby="native-launch-title">
    <h2 id="native-launch-title">{{ copy.title }}</h2><p>{{ copy.intro }}</p>
    <p v-if="!ready && !plan && !history.length">{{ copy.missing }}</p>
    <div class="actions">
      <button v-if="readyCheckpointVersion !== 4" class="review" type="button" :disabled="locked || !ready" @click="review()">{{ copy.review }}</button>
      <button v-if="readyCheckpointVersion" class="review-capture" type="button" :disabled="locked" @click="review(true)">{{ captureReviewLabel(readyCheckpointVersion) }}</button>
    </div>
    <p class="limitations">{{ copy.distinction }}</p><p class="limitations">{{ copy.reservation }}</p><p class="limitations">{{ copy.reviewPolicy }}</p><p class="limitations">{{ copy.closing }}</p>
    <p ref="feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1"><span v-if="pending">{{ copy.pending }}</span><span v-else-if="error">{{ nativeLaunchError(copy, error) }}</span><span v-if="notice"> {{ copy[notice] }}</span><span v-if="!pending && !error && plan"> {{ copy.states[plan.state] }}</span></p>
    <article v-for="record in records" :key="record.value.request.run_id" class="plan" :data-record="record.key">
      <h3>{{ copy.states[record.value.state] }}</h3>
      <p v-if="record.value.checkpoint">{{ checkpointLabel(record.value) }}</p>
      <dl v-if="['continue', 'fork'].includes(record.value.checkpoint?.mode)"><dt>{{ copy.captureRun }}</dt><dd class="mono">{{ record.value.checkpoint.source_run_id }}</dd><dt>{{ copy.lineage }}</dt><dd class="mono">{{ record.value.checkpoint.checkpoint_sha256 }}</dd></dl>
      <dl v-if="record.value.checkpoint?.mode === 'fork'"><dt>{{ copy.intervention }}</dt><dd>{{ copy.swapActiveActor }}</dd><dt>{{ copy.forkManifest }}</dt><dd class="mono">{{ record.value.checkpoint.intervention.manifest_sha256 }}</dd><dt>{{ copy.forkRunner }}</dt><dd class="mono">{{ record.value.checkpoint.intervention.runner_state_sha256 }}</dd></dl>
      <dl><dt>{{ copy.source }}</dt><dd>{{ record.preparation.source.source_name }}<br><span class="mono">{{ record.preparation.source.source_revision }}<br>{{ record.preparation.source.source_sha256 }}</span></dd><dt>{{ copy.project }}</dt><dd class="mono">{{ record.value.request.project_id }}</dd><dt>{{ copy.revision }}</dt><dd>{{ record.value.request.project_revision }}</dd><dt>{{ copy.operation }}</dt><dd class="mono">{{ record.value.preparation.operation_id }}</dd><dt>{{ copy.simulation }}</dt><dd class="mono">{{ record.value.request.simulation_id }}</dd><dt>{{ copy.artifact }}</dt><dd class="mono">{{ record.value.request.artifact_sha256 }}</dd><dt>{{ copy.run }}</dt><dd class="mono">{{ record.value.request.run_id }}</dd><dt>{{ copy.digest }}</dt><dd class="mono">{{ record.value.launch_sha256 }}</dd><dt>{{ copy.runtime }}</dt><dd class="mono">{{ record.value.request.runtime_sha256 }}</dd><dt>{{ copy.model }}</dt><dd>{{ record.value.model_label }}</dd><dt>{{ copy.ceiling }}</dt><dd>{{ record.value.ceiling_microusd || '—' }}</dd><dt>{{ copy.platforms }}</dt><dd>{{ record.value.request.platforms.join(', ') }}</dd><dt>{{ copy.seed }}</dt><dd>{{ record.value.request.seed }}</dd><dt>{{ copy.rounds }}</dt><dd>{{ record.value.request.max_rounds }}</dd><dt>{{ copy.calls }}</dt><dd>{{ record.value.limits.max_calls }}</dd><dt>{{ copy.input }}</dt><dd>{{ record.value.limits.max_input_bytes }}</dd><dt>{{ copy.output }}</dt><dd>{{ record.value.limits.max_output_tokens }}</dd><dt>{{ copy.seconds }}</dt><dd>{{ record.value.limits.max_run_seconds }}</dd></dl>
      <p v-if="record.value.error_code">{{ nativeLaunchError(copy, record.value.error_code) }}</p>
      <p v-if="unconfirmedCancels.has(record.value.request.run_id)" :id="'native-cancel-unconfirmed-' + record.value.request.run_id" class="cancellation-unconfirmed">{{ copy.cancelUnconfirmed }}</p>
      <p v-if="record.value.cancel_requested" class="cancellation">{{ copy.cancellation }}</p>
      <h4>{{ copy.cleanup }}</h4><p class="cleanup">{{ !record.value.cleanup.known ? copy.unknown : record.value.cleanup.pending ? copy.pendingCleanup : copy.observedCleanup }}<span v-if="record.value.cleanup.known"> · {{ record.value.cleanup.owner_thread_alive ? copy.alive : copy.stopped }}</span></p>
      <template v-if="record.value.workflow"><dl><dt>{{ copy.workflow }}</dt><dd class="mono">{{ record.value.workflow.workflow_id }}</dd><dt>{{ copy.temporal }}</dt><dd class="mono">{{ record.value.workflow.temporal_run_id }}</dd></dl></template>
      <template v-if="record.value.receipt"><h4>{{ copy.receipt }}</h4><dl class="receipt"><dt>{{ copy.attempt }}</dt><dd class="mono">{{ record.value.receipt.attempt_id }}</dd><dt>{{ copy.instance }}</dt><dd class="mono">{{ record.value.receipt.instance_id }}</dd><dt>{{ copy.requestDigest }}</dt><dd class="mono">{{ record.value.receipt.request_fingerprint }}</dd><dt>{{ completedCapture(record.value, record.value.schema_version) ? copy.lineage : ['continue', 'fork'].includes(record.value.checkpoint?.mode) ? copy.restoredEvidence : copy.evidence }}</dt><dd class="mono">{{ record.value.receipt.evidence_sha256 }}</dd></dl></template><p v-else class="no-receipt">{{ copy.noReceipt }}</p>
      <p v-if="!record.value.authorization.model_calls_enabled || !record.value.ceiling_microusd" class="limitations">{{ copy.disabled }}</p>
      <p v-if="monitor?.key === monitorKey(record.value)" class="native-monitor-status" role="status" aria-live="polite" aria-atomic="true">
        {{ copy.states[record.value.state] }} · {{ copy.monitor[monitor.phase] }}
      </p>
      <p v-else-if="canFollow(record.value) && typeof methods.monitorStatus !== 'function'" class="native-run-progress">
        {{ copy.monitor.manualOnly }}
      </p>
      <div class="actions">
        <button v-if="record.key === 'plan'" class="start primary" type="button" :disabled="!canStart" @click="request('start', record)">{{ copy.start }}</button>
        <button :id="'native-refresh-' + record.value.request.run_id" class="refresh" type="button" :disabled="locked" :aria-describedby="unconfirmedCancels.has(record.value.request.run_id) ? 'native-cancel-unconfirmed-' + record.value.request.run_id : undefined" @click="request('status', record)">{{ copy.refresh }}</button>
        <button v-if="typeof methods.monitorStatus === 'function' && (canFollow(record.value) || following(record.value))" :id="'native-follow-' + record.value.request.run_id" class="native-monitor-toggle" type="button" :disabled="(locked || monitorPending) && !following(record.value)" @click="toggleMonitoring(record.value)">{{ following(record.value) ? copy.monitor.stop : copy.monitor.start }}</button>
        <button class="cancel" type="button" :disabled="!canCancel(record.value)" @click="request('cancel', record)">{{ copy.cancel }}</button>
        <button v-if="canContinue(record)" class="review-continuation" type="button" :disabled="locked" @click="review(false, record)">{{ continuationReviewLabel(record.value.schema_version) }}</button>
        <button v-if="readyCheckpointVersion === 2 && canContinue(record) && typeof methods.forkPreview === 'function'" class="review-fork" type="button" :disabled="locked" @click="reviewFork(record)">{{ copy.reviewFork }}</button>
        <button v-if="observableNativeLaunch(record.value)" class="inspect" type="button" :disabled="locked" @click="inspect(record)">{{ copy.inspect }}</button>
        <button v-if="record.value.schema_version === 1 && observableNativeLaunch(record.value)" class="use-report" type="button" :disabled="locked" @click="inspect(record, 'report')">{{ copy.useReport }}</button>
      </div>
    </article>
    <div class="actions"><button class="clear" type="button" @click="clear">{{ copy.clear }}</button></div>
  </section>
</template>
<style scoped>
.native-launch{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere;font:16px/1.5 system-ui,sans-serif}.native-launch *{box-sizing:border-box}h2{font-size:1.25rem;margin:0 0 16px}h3{font-size:1.1rem}p{margin:8px 0}.limitations{color:var(--muted,#526174);font-size:.875rem}.actions{display:flex;flex-wrap:wrap;gap:12px;margin-top:16px}button{min-height:44px;max-width:100%;padding:10px 16px;border:1px solid var(--border,#b9c4d2);border-radius:5px;font:inherit;color:var(--primary,#174d96);background:var(--surface,#fff);cursor:pointer;overflow-wrap:anywhere;touch-action:manipulation}.primary{color:white;background:var(--primary,#174d96);border-color:var(--primary,#174d96)}button:disabled{opacity:.65;cursor:default}button:hover:not(:disabled){filter:brightness(.92)}button:active:not(:disabled){filter:brightness(.85)}:is(button,.feedback):focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}.feedback{border-left:3px solid var(--primary,#174d96);padding:8px 12px}.feedback:empty{display:none}.plan{border-top:1px solid var(--border,#b9c4d2);padding-top:16px;margin-top:16px}dl{display:grid;gap:4px 16px}dt{font-weight:550}dd{margin:0 0 8px;min-width:0}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}@media(min-width:768px){dl{grid-template-columns:minmax(140px,1fr) minmax(0,3fr)}}@media(max-width:480px){.native-launch{padding:16px}}
</style>
