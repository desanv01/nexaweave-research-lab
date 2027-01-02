<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { transferCopy } from '../../i18n/portableResearch.js'
import { archiveLimit } from '../../api/portableResearch.js'
import RecoveredResearch from './RecoveredResearch.vue'
import { mayDeliver } from '../../api/access14.js'

const props = defineProps({ request: { type: Function, required: true }, graph: String, connected: Boolean, locale: String })
defineEmits(['close'])
const c = computed(() => transferCopy(props.locale))
const title = ref(null), projectTitle = ref(null), receiptTitle = ref(null), saveButton = ref(null)
const catalog = shallowRef(null), inspected = shallowRef(null), project = shallowRef(null)
const file = shallowRef(null), expected = ref(''), confirmed = ref(false), download = shallowRef(null)
const mode = ref('full'), selection = ref([]), reviewing = ref(false), receipts = ref([])
const pending = ref(''), notice = ref(''), error = ref(''), unresolved = ref(false)
const selected = computed(() => catalog.value?.sources.filter(s => mode.value === 'full' || selection.value.includes(s.source_revision)) || [])
const omissionsPage = ref(0)
const pageSize = 20
watch(inspected, () => { omissionsPage.value = 0 }, { flush: 'sync' })
const omittedCount = computed(() => inspected.value?.omission_groups?.reduce((n, group) => n + group.short_ids.length, 0))
const omittedRows = computed(() => {
  const rows = []
  let skip = omissionsPage.value * pageSize
  for (const group of inspected.value?.omission_groups || []) {
    if (skip >= group.short_ids.length) { skip -= group.short_ids.length; continue }
    for (const code of group.short_ids.slice(skip, skip + pageSize - rows.length)) {
      rows.push({ ...group, id: code.slice(0, 8) + '…' + code.slice(8) })
    }
    if (rows.length === pageSize) break
    skip = 0
  }
  return rows
})
const matching = computed(() => inspected.value && inspected.value.sha256 === expected.value)
const existing = computed(() => inspected.value && receipts.value.find(row =>
  row.sha256 === inspected.value.sha256 && row.state !== 'cancelled'))
const needsProgress = computed(() => unresolved.value || (props.connected && !catalog.value))
const allowed = computed(() => matching.value && confirmed.value && !needsProgress.value && !existing.value && !pending.value)
watch([needsProgress, existing], () => { confirmed.value = false }, { flush: 'sync' })
const inspectionError = ref('')
let selectionVersion = 0
const number = n => n.toLocaleString(props.locale)
let mounted = true
onMounted(() => {
  title.value.focus()
  // The start-screen inspector also works when the local stores are down.
  if (props.connected) perform('catalog')
})
onBeforeUnmount(() => { mounted = false })
watch([mode, selection], () => { reviewing.value = false; download.value = null })
watch(expected, () => { confirmed.value = false })

