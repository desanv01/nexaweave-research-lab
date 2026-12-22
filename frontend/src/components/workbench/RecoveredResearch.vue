<script setup>
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
const props = defineProps({ project: Object, labels: Object, busy: Boolean })
const emit = defineEmits(['request'])
const known = props.project.receipt
const seals = props.project.history['mf_activity.recordings'] || []
const selectedRun = ref(seals[0]?.run_id), recording = shallowRef(null)
const stream = ref('events'), cursor = ref(0)
const frame = computed(() => recording.value?.[stream.value][cursor.value])
watch(selectedRun, () => { recording.value = null })
watch(stream, () => { cursor.value = 0 })
function replay() {
  const seal = seals.find(s => s.run_id === selectedRun.value)
  if (!seal || props.busy) return
  recording.value = null
  request('replay', { seal, display(data) {
    cursor.value = 0
    stream.value = 'events'
    recording.value = data
  } })
}
const query = ref(''), category = ref(''), page = ref(0), indexed = shallowRef(null)
const active = shallowRef(null), passageTitle = ref(null), searchInput = ref(null)
const documents = props.project.documents
const mapping = props.project.mapping
const evidence = new Map(), localIds = new Map()
for (const doc of documents) {
  for (const passage of doc.passages) {
    evidence.set(passage.evidence_id, { doc, passage })
    localIds.set(mapping[passage.evidence_id], passage.evidence_id)
  }
}
function request(action, input) { emit('request', action, { ...input, known }) }
function searchIndex() {
  const text = query.value.trim()
  if (!text || props.busy) return
  indexed.value = null
  request('search', { text, display(items) {
    const results = items.map(item => {
      const origin = localIds.get(item.evidence_id)
      const entry = evidence.get(origin)
      if (!entry || entry.passage.excerpt !== item.excerpt) throw new Error()
      return entry
    })
    if (text === query.value.trim()) indexed.value = results
  } })
}
let launcher
function follow({ doc, passage }, event) {
  launcher = event.currentTarget
  active.value = null
  request('citation', { source: doc.source_revision, evidence: passage.evidence_id, digest: passage.excerpt_sha256,
    display(source, verified) {
      active.value = { doc: source, passage: verified }
      nextTick(() => passageTitle.value?.focus())
    } })
}
function closePassage() {
  active.value = null
  nextTick(() => (launcher?.isConnected ? launcher : searchInput.value)?.focus())
}

// Link only declared evidence identifiers. A UUID embedded in prose is not a citation.
function citations(value, result = new Map()) {
  if (value && typeof value === 'object') {
    for (const [key, field] of Object.entries(value)) {
      if (key === 'evidence_id' || key === 'evidence_ids') {
        for (const id of Array.isArray(field) ? field : [field]) {
          const item = evidence.get(id)
          if (item && (!value.source_revision || value.source_revision === item.doc.source_revision) &&
              (!value.excerpt_sha256 || value.excerpt_sha256 === item.passage.excerpt_sha256)) result.set(id, item)
        }
      } else citations(field, result)
    }
  }
  return result
}
const records = []
function add(kind, value) {
  const row = value?.properties || value
  const at = [row?.recorded_at,row?.created_at,row?.sealed_at,row?.updated_at,row?.valid_at].find(v => typeof v === 'string' && Number.isFinite(Date.parse(v)))
  const summary = [row?.fact,row?.claim,row?.text,row?.answer_prefix,row?.title,row?.name,row?.reason,row?.verdict,
    row?.observed?.fact,row?.result?.answer,row?.state,row?.status,row?.kind].find(v => typeof v === 'string' && v)
  records.push({ index: records.length, kind, value, at, time: at ? Date.parse(at) : -Infinity, summary })
}
for (const [kind, items] of Object.entries(props.project.history)) for (const row of items) add(kind, row)
for (const {scope,nodes,edges} of props.project.graphs) {
  for (const node of nodes) add('nodes', { scope, ...node })
  for (const edge of edges) add('edges', { scope, ...edge })
}
for (const row of props.project.legacy) add('legacy', row)
records.sort((a,b) => b.time - a.time || a.index - b.index)
const kinds = [...new Set(records.map(r => r.kind))]
const label = key => Object.hasOwn(props.labels, key) && typeof props.labels[key] === 'string'
  ? props.labels[key] : props.labels.otherRecords
const needle = computed(() => query.value.trim().toLowerCase())
const match = value => !needle.value || JSON.stringify(value).toLowerCase().includes(needle.value)
const filtered = computed(() => records.filter(row => (!category.value || category.value === row.kind) && match(row.value)))
const pageSize = 12
const shown = computed(() => filtered.value.slice(page.value * pageSize, (page.value + 1) * pageSize)
  .map(row => ({ ...row, references:[...citations(row.value).values()] })))
