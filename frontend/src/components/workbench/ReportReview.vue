<script setup>
import { readerCopy } from '../../i18n/evidenceReader.js'
import { citedClaim, compactReference } from './citationReader.js'
import { locatePassage, PassagePositions } from './passageDetails.js'
import { FileReceipt, useDelivery, byteDigest, accessDenied } from './fileDelivery.js'
import { allowanceCopy } from '../../i18n/allowance.js'
import { draftLanguage, outputCopy, outputLanguages as languages } from '../../i18n/outputLanguage.js'
import { mayDeliver } from '../../api/access14.js'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { reportReviewCopy } from '../../i18n/reportReview.js'
import { reviewDetails } from '../../utils/nativeOrigin.js'
import { nativeOriginCopy } from '../../i18n/nativeOrigin.js'

const props = defineProps({
  review: { type: Function, required: true }, target: Object, sourceMethods: Object, graphId: String,
  connected: Boolean, locale: { type: String, default: 'en' }, reset: Number,
})
const emit = defineEmits(['open-original'])
const t = computed(() => reportReviewCopy(props.locale))
const reader = computed(() => readerCopy(props.locale))
const fileJob = useDelivery()
const highlight = shallowRef(null)
const detached = ref(false)
const output = computed(() => outputCopy(props.locale))
// Older records can lack a language field. Only attribute a language when
// returned explicitly or known from the same verified operation and digest.
const generated = new Map()
function savedLanguage(data) {
  if (Object.hasOwn(languages, data?.language)) return data.language
  const saved = generated.get(data?.target?.operation_id)
  return saved && saved.digest === data.digest ? saved.language : undefined
}
const choices = ['supported', 'contradicted', 'insufficient']
const uuid = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i
const asReview = operation_id => ({ kind: 'review', operation_id })
const actionLabel = kind => ({ report: t.value.report, challenge: t.value.challenge, revision: t.value.revisionAction })[kind]
const text = value => typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value)
const caption = code => Object.hasOwn(t.value, code) ? t.value[code] : code
const snapshot = data => JSON.parse(JSON.stringify(data))
const pending = ref(false), notice = ref(''), busy = computed(() => !props.connected || pending.value)
const catalogue = shallowRef(null), record = ref(''), documentData = shallowRef(null), comparison = shallowRef(null)
const search = ref(''), section = ref(''), filter = ref('all'), selection = ref('')
const verdict = ref(''), reason = ref(''), ratings = ref({}), editing = ref(false)
const mode = ref(''), question = ref(''), language = ref('en'), pins = ref([]), investigation = ref('')
const plan = shallowRef(null), uncertain = ref('')
const starting = ref(false), cancelling = ref(false)
const allEvidence = ref(null)
const heading = ref(null), list = ref(null), detail = ref(null), editor = ref(null), feedback = ref(null)
const prompt = ref(null), comparisonHeading = ref(null), fullText = ref(null), anchor = ref(null)
let epoch = 0, saveId = '', planId = ''

const claims = computed(() => documentData.value?.claims ?? [])
const claim = computed(() => claims.value.find(item => item.id === selection.value))
const sections = computed(() => [...new Set(claims.value.map(item => item.section))])
const evidence = computed(() => new Map(documentData.value?.evidence.map(item => [item.id, item])))
const origins = computed(() => {
  const copy = nativeOriginCopy(props.locale)
  const labels = new Map()
  for (const item of evidence.value.values()) {
    const details = reviewDetails(item)
    if (!details?.origin) continue
    const facts = []
    if (details.posts) {
      facts.push(item.platform === 'twitter' ? 'Twitter' : 'Reddit', `${copy.offset} ${item.index}`)
      if (details.posts.reposted) facts.push(`${copy.reposted} ${details.posts.reposted}`)
      facts.push(`${copy.created} ${details.posts.created}`)
    }
    labels.set(item.id, { label: copy[details.origin], facts: facts.join(' · ') })
  }
  return labels
})
const extraRefs = ref([])
const otherRefs = computed(() => documentData.value?.evidence.filter(item => !claim.value?.refs.includes(item.id)) ?? [])
const fixedScope = computed(() => mode.value === 'challenge' && !!documentData.value?.investigation_ids.length)
const parent = computed(() => documentData.value?.previous_target ||
  (documentData.value?.parent_id ? asReview(documentData.value.parent_id) : null))
const histories = computed(() => {
  const groups = new Map()
  for (const item of documentData.value?.history ?? []) {
    if (!groups.has(item.claim_id)) groups.set(item.claim_id, [])
    groups.get(item.claim_id).push(item)
  }
  return groups
})
const history = computed(() => histories.value.get(selection.value) || [])
const previous = computed(() => history.value.at(-1))
const priorRefs = row => row?.binding?.refs ?? row?.refs ?? []
const referenceIds = computed(() => [...new Set([...(claim.value?.refs ?? []), ...extraRefs.value])])
const references = computed(() => referenceIds.value.map(id => evidence.value.get(id)))
const rating = item => histories.value.get(item.id)?.at(-1)?.verdict || 'unreviewed'
const annotations = item => item.binding?.ref_verdicts ?? item.ref_verdicts ?? {}
const disputed = item => {
  const head = histories.value.get(item.id)?.at(-1)
  return head?.verdict === 'contradicted' || Object.values(annotations(head || {})).includes('contradicted')
}
const compact = item => compactReference(item, reader.value)
const opposition = computed(() => {
  const marked = annotations(previous.value || {})
  return [...new Set([...priorRefs(previous.value), ...referenceIds.value])]
    .filter(id => marked[id] === 'contradicted' || ratings.value[id] === 'contradicted')
    .map(id => ({ ref: evidence.value.get(id), saved: marked[id] === 'contradicted' }))
})
const legacy = computed(() => documentData.value?.limitations?.includes('legacy_scope'))
const toolCount = computed(() => {
  const tools = documentData.value?.tools
  if (!Array.isArray(tools) || (legacy.value && !tools.length)) return reader.value.unavailable
  return tools.length || reader.value.empty
})
const calculationCount = computed(() => {
  const calculations = documentData.value?.calculations
  return Array.isArray(calculations) && (!legacy.value || calculations.length) ? calculations.length : reader.value.unknown
})
watch([documentData, selection], () => {
  highlight.value = null
  detached.value = false
}, { flush: 'sync' })
watch(documentData, fileJob.reset, { flush: 'sync' })
function pinpoint(item) {
  action(async active => {
    highlight.value = null
    try {
      const positions = await locatePassage(item, props.sourceMethods, active)
      if (active()) highlight.value = { id: item.id, positions }
    } catch (error) {
      if (accessDenied(error)) throw error
      if (active()) highlight.value = { id: item.id, failed: true }
    }
  })
}
const visible = computed(() => claims.value.map((item, index) => ({ item, index })).filter(({ item }) =>
  (!section.value || String(item.section) === section.value) && item.text.includes(search.value) &&
  (filter.value === 'all' || (filter.value === 'disputed' ? disputed(item) : rating(item) === filter.value))))
