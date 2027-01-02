<script setup>
import { FileReceipt, useDelivery } from './fileDelivery.js'
import { PassagePositions, highlightedParts, passagePositions } from './passageDetails.js'
import { readerCopy } from '../../i18n/evidenceReader.js'
import { mayDeliver } from '../../api/access14.js'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { documentCopy } from '../../i18n/documentEvidence.js'
import { outputCopy } from '../../i18n/outputLanguage.js'
import { originalExtension, originalRequest, prepareSource, sourceRevision, validateSourceResult, validateSourceOriginalResult } from '../../api/sourceLibrary.js'
import { copyFor } from '../../i18n/workbench.js'
import { sourceRevisionRecoveryCopyFor } from '../../i18n/sourceRevisionRecovery.js'
const props = defineProps({ methods: { type: Object, required: true }, connected: Boolean, busy: Boolean, resetVersion: Number, locale: { type: String, default: 'en' }, active: { type: Boolean, default: true } })
const emit = defineEmits(['inspected', 'catalog'])
const reader = computed(() => readerCopy(props.locale))
const fileJob = useDelivery()
const copy = computed(() => copyFor(props.locale).sources)
const recoveryCopy = computed(() => sourceRevisionRecoveryCopyFor(props.locale))
const catalogStatus = ref('')
const savedInWindow = computed(() => windowData.value?.sources.some(item =>
  item.source_revision === receipt.value?.source.source_revision))
const windowData = ref(null), loadedAt = ref(''), inspected = ref(null), receipt = ref(null)
const newerNamesake = computed(() => {
  const source = inspected.value?.source
  return source && windowData.value?.sources.some(row => row.source_name === source.source_name &&
    row.source_revision !== source.source_revision && Date.parse(row.recorded_at) > Date.parse(source.recorded_at))
})
const dateFormat = computed(() => new Intl.DateTimeFormat(props.locale, {
  day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
}))
function localTime(value) {
  const date = Date.parse(value)
  return Number.isFinite(date) ? dateFormat.value.format(date) : value
}
const name = ref(''), draft = ref(''), inputMode = ref('paste'), selectedFile = ref(null), fileInput = ref(null)
const prepared = ref(null), attempt = ref(null), preparing = ref(false), pending = ref(false), message = ref(''), error = ref('')
const inspector = ref(null), excerptPanel = ref(null), activePassage = ref(null)
const recoveryRevision = ref(''), recoveryButton = ref(null)
const docs = computed(() => documentCopy(props.locale))
const ocrLanguage = ref('')
const ocrNames = { eng: 'en', chi_sim: 'zh', msa: 'ms' }
const review = ref(null)
const hasConflict = computed(() => review.value?.pages.some(p =>
  ['duplicate_layer', 'conflicting_layer', 'unreadable', 'refused'].includes(p.kind)))
