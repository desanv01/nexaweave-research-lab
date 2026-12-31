<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import { investigationCopy } from '../../i18n/investigation.js'
import { researchDecisionCopy } from '../../i18n/researchDecision.js'
import { mayDeliver } from '../../api/access14.js'
import { investigationMethods, investigationPayload, investigationReply, investigationAnswer, verifyInvestigationCitations } from '../../api/investigation.js'
import { originalExtension } from '../../api/sourceLibrary.js'

const emit = defineEmits(['review'])
const props = defineProps({
  reviewLabel: String,
  graphId: { type: String, required: true }, graphData: Object, inspected: Object,
  request: { type: Function, required: true }, discuss: Function, discussion: Function,
  original: Function, disabled: Boolean, locale: { type: String, required: true },
})
const t = computed(() => investigationCopy(props.locale))
const decision = computed(() => researchDecisionCopy(props.locale))
const editionLabels = {
  en: ['Use this edition only', 'Effective on', 'Known by', 'These are ranked passages. Check the edition, date and opposing evidence before citing a claim.'],
  zh: ['仅使用此版本', '生效时间', '获知时间上限', '以下片段按相关度排列。引用前请核实版本、日期和相反证据。'],
  ms: ['Gunakan edisi ini sahaja', 'Berkuat kuasa', 'Diketahui sehingga', 'Petikan disusun mengikut kerelevanan. Semak edisi, tarikh dan bukti yang bercanggah sebelum memetik dakwaan.']
}
const edition = computed(() => editionLabels[props.locale] || editionLabels.en)
function useInspectedEdition() {
  const rows = inspected.value?.passages
  if (!sourceOnly.value || busy.value || !rows?.length || rows.length > 100) return
  form.restrict = true
  form.selected = rows.map(row => row.evidence_id)
}
const reopened = ref(false)
const defaults = () => ({
  text: '', method: 'lexical', displays: [], limit: 10, effective: '', known: '',
  round: '', platform: '', start: '', end: '', restrict: false, selected: [],
})
const form = reactive(defaults())
const catalogue = shallowRef(null), saved = ref(''), pending = ref(false), notice = ref('')
const result = shallowRef(null), comparison = shallowRef(null), view = ref('evidence')
const answer = ref(''), turns = shallowRef([]), locations = ref({}), anchor = ref(0)
const opener = ref(null), prompt = ref(null), picker = ref(null), report = ref(null)
const pathIndex = ref(0), busy = computed(() => pending.value || props.disabled)
const selectedLayers = computed(() => catalogue.value?.layers.filter(item => form.displays.includes(item.display_graph_id)) || [])
const sourceOnly = computed(() => selectedLayers.value.length > 0 && selectedLayers.value.every(item => item.layer === 'source'))
const hasSimulation = computed(() => selectedLayers.value.some(item => item.layer === 'simulation'))
const inspected = computed(() => props.inspected?.source?.project_id === catalogue.value?.project_id ? props.inspected : null)
const canAsk = computed(() => result.value?.status === 'evidence' && result.value.citations.length &&
  result.value.routes.status !== 'alternatives' &&
  result.value.coverage.every(item => item.layer === 'source'))
const panes = computed(() => [result.value, comparison.value].filter(Boolean))
const anchorCount = computed(() => Math.max(0, ...panes.value.map(item => item.citations.length)))
const edgeIndex = computed(() => new Map(result.value?.edges.map(edge => [edge.provider_id, edge])))
const refIndex = computed(() => new Map(result.value?.citations.map(c => [c.evidence_id, c])))
const selectedPath = computed(() => result.value?.routes.paths[pathIndex.value])
const hasFilters = computed(() => form.start || form.end || form.round !== '' || form.platform)
const visibleMethods = investigationMethods
const requestId = ref(''), turnId = ref('')
const identities = new Map()
function identity(payload) {
  const key = JSON.stringify(payload)
  if (!identities.has(key)) identities.set(key, crypto.randomUUID())
  return identities.get(key)
}
let generation = 0
function cancel() {
  ++generation
  pending.value = false
  notice.value = ''
}
function clearResult() {
  cancel()
  reopened.value = false
  result.value = comparison.value = null
  turns.value = []
  answer.value = requestId.value = turnId.value = ''
  locations.value = {}
  anchor.value = pathIndex.value = 0
  view.value = 'evidence'
}
function reset() {
  clearResult()
  catalogue.value = null
  saved.value = ''
  Object.assign(form, defaults())
}
watch([() => props.graphId, () => props.graphData], () => {
  identities.clear()
  reset()
}, { flush: 'sync' })
watch(() => props.disabled, disabled => { if (disabled) cancel() }, { flush: 'sync' })
watch(() => props.inspected, () => {
  if (form.restrict || form.selected.length || result.value?.request.evidence_ids) {
    clearResult()
    form.selected = []
  }
}, { flush: 'sync' })
watch(form, clearResult, { flush: 'sync' })
watch(saved, () => { cancel(); comparison.value = null; anchor.value = 0 }, { flush: 'sync' })
watch(answer, () => { cancel(); turnId.value = '' }, { flush: 'sync' })
onBeforeUnmount(reset)