function choose(event) {
  if (pending.value && pending.value !== 'inspect') return
  selectionVersion++
  inspectionError.value = ''
  file.value = event.target.files[0] || null
  inspected.value = null
  expected.value = ''
  confirmed.value = false
  error.value = file.value && (!file.value.size || file.value.size > archiveLimit) ? 'large' : ''
  notice.value = ''
}
async function save(blob, name) {
  const subject = download.value
  if (!await mayDeliver() || !mounted || download.value !== subject) return
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = name
    a.click()
    notice.value = 'done'
  } finally { setTimeout(() => URL.revokeObjectURL(url), 1000) }
}
async function saveArchive() {
  const preview = download.value
  if (!preview || pending.value) return
  pending.value = preview.action
  error.value = ''
  try {
    const checked = await props.request(preview.action, preview.input)
    if (!mounted || preview !== download.value) return
    if (checked.digest !== preview.digest || checked.blob.size !== preview.size) throw new Error()
    await save(checked.blob, 'research-' + preview.digest + '.zip')
  } catch {
    if (!mounted || preview !== download.value) return
    download.value = null
    notice.value = ''
    error.value = 'stale'
    nextTick(() => title.value?.focus())
  } finally { pending.value = '' }
}
function publish(row) {
  receipts.value = [row, ...receipts.value.filter(r => r.operation_id !== row.operation_id)]
  notice.value = row.state
  nextTick(() => receiptTitle.value?.focus())
}
function showCatalog(value) {
  catalog.value = value
  receipts.value = value.operations
  reviewing.value = false
  selection.value = []
  unresolved.value = false
}
async function perform(action, input = {}) {
  if (pending.value || !mounted) return
  if (action === 'restore' && !allowed.value) return
  const selectionAtStart = selectionVersion
  const current = () => mounted && (action !== 'inspect' || selectionAtStart === selectionVersion && file.value === input.file)
  pending.value = action
  notice.value = error.value = ''
  if (!['original', 'archive', 'citation', 'search', 'replay'].includes(action)) {
    project.value = null
    download.value = null
  }
  if (action === 'inspect' || action === 'restore') confirmed.value = false
  if (action === 'inspect') {
    inspected.value = null
    inspectionError.value = ''
  }
  if (action === 'catalog') { catalog.value = null; receipts.value = [] }
  try {
    const data = await props.request(action === 'citation' ? 'open' : action, input)
    if (!current()) return
    if (action === 'catalog') showCatalog(data)
    else if (action === 'inspect') inspected.value = data
    else if (action === 'export' || action === 'reexport') {
      // Retain the preview identity only. Save obtains fresh authorized bytes.
      const request = action === 'export'
        ? { revision: input.revision, selection: input.selection?.slice() ?? null, expected: data.digest }
        : { known: input.known }
      download.value = { action, input: request, digest: data.digest, size: data.blob.size }
      notice.value = 'ready'
      nextTick(() => saveButton.value?.focus())
    } else if (action === 'open') {
      project.value = data
      nextTick(() => projectTitle.value?.focus())
    } else if (action === 'search' || action === 'replay') {
      input.display(data)
    } else if (action === 'citation') {
      const target = data.documents.find(d => d.source_revision === input.source)
      const passage = target?.passages.find(p => p.evidence_id === input.evidence)
      if (!passage || passage.excerpt_sha256 !== input.digest ||
          data.mapping[input.evidence] !== project.value.mapping[input.evidence]) throw new Error()
      input.display(target, passage)
    } else if (action === 'archive' || action === 'original') {
      const extensions = { 'application/pdf': 'pdf', 'text/plain': 'txt', 'text/markdown': 'md',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx' }
      const ext = action === 'original' ? extensions[input.document.original.media_type] : input.archive.name.match(/\.(json|md|txt|pdf)$/i)?.[1]
      await save(data.blob, data.digest + '.' + (typeof ext === 'string' ? ext : 'bin'))
    } else {
      if (action === 'restore') inspected.value = null
      publish(data)
    }
  } catch (e) {
    if (!current()) return
    project.value = null
    download.value = null
    if (action === 'inspect') {
      inspectionError.value = ['inspection_unavailable', 'transport_failure', 'deadline', 'busy'].includes(e?.code)
        ? 'inspectionUnavailable' : e?.code === 'invalid_request' ? 'inspectionRefused'
        : e?.code === 'result_too_large' ? 'large' : 'failed'
    } else if (e?.code === 'not_found') {
      catalog.value = inspected.value = null
      receipts.value = []
      error.value = 'stale'
    } else if (['restore', 'resume', 'cancel'].includes(action)) {
      // Only reconcile with a read. Never replay a write after an uncertain reply.
      if (action === 'restore') inspected.value = null
      unresolved.value = true
      pending.value = 'catalog'
      try {
        const updated = await props.request('catalog')
        if (!mounted) return
        showCatalog(updated)
      } catch { catalog.value = null; receipts.value = [] }
      error.value = e?.code === 'conflict' ? 'stale' : e?.code === 'invalid_request' ? 'failed' : 'lost'
    } else {
      error.value = e?.code === 'conflict' ? 'stale' : e?.code === 'result_too_large' ? 'large' : 'failed'
    }
  } finally { pending.value = '' }
}
</script>

<template>
  <section class="portable" aria-labelledby="transfer-title" @keydown.esc.prevent="$emit('close')">
    <header>
      <div>
        <h2 ref="title" id="transfer-title" tabindex="-1">{{ connected ? c.move : c.inspect }}</h2>
        <p>{{ c.to }} · <bdi>{{ graph }}</bdi></p>
      </div>
      <button type="button" @click="$emit('close')">{{ c.close }}</button>
    </header>
    <p role="status" aria-live="polite" aria-atomic="true" class="notice">
      {{ pending ? (['catalog','status'].includes(pending) ? c.checking : c.pending) : c[notice] }}
    </p>
    <p v-if="error" role="alert" class="warning">{{ c[error] }}</p>

    <div class="pair">
      <section v-if="connected && catalog" aria-labelledby="transfer-export">
        <h3 id="transfer-export">{{ c.scope }} · {{ c.revision }} {{ catalog.revision }}</h3>
        <fieldset :disabled="!!pending">
          <legend>{{ c.from }} · {{ graph }}</legend>
          <label v-for="key in ['full','limited']" :key="key" class="choice">
            <input type="radio" v-model="mode" :value="key" name="transfer-scope">{{ c[key] }}
          </label>
          <div v-if="mode === 'limited'" class="choices">
            <p>{{ c.limitedNote }}</p>
            <label v-for="s in catalog.sources" :key="s.source_revision" class="choice">
              <input type="checkbox" v-model="selection" :value="s.source_revision">
              <span><bdi>{{ s.name }}</bdi> <code>{{ s.source_revision }}</code></span>
            </label>
          </div>
          <p v-if="mode === 'limited' && !selection.length" id="select-documents">{{ c.chooseSources }}</p>
          <button type="button" class="review-export" :disabled="mode === 'limited' && !selection.length"
            :aria-describedby="mode === 'limited' && !selection.length ? 'select-documents' : undefined" @click="reviewing = true">{{ c.review }}</button>
          <div v-if="reviewing" class="review">
            <strong>{{ c[mode] }} · {{ c.documents }} {{ number(selected.length) }}</strong>
            <ul><li v-for="s in selected" :key="s.source_revision"><bdi>{{ s.name }}</bdi></li></ul>
            <p>{{ c.private }}</p>
            <button type="button" class="primary export-zip" @click="perform('export', {revision:catalog.revision, selection:mode === 'full' ? null : selection})">{{ c.export }}</button>
          </div>
        </fieldset>
      </section>
      <section aria-labelledby="transfer-inspect">
        <h3 id="transfer-inspect">{{ c.inspect }}</h3>
        <p>{{ c.inspectLocal }}</p>
        <label>{{ c.choose }}<input type="file" id="transfer-package" accept=".zip,application/zip" :disabled="!!pending" @change="choose"></label>
        <p v-if="file"><bdi>{{ file.name }}</bdi> · {{ c.bytes }} {{ number(file.size) }}</p>
        <p v-if="inspectionError" role="alert" class="warning" id="inspection-error">{{ c[inspectionError] }}</p>
        <button type="button" class="inspect-zip" :disabled="!!pending || !file?.size || file.size > archiveLimit"
          :aria-describedby="inspectionError ? 'inspection-error' : undefined" @click="perform('inspect', {file})">
          {{ inspectionError === 'inspectionUnavailable' ? c.retryInspect : c.inspect }}
        </button>
        <div v-if="inspected" class="review">
          <table>
            <caption>{{ c[inspected.scope] }} · v{{ inspected.version }}</caption>
            <tbody>
              <tr v-for="key in ['documents','history','graphs','bytes']" :key="key">
                <th scope="row">{{ c[key] }}</th><td>{{ number(inspected[key]) }}</td>
              </tr>
            </tbody>
          </table>
          <strong>{{ c.omitted }}</strong>
          <ul v-if="inspected.omissions.length"><li v-for="(line,i) in inspected.omissions" :key="i"><bdi>{{ Object.hasOwn(c,line) ? c[line] : line }}</bdi></li></ul>
          <div v-if="omittedCount !== undefined" class="omission-list">
            <p role="status">
              {{ c.omittedOutputs }} · {{ number(omittedCount) }}
              <span v-if="omittedCount > pageSize"> · {{ number(omissionsPage * pageSize + 1) }}–{{ number(omissionsPage * pageSize + omittedRows.length) }}</span>
            </p>
            <ol v-if="omittedCount" :start="omissionsPage * pageSize + 1">
              <li v-for="(row, index) in omittedRows" :key="omissionsPage * pageSize + index">
                <strong>{{ c[row.table] }}</strong> · <bdi>{{ row.id }}</bdi>
                <div>{{ c['omittedState_' + row.state] }} · {{ c[row.reason] }}</div>
              </li>
            </ol>
            <div v-if="omittedCount > pageSize">
              <button type="button" :disabled="!omissionsPage" @click="omissionsPage--">{{ c.previous }}</button>
              <button type="button" :disabled="(omissionsPage + 1) * pageSize >= omittedCount" @click="omissionsPage++">{{ c.next }}</button>
            </div>
          </div>
          <p v-else-if="inspected.scope === 'full'" class="missing-inventory">{{ c.absentInventory }}</p>
          <p>{{ c.backupScope }}</p>
          <details><summary>{{ c.manifest }}</summary><pre>{{ JSON.stringify(inspected, null, 2) }}</pre></details>
          <p>{{ c.trust }}</p><code>{{ inspected.sha256 }}</code>
          <label>{{ c.digest }}<input v-model.trim="expected" id="transfer-sha256" autocomplete="off" spellcheck="false"
            :disabled="!!pending" :aria-invalid="!!expected && !matching" aria-describedby="transfer-hash-error"></label>
          <p role="alert" id="transfer-hash-error">{{ expected && !matching ? c.mismatch : '' }}</p>
          <p>{{ c.required }}</p>
          <p v-if="existing || needsProgress" role="status" id="recovery-required">
            {{ existing ? c.existingRecovery : c.progressRequired }}
            <button v-if="existing" type="button" @click="receiptTitle?.focus()">{{ c.saved }}</button>
            <button v-else type="button" :disabled="!!pending" @click="perform('catalog')">{{ c.refresh }}</button>
          </p>
          <label class="choice" id="transfer-permission"><input type="checkbox" id="transfer-consent" v-model="confirmed"
            :disabled="!!pending || !matching || !!existing || needsProgress">{{ c.confirm }}</label>
          <button type="button" class="primary restore-package" :disabled="!allowed"
            :aria-describedby="existing || needsProgress ? 'recovery-required' : 'transfer-hash-error transfer-permission'"
            @click="perform('restore',{ file, expected, summary:inspected, after:receipts.find(r => r.sha256 === expected && r.state === 'cancelled')?.operation_id })">{{ c.restore }}</button>
        </div>
      </section>
    </div>
    <section v-if="download" class="review">
      <p>{{ c.private }}</p>
      <p>{{ c.bytes }} {{ number(download.size) }}</p>
      <code class="export-digest">{{ download.digest }}</code>
      <button type="button" class="primary save-zip" ref="saveButton" :disabled="!!pending" @click="saveArchive">{{ c.save }}</button>
    </section>
    <section aria-labelledby="transfer-saved">
      <header>
        <h3 ref="receiptTitle" id="transfer-saved" tabindex="-1">{{ c.saved }}</h3>
        <button type="button" class="refresh-saved" :disabled="!!pending" @click="perform('catalog')">{{ c.refresh }}</button>
      </header>
      <p v-if="!pending && catalog && !receipts.length">{{ c.none }}</p>
      <article v-for="row in receipts" :key="row.operation_id" class="receipt">
        <strong>{{ c[row.state] }}</strong>
        <progress v-if="row.state !== 'cancelled'" :aria-label="c[row.state]" :value="['staged','graph','completed'].indexOf(row.state) + 1" max="3"></progress>
        <p>{{ c.operation }} · <code>{{ row.operation_id }}</code></p>
        <details>
          <summary>{{ c.receipt }}</summary>
          <p>{{ c.to }} · <code>{{ row.target_id }}</code></p>
          <p>SHA-256 · <code>{{ row.sha256 }}</code></p>
        </details>
        <div class="actions">
          <button type="button" class="transfer-status" :disabled="!!pending" @click="perform('status',{known:row})">{{ c.refresh }}</button>
          <template v-if="row.state === 'completed'">
            <button type="button" class="primary open-recovered" :disabled="!!pending" @click="perform('open',{known:row})">{{ c.open }}</button>
            <button type="button" class="reexport-zip" :disabled="!!pending" @click="perform('reexport',{known:row})">{{ c.reexport }}</button>
          </template>
          <template v-else-if="row.state !== 'cancelled'">
            <button type="button" class="primary resume-restore" :disabled="!!pending || unresolved" @click="perform('resume',{known:row})">{{ c.resume }}</button>
            <button type="button" class="cancel-restore" :disabled="!!pending || unresolved" @click="perform('cancel',{known:row})">{{ c.cancel }}</button>
          </template>
        </div>
      </article>
    </section>
    <section v-if="project" class="recovered">
      <h3 ref="projectTitle" tabindex="-1">{{ c.project }}</h3>
      <p>{{ c.required }}</p>
      <RecoveredResearch :project="project" :labels="c" :busy="!!pending" @request="perform" />
    </section>
  </section>
</template>

<style scoped>
.omission-list { min-width:0; margin-block:12px; }
.omission-list ol { padding-inline-start:1.6rem; }
.omission-list li { padding-block:8px; border-top:1px solid var(--border); overflow-wrap:anywhere; }
.omission-list bdi { font: .9rem/1.4 ui-monospace,monospace; }
.omission-list button { margin-inline-end:8px; }
.missing-inventory { padding-inline-start:12px; border-inline-start:3px solid #ba731d; }

.portable { margin:8px 0 24px; padding:var(--inset,clamp(14px,3vw,26px)); background:var(--surface); color:var(--ink); border:1px solid var(--border); border-radius:15px; overflow-wrap:anywhere; box-shadow:var(--elevation,none) }
.portable :deep(*) { box-sizing:border-box; min-width:0 }
header,.actions,.portable :deep(.controls) { display:flex; flex-wrap:wrap; gap:10px 16px; align-items:center }
header { justify-content:space-between }
header h2 { font:600 clamp(1.4rem,2.1vw,1.88rem)/1.22 var(--heading,system-ui,sans-serif); letter-spacing:-.023em }
header p { font-size:.9rem; color:var(--muted) }
h2,h3,p { margin:.5em 0 }
.pair,.portable :deep(.comparison) { display:grid; gap:16px; grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr)); margin-block:16px }
.pair section,.receipt,.review,.portable :deep(.panel) { border:1px solid var(--border); border-radius:11px; padding:clamp(12px,2vw,18px); background:var(--canvas); margin-block:10px }
.review,.receipt,.portable :deep(.panel) { background:var(--surface) }
.portable :deep(button),.portable :deep(input),.portable :deep(select) { font:inherit; color:inherit; background:var(--surface); border:1px solid var(--control-border); border-radius:5px; padding:9px 12px; max-width:100%; min-height:44px }
.portable :deep(input:not([type=checkbox],[type=radio])),.portable :deep(select) { width:100% }
.portable :deep(button) { color:var(--primary); cursor:pointer; font-weight:600; overflow-wrap:anywhere; border-radius:8px }
.portable :deep(button:not(:disabled):not(.primary):hover) { border-color:var(--primary); background:var(--tint,var(--canvas)) }
.portable :deep(button.primary:hover:not(:disabled)) { filter:brightness(.93) }
.portable :deep(input[type=file]::file-selector-button) { border:0; border-radius:5px; padding:5px 9px; background:var(--tint,var(--canvas)); color:var(--primary); font:inherit; cursor:pointer; max-width:100% }
.portable :deep(button.primary) { background:var(--primary); color:var(--surface); border-color:var(--primary) }
.portable :deep(button:disabled) { cursor:default; opacity:.6 }
.portable :deep(:focus-visible) { outline:3px solid var(--primary); outline-offset:3px }
.portable :deep(label) { display:grid; gap:5px; margin-block:10px; font-weight:550 }
.portable :deep(label.choice) { display:flex; align-items:center; gap:10px; min-height:44px; margin:2px 0 }
input[type=checkbox],input[type=radio] { width:20px; height:20px; flex:none; accent-color:var(--primary) }
fieldset { margin:0; padding:0; border:0 }
.notice:not(:empty),.warning { border-inline-start:4px solid var(--primary); padding:10px 12px; background:var(--canvas) }
.warning { border-color:var(--accent) }
.portable :deep(code),.portable :deep(pre) { white-space:pre-wrap; overflow-wrap:anywhere; font: .875rem/1.6 ui-monospace,Consolas,monospace; user-select:all }
.portable :deep(pre) { max-height:26rem; overflow:auto; user-select:text }
.export-digest { display:block; margin-block:12px }
.portable :deep(summary) { cursor:pointer; padding:10px 0; min-height:44px; color:var(--primary) }
progress { display:block; width:min(100%,22rem); margin-top:8px; accent-color:var(--primary) }
table { width:100%; margin:0 0 16px; border-collapse:collapse }
caption,th { text-align:start; font-weight:600 }
td { text-align:end; font-variant-numeric:tabular-nums }
th,td { padding:6px 0; border-bottom:1px solid var(--border) }
</style>
