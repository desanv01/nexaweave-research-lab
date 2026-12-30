<script setup>
import { readerCopy } from '../../i18n/evidenceReader.js'
import { FileReceipt, useDelivery, accessDenied } from './fileDelivery.js'
import { CitationReader, compactReference, recordedTools } from './citationReader.js'
import { draftLanguage, outputCopy, outputLanguages } from '../../i18n/outputLanguage.js'
import { mayDeliver, saveBytes } from '../../api/access14.js'
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { reportIdentity, validateConnectedReportResult, validateConnectedReportRead } from '../../api/connectedReports.js'
import { reportCitations, challengeQuestion, matchesParent } from '../../api/evidenceChallenge.js'
import { challengeCopy } from '../../i18n/evidenceChallenge.js'
import { nativeOriginCopy } from '../../i18n/nativeOrigin.js'
import { connectedFollowupPayload, followupIdentity, followupSnapshot, newFollowupId, validateConnectedFollowupResult, validateConnectedFollowupRead, validateConnectedFollowupDownload, validateConnectedFollowupHistory } from '../../api/connectedFollowups.js'
import { connectedFollowupsCopyFor, connectedFollowupsError } from '../../i18n/connectedFollowups.js'
import { MAX_MARKDOWN_CHARS, renderSafeMarkdown } from '../../utils/safeMarkdown.js'