function failure(error) {
  const code = error?.code
  if (['source_denied', 'unauthorized', 'origin_denied', 'not_found', 'tombstoned', 'conflict', 'evidence_unavailable'].includes(code)) return 'denied'
  if (['busy', 'research_busy', 'index_rebuilding'].includes(code)) return 'busy'
  if (['research_unavailable', 'unsupported'].includes(code)) return 'unavailable'
  if (code === 'invalid_request') return 'invalid'
  return 'failed'
}
async function action(work) {
  if (busy.value) return
  const turn = ++generation
  const current = () => turn === generation && !props.disabled
  pending.value = true
  notice.value = ''
  try {
    await work(current)
  } catch (error) {
    if (!current()) return
    const key = failure(error)
    if (key === 'denied') reset()
    else if (key === 'unavailable' || error?.code === 'invalid_reply') clearResult()
    notice.value = key
  } finally {
    if (current()) pending.value = false
  }
}
async function read(operation, options = {}) {
  const payload = { schema_version: 4, display_graph_id: props.graphId, operation, ...options }
  investigationPayload(payload, props.graphId)
  const data = investigationReply(await props.request(payload), payload)
  if (operation !== 'catalogue') {
    if (data.project_id !== catalogue.value?.project_id || data.project_revision !== catalogue.value.project_revision ||
        data.coverage.some(row => !catalogue.value.layers.some(layer => layer.layer === row.layer &&
          layer.display_graph_id === row.display_graph_id)) ||
        data.events.some(event => !catalogue.value.layers.some(layer => layer.display_graph_id === event.display_graph_id &&
          layer.run_id === event.run_id && layer.branch_id === event.branch_id))) throw { code: 'invalid_reply' }
    await verifyInvestigationCitations(data)
  }
  return data
}
function reload() {
  if (busy.value) return
  reset()
  action(async current => {
    const data = await read('catalogue')
    if (!current()) return
    catalogue.value = data
    form.method = data.methods.includes('hybrid') ? 'hybrid' : 'lexical'
    const sources = data.layers.filter(item => item.layer === 'source')
    const layer = sources.find(item => item.display_graph_id === props.graphId) || sources[0]
    form.displays = layer ? [layer.display_graph_id] : []
    await nextTick()
    prompt.value?.focus()
  })
}
function stamp(value) {
  return value ? value + (value.length === 16 ? ':00Z' : 'Z') : null
}
function filters() {
  const { text, method, limit, displays, effective, known, start, end, round, platform, restrict, selected } = form
  if (!catalogue.value.methods.includes(method) || displays.length !== selectedLayers.value.length ||
    (restrict && (!sourceOnly.value || !inspected.value || !selected.length ||
      selected.some(id => !inspected.value.passages.some(p => p.evidence_id === id)))) ||
    (!hasSimulation.value && (round !== '' || platform))) throw { code: 'invalid_request' }
  return {
    project_revision: catalogue.value.project_revision, text: text.trim(), method, top_k: limit,
    displays: [...displays], valid_at: stamp(effective || known), recorded_before: stamp(known || effective),
    round_number: round === '' ? null : round, platform: platform || null,
    source_node_id: start.trim() || null, target_node_id: end.trim() || null,
    evidence_ids: restrict ? [...selected] : null,
  }
}
function investigate() {
  if (busy.value || !catalogue.value) return
  clearResult()
  action(async current => {
    const query = filters()
    requestId.value = identity(query)
    const data = await read('investigate', { ...query, operation_id: requestId.value })
    if (!current()) return
    identities.delete(JSON.stringify(query))
    const record = { operation_id: data.operation_id, created_at: data.created_at }
    catalogue.value = { ...catalogue.value, saved: [record, ...catalogue.value.saved.filter(s => s.operation_id !== record.operation_id)] }
    result.value = data
    requestId.value = ''
  })
}
async function recheck(item) {
  const data = await read('reopen', { operation_id: item.operation_id })
  if (data.digest !== item.digest) throw { code: 'invalid_reply' }
  return data
}
function reopen(compare) {
  if (busy.value || !saved.value) return
  if (!compare) clearResult()
  const item = result.value
  action(async current => {
    const data = await read('reopen', { operation_id: saved.value })
    if (!current()) return
    if (compare) {
      await recheck(item)
      if (!current()) return
      comparison.value = data
      anchor.value = 0
      view.value = 'history'
    } else {
      reopened.value = true
      result.value = data
    }
  })
}
function close() {
  if (comparison.value) {
    comparison.value = null
    anchor.value = 0
    picker.value?.focus()
  } else {
    clearResult()
    prompt.value?.focus()
  }
}
function nextHop() {
  const middle = selectedPath.value.middle
  const prior = result.value
  const q = prior.request
  if (q.evidence_ids && (!form.restrict || JSON.stringify(q.evidence_ids) !== JSON.stringify(form.selected))) return
  Object.assign(form, { displays: [...q.displays], method: q.method, text: q.text, limit: q.top_k,
    round: q.round_number ?? '', platform: q.platform || '', restrict: !!q.evidence_ids,
    effective: (q.valid_at || '').replace(/(Z|\+00:00)$/, ''), known: (q.recorded_before || '').replace(/(Z|\+00:00)$/, '') })
  saved.value = prior.operation_id
  form.start = middle
  form.end = ''
  const details = document.getElementById('investigation-more')
  details.open = true
  document.getElementById('investigation-end')?.focus()
}
function link(index) {
  anchor.value = index
  nextTick(() => report.value?.querySelectorAll('[data-anchor="true"]').forEach(el => el.scrollIntoView?.({ block: 'nearest' })))
}
function talk() {
  if (!canAsk.value || busy.value || !answer.value.trim()) return
  const item = result.value
  const question = { investigation_id: item.operation_id, parent_id: turns.value.at(-1)?.operation_id || null, question: answer.value.trim() }
  action(async current => {
    await recheck(item)
    if (!current()) return
    turnId.value = identity(question)
    const payload = { ...question, operation_id: turnId.value }
    const turn = investigationAnswer(await props.discuss(payload), payload, item)
    if (!current()) return
    identities.delete(JSON.stringify(question))
    turns.value = [...turns.value, turn]
    answer.value = ''
  })
}
async function conversation(item) {
  const rows = await props.discussion({ investigation_id: item.operation_id })
  const ids = new Set()
  if (!Array.isArray(rows)) throw { code: 'invalid_reply' }
  return rows.map(row => {
    if (ids.has(row.operation_id) || row.operation_id === row.parent_id) throw { code: 'invalid_reply' }
    ids.add(row.operation_id)
    return investigationAnswer(row, { ...row, investigation_id: item.operation_id }, item)
  })
}
function restore() {
  const item = result.value
  action(async current => {
    await recheck(item)
    if (!current()) return
    const rows = await conversation(item)
    if (current()) {
      turns.value = rows
      if (rows.some(row => row.operation_id === turnId.value)) answer.value = ''
    }
  })
}
function download(content, name, type) {
  const link = document.createElement('a')
  const url = URL.createObjectURL(new Blob([content], { type }))
  try {
    link.href = url
    link.download = name
    link.click()
  } finally { URL.revokeObjectURL(url) }
}
function original(c) {
  const item = result.value
  action(async current => {
    await recheck(item)
    if (!current()) return
    let data
    try { data = await props.original({ source_revision: c.source_revision }) }
    catch (error) {
      if (error?.code !== 'not_found') throw error
      if (current()) notice.value = 'missing'
      return
    }
    if (!current()) return
    if (data.source.source_revision !== c.source_revision || data.source.text_sha256 !== c.source_sha256 ||
      data.source.project_id !== c.project_id) throw { code: 'invalid_reply' }
    if (!await mayDeliver() || !current() || result.value !== item) return
    locations.value[c.evidence_id] = (data.blocks || []).filter(b => b.start < c.end && b.end > c.start)
    const bytes = Uint8Array.from(atob(data.content_base64), char => char.charCodeAt(0))
    download(bytes, c.source_revision + '.' + originalExtension(data.binary.media_type), data.binary.media_type)
  })
}
function scope(item) {
  const q = item.request, copy = t.value
  return [q.text, decision.value.searched + ' ' + item.created_at, copy.method + ' · ' + copy[q.method],
    item.model, decision.value.recorded + ' · ' + copy[item.status], copy.effective + ' ' + item.effective,
    copy.known + ' ' + item.known, ...item.coverage.map(row => copy[row.layer] + ' ' + row.display_graph_id),
    q.platform, q.round_number != null && copy.round + ' ' + q.round_number, q.source_node_id, q.target_node_id,
    q.evidence_ids && copy.selected + ' × ' + q.evidence_ids.length].filter(Boolean).join(' · ')
}
function plain(item, answers) {
  const copy = t.value
  return [copy.report, scope(item), item.operation_id, item.digest, copy.coverage,
    ...item.coverage.map(c => [c.display_graph_id, ...['scanned', 'eligible', 'excluded', 'unknown', 'pending'].map(k => copy[k] + ' ' + c[k]),
      c.truncated ? copy.incomplete_scan : ''].join(' · ')),
    copy[item.routes.status], ...item.routes.paths.map(p => [copy[p.reason], item.request.source_node_id,
      '→', p.middle, p.reason === 'shared_neighbor' ? '←' : '→', item.request.target_node_id,
      ...p.edge_ids].join(' ')),
    ...item.edges.map(e => [e.provider_id, copy[e.layer], e.display_graph_id, e.source_node_id, e.name, e.target_node_id, e.fact,
      e.valid_at, e.invalid_at, e.expired_at, e.evidence_ids.join(' ')].join(' · ')),
    ...item.events.map(e => [copy.simulation, e.platform, e.round, e.actor, e.id, e.run_id, e.branch_id, e.recorded_at, e.content].join(' · ')),
    ...answers.flatMap(a => [a.question, a.references.length ? a.answer : copy.insufficient_evidence, a.references.join(' ')]),
    copy.evidence, ...item.citations.flatMap(c => [c.evidence_id, [c.source_name, c.source_revision,
      c.declared_page && copy.page + ' ' + c.declared_page, c.start + '–' + c.end].filter(Boolean).join(' · '), c.excerpt]),
    ...(item.source_history?.length ? [copy.sourceHistory, ...item.source_history.flatMap(c =>
      [c.evidence_id, [c.source_name, c.source_revision, c.source_recorded_at,
        c.declared_page && copy.page + ' ' + c.declared_page, c.start + '–' + c.end].filter(Boolean).join(' · '), c.excerpt])] : []),
  ].join('\n\n')
}
function exportRecord(json) {
  const item = result.value
  action(async current => {
    const data = await recheck(item)
    if (!current()) return
    const answers = turns.value
    if (answers.length && props.discussion) {
      const rows = await conversation(data)
      if (!current()) return
      for (const a of answers) {
        const found = rows.find(r => r.operation_id === a.operation_id)
        if (!found || found.answer !== a.answer || found.question !== a.question || found.parent_id !== a.parent_id ||
          JSON.stringify(found.references) !== JSON.stringify(a.references)) throw { code: 'invalid_reply' }
      }
    }
    if (!await mayDeliver() || !current() || item !== result.value || answers !== turns.value) return
    if (json) download(JSON.stringify({ investigation: data, answers }, null, 2), data.operation_id + '.json', 'application/json')
    else download(plain(data, answers), data.operation_id + '.txt', 'text/plain;charset=utf-8')
  })
}
</script>