watch([prepared, ocrLanguage], () => { review.value = null }, { flush: 'sync' })
function inspectPages(page = null) {
  const source = prepared.value
  if (!source || disabled.value || source.payload.format !== 'pdf') return
  const payload = originalRequest(source, ocrLanguage.value || 'eng')
  if (page !== null) {
    payload.retry_page = page
    payload.review_sha256 = review.value.input_sha256
  }
  return read(() => props.methods.review(payload), (result, current) => {
    if (!current() || source !== prepared.value || (ocrLanguage.value || 'eng') !== result.ocr_language) return
    if (page === null) review.value = result
    else if (review.value && result.page_count === review.value.page_count &&
             result.input_sha256 === review.value.input_sha256) review.value.pages.splice(page - 1, 1, result.pages[0])
    else throw { code: 'invalid_reply' }
  })
}
const pageAnalysis = computed(() => originalInfo.value?.analysis || originalInfo.value?.extraction)
const originalRevision = ref(''), originalInfo = ref(null)
const originalField = ref(null)
async function useEdition() {
  if (disabled.value || !inspected.value) return
  originalRevision.value = inspected.value.source.source_revision
  await nextTick()
  originalField.value?.focus()
}
let originalUrl = null, originalAbort = null, originalOperation = null
let generation = 0, inspectorReturnFocus = null, passageReturnFocus = null
let readVersion = 0
watch(() => props.active, active => {
  if (!active) readVersion++
}, { flush: 'sync' })
const disabled = computed(() => !props.connected || props.busy || preparing.value || pending.value)
const points = computed(() => inspected.value ? Array.from(inspected.value.text) : [])
const excerpt = computed(() => activePassage.value ? points.value.slice(activePassage.value.start, activePassage.value.end).join('') : '')
watch(inspected, value => emit('inspected', value), { flush: 'sync' })
const feedback = computed(() => {
  if (preparing.value) return copy.value.preparing
  if (pending.value) return copy.value.working
  if (attempt.value?.uncertain) return copy.value.unknown + (error.value ? ' ' + errorText() : '')
  return error.value ? errorText() : copy.value[message.value] || ''
})
function errorText() {
  if (error.value === 'document_refused') return docs.value.refused
  if (error.value === 'invalid_revision') return recoveryCopy.value.invalid
  if (error.value === 'revision_not_found') return recoveryCopy.value.notFound
  if (error.value === 'source_denied') return copy.value.denied
  if (['source_unavailable', 'unsupported', 'not_found'].includes(error.value)) return error.value === 'not_found' && attempt.value ? copy.value.notFound : copy.value.unavailable
  if (['invalid_request', 'limit_exceeded'].includes(error.value)) return copy.value.invalid
  if (['invalid_reply', 'result_too_large'].includes(error.value)) return copy.value.invalidReply
  if (error.value === 'crypto_unavailable') return copy.value.crypto
  if (error.value === 'cancelled') return copy.value.cancelled
  return copy.value.failed
}
function clearDraft() { name.value = ''; draft.value = ''; selectedFile.value = null; prepared.value = null; if (fileInput.value) fileInput.value.value = '' }
function clearAll() {
  catalogStatus.value = ''
  fileJob.reset()
  emit('catalog', null)
  originalAbort?.abort(); originalAbort = null
  originalOperation = null
  if (originalUrl) URL.revokeObjectURL(originalUrl)
  originalUrl = null; originalRevision.value = ''; originalInfo.value = null; recoveryRevision.value = ''
  generation++; clearDraft(); windowData.value = null; loadedAt.value = ''; inspected.value = null; receipt.value = null
  inputMode.value = 'paste'
  attempt.value = null; activePassage.value = null; preparing.value = false; pending.value = false; error.value = ''; message.value = ''; inspectorReturnFocus = null; passageReturnFocus = null
}
watch(() => [props.connected, props.resetVersion], clearAll, { flush: 'sync' })
watch([name, draft, inputMode, selectedFile], () => { prepared.value = null; if (preparing.value) { generation++; preparing.value = false } })
watch(originalRevision, value => {
  fileJob.reset()
  originalInfo.value = null
  if (originalOperation && value.trim() !== originalOperation.revision) {
    originalOperation.controller.abort()
    originalOperation = null
    generation++
    pending.value = false
  }
}, { flush: 'sync' })
onBeforeUnmount(clearAll)
function fileChanged(event) {
  const files = event.target.files
  selectedFile.value = files?.length === 1 ? files[0] : null
  if (files?.length !== 1) { event.target.value = ''; error.value = 'invalid_request' }
}
async function prepare() {
  if (disabled.value || attempt.value?.uncertain) return
  const epoch = ++generation
  preparing.value = true; prepared.value = null; message.value = ''; error.value = ''
  try {
    if (inputMode.value === 'file' && !selectedFile.value) { error.value = 'invalid_request'; return }
    const data = await prepareSource({ name: name.value, text: draft.value, file: inputMode.value === 'file' ? selectedFile.value : null })
    if (epoch !== generation || !props.connected) return
    prepared.value = data; message.value = 'ready'
  } catch (e) { if (epoch === generation) error.value = e.code || 'invalid_request' }
  finally { if (epoch === generation) preparing.value = false }
}
async function read(action, apply, notFoundCode = 'not_found') {
  if (disabled.value) return
  const epoch = ++generation
  const view = readVersion
  const current = () => epoch === generation && props.connected && view === readVersion
  pending.value = true; message.value = ''; error.value = ''
  try {
    const data = await action()
    if (!current()) return
    await apply(data, current)
  } catch (e) { if (current()) error.value = e?.code === 'not_found' ? notFoundCode : e?.code || 'invalid_reply' }
  finally { if (epoch === generation) pending.value = false }
}
async function publishWindow(data, current) {
  await validateSourceResult('sourceList', data)
  if (!current()) return
  const project = data.sources[0]?.project_id
  const saved = receipt.value?.source
  if (project && (inspected.value && inspected.value.source.project_id !== project ||
      saved && saved.project_id !== project || windowData.value?.sources.some(row => row.project_id !== project))) {
    throw { code: 'invalid_reply' }
  }
  const sources = data.sources.map(source => ({ ...source }))
  const row = sources.find(item => item.source_revision === saved?.source_revision)
  if (row && (row.text_sha256 !== saved.text_sha256 || row.source_name !== saved.source_name)) throw { code: 'invalid_reply' }
  windowData.value = { ...data, sources }
  loadedAt.value = new Date().toISOString()
  catalogStatus.value = saved && !row ? 'outside' : ''
  emit('catalog', sources.map(source => ({ ...source })))
}
function load() {
  return read(() => props.methods.list(), async (data, current) => {
    await publishWindow(data, current)
    if (current()) message.value = 'loaded'
  })
}
// A receipt proves a write, not membership of the latest 20. Never turn
// a failed GET into an uncertain write or add an unlisted preparation input.
async function refreshSaved(epoch) {
  windowData.value = null
  emit('catalog', null)
  if (!props.methods.list) return
  catalogStatus.value = 'refreshing'
  const current = () => epoch === generation && props.connected
  try {
    const data = await props.methods.list()
    if (current()) await publishWindow(data, current)
  } catch (failure) {
    if (!current()) return
    if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(failure?.code)) {
      clearAll()
      error.value = 'source_denied'
    } else {
      catalogStatus.value = 'refreshFailed'
    }
  }
}
async function visitRecent(row, current) {
  if (disabled.value || !current() || row.kind !== 'source' || row.schema_version !== 1 || !row.fingerprint ||
      row.work !== 'completed' || !row.actions.includes('open')) return false
  const revision = sourceRevision(row.operation_id)
  const project = windowData.value?.sources[0]?.project_id || inspected.value?.source.project_id || receipt.value?.source.project_id
  const payload = { source_revision: revision, ...(project ? { project_id: project } : {}) }
  const epoch = ++generation
  pending.value = true
  try {
    const value = await props.methods.get(payload)
    await validateSourceResult('sourceGet', value, payload)
    if (epoch !== generation || !current() || !props.connected || value.source.text_sha256 !== row.fingerprint) return false
    inspectorReturnFocus = recoveryButton.value
    activePassage.value = null
    inspected.value = value
    message.value = 'inspected'
    error.value = ''
    await nextTick()
    if (generation !== epoch || !current()) return false
    inspector.value?.focus()
    return true
  } finally { if (epoch === generation) pending.value = false }
}
defineExpose({ visitRecent })
function inspectRevision() {
  if (disabled.value) return
  let revision
  try { revision = sourceRevision(recoveryRevision.value.trim()) }
  catch { message.value = ''; error.value = 'invalid_revision'; return }
  const known = attempt.value?.source_revision === revision ? attempt.value
    : windowData.value?.sources.find(source => source.source_revision === revision)
  return inspect(known || { source_revision: revision }, null, 'revision_not_found')
}
function inspect(source, event, notFoundCode) {
  if (disabled.value) return
  const project = source.project_id || windowData.value?.sources[0]?.project_id || receipt.value?.source.project_id
  inspectorReturnFocus = event?.currentTarget || recoveryButton.value
  inspected.value = null; activePassage.value = null
  return read(() => props.methods.get({ source_revision: source.source_revision, ...(project ? { project_id: project } : {}) }), async (data, current) => {
    // Project is a consistency check only; server binding remains authoritative.
    if (project && data.source.project_id !== project) throw { code: 'invalid_reply' }
    if (source.text_sha256 && data.source.text_sha256 !== source.text_sha256) throw { code: 'invalid_reply' }
    if (!source.original && source.format === 'text' && source.input_sha256 !== data.source.text_sha256 || source.source_name !== undefined && source.source_name !== data.source.source_name) throw { code: 'invalid_reply' }
    inspected.value = data; message.value = 'inspected'
    // A V1 text view cannot reconcile an original-byte retention attempt.
    if (!attempt.value?.original && attempt.value?.source_revision === data.source.source_revision) attempt.value = { ...attempt.value, uncertain: false }
    await nextTick()
    if (current()) inspector.value?.focus()
  }, notFoundCode)
}
async function retain() {
  if (disabled.value || !prepared.value || attempt.value?.uncertain) return
  const epoch = ++generation, payload = prepared.value.payload
  // Never POST this prepared payload twice. Keep only reconciliation identity.
  attempt.value = { source_revision: payload.source_revision, input_sha256: payload.input_sha256, source_name: payload.source_name, format: payload.format, uncertain: true }
  clearDraft(); receipt.value = null; inspected.value = null; activePassage.value = null
  pending.value = true; message.value = ''; error.value = ''
  try {
    const data = await props.methods.retain(payload)
    if (epoch !== generation || !props.connected) return
    const project = windowData.value?.sources[0]?.project_id
    if (project && data.source.project_id !== project) throw { code: 'invalid_reply' }
    receipt.value = data; attempt.value = { ...attempt.value, uncertain: false, project_id: data.source.project_id, text_sha256: data.source.text_sha256 }; message.value = 'saved'
    await refreshSaved(epoch)
  } catch (e) {
    if (epoch !== generation || !props.connected) return
    error.value = e.code || 'invalid_reply'
    // Even an unreadable receipt can follow a completed mutation. Conservatively
    // reconcile every submitted attempt; do not make a rollback assertion.
  } finally { if (epoch === generation) pending.value = false }
}
async function retainOriginal() {
  if (disabled.value || !prepared.value || !prepared.value.filename || attempt.value?.uncertain) return
  const epoch = ++generation, payload = originalRequest(prepared.value, ocrLanguage.value || (props.methods.review ? 'eng' : ''))
  const project = windowData.value?.sources[0]?.project_id || inspected.value?.source.project_id || receipt.value?.source.project_id || originalInfo.value?.source.project_id
  attempt.value = { source_revision: payload.source_revision, input_sha256: payload.input_sha256,
    source_name: payload.source_name, ...(project ? { project_id: project } : {}), format: payload.format, original: true, uncertain: true }
  clearDraft(); receipt.value = null; inspected.value = null; originalInfo.value = null
  pending.value = true; message.value = ''; error.value = ''
  originalAbort?.abort(); originalAbort = new AbortController()
  const controller = originalAbort
  originalOperation = { controller, revision: payload.source_revision }
  try {
    const data = await props.methods.retainOriginal(payload, { signal: controller.signal })
    if (epoch !== generation || !props.connected || controller.signal.aborted || originalOperation?.controller !== controller) return
    await validateSourceOriginalResult('sourceRetainOriginal', data, payload)
    if (epoch !== generation || !props.connected || controller.signal.aborted || originalOperation?.controller !== controller) return
    if (project && data.source.project_id !== project) throw { code: 'invalid_reply' }
    receipt.value = data; originalRevision.value = payload.source_revision; originalInfo.value = data
    attempt.value = { ...attempt.value, uncertain: false, project_id: data.source.project_id }
    message.value = 'saved'
    await refreshSaved(epoch)
  } catch (e) {
    if (epoch === generation && props.connected) {
      error.value = e.code || 'invalid_reply'
      originalRevision.value = payload.source_revision
      if (['invalid_request', 'limit_exceeded'].includes(e.code)) {
        attempt.value = null
        error.value = 'document_refused'
      }
    }
  }
  finally {
    if (originalOperation?.controller === controller) originalOperation = null
    if (epoch === generation) pending.value = false
  }
}
function originalMetadata() {
  if (disabled.value) return
  const revision = originalRevision.value.trim()
  const project = (attempt.value?.source_revision === revision ? attempt.value.project_id : null)
    || windowData.value?.sources[0]?.project_id || inspected.value?.source.project_id || receipt.value?.source.project_id || originalInfo.value?.source.project_id
  originalAbort?.abort(); originalAbort = new AbortController()
  const controller = originalAbort
  originalOperation = { controller, revision }
  return read(() => props.methods.originalMetadata({ source_revision: revision }, { signal: controller.signal }), async (data, current) => {
    await validateSourceOriginalResult('sourceOriginalMetadata', data, { source_revision: revision, ...(project ? { project_id: project } : {}) })
    if (!current() || controller.signal.aborted || originalOperation?.controller !== controller || originalRevision.value.trim() !== revision) return
    if (attempt.value?.original && attempt.value.source_revision === revision) {
      if (attempt.value.input_sha256 !== data.binary.sha256
        || attempt.value.source_name !== data.source.source_name
        || attempt.value.project_id && attempt.value.project_id !== data.source.project_id) throw { code: 'invalid_reply' }
      attempt.value = { ...attempt.value, uncertain: false, project_id: data.source.project_id }
    }
    originalInfo.value = data; message.value = 'inspected'
  }).finally(() => { if (originalOperation?.controller === controller) originalOperation = null })
}
function originalRead() {
  if (disabled.value || !originalInfo.value) return
  const revision = originalInfo.value.source.source_revision
  const expectedSource = { ...originalInfo.value.source }
  const expectedBinary = { ...originalInfo.value.binary }
  originalAbort?.abort(); originalAbort = new AbortController()
  const controller = originalAbort, signal = controller.signal
  const job = fileJob.begin('fetching', expectedSource.source_name)
  originalOperation = { controller, revision }
  return read(async () => {
    try {
      return await props.methods.originalRead({ source_revision: revision }, { signal })
    } catch (error) { job.fail(error); throw error }
  }, async (data, current) => {
    job.step('checking')
    await validateSourceOriginalResult('sourceOriginalRead', data, { source_revision: revision, project_id: expectedSource.project_id })
    if (!current() || signal.aborted || originalOperation?.controller !== controller || originalRevision.value.trim() !== revision) return
    job.step('authorizing')
    const allowed = await mayDeliver()
    if (!current() || signal.aborted || originalOperation?.controller !== controller || originalRevision.value.trim() !== revision) return
    if (!allowed) { job.finish('denied'); originalInfo.value = null; return }
    if (!originalInfo.value || originalInfo.value.source.source_revision !== revision
      || Object.keys(expectedSource).some(key => data.source[key] !== expectedSource[key] || originalInfo.value.source[key] !== expectedSource[key])
      || data.binary.media_type !== expectedBinary.media_type || data.binary.sha256 !== expectedBinary.sha256 || data.binary.byte_length !== expectedBinary.byte_length
      || originalInfo.value.binary.sha256 !== expectedBinary.sha256 || originalInfo.value.binary.byte_length !== expectedBinary.byte_length) throw { code: 'invalid_reply' }
    const bytes = Uint8Array.from(atob(data.content_base64), c => c.charCodeAt(0))
    if (originalUrl) URL.revokeObjectURL(originalUrl)
    originalUrl = URL.createObjectURL(new Blob([bytes], { type: expectedBinary.media_type }))
    const url = originalUrl
    let handedOff = false
    try {
      const link = document.createElement('a')
      link.href = url; link.download = revision + '.' + originalExtension(expectedBinary.media_type); link.click()
      handedOff = true
      job.finish('requested', { name: link.download, size: bytes.byteLength, sha256: expectedBinary.sha256 })
    } finally {
      if (originalUrl === url) originalUrl = null
      if (handedOff) setTimeout(() => URL.revokeObjectURL(url), 0)
      else URL.revokeObjectURL(url)
    }
  }).finally(() => {
    if (job.current()) job.finish('interrupted')
    if (originalOperation?.controller === controller) originalOperation = null
  })
}
function discard() { if (disabled.value) return; generation++; clearDraft(); message.value = ''; error.value = '' }
const search = ref(''), selectedOnly = ref(false), chosen = ref([]), matches = ref(null)
watch(inspected, () => {
  if (inspected.value && originalRevision.value.trim() !== inspected.value.source.source_revision) {
    originalRevision.value = ''
  }
  search.value = ''; chosen.value = []; selectedOnly.value = false; matches.value = null
}, { flush: 'sync' })
watch([search, selectedOnly, chosen], () => { matches.value = null }, { flush: 'sync', deep: true })
function findPassages() {
  const held = inspected.value
  if (!held || disabled.value || !search.value.trim() || (selectedOnly.value && !chosen.value.length)) return
  const ids = selectedOnly.value ? [...chosen.value] : null
  const s = held.source
  matches.value = null
  const payload = { schema_version: 3, operation: 'passage_search', text: search.value, top_k: 10,
    sources: [{ source_revision: s.source_revision, source_sha256: s.text_sha256, evidence_ids: ids }] }
  return read(() => props.methods.find(payload), (result, current) => {
    if (!current() || inspected.value !== held) return
    const scan = result.sources[0]
    if (result.scope.project_id !== s.project_id || scan.retained_codepoints !== s.codepoint_length ||
        scan.retained_passages !== held.passages.length) throw { code: 'invalid_reply' }
    const rows = result.hits.map(({ rank, citation: c }) => {
      const p = held.passages.find(p => p.evidence_id === c.evidence_id)
      if (!p || c.excerpt_sha256 !== p.excerpt_sha256 || c.start !== p.start || c.end !== p.end ||
          c.declared_page !== p.page || c.source_name !== s.source_name ||
          c.excerpt !== points.value.slice(p.start, p.end).join('')) throw { code: 'invalid_reply' }
      return { rank, passage: p, preview: points.value.slice(p.start, Math.min(p.start + 160, p.end)).join('') }
    })
    matches.value = { rows, scan }
  })
}
const excerpts = computed(() => highlightedParts(excerpt.value, search.value))
const positions = computed(() => passagePositions(inspected.value?.source, activePassage.value, excerpt.value, originalInfo.value))
function viewPositions() {
  if (disabled.value || !inspected.value) return
  originalRevision.value = inspected.value.source.source_revision
  return originalMetadata()
}
async function selectPassage(p, event) { passageReturnFocus = event.currentTarget; activePassage.value = p; await nextTick(); excerptPanel.value?.focus() }
async function closePassage() { activePassage.value = null; await nextTick(); passageReturnFocus?.focus() }
async function closeInspection() {
  inspected.value = null
  activePassage.value = null
  await nextTick()
  const trigger = inspectorReturnFocus?.isConnected && !inspectorReturnFocus.disabled ? inspectorReturnFocus : recoveryButton.value
  trigger?.focus()
}
</script>
<template>
  <section class="source-library" aria-labelledby="sources-title">
    <header><h2 id="sources-title">{{ copy.title }}</h2><p class="help">{{ copy.intro }}</p></header>
    <p v-if="!connected" class="help">{{ copy.disconnected }}</p>
    <div class="source-actions"><button type="button" :disabled="disabled" @click="load">{{ copy.load }}</button></div>
    <p id="source-feedback" class="source-feedback" :class="{ problem: error || attempt?.uncertain }" aria-live="polite" aria-atomic="true">{{ feedback }}</p>
    <div v-if="receipt && (!savedInWindow || catalogStatus)" class="saved-edition" role="status">
      <strong><bdi>{{ receipt.source.source_name }}</bdi></strong>
      <span>{{ recoveryCopy[catalogStatus] || copy.saved }}</span>
      <button v-if="!pending" type="button" :disabled="disabled" @click="inspect(receipt.source, $event)">{{ copy.select }}</button>
    </div>
    <div v-if="windowData || inspected" class="source-reader">
      <div v-if="windowData" class="source-window">
        <h3>{{ copy.window }}</h3>
        <p>{{ copy.current }} <time :datetime="loadedAt" :title="loadedAt">{{ localTime(loadedAt) }}</time></p>
        <p class="help">{{ copy.stale }}</p>
        <p v-if="windowData.has_more" class="notice">{{ copy.more }}</p><p v-if="!windowData.sources.length && !receipt">{{ copy.empty }}</p>
        <ul class="source-list"><li v-for="source in windowData.sources" :key="source.source_revision">
          <button type="button" :disabled="disabled"
            :aria-current="(inspected || receipt)?.source.source_revision === source.source_revision ? 'true' : undefined"
            @click="inspect(source, $event)">{{ copy.select }}: <bdi>{{ source.source_name }}</bdi></button>
          <details><summary>{{ reader.edition }} · <bdi>{{ source.source_revision.slice(0, 8) }}</bdi> ·
            <time :datetime="source.recorded_at" :title="source.recorded_at">{{ localTime(source.recorded_at) }}</time>
          </summary>
          <dl><dt>{{ copy.revision }}</dt><dd class="mono">{{ source.source_revision }}</dd><dt>{{ copy.digest }}</dt><dd class="mono">{{ source.text_sha256 }}</dd><dt>{{ copy.bytes }}</dt><dd>{{ source.byte_length }}</dd><dt>{{ copy.codepoints }}</dt><dd>{{ source.codepoint_length }}</dd><dt>{{ copy.recorded }}</dt><dd><time>{{ source.recorded_at }}</time></dd></dl></details>
        </li></ul>
      </div>
      <article v-if="inspected" id="source-inspector" ref="inspector" class="source-inspector" tabindex="-1" aria-labelledby="source-inspector-title" @keydown.esc.stop.prevent="closeInspection">
        <h3 id="source-inspector-title"><bdi>{{ inspected.source.source_name }}</bdi></h3>
        <p class="edition-line">{{ reader.edition }} <bdi>{{ inspected.source.source_revision.slice(0, 8) }}</bdi> · {{ copy.recorded }}
          <time :datetime="inspected.source.recorded_at" :title="inspected.source.recorded_at">{{ localTime(inspected.source.recorded_at) }}</time>
        </p>
        <p v-if="newerNamesake" class="edition-warning">{{ recoveryCopy.newerName }}</p>
        <p class="help">{{ recoveryCopy.editionDates }}</p>
        <details :key="inspected.source.source_revision" class="edition-details"><summary>{{ copy.revision }} · {{ inspected.source.source_revision.slice(0, 8) }}</summary>
          <p class="mono">{{ inspected.source.source_revision }}</p><p class="notice">{{ copy.v1ViewNotice }}</p><p>{{ copy.noGraph }}</p>
          <dl><dt>{{ copy.digest }}</dt><dd class="mono">{{ inspected.source.text_sha256 }}</dd>
            <dt>{{ copy.recorded }}</dt><dd>{{ inspected.source.recorded_at }}</dd></dl>
        </details>
        <div v-if="methods.originalMetadata" class="edition-actions">
          <button type="button" :disabled="disabled" aria-controls="source-original-revision" @click="useEdition">{{ reader.useEdition }}</button>
        </div>
        <form v-if="methods.find && inspected.passages.length" @submit.prevent="findPassages" class="passage-search">
          <fieldset :disabled="disabled">
            <legend>{{ docs.search }}</legend>
            <p class="search-boundary">{{ recoveryCopy.editionScope }}</p>
            <label>{{ docs.query }}<input v-model="search" required maxlength="2000" autocomplete="off"></label>
            <label>{{ docs.scope }}
              <select v-model="selectedOnly"><option :value="false">{{ docs.whole }}</option><option :value="true">{{ docs.chosen }}</option></select>
            </label>
            <div v-if="selectedOnly" class="scope-list">
              <label v-for="(p, i) in inspected.passages" :key="p.evidence_id">
                <input v-model="chosen" type="checkbox" :value="p.evidence_id">
                {{ p.page ? copy.page + ' ' + p.page : '#' + (i + 1) }} · {{ p.start }}–{{ p.end }}
              </label>
            </div>
            <p v-if="selectedOnly && !chosen.length" id="passage-selection-help" class="help">{{ recoveryCopy.choosePassages }}</p>
            <button type="submit" :disabled="!search.trim() || (selectedOnly && !chosen.length)"
              :aria-describedby="selectedOnly && !chosen.length ? 'passage-selection-help' : undefined">{{ docs.run }}</button>
          </fieldset>
          <div role="status" aria-live="polite">
            <p v-if="matches">{{ docs.results }} {{ docs.count }} {{ matches.scan.admitted_passages }} / {{ matches.scan.retained_passages }} ·
              {{ docs.missing }} {{ matches.scan.retained_passages - matches.scan.admitted_passages }}
              <strong v-if="matches.scan.uncovered_codepoints">{{ docs.partial }}</strong>
              <span v-if="!matches.rows.length" class="no-match">{{ docs.empty }}</span>
            </p>
          </div>
          <ol v-if="matches">
            <li v-for="row in matches.rows" :key="row.passage.evidence_id">
              <button type="button" :disabled="disabled" @click="selectPassage(row.passage, $event)">
                {{ docs.open }} <span v-if="row.passage.page">· {{ copy.page }} {{ row.passage.page }}</span>
                · {{ row.passage.start }}–{{ row.passage.end }}
              </button>
              <p>{{ row.preview }}</p>
            </li>
          </ol>
        </form>
        <details><summary>{{ copy.exact }} </summary><pre class="exact-text">{{ inspected.text }}</pre></details>
        <h4>{{ copy.passages }}</h4><p v-if="!inspected.passages.length">{{ copy.noPassages }}</p><ol><li v-for="p in inspected.passages" :key="p.evidence_id"><button type="button" :aria-expanded="activePassage?.evidence_id === p.evidence_id" aria-controls="source-excerpt" @click="selectPassage(p, $event)"><span v-if="p.page !== null">{{ copy.page }} {{ p.page }} · </span>{{ p.start }}–{{ p.end }} · <span class="passage-id">{{ p.evidence_id }}</span></button></li></ol>
        <div v-if="activePassage" id="source-excerpt" ref="excerptPanel" class="source-excerpt" tabindex="-1" @keydown.esc.stop.prevent="closePassage">
          <h4>{{ inspected.source.source_name }} · {{ reader.edition }} {{ inspected.source.source_revision.slice(0, 8) }}
            <span v-if="activePassage.page"> · {{ copy.page }} {{ activePassage.page }}</span>
          </h4>
          <pre class="excerpt-text"><template v-for="(part, i) in excerpts" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template></pre>
          <PassagePositions :positions="positions" :locale="locale" />
          <button v-if="methods.originalMetadata && originalInfo?.source.source_revision !== inspected.source.source_revision"
            type="button" :disabled="disabled" @click="viewPositions">{{ reader.positions }}</button>
          <details open><summary>{{ reader.exact }}</summary><dl><dt>{{ copy.evidence }}</dt><dd class="mono">{{ activePassage.evidence_id }}</dd><dt>{{ copy.offsets }}</dt><dd>{{ activePassage.start }}–{{ activePassage.end }}</dd><dt>{{ copy.page }}</dt><dd>{{ activePassage.page ?? copy.unknownLayout }}</dd><dt>{{ copy.excerptDigest }}</dt><dd class="mono">{{ activePassage.excerpt_sha256 }}</dd></dl></details><button type="button" @click="closePassage">{{ copy.close }}</button></div>
        <button type="button" @click="closeInspection">{{ copy.close }}</button>
      </article>
    </div>
    <div class="source-form original-file" role="group" aria-labelledby="source-original-title">
      <h3 id="source-original-title">{{ copy.originalTitle }}</h3>
      <p id="source-original-help" class="help">{{ copy.originalNotice }}</p>
      <p v-if="inspected && originalRevision.trim() === inspected.source.source_revision" class="edition-line">
        <bdi>{{ inspected.source.source_name }}</bdi> · {{ reader.edition }} {{ inspected.source.source_revision.slice(0, 8) }}
      </p>
      <label for="source-original-revision">{{ copy.revision }}
        <input id="source-original-revision" ref="originalField" v-model="originalRevision"
          autocomplete="off" spellcheck="false" aria-describedby="source-original-help source-feedback">
      </label>
      <div class="source-actions">
        <button type="button" :disabled="disabled || !methods.originalMetadata" @click="originalMetadata">{{ copy.originalLookup }}</button>
        <button v-if="originalInfo" class="primary" type="button" :disabled="disabled || !methods.originalRead"
          @click="originalRead">{{ copy.originalDownload }}</button>
      </div>
      <dl v-if="originalInfo" aria-live="polite">
        <dt>{{ copy.name }}</dt><dd><bdi>{{ originalInfo.source.source_name }}</bdi></dd>
        <dt>{{ copy.recorded }}</dt><dd><time :datetime="originalInfo.source.recorded_at">{{ localTime(originalInfo.source.recorded_at) }}</time></dd>
        <dt>{{ copy.inputDigest }}</dt><dd class="mono"><details><summary>SHA-256 · {{ originalInfo.binary.sha256.slice(0, 12) }}…</summary>{{ originalInfo.binary.sha256 }}</details></dd>
        <dt>{{ copy.bytes }}</dt><dd>{{ originalInfo.binary.byte_length }}</dd>
      </dl>
    </div>
    <FileReceipt :row="fileJob.receipt.value" :locale="locale" />
    <form class="source-form" @submit.prevent="prepare">
      <fieldset aria-describedby="source-feedback source-file-help" :disabled="disabled || !!attempt?.uncertain"><legend>{{ copy.input }}</legend>
        <label for="source-name">{{ copy.name }}<input id="source-name" v-model="name" required autocomplete="off" spellcheck="false"></label>
        <div class="choices"><label><input v-model="inputMode" type="radio" value="paste">{{ copy.paste }}</label><label><input v-model="inputMode" type="radio" value="file">{{ copy.file }}</label></div>
        <label v-if="inputMode === 'paste'" for="source-text">{{ copy.text }}<textarea id="source-text" v-model="draft" rows="5" required spellcheck="false"></textarea></label>
        <label v-else for="source-file">{{ copy.choose }}<input id="source-file" ref="fileInput" type="file" accept=".txt,.md,.docx,.pdf" required aria-describedby="source-file-help" @change="fileChanged"></label>
        <p id="source-file-help" class="help">{{ copy.originalFileHint }}</p><button type="submit">{{ copy.prepare }}</button>
      </fieldset>
    </form>
    <form class="source-form source-revision-recovery" @submit.prevent="inspectRevision">
      <fieldset :disabled="disabled">
        <legend>{{ recoveryCopy.title }}</legend>
        <label for="source-inspect-revision">{{ copy.revision }}
          <input id="source-inspect-revision" v-model="recoveryRevision" autocomplete="off" spellcheck="false" required aria-describedby="source-revision-help source-feedback">
        </label>
        <p id="source-revision-help" class="help">{{ recoveryCopy.hint }}</p>
        <button id="source-revision-inspect" ref="recoveryButton" type="submit">{{ copy.select }}</button>
      </fieldset>
    </form>
    <div v-if="prepared" class="prepared"><p v-if="prepared.payload.format === 'pdf'" class="notice">{{ copy.pdfPrepare }}</p><h3>{{ copy.prepared }}</h3><dl><dt>{{ copy.name }}</dt><dd>{{ prepared.payload.source_name }}</dd><template v-if="prepared.filename"><dt>{{ copy.filename }}</dt><dd>{{ prepared.filename }}</dd></template><dt>{{ copy.format }}</dt><dd>{{ prepared.payload.format }}</dd><dt>{{ copy.bytes }}</dt><dd>{{ prepared.inputBytes }}</dd><dt>{{ copy.codepoints }}</dt><dd>{{ prepared.codepoints ?? copy.unknownLayout }}</dd><dt>{{ copy.inputDigest }}</dt><dd class="mono">{{ prepared.payload.input_sha256 }}</dd><dt>{{ copy.revision }}</dt><dd class="mono">{{ prepared.payload.source_revision }}</dd></dl><button class="primary" type="button" :disabled="disabled || hasConflict" @click="retain">{{ copy.retain }}</button>
      <label v-if="prepared.payload.format === 'pdf'" for="source-language">{{ docs.language }}
        <select id="source-language" v-model="ocrLanguage" :disabled="disabled">
          <option value="">{{ docs.automatic }}</option><option value="eng" lang="en">English</option>
          <option value="chi_sim" lang="zh-Hans">简体中文</option><option value="msa" lang="ms">Bahasa Melayu</option>
        </select>
      </label>
      <button v-if="prepared.payload.format === 'pdf' && methods.review" type="button" :disabled="disabled" @click="inspectPages()">{{ docs.check }}</button>
      <section v-if="review" class="analysis">
        <h4><span role="status">{{ docs.review }} · {{ review.page_count }}</span></h4>
        <p v-if="hasConflict" role="alert">{{ docs.conflict }}</p>
        <details v-for="p in review.pages" :key="p.page">
          <summary>{{ copy.page }} {{ p.page }} · {{ p.kind === 'refused' ? docs.unsupportedPage : docs[p.kind] }}</summary>
          <p v-if="p.ocr_text" class="help">{{ docs.verifyScan }}</p>
          <h5>{{ docs.text }}</h5><pre class="exact-text">{{ p.native_text || '—' }}</pre>
          <h5>OCR</h5><pre class="exact-text">{{ p.ocr_text || '—' }}</pre>
          <button type="button" :disabled="disabled" @click="inspectPages(p.page)">{{ docs.retry }} · {{ p.page }}</button>
        </details>
      </section>
      <button v-if="prepared.filename" type="button" :disabled="disabled || hasConflict || !methods.retainOriginal" @click="retainOriginal">{{ prepared.payload.format === 'pdf' ? copy.originalRetain : docs.store }}</button>
    </div>
    <p v-if="attempt?.uncertain && attempt.original" role="status">{{ docs.unknown }} {{ attempt.source_revision }}</p>
    <details v-if="pageAnalysis?.page_analysis?.length || originalInfo?.blocks?.length" class="analysis">
      <summary>{{ docs.review }} · {{ originalInfo.source.source_name }} · {{ originalInfo.source.source_revision.slice(0, 8) }}</summary>
      <p class="mono">{{ originalInfo.source.source_revision }}</p>
      <p v-if="pageAnalysis?.ocr_profile">{{ outputCopy(locale)[ocrNames[pageAnalysis.ocr_profile.language]] ?? pageAnalysis.ocr_profile.language }} · {{ pageAnalysis.ocr_profile.engine }} · {{ pageAnalysis.ocr_profile.dpi }} DPI</p>
      <p v-if="pageAnalysis?.ocr_profile" class="help">{{ docs.verifyScan }}</p>
      <ol v-if="pageAnalysis?.page_analysis">
        <li v-for="page in pageAnalysis.page_analysis" :key="page.page">
          {{ copy.page }} {{ page.page }} · {{ docs[page.kind] }} · {{ docs[page.layout] }} · {{ page.rotation }}°
          <span v-if="page.regions.length">{{ docs.ranges }} {{ page.regions.map(r => r.start + '–' + r.end).join(', ') }}</span>
        </li>
      </ol>
      <ol v-else><li v-for="b in originalInfo.blocks" :key="b.ordinal">
        {{ b.ordinal + 1 }} · {{ b.start }}–{{ b.end }}
        <span v-if="b.kind === 'table_cell'">{{ docs.cells }} · {{ b.table + 1 }} / {{ b.row + 1 }} / {{ b.cell + 1 }}</span>
      </li></ol>
    </details>
    <div class="source-actions"><button type="button" :disabled="disabled" @click="discard">{{ copy.discard }}</button></div>
    <div v-if="attempt" class="attempt"><h3>{{ attempt.uncertain ? copy.uncertain : copy.revision }}</h3><p>{{ attempt.source_name }}</p><dl><dt>{{ copy.revision }}</dt><dd class="mono">{{ attempt.source_revision }}</dd><dt>{{ copy.inputDigest }}</dt><dd class="mono">{{ attempt.input_sha256 }}</dd></dl><button type="button" :disabled="disabled" @click="inspect(attempt, $event)">{{ copy.inspectAttempt }}</button></div>
    <article v-if="receipt" class="receipt"><h3>{{ copy.receipt }}</h3><p>{{ receipt.source.source_name }}</p><dl><dt>{{ copy.revision }}</dt><dd class="mono">{{ receipt.source.source_revision }}</dd><dt>{{ copy.digest }}</dt><dd class="mono">{{ receipt.source.text_sha256 }}</dd><dt>{{ copy.bytes }}</dt><dd>{{ receipt.source.byte_length }}</dd><dt>{{ copy.codepoints }}</dt><dd>{{ receipt.source.codepoint_length }}</dd><dt>{{ copy.recorded }}</dt><dd><time>{{ receipt.source.recorded_at }}</time></dd></dl><p class="notice">{{ receipt.binary_retained ? docs.saved : copy.flags }}</p><p>{{ copy.noGraph }}</p><h4>{{ copy.extraction }}</h4><p>{{ receipt.binary_retained && receipt.extraction.format === 'pdf' ? (receipt.extraction.ocr_performed ? copy.originalOcrExtraction : copy.originalExtraction) : receipt.extraction.format === 'pdf' ? copy.pdfExtraction : receipt.extraction.format === 'docx' ? copy.docxExtraction : copy.textExtraction }}</p><dl><dt>{{ copy.format }}</dt><dd>{{ receipt.extraction.format }}</dd><dt>{{ copy.inputDigest }}</dt><dd class="mono">{{ receipt.extraction.input_sha256 }}</dd></dl>
      <details v-if="receipt.extraction.blocks"><summary>{{ copy.blocks }} ({{ receipt.extraction.blocks.length }})</summary><ol><li v-for="block in receipt.extraction.blocks" :key="block.ordinal">{{ block.ordinal }} · {{ block.kind }} · {{ block.start }}–{{ block.end }}</li></ol></details>
      <div v-if="receipt.extraction.format === 'pdf'" class="pdf-summary"><dl><dt>{{ copy.pages }}</dt><dd>{{ receipt.extraction.page_count }}</dd><dt>{{ copy.emptyPages }}</dt><dd>{{ receipt.extraction.empty_page_count }}</dd><dt>{{ copy.pagePassages }}</dt><dd>{{ receipt.extraction.declared_passage_count }}</dd></dl><p>{{ copy.pdfEligibility }}</p><details><summary>{{ copy.pageDeclarations }}</summary><ol><li v-for="page in receipt.extraction.pages" :key="page.page">{{ copy.page }} {{ page.page }} · {{ page.start }}–{{ page.end }} · {{ page.empty ? copy.emptyPage : copy.textPage }}</li></ol></details></div><h4>{{ copy.passages }}</h4><ol><li v-for="p in receipt.passages" :key="p.evidence_id"><span v-if="p.page !== null">{{ copy.page }} {{ p.page }} · </span><span class="mono">{{ p.evidence_id }}</span> · {{ p.start }}–{{ p.end }}<p class="mono">{{ p.excerpt_sha256 }}</p></li></ol>
    </article>
  </section>