const unreviewed = computed(() => claims.value.filter(item => rating(item) === 'unreviewed').length)
const scopeTimes = computed(() => [...new Set((documentData.value?.evidence || [])
  .filter(item => item.effective || item.known)
  .map(item => [t.value.effective + ' ' + (item.effective ?? '—'), t.value.known + ' ' + (item.known ?? '—')].join(' · ')))])
const canInclude = computed(() => uuid.test(investigation.value) && !pins.value.includes(investigation.value.toLowerCase()) && pins.value.length < 8)
const canPlan = computed(() => !!mode.value && !!question.value.trim() && !!pins.value.length && !uncertain.value)
const canSave = computed(() => choices.includes(verdict.value) && (verdict.value === 'insufficient' || referenceIds.value.length) &&
  !!reason.value.trim() && (!previous.value || editing.value))

// Offsets identify an occurrence, including repeated text and non-BMP characters.
const passage = computed(() => {
  const body = documentData.value?.markdown || ''
  if (!claim.value) return { before: body }
  const { start, end, text } = claim.value
  const points = Array.from(body)
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end > points.length ||
      points.slice(start, end).join('') !== text) return { before: body }
  return { before: points.slice(0, start).join(''), match: text, after: points.slice(end).join('') }
})

// Compare occurrences as a multiset so repeated statements stay visible.
function difference(first, second) {
  const counts = new Map()
  const signature = (doc, c) => JSON.stringify([c.text, c.category, c.section,
    c.refs.map(id => doc.evidence.find(e => e.id === id)),
    doc.history?.filter(v => v.claim_id === c.id).at(-1)?.receipt_sha256])
  for (const c of second.claims) {
    const key = signature(second, c)
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  return first.claims.filter(c => {
    const key = signature(first, c)
    const n = counts.get(key) || 0
    if (!n) return true
    counts.set(key, n - 1)
    return false
  })
}
const versions = computed(() => comparison.value ? [
  { data: comparison.value, label: t.value.other, change: t.value.removed, rows: difference(comparison.value, documentData.value) },
  { data: documentData.value, label: t.value.currentVersion, change: t.value.added, rows: difference(documentData.value, comparison.value) },
] : [])

function clearDraft() {
  verdict.value = reason.value = saveId = ''
  ratings.value = {}
  extraRefs.value = []
  editing.value = false
}
function clearPlan() {
  planId = ''
  plan.value = null
}
function closePrompt() {
  clearPlan()
  mode.value = question.value = investigation.value = uncertain.value = ''
  pins.value = []
}
function resetReader() {
  ++epoch
  generated.clear()
  notice.value = record.value = selection.value = search.value = section.value = ''
  pending.value = starting.value = cancelling.value = false
  filter.value = 'all'
  catalogue.value = comparison.value = documentData.value = null
  clearDraft()
  closePrompt()
}
watch([question, language, pins], clearPlan, { deep: true, flush: 'sync' })
watch([verdict, reason, ratings, extraRefs], () => { saveId = '' }, { deep: true, flush: 'sync' })

async function action(work, operation = '') {
  if (busy.value) return
  const turn = ++epoch
  const active = () => turn === epoch && props.connected
  pending.value = true
  notice.value = ''
  try {
    await work(active)
  } catch (error) {
    if (!active()) return
    const code = error?.code
    if (['timeout', 'network_error', 'network', 'transport_failure', 'transport_error'].includes(code) || !code) {
      if (operation === 'start') uncertain.value = record.value = planId
      notice.value = operation === 'start' || operation === 'save' ? 'lost' : 'failed'
    } else if (code === 'busy' || code === 'research_busy') {
      notice.value = 'busy'
    } else if (code === 'invalid_request' || code === 'budget_exceeded') {
      notice.value = 'failed'
      clearPlan()
    } else {
      const stale = ['conflict', 'stale', 'stale_head'].includes(code)
      const id = uncertain.value || documentData.value?.target.operation_id
      resetReader()
      if (stale && id) record.value = id
      notice.value = stale ? 'stale' : 'revoked'
    }
    await nextTick()
    feedback.value?.focus()
  } finally {
    if (active()) pending.value = false
  }
}
function sameTarget(a, b) {
  if (a === b) return true
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b)) return false
  const keys = Object.keys(a)
  return keys.length === Object.keys(b).length && keys.every(key => Object.hasOwn(b, key) && sameTarget(a[key], b[key]))
}
function checkRecord(data, target) {
  if (!sameTarget(data?.target, target) ||
      typeof data.markdown !== 'string' || !Array.isArray(data.claims) || !Array.isArray(data.evidence) ||
      !Array.isArray(data.history)) throw { code: 'invalid_reply' }
  const ids = new Set(data.evidence.map(item => item.id))
  const keys = new Set(data.claims.map(c => c.id))
  if (keys.size !== data.claims.length || ids.size !== data.evidence.length ||
      data.claims.some(c => !Array.isArray(c.refs) || c.refs.some(id => !ids.has(id))) ||
      data.history.some(row => !keys.has(row.claim_id) || priorRefs(row).some(id => !ids.has(id)))) {
    throw { code: 'invalid_reply' }
  }
  return data
}
async function read(target) {
  return checkRecord(await props.review({ operation: 'read', target: snapshot(target) }), target)
}
async function display(data, focus, hint) {
  closePrompt()
  clearDraft()
  section.value = search.value = ''
  filter.value = 'all'
  comparison.value = null
  documentData.value = data
  let remembered
  try { if (data.target_key) remembered = sessionStorage.getItem('reader.' + data.target_key) } catch { /* private window */ }
  selection.value = data.claims.find(item => item.id === (remembered || selection.value))?.id || data.claims[0]?.id || ''
  if (hint) {
    const selected = citedClaim(data, hint)
    selection.value = selected?.id || ''
    detached.value = !selected
  }
  record.value = data.target.kind === 'review' ? data.target.operation_id : ''
  await nextTick()
  if (hint && selection.value) detail.value?.focus()
  else if (focus) {
    list.value?.querySelector('button[aria-pressed="true"]')?.scrollIntoView?.({ block: 'nearest' })
    heading.value?.focus()
  }
}
function reopen(target, focus = true) {
  action(async active => {
    // Navigation hints stay local. Only the exact original target reaches the service.
    const { readerHint, ...identity } = target
    const data = await read(identity)
    if (active()) await display(data, focus, readerHint)
  })
}
function load() {
  action(async active => {
    const data = await props.review({ operation: 'catalogue' })
    if (active()) catalogue.value = data
  })
}
function compare(target) {
  action(async active => {
    const current = await read(documentData.value.target)
    if (!active()) return
    const other = await read(target)
    if (!active()) return
    if (current.digest !== documentData.value.digest) throw { code: 'invalid_reply' }
    documentData.value = current
    comparison.value = other
    clearDraft()
    closePrompt()
    await nextTick()
    comparisonHeading.value?.focus()
  })
}