<template>
  <section class="investigation" aria-labelledby="investigation-title" @keydown.esc.stop.prevent="result ? close() : opener.focus()">
    <div class="bar">
      <h2 id="investigation-title">{{ t.title }}</h2>
      <button type="button" id="investigation-load" ref="opener" :disabled="busy" @click="reload">{{ t.load }}</button>
    </div>
    <form v-if="catalogue" @submit.prevent="investigate">
      <fieldset :disabled="disabled">
        <label>{{ t.question }}
          <textarea id="investigation-question" ref="prompt" rows="2" v-model="form.text" required maxlength="4000" @compositionstart="clearResult"></textarea>
        </label>
        <fieldset class="choices">
          <legend>{{ t.layers }}</legend>
          <label v-for="item in catalogue.layers" :key="item.display_graph_id">
            <input type="checkbox" name="investigation-layer" v-model="form.displays" :value="item.display_graph_id"
              :disabled="!form.displays.includes(item.display_graph_id) && form.displays.length >= 5">
            <span>{{ t[item.layer] }} · {{ item.display_graph_id }}
              <small v-if="item.run_id">{{ t.run }} {{ item.run_id }}</small>
              <small v-if="item.branch_id">{{ t.branch }} {{ item.branch_id }}</small>
            </span>
          </label>
        </fieldset>
        <p v-if="!sourceOnly" class="hint">{{ t.note }}</p>
        <div v-if="inspected?.passages?.length || form.restrict" class="choices">
          <label><input type="checkbox" v-model="form.restrict" :disabled="!sourceOnly && !form.restrict">
            {{ t.selected }} · {{ inspected?.source.source_name }}
          </label>
          <button v-if="inspected?.passages?.length" type="button" id="investigation-edition"
            :disabled="!sourceOnly || busy || inspected.passages.length > 100"
            @click="useInspectedEdition">{{ edition[0] }} · {{ inspected.source.source_revision.slice(0, 8) }}</button>
          <div class="list" v-if="form.restrict">
            <label v-for="p in inspected?.passages" :key="p.evidence_id">
              <input type="checkbox" v-model="form.selected" :value="p.evidence_id"
                :disabled="form.selected.length >= 100 && !form.selected.includes(p.evidence_id)">
              <span><template v-if="p.page">{{ t.page }} {{ p.page }} · </template>{{ p.start }}–{{ p.end }} · {{ p.evidence_id }}</span>
            </label>
          </div>
        </div>
        <div class="fields">
          <label>{{ t.method }}
            <select id="investigation-method" v-model="form.method">
              <option v-for="m in visibleMethods" :key="m" :value="m" :disabled="!catalogue.methods.includes(m)">
                {{ t[m] }}{{ catalogue.methods.includes(m) ? '' : ' · ' + t.unavailable }}
              </option>
            </select>
          </label>
          <label>{{ t.limit }}<input type="number" min="1" max="20" step="1" required v-model.number="form.limit"></label>
          <label>{{ t.effective }} · UTC (Z)
            <input type="datetime-local" id="investigation-effective" v-model="form.effective" step="any" aria-describedby="investigation-clocks">
          </label>
          <label>{{ t.known }} · UTC (Z)
            <input type="datetime-local" id="investigation-known" v-model="form.known" step="any" aria-describedby="investigation-clocks">
          </label>
        </div>
        <p class="hint" id="investigation-clocks">{{ t.clocks }}</p>
        <details id="investigation-more">
          <summary>{{ t.more }} <span v-if="hasFilters"> · {{ t.scope }}</span></summary>
          <div class="fields">
            <label>{{ t.start }} · UUID<input id="investigation-start" list="investigation-nodes" v-model="form.start" autocomplete="off"></label>
            <label>{{ t.end }} · UUID<input id="investigation-end" list="investigation-nodes" v-model="form.end" autocomplete="off"></label>
            <datalist id="investigation-nodes">
              <option v-for="node in graphData?.nodes" :key="node.uuid" :value="node.uuid">{{ node.name }} · {{ node.uuid }}</option>
            </datalist>
            <label>{{ t.simulation }} · {{ t.round }}
              <input id="investigation-round" v-model.number="form.round" type="number" min="0" max="2147483647" :disabled="!hasSimulation && form.round === ''">
            </label>
            <label>{{ t.platform }}
              <select id="investigation-platform" v-model="form.platform" :disabled="!hasSimulation && !form.platform">
                <option value="">—</option><option value="twitter">Twitter</option><option value="reddit">Reddit</option>
              </select>
            </label>
          </div>
        </details>
        <p class="hint">{{ t.scope }} · {{ form.displays.join(' · ') || '—' }}
          <template v-if="form.restrict"> · {{ t.selected }} × {{ form.selected.length }}</template>
          <template v-if="hasFilters"> · {{ form.start || '—' }} → {{ form.end || '—' }} · {{ form.platform }} {{ form.round }}</template>
        </p>
        <button id="investigation-submit" class="primary" :disabled="busy || !form.displays.length || !form.text.trim() ||
          (form.restrict && (!sourceOnly || !form.selected.length)) || !catalogue.methods.includes(form.method)">
          {{ requestId ? t.retry : t.investigate }}
        </button>
        <small v-if="requestId">{{ requestId }}</small>
      </fieldset>
    </form>
    <div v-if="catalogue?.saved.length" class="bar saved">
      <label>{{ t.saved }}
        <select ref="picker" id="investigation-saved" v-model="saved" :disabled="busy">
          <option value="">—</option>
          <option v-for="s in catalogue.saved" :key="s.operation_id" :value="s.operation_id">{{ s.created_at }} · {{ s.operation_id }}</option>
        </select>
      </label>
      <button type="button" id="investigation-reopen" :disabled="busy || !saved" @click="reopen(false)">{{ t.reopen }}</button>
      <button v-if="result" type="button" id="investigation-compare" :disabled="busy || !saved || saved === result.operation_id" @click="reopen(true)">{{ t.compare }}</button>
    </div>
    <p id="investigation-status" role="status" aria-live="polite" aria-atomic="true">
      {{ pending ? t.loading : notice ? t[notice] : result ? (reopened ? decision.previous + ' · ' + decision.recorded + ' · ' : '') + t[result.status] : '' }}
    </p>
    <article v-if="result" id="investigation-result" ref="report">
      <h3>{{ reopened ? decision.previous : t.current }}</h3>
      <p v-if="reopened" class="archive-notice">{{ decision.warning }}</p>
      <p class="scope">{{ result.request.text }}</p>
      <dl class="scope-clock">
        <div><dt>{{ edition[1] }}</dt><dd><time :datetime="result.effective">{{ result.effective }}</time></dd></div>
        <div><dt>{{ edition[2] }}</dt><dd><time :datetime="result.known">{{ result.known }}</time></dd></div>
      </dl>
      <strong role="status">{{ decision.recorded }} · {{ t[result.status] }}</strong>
      <details>
        <summary>{{ t.scope }} · {{ t[result.request.method] }}</summary>
        <p>{{ scope(result) }}</p>
        <small>{{ result.operation_id }} · {{ t.revision }} {{ result.project_revision }}</small>
      </details>
      <details>
        <summary>{{ t.coverage }} · {{ result.hits.length }} / {{ result.request.top_k }}</summary>
        <p v-for="row in result.coverage" :key="row.display_graph_id">
          <strong>{{ t[row.layer] }} · {{ row.display_graph_id }}</strong>
          <span v-for="key in ['scanned','eligible','excluded','unknown','pending']" :key="key"> · {{ t[key] }} {{ row[key] }}</span>
          <strong v-if="row.truncated"> · {{ t.incomplete_scan }}</strong>
        </p>
        <p>{{ t.embedding }} × {{ result.usage.local_embedding_inputs }} · {{ t.reranked }} × {{ result.usage.local_reranking_inputs }}</p>
        <small v-for="id in result.request.evidence_ids" :key="id">{{ id }}</small>
        <small>SHA-256 · {{ result.digest }}</small>
      </details>
      <div v-if="result.conflicts.length" class="scope">
        <strong>{{ reopened ? decision.recorded + ' · ' : '' }}{{ t.competing }}</strong>
        <ul v-for="(group,i) in result.conflicts" :key="i">
          <li v-for="id in group" :key="id">{{ t[edgeIndex.get(id).layer] }} · {{ edgeIndex.get(id).fact }}
            <small>{{ id }}</small>
          </li>
        </ul>
      </div>
      <div class="bar" role="group" :aria-label="t.title">
        <button v-for="tab in ['evidence','paths','history']" :key="tab" :id="'investigation-' + tab"
          type="button" :aria-pressed="view === tab" @click="view = tab">{{ t[tab] }}</button>
        <button type="button" @click="close">{{ t.close }}</button>
      </div>
      <section v-show="view === 'evidence'">
        <p class="hint">{{ t.review }}</p>
        <p v-if="result.hits.length" class="hint">{{ edition[3] }}</p>
        <p v-if="!result.hits.length && !result.events.length">{{ t[result.routes.paths.length ? 'paths' : result.status] }}</p>
        <article v-for="hit in result.hits" :key="hit.evidence_id" class="entry">
          <strong>#{{ hit.rank }} · <bdi>{{ hit.citation.source_name }}</bdi>
            <span v-if="hit.citation.declared_page"> · {{ t.page }} {{ hit.citation.declared_page }}</span>
          </strong>
          <small>{{ t.recorded }} {{ hit.citation.source_recorded_at }}</small>
          <blockquote>{{ hit.citation.excerpt }}</blockquote>
          <details>
            <summary>{{ t.revision }} · {{ hit.citation.source_revision.slice(0, 8) }}</summary>
            <small>{{ t.revision }} {{ hit.citation.source_revision }}</small>
            <small>Unicode [{{ hit.citation.start }}, {{ hit.citation.end }}) · {{ hit.evidence_id }}</small>
          </details>
          <details>
            <summary>{{ t.method }} · {{ t.score }} {{ hit.score }}</summary>
            <p v-for="(rank,m) in hit.ranks" :key="m">{{ t[m] }} · {{ t.rank }} {{ rank }} · {{ t.score }} {{ hit.scores[m] }}</p>
          </details>
          <button v-if="props.original" type="button" class="investigation-original" :disabled="busy" @click="original(hit.citation)">{{ t.original }}</button>
          <small v-for="b in locations[hit.evidence_id]" :key="b.ordinal">{{ t.block }} {{ b.ordinal }}
            <template v-if="b.kind === 'table_cell'"> · {{ t.cell }} {{ b.table }} / {{ b.row }} / {{ b.cell }}</template>
          </small>
        </article>
        <template v-if="result.source_history?.length">
          <h4>{{ t.sourceHistory }}</h4>
          <article v-for="c in result.source_history" :key="c.evidence_id" class="entry">
            <strong>{{ c.source_name }}</strong>
            <small>{{ t.revision }} {{ c.source_revision }} · {{ t.recorded }} {{ c.source_recorded_at }}</small>
            <small>{{ c.evidence_id }} · {{ t.page }} {{ c.declared_page || '—' }} · {{ c.start }}–{{ c.end }}</small>
            <blockquote>{{ c.excerpt }}</blockquote>
            <button v-if="props.original" type="button" :disabled="busy" @click="original(c)">{{ t.original }}</button>
          </article>
        </template>
        <article v-for="event in result.events" :key="event.id" class="entry">
          <strong>{{ t.simulation }} · {{ event.platform }} · {{ t.round }} {{ event.round }}</strong>
          <p>{{ event.actor || t.unknown }} · {{ event.actor_id }} · {{ event.action || event.kind }} · {{ event.outcome }}</p>
          <blockquote v-if="event.content">{{ event.content }}</blockquote>
          <small>{{ event.display_graph_id }} · {{ t.recorded }} {{ event.recorded_at }} · {{ event.id }}</small>
          <details>
            <summary>{{ t.run }} · {{ event.run_id }}</summary>
            <small>{{ t.branch }} {{ event.branch_id || '—' }} · {{ event.source_run_id }} · {{ event.checkpoint_sha256 }}</small>
            <small>{{ event.native_id }} · SHA-256 {{ event.sha256 }} · {{ t.graph }} {{ event.graph_sha256 }}</small>
            <small>{{ event.episode_id }} · {{ event.evidence }} · {{ event.completed_at }}</small>
          </details>
        </article>
      </section>
      <section v-show="view === 'paths'">
        <h4>{{ t[result.routes.status] }}</h4>
        <div class="bar">
          <button v-for="(path,i) in result.routes.paths" :key="i" type="button" :aria-pressed="pathIndex === i"
            @click="pathIndex = i">#{{ i+1 }} · {{ t[path.reason] }} · {{ t.score }} {{ path.score }}</button>
        </div>
        <template v-if="selectedPath">
          <div class="route" :aria-label="t.paths" role="group">
            <span>{{ result.request.source_node_id }}</span> → <mark>{{ selectedPath.middle }}</mark>
            {{ selectedPath.reason === 'shared_neighbor' ? '←' : '→' }} <span>{{ result.request.target_node_id }}</span>
          </div>
          <ol>
            <li v-for="e in selectedPath.edge_ids.map(id => edgeIndex.get(id))" :key="e.provider_id">
              <details>
                <summary>{{ e.name }} · {{ e.fact }}</summary>
                <small>{{ e.source_node_id }} → {{ e.target_node_id }}</small>
                <small>{{ t[e.layer] }} · {{ e.display_graph_id }} · {{ e.provider_id }} · {{ e.episode_ids.join(' · ') }}</small>
                <small>{{ t.effective }} {{ e.valid_at || t.unknown }} · {{ t.recorded }} {{ e.created_at }}</small>
                <small v-if="e.invalid_at">{{ t.until }} {{ e.invalid_at }} · {{ t.expired }} {{ e.expired_at }}</small>
                <div v-for="c in e.evidence_ids.map(id => refIndex.get(id))" :key="c.evidence_id">
                  <strong>{{ c.source_name }}</strong>
                  <small>{{ c.evidence_id }} · {{ c.source_revision }} · {{ t.page }} {{ c.declared_page || '—' }} · {{ c.start }}–{{ c.end }}</small>
                  <blockquote>{{ c.excerpt }}</blockquote>
                  <button v-if="props.original" type="button" :disabled="busy" @click="original(c)">{{ t.original }}</button>
                </div>
              </details>
            </li>
          </ol>
          <button type="button" :disabled="busy || !!result.request.evidence_ids && !form.restrict" @click="nextHop">{{ t.continue }}</button>
        </template>
      </section>
      <section v-show="view === 'history'">
        <div v-if="comparison" class="bar">
          <label v-if="anchorCount">{{ t.anchor }}
            <select :value="anchor" @change="link(Number($event.target.value))">
              <option v-for="n in anchorCount" :key="n" :value="n - 1">#{{ n }}</option>
            </select>
          </label>
          <button type="button" @click="close">{{ t.close }} · {{ t.other }}</button>
        </div>
        <div class="panes">
          <article v-for="(item,i) in panes" :key="item.operation_id" tabindex="0" :aria-label="i || reopened ? decision.previous : t.current" class="pane">
            <strong>{{ i || reopened ? decision.previous : t.current }}</strong>
            <p v-if="i || reopened" class="archive-notice">{{ decision.warning }}</p>
            <p>{{ scope(item) }}</p>
            <small>{{ item.operation_id }}</small>
            <div v-for="h in item.history" :key="h.provider_id" class="entry">
              <strong>{{ h.display_graph_id }} · {{ h.fact }}</strong>
              <small>{{ h.provider_id }} · {{ t.effective }} {{ h.valid_at || t.unknown }}</small>
              <small v-if="h.invalid_at">{{ t.until }} {{ h.invalid_at }} · {{ t.expired }} {{ h.expired_at }}</small>
              <small>{{ h.evidence_ids.join(' · ') }}</small>
            </div>
            <h4 v-if="item.source_history?.length">{{ t.sourceHistory }}</h4>
            <div v-for="c in item.source_history" :key="c.evidence_id" class="entry">
              <strong>{{ c.source_name }}</strong>
              <small>{{ t.revision }} {{ c.source_revision }} · {{ t.recorded }} {{ c.source_recorded_at }}</small>
              <small>{{ c.evidence_id }} · {{ t.page }} {{ c.declared_page || '—' }} · {{ c.start }}–{{ c.end }}</small>
              <blockquote>{{ c.excerpt }}</blockquote>
            </div>
            <h4 v-if="item.source_history?.length && item.citations.length">{{ t.evidence }}</h4>
            <div v-for="(c,n) in item.citations" :key="c.evidence_id" class="entry" :data-anchor="!!comparison && n === anchor">
              <button v-if="comparison" type="button" :aria-pressed="anchor === n" @click="link(n)">#{{ n+1 }} · {{ t.anchor }}</button>
              <strong>{{ c.source_name }}</strong>
              <small>{{ t.revision }} {{ c.source_revision }} · {{ t.recorded }} {{ c.source_recorded_at }}</small>
              <small>{{ c.evidence_id }} · {{ t.page }} {{ c.declared_page || '—' }} · {{ c.start }}–{{ c.end }}</small>
              <blockquote>{{ c.excerpt }}</blockquote>
            </div>
          </article>
        </div>
      </section>
      <section v-if="discuss && canAsk" class="entry">
        <p id="investigation-quote-language">{{ t.quoteLanguage }}</p>
        <button type="button" v-if="discussion" :disabled="busy" @click="restore">{{ t.restore }}</button>
        <article v-for="turn in turns" :key="turn.operation_id" class="entry">
          <strong>{{ turn.question }}</strong>
          <p v-if="turn.references.length" class="verbatim">{{ turn.answer }}</p>
          <small v-if="!turn.references.length">{{ t.insufficient_evidence }}</small>
          <details v-for="id in turn.references" :key="id">
            <summary>{{ refIndex.get(id).source_name }} · {{ id }}</summary>
            <small>{{ refIndex.get(id).source_revision }} · {{ refIndex.get(id).start }}–{{ refIndex.get(id).end }}</small>
            <blockquote>{{ refIndex.get(id).excerpt }}</blockquote>
          </details>
          <button v-if="reviewLabel" type="button" @click="emit('review', { kind: 'investigation', investigation_id: result.operation_id, operation_id: turn.operation_id })">{{ reviewLabel }}</button>
          <small>{{ turn.operation_id }} · {{ t.held }} {{ turn.cost.held_microusd }} μUSD · {{ t.estimated }} {{ turn.cost.estimated_microusd }} μUSD</small>
        </article>
        <form @submit.prevent="talk">
          <label>{{ turns.length ? t.ask : t.question }}
            <textarea id="investigation-followup" v-model="answer" aria-describedby="investigation-quote-language" :disabled="disabled" required rows="2" maxlength="2000" @compositionstart="cancel"></textarea>
          </label>
          <button id="investigation-ask" :disabled="busy || !answer.trim()">{{ turnId ? t.retry : t.generate }}</button>
          <small v-if="turnId">{{ turnId }}</small>
        </form>
      </section>
      <div class="bar entry" v-if="!comparison">
        <button type="button" id="investigation-report" :disabled="busy" @click="exportRecord(false)">{{ t.download }} · {{ t.report }}</button>
        <button type="button" id="investigation-json" :disabled="busy" @click="exportRecord(true)">{{ t.download }} · JSON</button>
      </div>
    </article>
  </section>
