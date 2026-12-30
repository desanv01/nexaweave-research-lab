<script setup>
import { readerCopy } from '../../i18n/evidenceReader.js'
import { FileReceipt, useDelivery, accessDenied } from './fileDelivery.js'
import { CitationReader } from './citationReader.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver, saveBytes } from '../../api/access14.js'
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { reportSelection } from '../../api/connectedReports.js'
import { connectedReportPayload, newReportId, reportIdentity, reportSnapshot, validateConnectedReportResult, validateConnectedReportRead, validateConnectedReportDownload } from '../../api/connectedReports.js'
import { connectedReportsCopyFor, connectedReportsError } from '../../i18n/connectedReports.js'
import { nativeOriginCopy } from '../../i18n/nativeOrigin.js'
import { connectedFollowupsCopyFor } from '../../i18n/connectedFollowups.js'
import { MAX_MARKDOWN_CHARS, renderSafeMarkdown } from '../../utils/safeMarkdown.js'
const props = defineProps({ reviewLabel: String, methods: { type: Object, required: true }, selection: { type: Object, default: null }, sourceCatalog: { type: Array, default: null }, connected: Boolean, busy: Boolean, displayGraphId: { type: String, default: '' }, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' } })
const emit = defineEmits(['followup', 'review'])
const copy = computed(() => connectedReportsCopyFor(props.locale))
const followupCopy = computed(() => connectedFollowupsCopyFor(props.locale))
const selected = ref(null), requirement = ref(''), outputLanguage = ref(draftLanguage(props.locale)), coverageMode = ref('complete'), declared = ref([])
const plan = ref(null), history = ref([]), pending = ref(false), error = ref(''), notice = ref(''), feedback = ref(null)
const recoveryId = ref(''), recoveryHash = ref(''), content = ref(null), artifact = ref('report'), sectionIndex = ref('1'), download = ref(null)
const attempted = new Set()
const selectedExtras = ref([])
let epoch = 0, selectionEpoch = 0, declaration = null
const output = computed(() => outputCopy(props.locale))
const clone = reportSnapshot
const locked = computed(() => !props.connected || props.busy || pending.value)
const anchor = computed(() => selected.value?.preparation.source || null)
const preparedSources = computed(() => selected.value?.preparation.schema_version === 2 ? selected.value.preparation.sources : null)
const additionalSources = computed(() => {
  if (preparedSources.value) return []
  const project = selected.value?.preparation.scope.project_id
  const seen = new Set(anchor.value ? [anchor.value.source_revision] : [])
  return (props.sourceCatalog || []).filter(source => {
    if (!project || source.project_id !== project || seen.has(source.source_revision)) return false
    seen.add(source.source_revision); return true
  })
})
const records = computed(() => [plan.value && { value: plan.value, reviewed: true }, ...history.value.filter(v => v.report_id !== plan.value?.report_id).map(value => ({ value, reviewed: false }))].filter(Boolean))
const gate = useAllowanceGate('report', () => plan.value?.model_label)
const canStart = v => gate.ready.value && !locked.value && v === plan.value && v.state === 'planned' && !attempted.has(v.report_id) && v.authorization.model_calls_enabled && v.authorization.budget_configured && !!v.ceiling_microusd
const reader = computed(() => readerCopy(props.locale))
const { begin, receipt: transfer, reset: resetTransfer } = useDelivery()
const transferOwner = ref('')
const reading = ref(null)
function inspectCitation(readerHint) {
  if (locked.value || !content.value) return
  const parent = content.value.report
  emit('review', { kind: 'report', report_id: parent.report_id, plan_sha256: parent.plan_sha256, ...(readerHint ? { readerHint } : {}) })
}
function cancelTransfer() {
  if (!transfer.value?.running) return
  epoch++
  props.methods.clear?.()
  pending.value = false
  download.value = null
  notice.value = ''
  begin('fetching').finish('interrupted')
}
function transferError(e, life) {
  if (life !== epoch) return
  discardArtifacts()
  handleError(e, life)
  if (accessDenied(e)) begin('authorizing').finish('denied')
  else begin('checking').finish('interrupted')
}
const rendered = computed(() => content.value && content.value.content.length <= MAX_MARKDOWN_CHARS ? renderSafeMarkdown(content.value.content) : '')
function discardArtifacts(keepContent = false) { resetTransfer(); if (!keepContent) content.value = null; download.value = null }
function invalidate(keepContent = false) { epoch++; props.methods.clear?.(); pending.value = false; declaration = null; discardArtifacts(keepContent) }
function clear() { outputLanguage.value = draftLanguage(props.locale); selectionEpoch++; invalidate(); selectedExtras.value = []; selected.value = null; plan.value = null; history.value = []; requirement.value = ''; recoveryId.value = ''; recoveryHash.value = ''; error.value = ''; notice.value = '' }
function retain(value) { const index = history.value.findIndex(v => v.report_id === value.report_id); if (index < 0) history.value.push(value); else history.value[index] = value }
async function announce() { await nextTick(); feedback.value?.focus() }
function changeOptions(keepContent = false) {
  invalidate(keepContent)
  if (plan.value && attempted.has(plan.value.report_id)) retain(clone(plan.value))
  if (plan.value || history.value.length) notice.value = 'changed'
  plan.value = null; error.value = ''
}
async function select(value) {
  const life = ++selectionEpoch
  changeOptions(); selectedExtras.value = []; selected.value = null; declared.value = []
  if (!value || !props.connected) return
  try {
    const admitted = await reportSelection(value, props.displayGraphId)
    if (life !== selectionEpoch || !props.connected) return
    selected.value = admitted; declared.value = admitted.launch.request.platforms.map(platform => ({ platform, enabled: true, offset: '0', count: '1' }))
  } catch (e) { if (life === selectionEpoch) { error.value = e?.code || 'invalid_reply'; await announce() } }
}
watch(() => props.selection, select, { deep: true, immediate: true, flush: 'sync' })
watch([requirement, coverageMode, declared, selectedExtras], () => changeOptions(), { deep: true, flush: 'sync' })
watch(outputLanguage, () => changeOptions(true), { flush: 'sync' })
watch(() => props.sourceCatalog, () => { if (!preparedSources.value) { selectedExtras.value = []; changeOptions() } }, { deep: true, flush: 'sync' })
watch(() => props.connected, value => { if (!value) clear() }, { flush: 'sync' })
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
watch([artifact, sectionIndex], () => {
  download.value = null
  resetTransfer()
  if (notice.value === 'downloadReady') notice.value = ''
}, { flush: 'sync' })
onBeforeUnmount(clear)
function windowNumber(v) { if (typeof v !== 'string' || !/^(0|[1-9][0-9]*)$/.test(v)) throw { code: 'invalid_request' }; return Number(v) }
async function review() {
  if (locked.value || !selected.value) return
  if (history.value.length >= 100) { error.value = 'busy'; await announce(); return }
  let payload
  try {
    declaration ||= newReportId()
    payload = { schema_version: 1, report_id: declaration, launch_id: selected.value.launch.request.run_id, launch_sha256: selected.value.launch.launch_sha256, requirement: requirement.value, output_language: outputLanguage.value, native_windows: coverageMode.value === 'complete' ? null : declared.value.filter(w => w.enabled).map(w => ({ platform: w.platform, offset: windowNumber(w.offset), count: windowNumber(w.count) })) }
    if (selected.value.activity) {
      const a = selected.value.activity
      payload.activity = { ...a }
      payload.native_windows = [{ platform: a.platform, offset: a.platform_index, count: 1 }]
    }
    if (preparedSources.value) {
      payload.schema_version = 2; payload.source_revisions = preparedSources.value.map(source => source.source_revision)
    } else if (selectedExtras.value.length) {
      const revisions = additionalSources.value.filter(source => selectedExtras.value.includes(source.source_revision)).map(source => source.source_revision)
      if (revisions.length !== selectedExtras.value.length || revisions.length > 99) throw { code: 'invalid_request' }
      payload.schema_version = 2; payload.source_revisions = [anchor.value.source_revision, ...revisions]
    }
    connectedReportPayload(payload, 'plan')
  } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  const life = epoch, selection = clone(selected.value)
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts()
  try {
    const reply = await props.methods.plan(clone(payload), clone(selection))
    const value = await validateConnectedReportResult(reply, { graph: props.displayGraphId, payload, selection, planning: true })
    if (life !== epoch) return
    plan.value = value; declaration = null; recoveryId.value = value.report_id; recoveryHash.value = value.plan_sha256; notice.value = 'reviewed'
  } catch (e) { handleError(e, life) }
  finally { if (life === epoch) { pending.value = false; await announce() } }
}
function handleError(e, life, method = '') {
  if (life !== epoch) return
  const code = e?.code || 'invalid_reply'
  if (['unauthorized', 'origin_denied', 'disconnected', 'tombstoned', 'source_denied'].includes(code)) {
    clear(); error.value = code === 'source_denied' ? 'unauthorized' : code
    void announce()
    return
  }
  error.value = code
  if (['start', 'cancel'].includes(method) && e?.replyConfirmed !== true && e?.requestSent !== false) notice.value = 'lost'
}
async function request(method, target) {
  if (locked.value || !target || method === 'start' && !canStart(target) || method === 'cancel' && (target.receipt || target.cancel_requested)) return
  if (method === 'start' && (!await gate.verify() || !canStart(target))) return
  const known = clone(target), payload = reportIdentity(known), life = epoch
  if (method === 'start' || method === 'cancel') { attempted.add(known.report_id); retain(known) }
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts()
  recoveryId.value = known.report_id; recoveryHash.value = known.plan_sha256
  try {
    const reply = await props.methods[method](clone(payload), clone(known))
    const context = { graph: props.displayGraphId, payload, known }
    const value = method === 'read' ? await validateConnectedReportRead(reply, context) : await validateConnectedReportResult(reply, context)
    if (life !== epoch) return
    const report = method === 'read' ? value.report : value
    if (plan.value?.report_id === report.report_id) plan.value = report
    if (attempted.has(report.report_id) || report.state !== 'planned' || method === 'cancel') { attempted.add(report.report_id); retain(report) }
    if (method === 'read') { content.value = value; notice.value = 'readReady' }
  } catch (e) { handleError(e, life, method) }
  finally { if (life === epoch) { pending.value = false; if (method !== 'read') gate.refresh(); if (method === 'read' && content.value) { await nextTick(); reading.value?.focus() } else await announce() } }
}
// A history handoff can inspect an existing operation, never review or start it.
async function visitRecent(row, action, current) {
  if (locked.value || !current() || row.kind !== 'report' || row.schema_version !== 1 ||
      !row.fingerprint || !row.actions.includes(action) || !['open', 'reconcile', 'cancel'].includes(action)) return false
  const payload = { schema_version: 1, report_id: row.operation_id, plan_sha256: row.fingerprint }
  const known = records.value.find(r => r.value.report_id === row.operation_id)?.value
  if (known && known.plan_sha256 !== row.fingerprint) return false
  const life = epoch, valid = () => life === epoch && props.connected && current()
  const context = { graph: props.displayGraphId, payload, known: known ? clone(known) : null }
  pending.value = true
  try {
    const reply = await props.methods.status(clone(payload), context.known)
    const record = await validateConnectedReportResult(reply, context)
    if (!valid()) return false
    let result = null
    if (action === 'open') {
      if (record.state !== 'completed') return false
      const read = await props.methods.read(clone(payload), clone(record))
      result = await validateConnectedReportRead(read, { ...context, known: record })
      if (!valid()) return false
    }
    if (action === 'cancel' && (record.receipt || record.cancel_requested || !['queued', 'generating'].includes(record.state))) return false
    discardArtifacts()
    attempted.add(row.operation_id)
    if (plan.value?.report_id === row.operation_id) plan.value = null
    retain(record)
    content.value = result
    error.value = ''
    notice.value = result ? 'readReady' : 'recovered'
    pending.value = false
    await nextTick()
    if (!valid()) return false
    const root = feedback.value?.closest('.connected-reports')
    const target = root?.querySelector(result ? '.narrative' : '[data-report-id="' + row.operation_id + '"]' +
      (action === 'cancel' ? ' .report-cancel' : ''))
    if (!target || target.matches(':disabled')) return false
    if (action !== 'cancel') target.tabIndex = -1
    target.focus()
    return true
  } catch (e) {
    if (valid()) handleError(e, life)
    throw e
  } finally { if (life === epoch) pending.value = false }
}
defineExpose({ visitRecent })
async function recover() {
  if (locked.value) return
  const payload = { schema_version: 1, report_id: recoveryId.value, plan_sha256: recoveryHash.value }
  try { connectedReportPayload(payload) } catch (e) { error.value = e.code; await announce(); return }
  const life = epoch, known = records.value.find(r => r.value.report_id === payload.report_id)?.value
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts()
  try {
    const reply = await props.methods.status(clone(payload), known ? clone(known) : null)
    const value = await validateConnectedReportResult(reply, { graph: props.displayGraphId, payload, known: known ? clone(known) : null })
    if (life !== epoch) return
    attempted.add(value.report_id); retain(value); if (plan.value?.report_id === value.report_id) plan.value = null
    notice.value = 'recovered'
  } catch (e) { handleError(e, life) }
  finally { if (life === epoch) { pending.value = false; await announce() } }
}
async function readArtifact({ payload, known, graph }, job) {
  const reply = await props.methods.download(clone(payload), clone(known))
  job.step('checking')
  const value = await validateConnectedReportDownload(reply, { graph, payload, known })
  return value.artifact
}
async function prepareDownload(target, saveNow = false) {
  if (locked.value || target.state !== 'completed') return
  let payload
  try { payload = { ...reportIdentity(target), kind: artifact.value, section_index: artifact.value === 'section' ? windowNumber(sectionIndex.value) : null }; connectedReportPayload(payload, 'download') } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  const life = epoch, known = clone(target)
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts(content.value?.report.report_id === target.report_id)
  transferOwner.value = known.report_id
  const job = begin('fetching', copy.value.artifacts[payload.kind])
  try {
    const request = { payload, known, graph: props.displayGraphId }
    const file = await readArtifact(request, job)
    if (life !== epoch || payload.kind !== artifact.value || (payload.kind === 'section' && String(payload.section_index) !== sectionIndex.value)) return
    const literal = file.mime === 'application/json'
      ? new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(atob(file.content_base64), c => c.charCodeAt(0)))
      : null
    download.value = { request, name: file.name, mime: file.mime, sha256: file.sha256, size: file.size, literal, report_id: known.report_id }
    if (saveNow) {
      // This click asks for delivery now, so the just-authorized file is
      // current. A later click on Save still repeats the protected read.
      const selected = download.value
      const bytes = Uint8Array.from(atob(file.content_base64), c => c.charCodeAt(0))
      job.step('authorizing')
      const allowed = await mayDeliver()
      if (life !== epoch || selected !== download.value || !props.connected || props.busy) {
        if (job.current()) job.finish('interrupted')
        return
      }
      if (!allowed) throw { code: 'unauthorized' }
      saveBytes(bytes, file.mime, file.name)
      job.finish('requested', file)
    } else {
      job.finish('ready', file)
      notice.value = 'downloadReady'
    }
  } catch (e) { transferError(e, life) }
  finally { if (life === epoch) { pending.value = false
    await nextTick()
    if (download.value) feedback.value?.closest('section')?.querySelector('.report-save')?.focus()
    else await announce()
  } }
}
async function selectFollowup(target) {
  if (locked.value || target?.state !== 'completed') return
  const life = epoch
  try {
    const admitted = await validateConnectedReportResult(clone(target), { graph: props.displayGraphId, payload: reportIdentity(target), known: clone(target) })
    if (life === epoch && admitted.state === 'completed') emit('followup', clone(admitted))
  } catch (e) { handleError(e, life) }
}
async function savePrepared() {
  const item = download.value, life = epoch
  if (!item || locked.value) return
  pending.value = true; error.value = ''; notice.value = ''
  const job = begin('fetching', item.name)
  try {
    // The project grant can still be valid after a child artifact is withdrawn.
    const file = await readArtifact(item.request, job)
    if (life !== epoch || item !== download.value || !props.connected || props.busy) return
    if (file.sha256 !== item.sha256 || file.name !== item.name || file.mime !== item.mime) throw { code: 'invalid_reply' }
    const bytes = Uint8Array.from(atob(file.content_base64), c => c.charCodeAt(0))
    job.step('authorizing')
    const allowed = await mayDeliver()
    if (life !== epoch || item !== download.value || !props.connected || props.busy) return
    if (!allowed) throw { code: 'unauthorized' }
    saveBytes(bytes, file.mime, file.name)
    job.finish('requested', file)
  } catch (e) {
    if (life !== epoch || item !== download.value) return
    transferError(e, life)
    if (life === epoch) void announce()
  } finally {
    if (life === epoch) {
      pending.value = false
      if (job.current()) job.finish('interrupted')
    }
  }
}
</script>
<template>
  <section class="connected-reports" :lang="locale" aria-labelledby="connected-reports-title" :aria-busy="pending">
    <h2 id="connected-reports-title">{{ copy.title }}</h2><p>{{ copy.intro }}</p><p v-if="!selected">{{ copy.missing }}</p>
    <form @submit.prevent="review"><fieldset :disabled="locked || !selected">
      <div v-if="anchor" class="report-anchor"><strong>{{ copy.anchor }}</strong><p>{{ anchor.source_name }}<br><span class="mono">{{ anchor.source_revision }}</span></p></div>
      <div v-if="preparedSources" class="report-prepared-sources"><strong>{{ copy.preparedSources }}</strong><p class="limitations">{{ copy.preparedSourcesHint }}</p><ol><li v-for="source in preparedSources" :key="source.source_revision">{{ source.source_name }}<br><span class="mono">{{ source.source_revision }}</span></li></ol></div>
      <fieldset v-else class="report-sources" aria-describedby="report-sources-help"><legend>{{ copy.additionalSources }}</legend><p id="report-sources-help" class="limitations">{{ copy.sourcesHint }}</p><p v-if="!additionalSources.length" class="limitations">{{ copy.noAdditionalSources }}</p><label v-for="source in additionalSources" :key="source.source_revision" class="check"><input v-model="selectedExtras" class="report-source-checkbox" type="checkbox" :value="source.source_revision" :disabled="selectedExtras.length >= 99 && !selectedExtras.includes(source.source_revision)"><span>{{ source.source_name }}<br><span class="mono">{{ source.source_revision }}</span></span></label></fieldset>
      <label for="report-requirement">{{ copy.requirement }}<textarea id="report-requirement" v-model="requirement" rows="3" required aria-describedby="report-context-help report-feedback"></textarea></label>
      <p v-if="selected?.activity" class="limitations" role="status">{{ copy.partialCoverage }} · {{ selected.activity.platform }} · #{{ selected.activity.seq }} · {{ selected.activity.event_id }}</p>
      <div class="options"><label for="report-output-language">{{ copy.outputLanguage }}<select id="report-output-language" v-model="outputLanguage" aria-describedby="report-feedback"><option v-for="(name, key) in outputLanguages" :key="key" :lang="key" :value="key">{{ name }}</option></select></label><label v-if="!selected?.activity" for="report-coverage">{{ copy.coverageMode }}<select id="report-coverage" v-model="coverageMode"><option value="complete">{{ copy.complete }}</option><option value="selected">{{ copy.selected }}</option></select></label></div>
      <div v-if="!selected?.activity && coverageMode === 'selected'" class="windows"><div v-for="w in declared" :key="w.platform" class="window"><label class="check"><input v-model="w.enabled" type="checkbox">{{ w.platform }}</label><label :for="`report-offset-${w.platform}`">{{ copy.offset }}<input :id="`report-offset-${w.platform}`" v-model="w.offset" :disabled="!w.enabled" inputmode="numeric" autocomplete="off" spellcheck="false"></label><label :for="`report-count-${w.platform}`">{{ copy.count }}<input :id="`report-count-${w.platform}`" v-model="w.count" :disabled="!w.enabled" inputmode="numeric" autocomplete="off" spellcheck="false"></label></div><p>{{ copy.windowHint }}</p></div>
      <div class="actions"><button class="report-review primary" type="submit">{{ copy.review }}</button></div>
    </fieldset></form>
    <p id="report-context-help" class="limitations">{{ copy.snapshot }}</p><p class="limitations">{{ copy.reservation }}</p><p class="limitations">{{ copy.closing }}</p>
    <FileReceipt v-if="transfer?.phase === 'denied'" :row="transfer" :locale="locale" />
    <p id="report-feedback" ref="feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1"><span v-if="pending">{{ copy.pending }}</span><span v-else-if="error">{{ connectedReportsError(copy, error) }}</span><span v-if="notice"> {{ copy[notice] }}</span></p>
    <form class="recovery" @submit.prevent="recover"><h3>{{ copy.recovery }}</h3><p id="report-recovery-help">{{ copy.recoveryHint }}</p><fieldset :disabled="locked"><label for="report-recovery-id">{{ copy.reportId }}<input id="report-recovery-id" v-model="recoveryId" required maxlength="36" autocomplete="off" spellcheck="false" aria-describedby="report-recovery-help report-feedback"></label><label for="report-recovery-hash">{{ copy.planHash }}<input id="report-recovery-hash" v-model="recoveryHash" required maxlength="64" autocomplete="off" spellcheck="false" aria-describedby="report-recovery-help report-feedback"></label><button class="report-recover" type="submit">{{ copy.recover }}</button></fieldset></form>
    <article v-for="record in records" :key="record.value.report_id" class="report-record" :data-report-id="record.value.report_id">
      <h3>{{ copy.states[record.value.state] }}</h3>
      <details class="record-inspector" :open="record.value.state !== 'completed'">
        <summary>{{ reader.identity }} · {{ record.value.report_id.slice(0, 8) }} · {{ output[record.value.options.output_language] }} · {{ record.value.model_label }}</summary>
      <template v-if="record.value.binding.source_set"><h4>{{ copy.sourceSet }}</h4><ol class="report-source-set"><li v-for="revision in record.value.binding.source_set.source_revisions" :key="revision" class="mono">{{ revision }}</li></ol></template>
      <dl><dt>{{ copy.reportId }}</dt><dd class="mono">{{ record.value.report_id }}</dd><dt>{{ copy.planHash }}</dt><dd class="mono">{{ record.value.plan_sha256 }}</dd><dt>{{ copy.requirement }}</dt><dd>{{ record.value.options.requirement }}</dd><dt>{{ copy.outputLanguage }}</dt><dd>{{ output[record.value.options.output_language] }}</dd><dt>{{ copy.source }}</dt><dd>{{ record.value.binding.source.source_name }}<br><span class="mono">{{ record.value.binding.source.source_revision }}<br>{{ record.value.binding.source.source_sha256 }}</span></dd><dt>{{ copy.native }}</dt><dd class="mono">{{ record.value.binding.native.run_id }}</dd><dt>{{ copy.nativeHash }}</dt><dd class="mono">{{ record.value.binding.native.evidence_sha256 }}</dd><dt>{{ copy.contextHash }}</dt><dd class="mono">{{ record.value.context_sha256 }}</dd><dt>{{ copy.projectionHash }}</dt><dd class="mono">{{ record.value.source_projection_sha256 }}</dd><dt>{{ copy.model }}</dt><dd>{{ record.value.model_label }}</dd><dt>{{ copy.ceiling }}</dt><dd>{{ record.value.ceiling_microusd ?? copy.unknown }}</dd><dt>{{ copy.calls }}</dt><dd>{{ record.value.limits.max_calls }}</dd><dt>{{ copy.input }}</dt><dd>{{ record.value.limits.max_input_bytes }}</dd><dt>{{ copy.output }}</dt><dd>{{ record.value.limits.max_output_tokens }}</dd><dt>{{ copy.seconds }}</dt><dd>{{ record.value.limits.max_run_seconds }}</dd><dt>{{ copy.progress }}</dt><dd>{{ copy.stages[record.value.progress.stage] }} · {{ record.value.progress.percent }}% · {{ copy.sections }}: {{ record.value.progress.completed_sections }} / {{ record.value.progress.total_sections }}</dd></dl>
      <h4>{{ copy.coverageMode }}</h4><p>{{ record.value.options.native_windows === null ? copy.fullCoverage : copy.partialCoverage }}</p><ul class="coverage"><li v-for="c in record.value.binding.coverage" :key="c.platform">{{ c.platform }} · {{ copy.records }}: {{ c.selected_records }} / {{ c.total_records }} · {{ c.complete ? copy.complete : copy.partialCoverage }}<span v-for="w in c.windows" :key="w.offset"> · {{ copy.windows }}: {{ w.offset }} + {{ w.count }}</span></li></ul>
      <details class="references"><summary>{{ copy.references }}</summary><h4>{{ copy.sourceReferences }}</h4><ul><li v-for="key in record.value.binding.reference_keys.filter(k => k.startsWith('source:'))" :key="key" class="mono">{{ key }}</li></ul><h4>{{ copy.nativeReferences }}</h4><ul><li v-for="key in record.value.binding.reference_keys.filter(k => k.startsWith('native:'))" :key="key" class="mono">{{ key }}</li></ul></details>
      <div v-if="record.value.error_code" role="status" class="report-failure">
        <strong v-if="record.value.state === 'failed' && record.value.progress.completed_sections < record.value.progress.total_sections">
          {{ copy.section }} {{ record.value.progress.completed_sections + 1 }} / {{ record.value.progress.total_sections }}
        </strong>
        <p>{{ connectedReportsError(copy, record.value.error_code) }}</p>
        <p v-if="record.value.state === 'failed'">{{ copy.failedRecovery }}</p>
      </div>
      <p v-if="record.value.cancel_requested">{{ copy.cancellation }}</p>
      <h4>{{ copy.cleanup }}</h4><p class="cleanup">{{ record.value.cleanup.known ? (record.value.cleanup.pending ? copy.pendingCleanup : copy.observedCleanup) : copy.unknown }} · {{ record.value.cleanup.owner_thread_alive === null ? copy.unknown : record.value.cleanup.owner_thread_alive ? copy.alive : copy.stopped }}</p>
      <template v-if="record.value.receipt"><h4>{{ copy.receipt }}</h4><dl><dt>{{ copy.receiptHash }}</dt><dd class="mono">{{ record.value.receipt_sha256 }}</dd><dt>{{ copy.manifestHash }}</dt><dd class="mono">{{ record.value.receipt.manifest_sha256 }}</dd></dl><p class="limitations">{{ copy.interpretation }}</p></template><p v-else>{{ copy.noReceipt }}</p>
      </details>
      <AllowanceReview v-if="record.reviewed && record.value.state === 'planned' && !attempted.has(record.value.report_id)" kind="report" :ceiling="record.value.ceiling_microusd" :model="record.value.model_label" />
      <AllowanceReview v-else :operation-id="record.value.report_id" />
      <p v-if="!record.value.authorization.model_calls_enabled || !record.value.authorization.budget_configured || !record.value.ceiling_microusd">{{ copy.disabled }}</p>
      <div class="actions"><button v-if="record.reviewed && record.value.state === 'planned'" class="report-start primary" type="button" :disabled="!canStart(record.value)" @click="request('start', record.value)">{{ copy.start }}</button><button class="report-refresh" type="button" :disabled="locked" @click="request('status', record.value)">{{ copy.refresh }}</button><button v-if="!['failed', 'cancelled', 'completed'].includes(record.value.state)" class="report-cancel" type="button" :disabled="locked || !!record.value.receipt || record.value.cancel_requested" @click="request('cancel', record.value)">{{ copy.cancel }}</button><button v-if="record.value.state === 'completed'" class="report-read" type="button" :disabled="locked" @click="request('read', record.value)">{{ copy.read }}</button><button v-if="record.value.state === 'completed'" class="report-followup" type="button" :disabled="locked" @click="selectFollowup(record.value)">{{ followupCopy.useForFollowup }}</button></div>
<div v-if="record.value.state === 'completed'" class="download-controls"><label :for="`report-artifact-${record.value.report_id}`">{{ copy.artifact }}<select :id="`report-artifact-${record.value.report_id}`" v-model="artifact" :disabled="locked"><option v-for="(label, kind) in copy.artifacts" :key="kind" :value="kind">{{ label }}</option></select></label><label v-if="artifact === 'section'" :for="`report-section-${record.value.report_id}`">{{ copy.section }}<select :id="`report-section-${record.value.report_id}`" v-model="sectionIndex" :disabled="locked"><option v-for="n in record.value.progress.total_sections" :key="n" :value="String(n)">{{ n }}</option></select></label><button type="button" class="primary report-save-now" :disabled="locked" @click="prepareDownload(record.value, true)">{{ reader.saveNow }}</button><button class="report-download" type="button" :disabled="locked" @click="prepareDownload(record.value)">{{ copy.download }}</button><a v-if="download?.report_id === record.value.report_id" class="report-save" href="#" :download="download.name" :aria-disabled="locked" :tabindex="locked ? -1 : 0" @click.prevent="savePrepared">{{ transfer?.phase === 'requested' ? reader.retry : copy.save }} · {{ download.name }}</a></div>
      <FileReceipt v-if="transferOwner === record.value.report_id" :row="transfer" :locale="locale" cancellable @cancel="cancelTransfer" />
    </article>
    <p v-if="content && content.report.binding.coverage.some(c => c.selected_records)" class="native-origin">{{ nativeOriginCopy(locale).guide }}</p>
    <section v-if="content" ref="reading" tabindex="-1" class="narrative" aria-labelledby="report-narrative-title"><h3 id="report-narrative-title">{{ copy.narrative }}</h3><details><summary>{{ reader.identity }} · {{ content.report.report_id.slice(0, 8) }}</summary><p class="mono">{{ content.report.report_id }}</p></details><p>{{ copy.outputLanguage }} · {{ output[content.report.options.output_language] }}</p><button v-if="reviewLabel" type="button" :disabled="locked" @click="inspectCitation()">{{ reviewLabel }}</button>
      <p>{{ copy.interpretation }}</p>
      <CitationReader v-if="rendered" :key="content.report.report_id" :body="content.content" :locale="locale"
        :language="content.report.options.output_language" :references="content.report.binding.reference_keys"
        :digest="content.report.manifest.files.find(file => file.name === 'full_report.md').sha256"
        :review="!!reviewLabel && !locked" @inspect="inspectCitation">
        <div v-if="rendered" class="markdown" :lang="content.report.options.output_language" dir="auto" v-html="rendered"></div>
      </CitationReader><template v-else><p v-if="content.content.length > MAX_MARKDOWN_CHARS">{{ copy.largeContent }}</p><pre class="literal" :lang="content.report.options.output_language" dir="auto">{{ content.content }}</pre></template></section>
    <details v-if="download?.literal" class="literal-artifact"><summary>{{ copy.literal }} · {{ download.name }}</summary><pre class="literal">{{ download.literal }}</pre></details>
    <div class="actions"><button class="report-clear" type="button" @click="clear">{{ copy.clear }}</button></div>
  </section>
</template>
<style scoped>
:deep(.citation-reader){container-type:inline-size}
:deep(.reader-grid){display:grid;gap:16px;align-items:start;grid-template-columns:minmax(0,1fr)}
:deep(.reader-prose){font-size:1.1rem;line-height:1.7;max-width:70ch;min-width:0;white-space:pre-wrap}
:deep(.reader-prose h4),:deep(.reader-prose h5){font-size:1.15em;margin:20px 0 8px}
:deep(.citation-reader button){cursor:pointer;max-width:100%;overflow-wrap:anywhere;color:var(--primary);background:var(--surface);border-radius:6px;border:1px solid var(--border);font:inherit;padding:8px 12px;margin:4px}
:deep(.citation-reader .citation-chip){font:600 .85rem/1.4 system-ui,sans-serif;min-height:32px;padding:4px 8px;margin:2px 4px;border-radius:16px;background:var(--canvas)}
:deep(.citation-reader button[aria-expanded=true]),:deep(.citation-reader :focus-visible){outline:2px solid var(--primary);outline-offset:2px}
:deep(.reader-evidence){min-width:0;padding:16px;background:var(--canvas);border-inline-start:3px solid var(--primary);overflow-wrap:anywhere}
:deep(.reader-evidence summary){padding-block:12px;cursor:pointer}
@container (min-width: 48rem){:deep(.reader-grid){grid-template-columns:minmax(0,2fr) minmax(14rem,1fr)}:deep(.reader-evidence){position:sticky;top:8px}}

.connected-reports{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere;font:16px/1.5 system-ui,sans-serif}.connected-reports *{box-sizing:border-box}h2{font-size:1.25rem;margin:0 0 16px}h3{font-size:1.1rem}h4{font-size:1rem}p{margin:8px 0}fieldset{border:0;margin:0;padding:0;min-width:0;display:grid;gap:12px}label{display:flex;flex-direction:column;gap:6px;min-width:0;font-weight:550}input,textarea,select{width:100%;min-width:0;min-height:44px;padding:10px 12px;border:1px solid var(--control-border,#7b8797);border-radius:5px;color:inherit;background:var(--surface,#fff);font:inherit}textarea{resize:vertical}.options,.window,.download-controls{display:grid;gap:12px;margin-top:12px}.check{flex-direction:row;align-items:center;min-height:44px}.check input{width:20px;min-height:20px}.actions{display:flex;flex-wrap:wrap;gap:12px;margin-top:16px}button,.report-save{display:inline-flex;align-items:center;justify-content:center;min-height:44px;max-width:100%;padding:10px 16px;border:1px solid var(--border,#b9c4d2);border-radius:5px;font:inherit;color:var(--primary,#174d96);background:var(--surface,#fff);cursor:pointer;overflow-wrap:anywhere;touch-action:manipulation}.primary{color:white;background:var(--primary,#174d96);border-color:var(--primary,#174d96)}button:disabled,fieldset:disabled{opacity:.65}button:disabled{cursor:default}button:hover:not(:disabled),.report-save:hover{filter:brightness(.92)}:is(button,input,textarea,select,a,summary,.feedback):focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}.feedback{border-left:3px solid var(--primary,#174d96);padding:8px 12px}.feedback:empty{display:none}.limitations{color:var(--muted,#526174);font-size:.875rem}.report-record,.recovery,.narrative{border-top:1px solid var(--border,#b9c4d2);margin-top:20px;padding-top:16px;min-width:0}dl{display:grid;gap:4px 16px}dt{font-weight:550}dd{margin:0 0 8px;min-width:0}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}.literal{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:.875rem/1.6 ui-monospace,Consolas,monospace;max-width:100%;padding:12px;background:var(--canvas,#f4f6f9)}summary{min-height:44px;cursor:pointer;padding:10px 0}ul{padding-left:20px}.markdown{max-width:78ch;line-height:1.7;min-width:0}.markdown :deep(pre){white-space:pre-wrap;overflow-wrap:anywhere}.markdown :deep(table){display:block;overflow-x:auto;max-width:100%}.markdown :deep(img){max-width:100%}.markdown :deep(h2),.markdown :deep(h3){line-height:1.3;margin-top:24px}.markdown :deep(a){color:var(--primary,#174d96);overflow-wrap:anywhere}@media(min-width:768px){dl{grid-template-columns:minmax(140px,1fr) minmax(0,3fr)}.options{grid-template-columns:repeat(2,minmax(0,1fr))}.window{grid-template-columns:repeat(3,minmax(0,1fr))}.download-controls{grid-template-columns:repeat(2,minmax(0,1fr));align-items:end}}@media(max-width:480px){.connected-reports{padding:16px}}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>