function compose(kind) {
  closePrompt()
  mode.value = kind
  language.value = draftLanguage(props.locale)
  if (kind !== 'report') pins.value = [...(documentData.value.investigation_ids || [])]
  nextTick(() => prompt.value?.focus())
}
function include() {
  if (!canInclude.value || busy.value) return
  pins.value.push(investigation.value.toLowerCase())
  investigation.value = ''
}
function preview() {
  if (!canPlan.value) return
  action(async active => {
    planId ||= crypto.randomUUID()
    const payload = {
      operation: 'plan', operation_id: planId, kind: mode.value,
      parent: mode.value === 'report' ? null : documentData.value.target,
      claim_id: mode.value === 'report' ? null : claim.value?.id ?? null,
      question: question.value.trim(), language: language.value, investigation_ids: [...pins.value],
    }
    const info = await props.review(snapshot(payload))
    if (!active() || planId !== payload.operation_id) return
    if (!info?.plan_sha256 || !info.model || !Number.isSafeInteger(info.ceiling_microusd) ||
        (info.available_microusd !== null && !Number.isSafeInteger(info.available_microusd))) throw { code: 'invalid_reply' }
    plan.value = { payload, info }
    await nextTick()
    editor.value?.focus()
  })
}
function start() {
  if (!plan.value || !canPlan.value) return
  const { payload, info } = plan.value
  if (info.available_microusd !== null && info.ceiling_microusd > info.available_microusd) return
  action(async active => {
    starting.value = true
    try {
      const data = await props.review(snapshot({ ...payload, operation: 'start', plan_sha256: info.plan_sha256 }))
      if (!active() || planId !== payload.operation_id) return
      checkRecord(data, asReview(planId))
      if (data.language != null && data.language !== payload.language) throw { code: 'invalid_reply' }
      if (data.digest) generated.set(planId, { digest: data.digest, language: payload.language })
      await display(data, true)
    } finally {
      if (active()) starting.value = cancelling.value = false
    }
  }, 'start')
}
async function cancelGeneration() {
  if (!starting.value || cancelling.value) return
  const turn = epoch
  cancelling.value = true
  try {
    const result = await props.review({ operation: 'cancel', operation_id: planId })
    if (turn !== epoch || !starting.value) return
    if (!['uncertain', 'completed', 'refused'].includes(result.status)) throw { code: 'invalid_reply' }
    ++epoch
    starting.value = pending.value = cancelling.value = false
    uncertain.value = record.value = planId
    notice.value = result.status
  } catch (error) {
    if (turn !== epoch || !starting.value) return
    if (['unauthorized', 'origin_denied', 'tombstoned', 'source_denied', 'disconnected'].includes(error?.code)) {
      resetReader()
      notice.value = 'revoked'
    } else {
      notice.value = 'lost'
      cancelling.value = false
    }
  }
}
function save() {
  if (!canSave.value) return
  action(async active => {
    saveId ||= crypto.randomUUID()
    const target = documentData.value.target
    const ref_verdicts = Object.fromEntries(Object.entries(ratings.value)
      .filter(([key,value]) => referenceIds.value.includes(key) && choices.includes(value)))
    const payload = {
      operation: 'save', target, claim_id: selection.value, intent_id: saveId, expected: previous.value?.intent_id ?? null,
      verdict: verdict.value, reason: reason.value.trim(), refs: referenceIds.value, ref_verdicts,
    }
    const updated = await props.review(snapshot(payload))
    if (!active() || saveId !== payload.intent_id) return
    checkRecord(updated, target)
    if (updated.target_key !== documentData.value.target_key || updated.digest !== documentData.value.digest || !updated.history.some(row =>
      row.intent_id === saveId && row.claim_id === selection.value && row.verdict === verdict.value && row.receipt_sha256)) {
      throw { code: 'invalid_reply' }
    }
    closePrompt()
    documentData.value = updated
    clearDraft()
    notice.value = 'savedAssessment'
    await nextTick()
    detail.value?.focus()
  }, 'save')
}
function verifyPackage(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  action(async active => {
    const target = snapshot(documentData.value.target)
    const current = checkRecord(await props.review({ operation: 'export', target }), target)
    if (!active()) return
    // Never follow a supplied target, render file text, or upload local bytes.
    const matches = file.size <= 16 * 1024 * 1024 && current.manifest?.schema_version === 1 &&
      await file.text() === text(current)
    if (active()) notice.value = matches ? 'verifiedFile' : 'invalidFile'
  })
}