const emit = defineEmits(['review'])
const props = defineProps({ reviewLabel: String, methods: { type: Object, required: true }, selection: { type: Object, default: null }, connected: Boolean, busy: Boolean, displayGraphId: { type: String, default: '' }, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' } })
const copy = computed(() => connectedFollowupsCopyFor(props.locale))
const selected = ref(null), question = ref(''), outputLanguage = ref(draftLanguage(props.locale))
const labels = computed(() => challengeCopy(props.locale))
const challenge = ref(false), pinned = ref([]), reportRead = ref(null), citationPanel = ref(null)
const citationLabel = (key, i) => key.startsWith('native:')
  ? compactReference({ id: '[[' + key + ']]' }, reader.value)
  : reader.value.source + ' ' + (i + 1)
const contextText = value => value.replace(/\[\[(?:source|native):[^\[\]]+\]\]/g, '…')
const citations = computed(() => reportRead.value ? reportCitations(reportRead.value) : [])
const challengeText = computed(() => {
  if (!challenge.value) return question.value
  try { return challengeQuestion(question.value, pinned.value, citations.value) }
  catch { return null }
})
function resetCitations() { reportRead.value = null; pinned.value = []; challenge.value = false }
const plan = ref(null), records = ref([]), page = ref(null), pending = ref(false), error = ref(''), notice = ref(''), feedback = ref(null)
const recoveryId = ref(''), recoveryHash = ref(''), content = ref(null), artifact = ref('answer'), download = ref(null)
const attempted = new Set()
let epoch = 0, declaration = null
const output = computed(() => outputCopy(props.locale))
const clone = followupSnapshot
const locked = computed(() => !props.connected || props.busy || pending.value)
const shown = computed(() => [plan.value && { value: plan.value, reviewed: true }, ...records.value.filter(v => v.turn_id !== plan.value?.turn_id).map(value => ({ value, reviewed: false }))].filter(Boolean))
const gate = useAllowanceGate('followup', () => plan.value?.model_label)
const canStart = v => gate.ready.value && !locked.value && v === plan.value && v.state === 'planned' && v.history.total_completed < 1000 && !attempted.has(v.turn_id) && v.authorization.model_calls_enabled && v.authorization.budget_configured && !!v.ceiling_microusd
const reader = computed(() => readerCopy(props.locale))
const { begin, receipt: transfer, reset: resetTransfer } = useDelivery()
const transferOwner = ref('')
const reading = ref(null)
function inspectCitation(readerHint) {
  if (locked.value || !content.value) return
  const parent = content.value.turn
  emit('review', { kind: 'followup', turn_id: parent.turn_id, plan_sha256: parent.plan_sha256, ...(readerHint ? { readerHint } : {}) })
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
const tools = computed(() => download.value?.name === 'tool_trace.json' ? recordedTools(download.value.literal) : null)
const rendered = computed(() => content.value && content.value.content.length <= MAX_MARKDOWN_CHARS ? renderSafeMarkdown(content.value.content) : '')
function discardArtifacts(keepAnswer = false) { resetTransfer(); if (!keepAnswer) content.value = null; download.value = null }
function invalidate(keepAnswer = false) { epoch++; props.methods.clear?.(); pending.value = false; declaration = null; discardArtifacts(keepAnswer) }
function clear() { outputLanguage.value = draftLanguage(props.locale); invalidate(); resetCitations(); selected.value = null; plan.value = null; records.value = []; page.value = null; question.value = ''; recoveryId.value = ''; recoveryHash.value = ''; error.value = ''; notice.value = '' }
function retain(value) { const index = records.value.findIndex(v => v.turn_id === value.turn_id); if (index < 0) records.value.push(value); else records.value[index] = value }
async function announce() { await nextTick(); feedback.value?.focus() }
function changeQuestion(keepAnswer = false) { invalidate(keepAnswer); if (plan.value && attempted.has(plan.value.turn_id)) retain(clone(plan.value)); if (plan.value || records.value.length) notice.value = 'changed'; plan.value = null; error.value = '' }
async function select(value) {
  resetCitations(); changeQuestion(); selected.value = null; page.value = null
  if (!value || !props.connected) return
  const life = epoch
  try {
    const admitted = await validateConnectedReportResult(value, { graph: props.displayGraphId, payload: reportIdentity(value), known: value })
    if (life !== epoch || !props.connected) return
    if (admitted.state !== 'completed') throw { code: 'invalid_request' }
    selected.value = admitted
  } catch (e) { if (life === epoch) { error.value = e?.code || 'invalid_reply'; await announce() } }
}
watch(() => props.selection, select, { deep: true, immediate: true, flush: 'sync' })
watch(question, () => changeQuestion(), { flush: 'sync' })
watch(outputLanguage, () => changeQuestion(true), { flush: 'sync' })
watch([challenge, pinned], () => {
  // Reviewing citations invalidates a draft. Keep a settled answer beside
  // its exact report only while the verified parent and receipt still match.
  changeQuestion(!!(content.value && selected.value && matchesParent(content.value.turn, selected.value)))
}, { flush: 'sync' })
watch(() => props.connected, value => { if (!value) clear() }, { flush: 'sync' })
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
watch(artifact, () => {
  download.value = null
  resetTransfer()
  if (notice.value === 'downloadReady') notice.value = ''
}, { flush: 'sync' })
onBeforeUnmount(clear)
function handleError(e, life, method = '') {
  if (life !== epoch) return
  const code = e?.code || 'invalid_reply'
  if (['unauthorized', 'origin_denied', 'disconnected', 'tombstoned', 'source_denied'].includes(code)) {
    clear(); error.value = code === 'source_denied' ? 'unauthorized' : code
    void announce()
    return
  }
  error.value = code
  if (code === 'history_changed') { if (plan.value && attempted.has(plan.value.turn_id)) retain(clone(plan.value)); plan.value = null; declaration = null; notice.value = 'historyChanged' }
  else if (['start', 'cancel'].includes(method) && e?.replyConfirmed !== true && e?.requestSent !== false) notice.value = 'lost'
}
async function readCitations(turn = null) {
  if (locked.value || (!turn && !selected.value)) return
  const known = turn ? null : clone(selected.value)
  const payload = reportIdentity(known || turn.binding.report)
  const life = epoch
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const reply = await props.methods.readParent(clone(payload), known)
    const value = await validateConnectedReportRead(reply, { graph: props.displayGraphId, payload, known })
    if (life !== epoch) return
    if (turn && !matchesParent(turn, value.report)) throw { code: 'invalid_reply' }
    if (content.value && (!matchesParent(content.value.turn, value.report) ||
        (turn && turn.turn_id !== content.value.turn.turn_id))) discardArtifacts()
    if (turn) {
      page.value = null
      selected.value = value.report
      challenge.value = true
    }
    pinned.value = []
    reportRead.value = value
    await nextTick()
    citationPanel.value?.focus()
  } catch (e) {
    if (life === epoch) {
      discardArtifacts()
      resetCitations()
      handleError(e, epoch)
      await announce()
    }
  }
  finally { if (life === epoch) pending.value = false }
}
async function review() {
  if (locked.value || !selected.value) return
  if (records.value.length >= 100) { error.value = 'busy'; await announce(); return }
  let payload
  try {
    declaration ||= newFollowupId()
    payload = { schema_version: 1, turn_id: declaration, report_id: selected.value.report_id, report_plan_sha256: selected.value.plan_sha256, question: challengeText.value, output_language: outputLanguage.value, expected_history_sha256: page.value?.before_ordinal === null && page.value.report_id === selected.value.report_id ? page.value.head_sha256 : null }
    connectedFollowupPayload(payload, 'plan')
  } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  const life = epoch, parent = clone(selected.value)
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts()
  try {
    const reply = await props.methods.plan(clone(payload), clone(parent))
    const value = await validateConnectedFollowupResult(reply, { graph: props.displayGraphId, payload, parentReport: parent, planning: true })
    if (life !== epoch) return
    plan.value = value; declaration = null; recoveryId.value = value.turn_id; recoveryHash.value = value.plan_sha256; notice.value = 'reviewed'
  } catch (e) { handleError(e, life) }
  finally { if (life === epoch) { pending.value = false; await announce() } }
}
async function request(method, target) {
  if (locked.value || !target || method === 'start' && !canStart(target) || method === 'cancel' && (target.receipt || target.cancel_requested)) return
  if (method === 'start' && (!await gate.verify() || !canStart(target))) return
  const known = clone(target), payload = followupIdentity(known), life = epoch
  if (method === 'start' || method === 'cancel') { attempted.add(known.turn_id); retain(known) }
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts(); recoveryId.value = known.turn_id; recoveryHash.value = known.plan_sha256
  try {
    const reply = await props.methods[method](clone(payload), clone(known))
    const context = { graph: props.displayGraphId, payload, known }
    const value = method === 'read' ? await validateConnectedFollowupRead(reply, context) : await validateConnectedFollowupResult(reply, context)
    if (life !== epoch) return
    const turn = method === 'read' ? value.turn : value
    if (plan.value?.turn_id === turn.turn_id) plan.value = turn
    if (attempted.has(turn.turn_id) || turn.state !== 'planned' || method === 'cancel') { attempted.add(turn.turn_id); retain(turn) }
    if (method === 'read') { content.value = value; notice.value = 'readReady' }
  } catch (e) { handleError(e, life, method) }
  finally { if (life === epoch) { pending.value = false; if (method !== 'read') gate.refresh(); if (method === 'read' && content.value) { await nextTick(); reading.value?.focus() } else await announce() } }
}
// A history handoff can inspect an existing operation, never review or start it.
async function visitRecent(row, action, current) {
  if (locked.value || !current() || row.kind !== 'followup' || row.schema_version !== 1 ||
      !row.fingerprint || !row.actions.includes(action) || !['open', 'reconcile', 'cancel'].includes(action)) return false
  const payload = { schema_version: 1, turn_id: row.operation_id, plan_sha256: row.fingerprint }
  const known = shown.value.find(r => r.value.turn_id === row.operation_id)?.value
  if (known && known.plan_sha256 !== row.fingerprint) return false
  const life = epoch, valid = () => life === epoch && props.connected && current()
  const context = { graph: props.displayGraphId, payload, known: known ? clone(known) : null }
  pending.value = true
  try {
    const reply = await props.methods.status(clone(payload), context.known)
    const record = await validateConnectedFollowupResult(reply, context)
    if (!valid()) return false
    let result = null
    if (action === 'open') {
      if (record.state !== 'completed') return false
      const read = await props.methods.read(clone(payload), clone(record))
      result = await validateConnectedFollowupRead(read, { ...context, known: record })
      if (!valid()) return false
    }
    if (action === 'cancel' && (record.receipt || record.cancel_requested || !['queued', 'generating'].includes(record.state))) return false
    discardArtifacts()
    attempted.add(row.operation_id)
    if (plan.value?.turn_id === row.operation_id) plan.value = null
    retain(record)
    content.value = result
    error.value = ''
    notice.value = result ? 'readReady' : 'recovered'
    pending.value = false
    await nextTick()
    if (!valid()) return false
    const root = feedback.value?.closest('.connected-followup')
    const target = root?.querySelector(result ? '.answer' : '[data-turn-id="' + row.operation_id + '"]' +
      (action === 'cancel' ? ' .followup-cancel' : ''))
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
  const payload = { schema_version: 1, turn_id: recoveryId.value, plan_sha256: recoveryHash.value }
  try { connectedFollowupPayload(payload) } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  const known = shown.value.find(r => r.value.turn_id === payload.turn_id)?.value, life = epoch
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts()
  try {
    const reply = await props.methods.status(clone(payload), known ? clone(known) : null)
    const value = await validateConnectedFollowupResult(reply, { graph: props.displayGraphId, payload, known: known ? clone(known) : null })
    if (life !== epoch) return
    attempted.add(value.turn_id); retain(value); if (plan.value?.turn_id === value.turn_id) plan.value = null; notice.value = 'recovered'
  } catch (e) { handleError(e, life) }
  finally { if (life === epoch) { pending.value = false; await announce() } }
}
async function loadHistory(beforeOrdinal = null) {
  if (locked.value) return
  const report = selected.value || content.value?.turn.binding.report || shown.value[0]?.value?.binding?.report
  if (!report) { error.value = 'invalid_request'; await announce(); return }
  const payload = { schema_version: 1, report_id: report.report_id, report_plan_sha256: report.plan_sha256, before_ordinal: beforeOrdinal }
  try { connectedFollowupPayload(payload, 'history') } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  const life = epoch
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const reply = await props.methods.history(clone(payload))
    const value = await validateConnectedFollowupHistory(reply, { graph: props.displayGraphId, payload, parentReport: selected.value ? clone(selected.value) : null })
    if (life !== epoch) return
    page.value = value
    if (plan.value?.state === 'planned' && value.head_sha256 !== plan.value.history.head_sha256) {
      handleError({ code: 'history_changed' }, life)
    }
  } catch (e) { handleError(e, life) }
  finally { if (life === epoch) { pending.value = false; await announce() } }
}
async function readArtifact({ payload, known, graph }, job) {
  const reply = await props.methods.download(clone(payload), clone(known))
  job.step('checking')
  const value = await validateConnectedFollowupDownload(reply, { graph, payload, known })
  return value.artifact
}
async function prepareDownload(target, kind = artifact.value, saveNow = false) {
  if (locked.value || target.state !== 'completed') return
  artifact.value = kind
  const payload = { ...followupIdentity(target), kind: artifact.value }, known = clone(target), life = epoch
  try { connectedFollowupPayload(payload, 'download') } catch (e) { error.value = e?.code || 'invalid_request'; await announce(); return }
  pending.value = true; error.value = ''; notice.value = ''; discardArtifacts(content.value?.turn.turn_id === target.turn_id)
  transferOwner.value = known.turn_id
  const job = begin('fetching', copy.value.artifacts[payload.kind])
  try {
    const request = { payload, known, graph: props.displayGraphId }
    const file = await readArtifact(request, job)
    if (life !== epoch || payload.kind !== artifact.value) return
    const literal = file.mime === 'application/json'
      ? new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(atob(file.content_base64), c => c.charCodeAt(0)))
      : null
    download.value = { request, name: file.name, mime: file.mime, sha256: file.sha256, size: file.size, literal, turn_id: known.turn_id }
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
    if (download.value) feedback.value?.closest('section')?.querySelector('.followup-save')?.focus()
    else await announce()
  } }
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
  <section class="connected-followup" :lang="locale" aria-labelledby="followup-title" :aria-busy="pending">
    <h2 id="followup-title">{{ copy.title }}</h2><p>{{ copy.intro }}</p><p v-if="!selected">{{ copy.missing }}</p>
    <div v-if="selected" class="challenge-context">
      <strong>{{ copy.report }} · {{ selected.report_id }}</strong>
      <p>{{ labels.revision }} {{ selected.binding.project_revision }} · {{ selected.binding.source.source_name }} · {{ output[selected.options.output_language] }}</p>
      <p>{{ labels.context }}</p>
      <details>
        <summary>{{ labels.technical }}</summary>
        <p>{{ copy.reportHash }} · {{ selected.receipt_sha256 }}</p>
        <p>{{ labels.run }} · {{ selected.binding.native.run_id }}</p>
        <p v-for="revision in selected.binding.source_set?.source_revisions || [selected.binding.source.source_revision]" :key="revision">{{ copy.source }} · {{ revision }}</p>
      </details>
    </div>
    <form @submit.prevent="review"><fieldset :disabled="locked || !selected">
      <label class="challenge-toggle"><input id="followup-challenge" v-model="challenge" type="checkbox">{{ labels.enable }}</label>
      <template v-if="challenge">
        <p>{{ labels.guide }}</p>
        <button class="challenge-read" type="button" @click="readCitations()">{{ labels.read }}</button>
      </template>
      <div class="challenge-columns" :class="{ split: challenge && reportRead }">
        <section v-if="challenge && reportRead" class="challenge-panel" aria-labelledby="challenge-title">
          <h3 id="challenge-title" ref="citationPanel" tabindex="-1">{{ labels.heading }}</h3>
          <p v-if="citations.some(c => c.native)" class="native-origin">{{ nativeOriginCopy(locale).guide }}</p>
          <details><summary>{{ labels.full }}</summary><pre class="literal" :lang="reportRead.report.options.output_language" dir="auto">{{ reportRead.content }}</pre></details>
          <p role="status">{{ labels.selected }} · {{ pinned.length }} / 6</p>
          <div v-for="(citation, index) in citations" :key="citation.key">
          <label class="challenge-pin">
            <input v-model="pinned" type="checkbox" :value="citation.key"
              :disabled="pinned.length >= 6 && !pinned.includes(citation.key)">
            <span><strong>{{ citation.native ? labels.native : labels.source }}</strong><br>
              {{ contextText(citation.before) }}<mark>{{ citationLabel(citation.key, index) }}</mark>{{ contextText(citation.after) }}</span>
          </label>
          <details><summary>{{ reader.exact }}</summary><code>{{ citation.key }}</code></details>
          </div>
        </section>
        <div class="challenge-editor">
          <p v-if="challenge" id="challenge-hint">{{ labels.hint }}</p>
          <label for="followup-question">{{ copy.question }}<textarea id="followup-question" v-model="question" rows="3" required maxlength="4000"
            :aria-describedby="challenge ? 'challenge-hint followup-limits followup-feedback' : 'followup-limits followup-feedback'"></textarea></label>
          <label for="followup-language">{{ copy.language }}<select id="followup-language" v-model="outputLanguage" aria-describedby="followup-feedback"><option v-for="(name, key) in outputLanguages" :key="key" :lang="key" :value="key">{{ name }}</option></select></label>
          <button class="followup-review primary" type="submit" :disabled="challenge && !challengeText">{{ copy.review }}</button>
        </div>
      </div>
    </fieldset></form>
    <div id="followup-limits" class="limitations"><p>{{ copy.historyLimit }}</p><p>{{ copy.reportLimit }}</p><p>{{ copy.exportLimit }}</p><p>{{ copy.proofNote }}</p></div>
    <FileReceipt v-if="transfer?.phase === 'denied'" :row="transfer" :locale="locale" />
    <p id="followup-feedback" ref="feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1"><span v-if="pending">{{ copy.pending }}</span><span v-else-if="error">{{ connectedFollowupsError(copy, error) }}</span><span v-if="notice"> {{ copy[notice] }}</span></p>
    <form class="recovery" @submit.prevent="recover"><h3>{{ copy.recovery }}</h3><p id="followup-recovery-help">{{ copy.recoveryHint }}</p><fieldset :disabled="locked"><label for="followup-recovery-id">{{ copy.turnId }}<input id="followup-recovery-id" v-model="recoveryId" maxlength="36" required autocomplete="off" spellcheck="false" aria-describedby="followup-recovery-help followup-feedback"></label><label for="followup-recovery-hash">{{ copy.planHash }}<input id="followup-recovery-hash" v-model="recoveryHash" maxlength="64" required autocomplete="off" spellcheck="false" aria-describedby="followup-recovery-help followup-feedback"></label><button type="submit">{{ copy.recover }}</button></fieldset></form>
    <section class="history" aria-labelledby="followup-history-title"><h3 id="followup-history-title">{{ copy.fullHistory }}</h3><div class="actions"><button type="button" :disabled="locked" @click="loadHistory(null)">{{ copy.latest }}</button><button v-if="page?.pairs?.[0]?.ordinal > 1" type="button" :disabled="locked" @click="loadHistory(page.pairs[0].ordinal)">{{ copy.older }}</button></div><template v-if="page"><p>{{ copy.total }}: {{ page.total_completed }}</p><p class="mono">{{ copy.currentHead }}: {{ page.head_sha256 }}</p><p v-if="!page.pairs.length">{{ copy.noHistory }}</p><ol v-else :start="page.pairs[0].ordinal"><li v-for="pair in page.pairs" :key="pair.turn_id"><strong>{{ copy.pair }} {{ pair.ordinal }}</strong><p>{{ pair.question }}</p><p>{{ copy.answerPrefix }}: {{ pair.answer_prefix }}</p><p v-if="pair.truncated">{{ copy.historyLimit }}</p><p class="mono">{{ pair.published_head_sha256 }}</p></li></ol></template></section>
    <p v-if="page?.pairs?.length" role="status">{{ labels.recent }} · {{ page.pairs.at(-1).ordinal }} · {{ page.pairs.at(-1).turn_id }}</p>
    <article v-for="record in shown" :key="record.value.turn_id" class="turn-record" :data-turn-id="record.value.turn_id">
      <h3>{{ copy.states[record.value.state] }}</h3>
      <details class="record-inspector" :open="record.value.state !== 'completed'">
        <summary>{{ reader.identity }} · {{ record.value.turn_id.slice(0, 8) }} · {{ output[record.value.options.output_language] }} · {{ record.value.model_label }}</summary><dl><dt>{{ copy.turnId }}</dt><dd class="mono">{{ record.value.turn_id }}</dd><dt>{{ copy.planHash }}</dt><dd class="mono">{{ record.value.plan_sha256 }}</dd><dt>{{ copy.report }}</dt><dd class="mono">{{ record.value.binding.report.report_id }}</dd><dt>{{ copy.reportHash }}</dt><dd class="mono">{{ record.value.binding.report.receipt_sha256 }}</dd><dt>{{ copy.question }}</dt><dd>{{ record.value.options.question }}</dd><dt>{{ copy.language }}</dt><dd>{{ output[record.value.options.output_language] }}</dd><dt>{{ copy.historyHead }}</dt><dd class="mono">{{ record.value.history.head_sha256 }}</dd><dt>{{ copy.total }}</dt><dd>{{ record.value.history.total_completed }}</dd><dt>{{ copy.model }}</dt><dd>{{ record.value.model_label }}</dd><dt>{{ copy.ceiling }}</dt><dd>{{ record.value.ceiling_microusd ?? copy.unknown }}</dd><dt>{{ copy.calls }}</dt><dd>{{ record.value.limits.max_calls }}</dd><dt>{{ copy.input }}</dt><dd>{{ record.value.limits.max_input_bytes }}</dd><dt>{{ copy.output }}</dt><dd>{{ record.value.limits.max_output_tokens }}</dd><dt>{{ copy.seconds }}</dt><dd>{{ record.value.limits.max_run_seconds }}</dd><dt>{{ copy.progress }}</dt><dd>{{ copy.stages[record.value.progress.stage] }} · {{ record.value.progress.percent }}%</dd></dl>
      <p v-if="record.value.error_code">{{ connectedFollowupsError(copy, record.value.error_code) }}</p><p v-if="record.value.cancel_requested">{{ copy.cancellation }}</p>
      <h4>{{ copy.cleanup }}</h4><p>{{ record.value.cleanup.known ? (record.value.cleanup.pending ? copy.pendingCleanup : copy.observedCleanup) : copy.unknown }} · {{ record.value.cleanup.owner_thread_alive === null ? copy.unknown : record.value.cleanup.owner_thread_alive ? copy.alive : copy.stopped }}</p>
      <p v-if="record.value.receipt" class="mono">{{ copy.ordinal }}: {{ record.value.receipt.ordinal }} · {{ record.value.receipt_sha256 }} · {{ record.value.published_history_head_sha256 }}</p><p v-else>{{ copy.noReceipt }}</p>
      <details><summary>{{ copy.promptHistory }}</summary><ol :start="record.value.history.window_start"><li v-for="pair in record.value.history.pairs" :key="pair.turn_id"><p>{{ pair.question }}</p><p>{{ copy.answerPrefix }}: {{ pair.answer_prefix }}</p><p v-if="pair.truncated">{{ copy.historyLimit }}</p></li></ol><p>{{ copy.historyLimit }}</p><p>{{ copy.reportLimit }} {{ record.value.report_context.prefix_characters }} / {{ record.value.report_context.total_characters }}</p></details>
      <details><summary>{{ copy.source }} / {{ copy.native }}</summary><ul><li v-for="key in record.value.binding.native_binding.reference_keys" :key="key" class="mono">{{ key }}</li></ul></details>
      <p v-if="record.value.options.question.startsWith('[Evidence] ')">{{ labels.challenge }} · {{ labels.warning }}</p>
      </details>
      <AllowanceReview v-if="record.reviewed && record.value.state === 'planned' && !attempted.has(record.value.turn_id)" kind="followup" :ceiling="record.value.ceiling_microusd" :model="record.value.model_label" />
      <AllowanceReview v-else :operation-id="record.value.turn_id" />
      <p v-if="!record.value.authorization.model_calls_enabled || !record.value.authorization.budget_configured || !record.value.ceiling_microusd">{{ copy.disabled }}</p><p v-if="record.value.history.total_completed >= 1000">{{ copy.limitReached }}</p>
      <div class="actions"><button v-if="record.reviewed && record.value.state === 'planned'" class="followup-start primary" type="button" :disabled="!canStart(record.value)" @click="request('start', record.value)">{{ copy.start }}</button><button class="followup-refresh" type="button" :disabled="locked" @click="request('status', record.value)">{{ copy.refresh }}</button><button class="followup-cancel" type="button" :disabled="locked || !!record.value.receipt || record.value.cancel_requested" @click="request('cancel', record.value)">{{ copy.cancel }}</button><button v-if="record.value.state === 'completed'" class="followup-read" type="button" :disabled="locked" @click="request('read', record.value)">{{ copy.read }}</button></div>
      <div v-if="record.value.state === 'completed'" class="download-controls"><label :for="`followup-artifact-${record.value.turn_id}`">{{ copy.artifact }}<select :id="`followup-artifact-${record.value.turn_id}`" v-model="artifact" :disabled="locked"><option v-for="(label, kind) in copy.artifacts" :key="kind" :value="kind">{{ label }}</option></select></label><button type="button" class="primary followup-save-now" :disabled="locked" @click="prepareDownload(record.value, artifact, true)">{{ reader.saveNow }}</button><button class="followup-download" type="button" :disabled="locked" @click="prepareDownload(record.value)">{{ copy.download }}</button><a v-if="download?.turn_id === record.value.turn_id" class="followup-save" href="#" :download="download.name" :aria-disabled="locked" :tabindex="locked ? -1 : 0" @click.prevent="savePrepared">{{ transfer?.phase === 'requested' ? reader.retry : copy.save }} · {{ download.name }}</a></div>
      <FileReceipt v-if="transferOwner === record.value.turn_id" :row="transfer" :locale="locale" cancellable @cancel="cancelTransfer" />
    </article>
    <section v-if="content" ref="reading" tabindex="-1" class="answer" aria-labelledby="followup-answer-title"><h3 id="followup-answer-title">{{ copy.answer }}</h3><details><summary>{{ reader.identity }} · {{ content.turn.turn_id.slice(0, 8) }}</summary><p class="mono">{{ content.turn.turn_id }}</p></details><button v-if="reviewLabel" type="button" :disabled="locked" @click="inspectCitation()">{{ reviewLabel }}</button>
      <p>{{ copy.interpretation }}</p>
      <CitationReader v-if="rendered" :key="content.turn.turn_id" :body="content.content" :locale="locale"
        :language="content.turn.options.output_language" :references="content.turn.binding.native_binding.reference_keys"
        :digest="content.turn.manifest.files.find(file => file.name === 'answer.md').sha256"
        :review="!!reviewLabel && !locked" @inspect="inspectCitation">
        <div v-if="rendered" class="markdown" :lang="content.turn.options.output_language" dir="auto" v-html="rendered"></div>
      </CitationReader><template v-else><p v-if="content.content.length > MAX_MARKDOWN_CHARS">{{ copy.largeContent }}</p><pre class="literal" :lang="content.turn.options.output_language" dir="auto">{{ content.content }}</pre></template></section>
    <div v-if="content" class="answer-context">
      <p>{{ copy.report }} · {{ content.turn.binding.report.report_id }} · {{ output[content.turn.options.output_language] }}</p>
      <p>{{ copy.question }} · {{ contextText(content.turn.options.question) }}</p>
      <details v-if="content.turn.options.question.includes('[[')"><summary>{{ reader.exact }}</summary>
        <p class="mono">{{ content.turn.options.question }}</p>
      </details>
      <button v-if="!selected || !matchesParent(content.turn, selected)" type="button" :disabled="locked" @click="readCitations(content.turn)">{{ labels.original }}</button>
      <h4>{{ labels.evidence }}</h4>
      <p v-if="content.turn.binding.native_binding.reference_keys.some(k => k.startsWith('native:'))" class="native-origin">{{ nativeOriginCopy(locale).guide }}</p>
      <p>{{ labels.warning }}</p>
      <div class="actions">
        <button v-for="kind in ['tools', 'evidence', 'native_evidence']" :key="kind" type="button"
          :disabled="locked" @click="prepareDownload(content.turn, kind)">{{ copy.artifacts[kind] }}</button>
      </div>
    </div>
    <aside v-if="download?.name === 'tool_trace.json'" class="recorded-tools">
      <strong>{{ tools ? (tools.length ? reader.history + ' · ' + tools.length : reader.empty) : reader.unavailable }}</strong>
      <details v-for="(entry, i) in tools" :key="i">
        <summary>#{{ i+1 }} · {{ entry.tool }}</summary>
        <pre class="literal">{{ JSON.stringify(entry.parameters, null, 2) }}</pre>
        <p dir="auto">{{ entry.observation }}</p>
      </details>
    </aside>
    <details v-if="download?.literal"  class="literal-artifact" :open="!!content"><summary>{{ copy.literal }} · {{ download.name }}</summary><pre class="literal">{{ download.literal }}</pre></details>
    <div class="actions"><button class="followup-clear" type="button" @click="clear">{{ copy.clear }}</button></div>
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

.challenge-columns,.challenge-editor{display:grid;gap:16px;min-width:0;align-content:start}
.challenge-context,.challenge-panel{background:var(--canvas);padding:14px;border-radius:6px;min-width:0}
.challenge-panel{max-height:32rem;overflow:auto}
.challenge-panel :focus,.challenge-panel:focus-within{outline:2px solid var(--primary);outline-offset:2px}
.challenge-toggle,.challenge-pin{display:flex;flex-direction:row;align-items:center;gap:12px;min-height:44px;cursor:pointer}
.challenge-pin{align-items:start;border-top:1px solid var(--border);padding:14px 0;font-weight:400}
.challenge-pin span{min-width:0}
.challenge-toggle input,.challenge-pin input{flex:none;min-height:20px;width:20px}
.challenge-pin mark{background:#ffe5a8;color:#322506;font: .875rem/1.6 ui-monospace,monospace}
@media(min-width:900px){.challenge-columns.split{grid-template-columns:1fr 1fr}}
@media(prefers-color-scheme:dark){.connected-followup{--ink:#eef4f5;--muted:#adbec3;--border:#39494e;--surface:#1a2328;--canvas:#12191d;--primary:#9abdfb;color-scheme:dark}.connected-followup .primary{color:#12191d}}
.connected-followup{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere;font:16px/1.5 system-ui,sans-serif}.connected-followup *{box-sizing:border-box}h2{font-size:1.25rem}h3{font-size:1.1rem}h4{font-size:1rem}p{margin:8px 0}fieldset{border:0;margin:0;padding:0;min-width:0;display:grid;gap:12px}label{display:flex;flex-direction:column;gap:6px;min-width:0;font-weight:550}input,textarea,select{width:100%;min-width:0;min-height:44px;padding:10px 12px;border:1px solid var(--control-border,#7b8797);border-radius:5px;color:inherit;background:var(--surface,#fff);font:inherit}textarea{resize:vertical}.actions,.download-controls{display:flex;flex-wrap:wrap;gap:12px;margin-top:16px}button,.followup-save{display:inline-flex;align-items:center;justify-content:center;min-height:44px;max-width:100%;padding:10px 16px;border:1px solid var(--border,#b9c4d2);border-radius:5px;font:inherit;color:var(--primary,#174d96);background:var(--surface,#fff);cursor:pointer;overflow-wrap:anywhere;touch-action:manipulation}.primary{color:white;background:var(--primary,#174d96);border-color:var(--primary,#174d96)}button:disabled,fieldset:disabled{opacity:.65}button:disabled{cursor:default}:is(button,input,textarea,select,a,summary,.feedback):focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}.feedback{border-left:3px solid var(--primary,#174d96);padding:8px 12px}.feedback:empty{display:none}.limitations{color:var(--muted,#526174);font-size:.875rem}.recovery,.history,.turn-record,.answer{border-top:1px solid var(--border,#b9c4d2);margin-top:20px;padding-top:16px;min-width:0}dl{display:grid;gap:4px 16px}dt{font-weight:550}dd{margin:0 0 8px;min-width:0}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}.literal{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:.875rem/1.6 ui-monospace,Consolas,monospace;max-width:100%;padding:12px;background:var(--canvas,#f4f6f9)}summary{min-height:44px;cursor:pointer;padding:10px 0}.markdown{max-width:78ch;line-height:1.7;min-width:0}.markdown :deep(pre){white-space:pre-wrap;overflow-wrap:anywhere}.markdown :deep(table){display:block;overflow-x:auto;max-width:100%}.markdown :deep(a){color:var(--primary,#174d96);overflow-wrap:anywhere}@media(min-width:768px){dl{grid-template-columns:minmax(140px,1fr) minmax(0,3fr)}.download-controls{align-items:end}}@media(max-width:480px){.connected-followup{padding:16px}}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>