</template>
<style scoped>
.excerpt-text mark { color:#302307; background:#fce7a5; font-weight:650; }
.source-excerpt { overflow-wrap:anywhere; }
.passage-id { display:inline-block; vertical-align:bottom; max-width:10ch; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.source-excerpt .excerpt-text { font:1.075rem/1.65 system-ui,sans-serif; max-width:70ch; }

.passage-search fieldset{display:grid;gap:.75rem;min-width:0;padding:1rem;border:1px solid var(--border)}
.passage-search label{display:flex;align-items:center;flex-wrap:wrap;gap:.5rem}
.passage-search input,.passage-search select{min-width:0;max-width:100%;padding:.5rem;background:var(--surface);color:inherit;font:inherit}
.scope-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(13rem,100%),1fr));max-height:14rem;overflow:auto}
.passage-search fieldset>label{align-items:stretch}
.passage-search select{min-height:44px;border:1px solid var(--control-border);border-radius:5px}
.passage-search .scope-list label{flex-flow:row nowrap;align-items:center;min-height:44px;padding:.375rem .5rem;border-block-end:1px solid var(--border);cursor:pointer;font-weight:500;font-size:.9rem;font-variant-numeric:tabular-nums}
.passage-search .scope-list label:focus-within{outline:2px solid var(--primary);outline-offset:-2px}
.passage-search .scope-list input[type=checkbox]{flex:0 0 20px;width:20px;height:20px;min-height:20px;margin:0;padding:0;accent-color:var(--primary)}
.no-match{display:block;margin-top:.5rem;font-weight:600}
.analysis{background:var(--surface);border-inline-start:3px solid currentColor;padding:1rem;overflow-wrap:anywhere}
.analysis summary{cursor:pointer;font-weight:600}
#source-language{padding:.5rem;max-width:100%;font:inherit;color:inherit;background:var(--surface)}
.source-library{background:var(--surface);color:var(--ink);padding:24px;border:1px solid var(--border);border-radius:8px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere}.source-library *{box-sizing:border-box}h2{font-size:1.25rem;margin:0 0 12px}h3{font-size:1.1rem;margin:16px 0 8px}h4{font-size:1rem}p{margin:8px 0}.help{color:var(--muted);font-size:.875rem}.source-actions{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}.source-feedback{min-height:24px}.source-form,.prepared,.attempt,.receipt,.source-inspector{margin-top:20px;padding-top:20px;border-top:1px solid var(--border)}fieldset{padding:0;margin:0;border:0;min-width:0}legend{color:var(--muted)}label{display:flex;flex-direction:column;gap:6px;font-weight:550;min-width:0}input,textarea{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--control-border);border-radius:5px;padding:10px 12px;min-height:44px;width:100%;min-width:0}textarea{resize:vertical}button{font:inherit;font-weight:550;min-height:44px;max-width:100%;padding:10px 16px;border:1px solid var(--control-border);border-radius:5px;color:var(--primary);background:var(--surface);cursor:pointer;overflow-wrap:anywhere;touch-action:manipulation}.primary{background:var(--primary);color:var(--surface)}button:disabled{opacity:.65;cursor:default}button:hover:not(:disabled),button:active:not(:disabled){filter:brightness(.92)}button:focus-visible,input:focus-visible,textarea:focus-visible,summary:focus-visible,.source-inspector:focus,.source-excerpt:focus{outline:3px solid var(--primary);outline-offset:3px}.choices{display:flex;flex-wrap:wrap;gap:16px;margin:16px 0}.choices label{flex-direction:row;align-items:center;min-height:44px}.choices input{width:20px;min-height:20px}.source-list{list-style:none;padding:0;display:grid;gap:16px}.source-list li{padding:16px;border:1px solid var(--border);border-radius:5px;min-width:0}dl{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;margin:12px 0}dt{font-weight:600;color:var(--muted)}dd{margin:0 0 8px;min-width:0}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}.notice{border-left:3px solid var(--accent);padding:8px 12px}.exact-text,.excerpt-text{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;max-width:100%;font:inherit;line-height:1.6}.source-excerpt{padding:16px;background:var(--canvas);margin:16px 0}summary{cursor:pointer;min-height:44px;padding:10px 0}ol{padding-left:24px}li{margin-bottom:8px}@media(min-width:768px){dl{grid-template-columns:minmax(120px,1fr) minmax(0,3fr);gap:8px 16px}.source-list{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:480px){.source-library{padding:16px}}@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
.saved-edition {display:flex;align-items:center;flex-wrap:wrap;gap:.5rem 1rem;padding:1rem;color:var(--text);background:var(--canvas);border-inline-start:3px solid var(--primary);border-radius:8px;overflow-wrap:anywhere}
.saved-edition button {margin-inline-start:auto}
.source-inspector .edition-line,.search-boundary {font-size:.925rem;line-height:1.5;color:var(--muted);margin:.25rem 0 .65rem}
.source-inspector .edition-details summary {font-size:.9rem;color:var(--primary)}
.edition-warning {padding:.6rem .8rem;border-inline-start:3px solid var(--accent);background:var(--canvas);font-size:.95rem}
.original-file {scroll-margin-block:1rem}
.source-window .source-list {gap:.5rem;grid-template-columns:minmax(0,1fr)}
.source-window .source-list li {margin:0;padding:.4rem .6rem;border-radius:10px}
.source-window .source-list li:has([aria-current="true"]) {border-color:var(--primary);box-shadow:inset 3px 0 var(--primary)}
.source-window .source-list button {text-align:start;width:100%;border-color:transparent;background:transparent;line-height:1.45;padding:.5rem;font-weight:600}
.source-window .source-list summary {font-size:.85rem;padding:.5rem;color:var(--muted)}
.source-window .source-list .mono {overflow-wrap:anywhere}
.source-window .source-list dl {grid-template-columns:minmax(0,1fr)}
</style>