function download(json, original = false) {
  action(async active => {
    const target = documentData.value.target
    const name = original ? 'report.md' : json ? 'review.json' : 'review.md'
    const job = fileJob.begin('fetching', name)
    try {
      const data = await props.review({ operation: 'export', target: snapshot(target) })
      if (!active()) return
      checkRecord(data, target)
      if (data.target_key !== documentData.value.target_key || data.digest !== documentData.value.digest ||
          data.history.map(h => h.receipt_sha256).join() !== documentData.value.history.map(h => h.receipt_sha256).join()) {
        throw { code: 'stale' }
      }
      job.step('preparing')
      // Indent every line in Markdown. Report and assessment text must stay inert.
      const literal = s => s.replace(/\r\n?/g, '\n').split('\n').map(line => '    ' + line).join('\n')
      const { markdown, ...metadata } = data
      const body = original ? markdown : json ? text(data) : '# ' + t.value.report + '\n\n' + literal(markdown) +
        '\n\n## ' + t.value.details + '\n\n' + literal(text(metadata)) + '\n'
      const bytes = new TextEncoder().encode(body)
      job.step('checking')
      const sha256 = await byteDigest(bytes)
      if (!active()) return
      job.step('authorizing')
      const allowed = await mayDeliver()
      if (!active() || data.digest !== documentData.value?.digest) return
      if (!allowed) throw { code: 'unauthorized' }
      const url = URL.createObjectURL(new Blob([bytes], { type: json ? 'application/json' : 'text/markdown;charset=utf-8' }))
      try {
        const link = document.createElement('a')
        link.download = name
        link.href = url
        link.click()
        job.finish('requested', { name, size: bytes.byteLength, sha256 })
      } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
    } catch (error) {
      job.fail(error)
      throw error
    }
  })
}

function select(item) {
  if (busy.value) return
  if (selection.value !== item.id) {
    clearDraft()
    closePrompt()
    notice.value = ''
    selection.value = item.id
    const key = documentData.value?.target_key
    try { if (key) sessionStorage.setItem('reader.' + key, item.id) } catch { /* private window */ }
  }
  nextTick(() => detail.value?.focus())
}
function back() {
  const button = list.value?.querySelector('button[aria-pressed="true"]')
  if (button) button.focus()
  else list.value?.focus()
}
function locate(id) {
  allEvidence.value.open = true
  const index = documentData.value.evidence.findIndex(item => item.id === id)
  const entry = allEvidence.value.querySelectorAll('details')[index]
  if (entry) {
    entry.open = true
    entry.querySelector('summary').focus()
  }
}
async function jump() {
  fullText.value.open = true
  await nextTick()
  anchor.value?.focus()
}
watch([() => props.target, () => props.graphId, () => props.reset, () => props.connected], () => {
  resetReader()
  if (props.connected && props.target) reopen(snapshot(props.target), false)
  else if (props.connected) compose('report')
}, { immediate: true, deep: true, flush: 'sync' })
onBeforeUnmount(resetReader)
</script>