const shownDocs = computed(() => documents.filter(match))
const expanded = ref(null), openDocs = ref(new Set())
function toggleDocument(event, revision) {
  if (event.currentTarget.open) openDocs.value.add(revision)
  else openDocs.value.delete(revision)
}
watch([category, query], () => { page.value = 0; indexed.value = active.value = null; expanded.value = null })
</script>

<template>
  <div class="comparison">
    <div class="panel">
      <strong>{{ labels.from }}</strong>
      <p><code>{{ project.history.origin?.[0]?.project_id || documents[0]?.project_id || known.sha256 }}</code></p>
      <span>{{ labels.documents }} {{ project.summary.documents }} · {{ labels.graphs }} {{ project.summary.graphs }}</span>
    </div>
    <div class="panel">
      <strong>{{ labels.to }}</strong>
      <p><code>{{ known.target_id }}</code></p>
      <span>{{ labels.documents }} {{ documents.length }} · {{ labels.graphs }} {{ project.graphs.length }}</span>
    </div>
  </div>
  <ul v-if="project.summary.omissions?.length">
    <li v-for="(reason,i) in project.summary.omissions" :key="i">
      <bdi>{{ Object.hasOwn(labels,reason) ? labels[reason] : reason }}</bdi>
    </li>
  </ul>
  <p>{{ labels.localIndex }}</p>
  <details v-if="seals.length" class="panel playback">
    <summary>{{ labels.replay }} · {{ seals.length }}</summary>
    <label>{{ labels.run }}
      <select v-model="selectedRun" :disabled="busy">
        <option v-for="seal in seals" :key="seal.run_id" :value="seal.run_id">{{ seal.run_id }} · {{ seal.sealed_at }}</option>
      </select>
    </label>
    <button class="replay-recording" type="button" :disabled="busy" @click="replay">{{ labels.replay }}</button>
    <template v-if="recording">
      <p>{{ labels.revision }} · <code>{{ recording.revision }}</code></p>
      <div class="controls">
        <label v-for="key in ['events','journal']" :key="key" class="choice">
          <input type="radio" name="recovered-stream" :value="key" v-model="stream" :disabled="!recording[key].length">
          {{ labels[key] }} · {{ recording[key].length }}
        </label>
      </div>
      <div v-if="frame" class="controls">
        <button type="button" :disabled="!cursor" @click="cursor--">{{ labels.previous }}</button>
        <span role="status">{{ cursor + 1 }} / {{ recording[stream].length }} · {{ frame.platform }} · {{ labels.eventLabel(frame.kind) }}
          <span v-if="frame.round != null"> · {{ labels.round }} {{ frame.round }}</span>
        </span>
        <button type="button" :disabled="cursor + 1 >= recording[stream].length" @click="cursor++">{{ labels.next }}</button>
      </div>
      <pre tabindex="0" role="region" :aria-label="labels.raw">{{ JSON.stringify(frame, null, 2) }}</pre>
    </template>
  </details>
  <form @submit.prevent="searchIndex">
    <label>{{ labels.search }}<input id="recovered-search" ref="searchInput" type="search" v-model="query" :disabled="busy" maxlength="1024" autocomplete="off"></label>
    <button type="submit" class="search-destination" :disabled="busy || !needle">{{ labels.index }}</button>
  </form>
  <div v-if="indexed" class="panel">
    <p role="status">{{ labels.results }} · {{ indexed.length }}</p>
    <article v-for="item in indexed" :key="item.passage.evidence_id">
      <p><bdi>{{ item.doc.name }}</bdi></p>
      <blockquote>{{ item.passage.excerpt }}</blockquote>
      <button type="button" class="follow-citation" :disabled="busy" @click="follow(item,$event)">{{ labels.citation }}</button>
    </article>
  </div>
  <section v-if="active" class="panel passage" @keydown.esc.stop.prevent="closePassage">
    <div class="controls">
      <h4 ref="passageTitle" tabindex="-1">{{ labels.passage }} · <bdi>{{ active.doc.name }}</bdi></h4>
      <button type="button" @click="closePassage">{{ labels.close }}</button>
    </div>
    <p><span v-if="active.passage.page">{{ labels.page }} {{ active.passage.page }} · </span>{{ labels.offset }} [{{ active.passage.start }}, {{ active.passage.end }})</p>
    <blockquote>{{ active.passage.excerpt }}</blockquote>
    <details>
      <summary>{{ labels.mapping }}</summary>
      <div class="comparison">
        <div v-for="key in ['from','to']" :key="key">
          <strong>{{ labels[key] }}</strong>
          <p><code>{{ key === 'from' ? active.doc.source_revision : mapping[active.doc.source_revision] }}</code></p>
          <p>{{ labels.evidence }} · <code>{{ key === 'from' ? active.passage.evidence_id : mapping[active.passage.evidence_id] }}</code></p>
        </div>
      </div>
      <code>SHA-256 · {{ active.passage.excerpt_sha256 }}</code>
    </details>
    <button v-if="active.doc.original" type="button" class="download-original" :disabled="busy" @click="request('original',{document:active.doc})">{{ labels.download }}</button>
    <p v-else>{{ labels.noFile }}</p>
  </section>
  <section class="panel">
    <h4>{{ labels.timeline }}</h4>
    <label>{{ labels.category }}
      <select id="history-category" v-model="category" :disabled="busy">
        <option value="">{{ labels.all }}</option>
        <option v-for="kind in kinds" :key="kind" :value="kind">{{ label(kind) }}</option>
      </select>
    </label>
    <p role="status">{{ labels.results }} · {{ filtered.length }}</p>
    <article v-for="row in shown" :key="row.index" class="history-row">
      <time v-if="row.at" :datetime="row.at">{{ row.at }}</time>
      <strong>{{ label(row.kind) }}</strong>
      <p v-if="row.summary"><bdi>{{ row.summary }}</bdi></p>
      <div class="controls">
        <button type="button" :aria-expanded="expanded === row.index" :aria-label="labels.record + ' · ' + label(row.kind) + ' #' + (row.index + 1)" @click="expanded = expanded === row.index ? null : row.index">{{ labels.record }}</button>
        <button v-for="item in row.references" :key="item.passage.evidence_id" type="button" class="follow-citation" :disabled="busy" @click="follow(item,$event)">
          {{ labels.citation }} · <bdi>{{ item.doc.name }}</bdi> · {{ item.passage.start }}–{{ item.passage.end }}
        </button>
      </div>
      <pre v-if="expanded === row.index" tabindex="0" role="region" :aria-label="labels.raw">{{ JSON.stringify(row.value, null, 2) }}</pre>
    </article>
    <div v-if="filtered.length > pageSize" class="controls">
      <button type="button" :disabled="page === 0 || busy" @click="page--">{{ labels.previous }}</button>
      <span>{{ page + 1 }} / {{ Math.ceil(filtered.length / pageSize) }}</span>
      <button type="button" :disabled="(page+1)*pageSize >= filtered.length || busy" @click="page++">{{ labels.next }}</button>
    </div>
  </section>
  <section class="panel">
    <h4>{{ labels.documents }} · {{ shownDocs.length }}</h4>
    <details v-for="doc in shownDocs" :key="doc.source_revision" @toggle="toggleDocument($event,doc.source_revision)">
      <summary><bdi>{{ doc.name }}</bdi> · {{ doc.recorded_at }}</summary>
      <template v-if="openDocs.has(doc.source_revision)">
      <p><code>{{ doc.source_revision }}</code> → <code>{{ mapping[doc.source_revision] }}</code></p>
      <button type="button" v-if="doc.original" :disabled="busy" class="download-original" @click="request('original',{document:doc})">{{ labels.download }}</button>
      <p v-else>{{ labels.noFile }}</p>
      <details><summary>{{ labels.raw }}</summary><pre tabindex="0">{{ JSON.stringify(doc.original, null, 2) }}</pre></details>
      <article v-for="p in doc.passages" :key="p.evidence_id">
        <blockquote>{{ p.excerpt }}</blockquote>
        <button type="button" :disabled="busy" class="follow-citation" @click="follow({doc,passage:p},$event)">{{ labels.citation }} · {{ p.start }}–{{ p.end }}</button>
      </article>
      <details><summary>{{ labels.record }}</summary><pre tabindex="0">{{ doc.text }}</pre></details>
      </template>
    </details>
  </section>
  <details v-if="project.archives.length" class="panel">
    <summary>{{ labels.files }} · {{ project.archives.length }}</summary>
    <article v-for="(archive,index) in project.archives" :key="index">
      <strong><bdi>{{ archive.name }}</bdi> · {{ labels.bytes }} {{ archive.byte_length }}</strong>
      <p><code>{{ archive.sha256 }}</code></p>
      <button type="button" class="download-archive" :disabled="busy" @click="request('archive',{archive})">{{ labels.file }}</button>
    </article>
  </details>
</template>

<style scoped>
.passage { border-inline-start:4px solid var(--primary) }
blockquote { white-space:pre-wrap; margin:12px 0; background:var(--canvas); padding:14px }
article { border-top:1px solid var(--border); padding-block:12px }
time { color:var(--muted); display:block; font-size:.9rem }
h4 { margin:0 0 8px }
.controls { margin:10px 0 }
</style>