</template>

<style scoped>
.investigation {
  margin-bottom: 24px; padding: clamp(12px, 3vw, 24px); min-width: 0;
  background: var(--surface); color: var(--ink); border: 1px solid var(--border);
  border-radius: 8px; overflow-wrap: anywhere; line-height: 1.5;
}
.investigation * { box-sizing: border-box; min-width: 0; max-width: 100%; }
.archive-notice { padding: 12px; border-inline-start: 4px solid var(--accent); background: var(--canvas); }
h2 { margin: 0; font-size: 1.25rem; }
h3, h4, p { margin: 8px 0; }
fieldset, form { padding: 0; border: 0; margin: 12px 0 0; }
.bar, .choices, .panes { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; }
.saved { align-items: end; margin-top: 16px; }
.saved label { flex: 1 1 15rem; }
.fields { display: grid; gap: 8px 12px; grid-template-columns: repeat(auto-fit,minmax(min(100%,15rem),1fr)); margin-top: 12px; }
label { display: grid; gap: 4px; font-weight: 550; }
.choices label { display: flex; align-items: center; gap: 8px; min-height: 44px; }
input, textarea, select, button {
  display: block; min-height: 44px; padding: 8px; font: inherit; color: inherit;
  border: 1px solid var(--control-border,var(--border)); border-radius: 5px; background: var(--surface);
}
input, textarea, select { width: 100%; font-weight: 400; }
input[type=checkbox] { flex: 0 0 20px; min-height: 20px; width: 20px; height: 20px; accent-color: var(--primary); }
textarea { resize: vertical; }
summary, button { min-height: 44px; padding: 10px 0; color: var(--primary); cursor: pointer; font-weight: 550; }
button { padding: 8px 12px; white-space: normal; overflow-wrap: anywhere; }
button.primary, button[aria-pressed=true] { background: var(--primary); color: white; }
:disabled { opacity: .68; cursor: default; }
:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
small, .hint { display: block; color: var(--muted); font-size: .875rem; font-weight: 400; }
#investigation-status:empty { margin: 0; }
#investigation-status { font-weight: 600; }
.entry, .scope { border-top: 1px solid var(--border); margin-top: 12px; padding-top: 12px; }
.scope, blockquote { margin: 8px 0; padding: 8px 12px; border-left: 3px solid var(--primary); background: var(--canvas); }
blockquote, .verbatim { white-space: pre-wrap; }
.list { width: 100%; overflow: auto; max-height: 14rem; padding: 6px; }
ol, ul { padding-inline-start: 1.5rem; }
.route { display: grid; grid-template-columns: 1fr auto 1fr auto 1fr; gap: 6px; margin-top: 12px; align-items: center; font-size: .875rem; }
.route span, mark { padding: 6px; background: var(--canvas); border: 1px solid var(--border); border-radius: 5px; }
mark { border-color: var(--primary); color: var(--primary); font-weight: bold; }
.panes { align-items: start; margin-top: 12px; }
.pane { flex: 1 1 17rem; max-height: 60vh; overflow: auto; padding: 10px; border: 1px solid var(--border); }
[data-anchor=true] { border-top: 3px solid var(--primary); }
@media (max-width: 480px) { .route { display: flex; flex-wrap: wrap; } }
.scope-clock { display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:1rem;padding:1rem;background:var(--canvas);border-radius:.65rem }
.scope-clock dt { font-weight:600;color:var(--muted) }
.scope-clock dd { margin:.2rem 0 0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums }
#investigation-result .entry blockquote { line-height:1.7;max-inline-size:68ch;margin:1rem 0;border-inline-start:3px solid var(--primary);padding-inline-start:1rem }
</style>