<template>
  <section v-if="connected" class="report-review" :lang="locale" :aria-label="t.title">
    <header class="bar">
      <h2>{{ t.title }}</h2>
      <button id="review-load" type="button" :disabled="busy" @click="load">{{ t.loadSaved }}</button>
      <button v-if="documentData" type="button" :disabled="busy" @click="compose('report')">{{ t.newReport }}</button>
    </header>
    <div class="bar records">
      <label v-if="catalogue">{{ t.recent }}
        <select v-model="record" :disabled="busy">
          <option value="">—</option>
          <option v-for="row in catalogue.recent" :key="row.operation_id" :value="row.operation_id">
            {{ actionLabel(row.kind) }} · {{ caption(row.status) }} · {{ row.recorded_at }} · {{ row.operation_id }}
          </option>
        </select>
      </label>
      <label>{{ t.opId }}
        <input id="review-record" v-model.trim="record" :disabled="busy" spellcheck="false" autocomplete="off" maxlength="36">
      </label>
      <button id="review-reopen" type="button" :disabled="busy || (!uuid.test(record) && (record || !props.target))"
        @click="reopen(uuid.test(record) ? asReview(record) : props.target)">{{ t.reopen }}</button>
      <button v-if="documentData" id="review-compare" type="button" :disabled="busy || !uuid.test(record) || record === documentData.target.operation_id"
        @click="compare(asReview(record))">{{ t.compareVersion }}</button>
    </div>
    <p id="review-status" ref="feedback" role="status" aria-live="polite" tabindex="-1">{{ notice ? t[notice] : pending ? t.loading : '' }}</p>

    <article v-if="documentData" id="review-document">
      <h3 ref="heading" tabindex="-1" :lang="savedLanguage(documentData)">{{ documentData.title }}</h3>
      <p v-if="savedLanguage(documentData)">{{ t.language }} · {{ output[savedLanguage(documentData)] }}</p>
      <div class="bar">
        <strong v-if="documentData.target.kind === 'review'">{{ t.completed }}</strong>
        <span>{{ t.coverage }} · {{ claims.length }} {{ t.claims }} · {{ unreviewed }} {{ t.unreviewed }}</span>
        <span v-if="documentData.cost">
          <span v-if="documentData.cost.ceiling_microusd">{{ t.ceiling }} {{ documentData.cost.ceiling_microusd }} μUSD · </span>
          {{ t.calls }} {{ documentData.cost.calls }} · {{ t.held }} {{ documentData.cost.held_microusd }} μUSD ·
          {{ t.estimated }} {{ documentData.cost.estimated_microusd }} μUSD
        </span>
      </div>
      <small v-for="pair in scopeTimes" :key="pair">{{ pair }}</small>
      <details>
        <summary>{{ t.revision }} · {{ documentData.digest?.slice(0, 8) }}</summary>
        <small>{{ documentData.target.operation_id || documentData.target.kind }} · {{ documentData.digest }}</small>
      </details>
      <details>
        <summary>{{ t.scope }} · {{ graphId }}</summary>
        <p class="literal">{{ text(documentData.target) }}</p>
        <small v-if="documentData.receipt_sha256">{{ t.receipt }} · {{ documentData.receipt_sha256 }}</small>
        <small v-if="documentData.cost?.receipts" class="literal">{{ text(documentData.cost.receipts) }}</small>
        <ol><li v-for="id in documentData.investigation_ids" :key="id">{{ id }}</li></ol>
      </details>
      <p v-if="documentData.question" class="literal">{{ documentData.question }}</p>
      <div v-if="parent" class="bar">
        <small>{{ t.parent }} · {{ parent.operation_id || parent.kind }}</small>
        <button type="button" :disabled="busy" @click="reopen(parent)">{{ t.reopen }}</button>
        <button type="button" :disabled="busy" @click="compare(parent)">{{ t.compareVersion }}</button>
      </div>
      <div v-if="documentData.limitations?.length" class="note">
        <strong>{{ t.limitations }}</strong>
        <ul><li v-for="(line,i) in documentData.limitations" :key="i">{{ line === 'legacy_scope' ? t.legacy : line }}</li></ul>
      </div>

      <section v-if="comparison" class="review-comparison" @keydown.esc.stop.prevent="comparison = null; heading.focus()">
        <div class="bar">
          <h4 ref="comparisonHeading" tabindex="-1">{{ t.compareVersion }}</h4>
          <button type="button" @click="comparison = null; heading.focus()">{{ t.close }}</button>
        </div>
        <div class="columns">
          <article v-for="entry in versions" :key="entry.data.digest" class="pane" tabindex="0">
            <strong>{{ entry.label }} · {{ entry.data.title }}</strong>
            <small>{{ entry.data.target.operation_id || entry.data.digest }}</small>
            <p>{{ entry.data.question }}</p>
            <strong>{{ entry.change }} · {{ entry.rows.length }}</strong>
            <blockquote v-for="item in entry.rows" :key="item.id">{{ item.text }}<small>{{ item.refs.join(' · ') }}</small></blockquote>
            <div v-for="(calc,i) in entry.data.calculations" :key="i">{{ calc.label }} · {{ calc.formula }} = {{ calc.result }}</div>
            <details><summary>{{ t.fullText }}</summary><p class="literal" :lang="savedLanguage(entry.data)" dir="auto">{{ entry.data.markdown }}</p></details>
            <details><summary>{{ t.evidence }}</summary>
              <blockquote v-for="ref in entry.data.evidence" :key="ref.id">{{ ref.id }} · {{ ref.label }}<br>{{ ref.text }}</blockquote>
            </details>
          </article>
        </div>
      </section>

      <p v-if="detached" role="status" class="note">{{ reader.detached }}</p>
      <div class="fields">
        <label>{{ t.find }}<input id="review-search" v-model="search" type="search" :disabled="busy"></label>
        <label>{{ t.section }}
          <select v-model="section" :disabled="busy"><option value="">{{ t.all }}</option>
            <option v-for="s in sections" :key="s" :value="String(s)">{{ s }}</option>
          </select>
        </label>
        <label>{{ t.claims }}
          <select id="review-filter" v-model="filter" :disabled="busy">
            <option v-for="value in ['all','unreviewed','disputed',...choices]" :key="value" :value="value">{{ t[value] }}</option>
          </select>
        </label>
      </div>
      <div class="columns">
        <div ref="list" class="pane list" tabindex="0" :aria-label="t.claims" role="region">
          <small role="status">{{ visible.length }} / {{ claims.length }}</small>
          <button v-for="{ item, index } in visible" :key="item.id" type="button" class="review-claim" :aria-pressed="selection === item.id"
            :disabled="busy" @click="select(item)">
            <small>#{{ index + 1 }} · {{ item.section }} · {{ caption(item.category) }}</small>
            <span class="literal" :lang="savedLanguage(documentData)" dir="auto">{{ item.text }}</span>
            <small>{{ t[rating(item)] }} · {{ t.references }} {{ item.refs.length }}</small>
          </button>
        </div>
        <div v-if="claim" class="pane detail" role="region" :aria-label="t.evidence" @keydown.esc.stop.prevent="back">
          <div class="bar">
            <h4 ref="detail" tabindex="-1">{{ t.claim }} #{{ claims.indexOf(claim) + 1 }} · {{ t[rating(claim)] }}</h4>
            <button type="button" :disabled="busy" @click="back">{{ t.back }}</button>
          </div>
          <p class="literal" :lang="savedLanguage(documentData)" dir="auto">{{ claim.text }}</p>
          <small v-if="claim.start != null">{{ claim.start }}–{{ claim.end }} · {{ documentData.offset_unit }}</small>
          <div class="bar">
            <button v-if="passage.match" type="button" @click="jump">{{ t.showPassage }}</button>
            <button id="review-challenge" type="button" :disabled="busy" @click="compose('challenge')">{{ t.challenge }}</button>
            <button v-if="documentData.target.kind === 'review'" id="review-revise" type="button" :disabled="busy"
              @click="compose('revision')">{{ t.revisionAction }}</button>
          </div>
          <aside class="opposition">
            <strong>{{ reader.against }}</strong>
            <p v-if="!opposition.length">{{ reader.none }}</p>
            <article v-for="item in opposition" :key="item.ref.id">
              <small>{{ item.saved ? reader.assessment : reader.draft }}</small>
              <button type="button" @click="locate(item.ref.id)">{{ compact(item.ref) }}</button>
              <blockquote dir="auto">{{ item.ref.text }}</blockquote>
            </article>
          </aside>
          <details v-if="history.length"  :key="selection + history.length" class="review-history" open>
            <summary>{{ t.history }} · {{ history.length }}</summary>
            <article v-for="row in history" :key="row.intent_id" class="entry">
              <strong>{{ t[row.verdict] }} · {{ row.assessor || row.principal }}</strong>
              <small>{{ row.recorded_at }} · {{ row.principal }}</small>
              <p class="literal">{{ row.reason }}</p>
              <div class="bar">
                <button v-for="id in priorRefs(row)" :key="id" type="button" @click="locate(id)">
                  {{ compact(evidence.get(id)) }} · {{ t[annotations(row)[id] || 'unreviewed'] }}
                </button>
              </div>
              <small>{{ t.receipt }} · {{ row.receipt_sha256 }}</small>
              <small>{{ row.expected ? row.expected + ' → ' : '' }}{{ row.intent_id }}</small>
            </article>
          </details>
          <button v-if="previous && !editing" id="review-reassess" type="button" :disabled="busy" @click="editing = true; extraRefs = priorRefs(previous).filter(id => !claim.refs.includes(id))">{{ t.reassess }}</button>
          <details v-if="otherRefs.length && (!previous || editing)" :key="selection" class="other-refs">
            <summary>{{ t.otherRefs }} · {{ extraRefs.length }}</summary>
            <label v-for="ref in otherRefs" :key="ref.id" class="choice">
              <input type="checkbox" v-model="extraRefs" :value="ref.id" :disabled="busy">
              <span>{{ compact(ref) }}<small class="literal">{{ ref.text }}</small></span>
            </label>
          </details>
          <h4>{{ t.evidence }} · {{ references.length }}</h4>
          <p v-if="!references.length">{{ t.noRefs }}</p>
          <article v-for="ref in references" :key="ref.id" class="entry">
            <strong>{{ caption(ref.kind) }} · {{ compact(ref) }}</strong>
            <details><summary>{{ reader.exact }}</summary><code>{{ ref.id }}</code><small>{{ ref.source_revision }}</small></details>
            <p v-if="origins.has(ref.id)">
              <strong class="native-origin">{{ origins.get(ref.id).label }}</strong>
              <small v-if="origins.get(ref.id).facts" class="native-facts">{{ origins.get(ref.id).facts }}</small>
            </p>
            <small v-if="ref.source_revision">{{ t.page }} {{ ref.declared_page ?? ref.page ?? '—' }} · {{ ref.start }}–{{ ref.end }}</small>
            <small v-if="ref.effective || ref.known">{{ t.effective }} {{ ref.effective }} · {{ t.known }} {{ ref.known }}</small>
            <small v-if="ref.event_id">{{ t.simulation }} · {{ ref.actor }} · {{ ref.platform }} · {{ t.round }} {{ ref.round }} · {{ ref.event_id }}</small>
            <small v-if="ref.source_node_id">{{ ref.source_node_id }} → {{ ref.target_node_id }}</small>
            <blockquote dir="auto" :class="{ located: highlight?.id === ref.id && !highlight.failed }">{{ ref.text }}</blockquote>
            <div v-if="highlight?.id === ref.id" role="status">
              <p v-if="highlight.failed">{{ reader.locationFailed }}</p>
              <PassagePositions v-else :positions="highlight.positions" :locale="locale" />
            </div>
            <div class="bar">
              <button v-if="ref.source_revision && ref.evidence_id && sourceMethods?.get" type="button"
                :disabled="busy" @click="pinpoint(ref)">{{ reader.locate }}</button>
              <button v-if="ref.source_revision" type="button" :disabled="busy" @click="emit('open-original', ref)">{{ t.original }}</button>
              <button v-for="id in ref.refs" :key="id" type="button" @click="locate(id)">{{ t.evidence }} · {{ id }}</button>
            </div>
            <details><summary>{{ t.details }}</summary><small class="literal">{{ text(ref) }}</small></details>
            <label v-if="!previous || editing">{{ t.evidence }} · {{ compact(ref) }}
              <select v-model="ratings[ref.id]" :disabled="busy" class="review-rating">
                <option :value="undefined">{{ t.unreviewed }}</option>
                <option v-for="choice in choices" :key="choice" :value="choice">{{ t[choice] }}</option>
              </select>
            </label>
          </article>
          <form v-if="!previous || editing" @submit.prevent="save">
            <fieldset :disabled="busy">
              <legend>{{ t.verdict }}</legend>
              <div class="bar">
                <label v-for="choice in choices" :key="choice" class="choice">
                  <input v-model="verdict" type="radio" name="review-verdict" :value="choice" required>{{ t[choice] }}
                </label>
              </div>
              <p v-if="previous && verdict" class="note">{{ t[previous.verdict] }} → {{ t[verdict] }}</p>
              <label>{{ t.reason }}<textarea id="review-reason" v-model="reason" required rows="3" maxlength="1000"></textarea></label>
              <div class="bar">
                <button id="review-save" type="submit" class="primary" :disabled="!canSave">{{ t.save }}</button>
                <button v-if="editing" type="button" @click="clearDraft">{{ t.close }}</button>
              </div>
            </fieldset>
          </form>
        </div>
      </div>

      <details ref="fullText" :key="documentData.digest" @keydown.esc.stop.prevent="fullText.open = false; back()">
        <summary>{{ t.fullText }}</summary>
        <p class="literal" :lang="savedLanguage(documentData)" dir="auto">{{ passage.before }}<mark v-if="passage.match" ref="anchor" tabindex="-1">{{ passage.match }}</mark>{{ passage.after }}</p>
      </details>
      <details ref="allEvidence" @keydown.esc.stop.prevent="allEvidence.open = false; back()">
        <summary>{{ t.showEvidence }} · {{ documentData.evidence.length }}</summary>
        <details v-for="ref in documentData.evidence" :key="ref.id">
          <summary>{{ caption(ref.kind) }} · {{ compact(ref) }}</summary>
          <p v-if="origins.has(ref.id)">
            <strong class="native-origin">{{ origins.get(ref.id).label }}</strong>
            <small v-if="origins.get(ref.id).facts" class="native-facts">{{ origins.get(ref.id).facts }}</small>
          </p>
          <blockquote>{{ ref.text }}</blockquote>
          <small class="literal">{{ text(ref) }}</small>
          <button v-if="ref.source_revision" type="button" :disabled="busy" @click="emit('open-original', ref)">{{ t.original }}</button>
        </details>
      </details>
      <details class="review-calculations">
        <summary>{{ t.calculations }} · {{ calculationCount }}</summary>
        <article v-for="(calc,i) in documentData.calculations" :key="i" class="entry">
          <strong>{{ calc.label }} · {{ calc.formula }} = {{ calc.result }}</strong>
          <div class="bar"><button v-for="id in calc.refs" :key="id" type="button" @click="locate(id)">{{ t.evidence }} · {{ id }}</button></div>
          <small class="literal">{{ text(calc) }}</small>
        </article>
      </details>
      <details class="review-tools">
        <summary>{{ t.tools }} · {{ toolCount }}</summary>
        <details v-for="(tool,i) in documentData.tools" :key="i">
          <summary>#{{ tool.order ?? i+1 }} · {{ tool.name }} · {{ caption(tool.status) }}</summary>
          <small>{{ tool.section }} · {{ tool.started_at }} → {{ tool.finished_at }}</small>
          <small>{{ t.revision }} {{ tool.version }} · {{ tool.phase }} · {{ tool.snapshot_sha256 }}</small>
          <strong>{{ t.parameters }}</strong><p class="literal">{{ text(tool.parameters) }}</p>
          <div class="bar"><button v-for="id in tool.refs" :key="id" type="button" @click="locate(id)">{{ t.evidence }} · {{ id }}</button></div>
          <p class="literal">{{ text(tool.detail ?? tool.details ?? '') }}</p>
          <small>{{ t.receipt }} · {{ tool.input_sha256 }} → {{ tool.output_sha256 }}</small>
        </details>
      </details>
      <div class="bar">
        <details v-if="documentData.manifest"><summary>{{ t.coverage }} · {{ t.details }}</summary>
          <pre class="literal">{{ text(documentData.manifest) }}</pre>
          <pre v-if="documentData.selections" class="literal">{{ text(documentData.selections) }}</pre>
        </details>
        <button v-if="documentData.target.kind !== 'dossier'" id="review-original" type="button" :disabled="busy" @click="download(false, true)">{{ t.original }} · Markdown</button>
        <label v-if="documentData.manifest">{{ t.verifyFile }} <input id="review-verify" type="file" accept=".json" :disabled="busy" @change="verifyPackage"></label>
        <button id="review-json" type="button" :disabled="busy" @click="download(true)">{{ t.exportReviewed }} · JSON</button>
        <button id="review-markdown" type="button" :disabled="busy" @click="download(false)">{{ t.exportReviewed }} · Markdown</button>
      </div>
      <FileReceipt :row="fileJob.receipt.value" :locale="locale" />
    </article>

    <section v-if="mode"  class="compose" @keydown.esc.stop.prevent="!busy && documentData && (closePrompt(), back())">
      <div class="bar">
        <h3 ref="prompt" tabindex="-1">{{ mode === 'report' ? t.newReport : actionLabel(mode) }}</h3>
        <button v-if="documentData" type="button" :disabled="busy" @click="closePrompt(); back()">{{ t.close }}</button>
      </div>
      <blockquote v-if="mode !== 'report'">{{ claim?.text }}</blockquote>
      <form @submit.prevent="preview">
        <fieldset :disabled="busy || !!uncertain">
          <legend>{{ t.saved }}</legend>
          <small v-if="mode === 'challenge' && !fixedScope">{{ t.newScope }}</small>
          <small>{{ fixedScope ? t.fixedScope : t.pinHint }}</small>
          <ol class="pins">
            <li v-for="(id,i) in pins" :key="id">
              <div class="bar"><span>{{ id }}</span>
                <button v-if="!fixedScope" type="button" @click="pins.splice(i,1)">{{ t.unpin }} #{{ i+1 }}</button>
              </div>
            </li>
          </ol>
          <div v-if="!fixedScope" class="bar records">
            <label v-if="catalogue">{{ t.saved }}
              <select v-model="investigation">
                <option value="">—</option>
                <option v-for="row in catalogue.investigations" :key="row.operation_id" :value="row.operation_id"
                  :disabled="pins.includes(row.operation_id)">{{ row.created_at }} · {{ row.operation_id }}</option>
              </select>
            </label>
            <label>{{ t.opId }}
              <input id="review-investigation" v-model.trim="investigation" maxlength="36" autocomplete="off" spellcheck="false" @keydown.enter.prevent="include">
            </label>
            <button id="review-include" type="button" :disabled="!canInclude" @click="include">{{ t.pin }}</button>
          </div>
          <label>{{ mode === 'revision' ? t.reasonForRevision : t.question }}
            <textarea id="review-question" v-model="question" required maxlength="2000" rows="3" @compositionstart="clearPlan"></textarea>
          </label>
          <div class="bar records">
            <label>{{ t.language }}
              <select id="review-language" v-model="language" aria-describedby="review-status">
                <option v-for="(label,key) in languages" :key="key" :lang="key" :value="key">{{ label }}</option>
              </select>
            </label>
            <button id="review-plan" type="submit" :disabled="!canPlan || !!plan">{{ t.preview }}</button>
          </div>
        </fieldset>
      </form>
      <div v-if="plan" class="note review-plan">
        <h4 ref="editor" tabindex="-1">{{ t.preview }} · {{ actionLabel(plan.payload.kind) }}</h4>
        <p class="literal">{{ plan.info.description }}</p>
        <p class="literal">{{ plan.payload.question }}</p>
        <ul><li v-for="(line,i) in plan.info.coverage" :key="i">{{ line }}</li></ul>
        <dl>
          <dt>{{ t.language }}</dt><dd>{{ output[plan.payload.language] }}</dd>
          <dt>{{ t.model }}</dt><dd>{{ plan.info.model }}</dd>
          <dt>{{ t.ceiling }}</dt><dd>{{ plan.info.ceiling_microusd }} μUSD</dd>
          <dt>{{ t.available }}</dt><dd>{{ plan.info.available_microusd === null ? allowanceCopy(locale).uncapped : plan.info.available_microusd + ' μUSD' }}</dd>
        </dl>
        <small>{{ t.opId }} · {{ plan.payload.operation_id }}</small>
        <small>{{ plan.info.plan_sha256 }}</small>
        <button v-if="starting" id="review-cancel" type="button" :disabled="cancelling" @click="cancelGeneration">{{ t.cancel }}</button>
        <button v-else-if="uncertain" id="review-recover" type="button" :disabled="busy" @click="reopen(asReview(uncertain))">{{ t.retry }}</button>
        <button v-else id="review-start" type="button" class="primary"
          :disabled="busy || !canPlan || (plan.info.available_microusd !== null && plan.info.ceiling_microusd > plan.info.available_microusd)" @click="start">{{ t.confirm }}</button>
      </div>
    </section>
  </section>
</template>

<style scoped>
.opposition { margin:16px 0; padding:12px; background:color-mix(in srgb,#e9a33b 12%,var(--surface)); border-inline-start:4px solid #bd7a16; }
.located { background:#fce7a5; color:#302307; }
.entry blockquote, .opposition blockquote, .detail > .literal { font-size:1.075rem; line-height:1.65; white-space:pre-wrap; }

.report-review {
  container-type: inline-size;
  min-width: 0;
  padding: clamp(12px, 3vw, 24px);
  margin-bottom: 24px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--ink);
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.report-review * { box-sizing: border-box; min-width: 0; max-width: 100%; }
.bar { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; }
.bar > :is(h2,h3,h4) { flex: 1 1 14rem; }
h2, h3, h4 { margin: 0; line-height: 1.35; }
h2 { font-size: 1.25rem; }
h3 { font-size: 1.15rem; margin-bottom: 8px; }
h4 { font-size: 1rem; margin: 12px 0 8px; }
p { margin: 8px 0; }
small { display: block; color: var(--muted); font-size: .875rem; font-weight: 400; }
#review-status:empty { margin: 0; }
#review-status { font-weight: 650; }
.records { align-items: end; margin: 12px 0; }
.records label { flex: 1 1 14rem; }
.fields { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,12rem),1fr)); gap: 12px; margin: 12px 0; }
.columns { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1.14fr); gap: 12px; margin: 12px 0; }
.pane { padding: 12px; border: 1px solid var(--border); border-radius: 6px; overflow: auto; max-height: 70vh; scroll-padding: 10px; }
.list { padding: 6px; background: var(--canvas); }
.list > small { padding: 4px 8px; font-variant-numeric: tabular-nums; }
.review-claim { width: 100%; padding: 12px; margin-top: 6px; text-align: start; color: inherit; font-weight: 400; }
.review-claim span { display: block; margin: 4px 0; }
.review-claim[aria-pressed=true] { box-shadow: inset 4px 0 var(--primary); border-color: var(--primary); }
.review-claim[aria-pressed=true] small { font-weight: 650; color: var(--primary); }
fieldset { padding: 0; margin: 12px 0; border: 0; }
label, legend { font-weight: 600; }
label { display: grid; gap: 4px; }
.choice { display: flex; gap: 8px; align-items: center; min-height: 44px; cursor: pointer; }
input, textarea, select, button {
  min-height: 44px; padding: 8px 10px; font: inherit; font-weight: 400; color: inherit;
  background: var(--surface); border: 1px solid var(--control-border,var(--border)); border-radius: 5px;
}
input, textarea, select { width: 100%; }
textarea { resize: vertical; margin-bottom: 8px; }
.other-refs { max-height: 18rem; overflow: auto; padding-inline: 6px; }
input[type=radio], input[type=checkbox] { width: 20px; height: 20px; min-height: 20px; flex-shrink: 0; margin: 0; accent-color: var(--primary); }
summary, button { cursor: pointer; font-weight: 600; color: var(--primary); white-space: normal; overflow-wrap: anywhere; }
summary { min-height: 44px; padding: 10px 0; }
button.primary { background: var(--primary); color: white; }
button:hover:enabled { border-color: var(--primary); }
:disabled:not(fieldset) { opacity: .65; cursor: default; }
:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
.entry, .compose, #review-document, .review-comparison { border-top: 1px solid var(--border); margin-top: 12px; padding: 12px 0; }
.note, blockquote { margin: 10px 0; padding: 10px 12px; background: var(--canvas); border-inline-start: 3px solid var(--primary); }
blockquote, .literal { white-space: pre-wrap; }
mark { background: var(--canvas); color: var(--primary); font-weight: bold; }
ol, ul { padding-inline-start: 1.5rem; margin: 6px 0; }
.pins span { flex: 1 1 12rem; }
.pins li { margin-bottom: 6px; }
dl { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 6px; }
dd { margin: 0; font-weight: 650; }
.review-plan button { margin-top: 12px; }
@container (max-width: 44rem) {
  .columns { grid-template-columns: minmax(0,1fr); }
  .pane { max-height: none; overflow: visible; }
  .list { max-height: 48vh; overflow: auto; }
}
</style>
