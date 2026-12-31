<script setup>
import { computed, ref, watch } from 'vue'
import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation } from 'd3'
import { journeyCopy } from '../../i18n/journey.js'
import { copyFor } from '../../i18n/workbench.js'

const props = defineProps({
  graph: Object, locale: String, pathCopy: Object, locked: Boolean,
  source: String, target: String, choose: Function,
})
const labels = computed(() => journeyCopy[props.locale])
const copy = computed(() => copyFor(props.locale))
const search = ref(''), page = ref(0), selection = ref('')
const limit = 18
const nodes = computed(() => {
  const term = search.value.trim().toLowerCase()
  return term ? props.graph.nodes.filter(n => (n.name || n.uuid).toLowerCase().includes(term)) : props.graph.nodes
})
const visible = computed(() => nodes.value.slice(page.value * limit, (page.value + 1) * limit))
const selected = computed(() => visible.value.find(n => n.uuid === selection.value))
const adjacent = computed(() => selected.value ? props.graph.edges.filter(e =>
  e.source_node_uuid === selection.value || e.target_node_uuid === selection.value) : [])
watch([search, () => props.graph], () => { page.value = 0; selection.value = '' })
watch(page, () => { selection.value = '' })
function select(id) { selection.value = id === selection.value ? '' : id }
function linked(edge) { return edge.source.id === selection.value || edge.target.id === selection.value }

// The layout mutates only these small page-local copies. The full evidence
// graph, edge direction and both path endpoints stay under Workbench control.
const map = computed(() => {
  const points = visible.value.map(n => ({ id: n.uuid, name: n.name || n.uuid }))
  if (!points.length) return { points, links: [] }
  const ids = new Set(points.map(n => n.id))
  const links = props.graph.edges.filter(e => ids.has(e.source_node_uuid) && ids.has(e.target_node_uuid))
    .map(e => ({ id: e.uuid, source: e.source_node_uuid, target: e.target_node_uuid }))
  const simulation = forceSimulation(points).stop()
    .force('link', forceLink(links).id(d => d.id).distance(110))
    .force('charge', forceManyBody().strength(-560))
    .force('collide', forceCollide(34))
    .force('center', forceCenter(0, 0))
  simulation.tick(70)
  const scale = Math.max(1, ...points.map(p => Math.max(Math.abs(p.x) / 198, Math.abs(p.y) / 146)))
  for (const p of points) {
    p.x = 230 + p.x / scale
    p.y = 176 + p.y / scale
  }
  return { points, links }
})
const caption = name => Array.from(name).length > 18 ? Array.from(name).slice(0, 17).join('') + '…' : name
</script>
<template>
  <section class="network" :aria-label="copy.overview">
    <label>{{ labels.find }}<input type="search" v-model="search" autocomplete="off"></label>
    <p v-if="!visible.length" role="status">{{ search ? labels.noMatch : labels.graphEmpty }}</p>
    <template v-else>
      <p>{{ labels.graphHint }}</p>
      <svg class="map" viewBox="0 0 460 352" aria-hidden="true" focusable="false">
        <line v-for="link in map.links" :key="link.id" :x1="link.source.x" :y1="link.source.y"
          :x2="link.target.x" :y2="link.target.y" :class="{ active: linked(link) }" />
        <g v-for="point in map.points" :key="point.id" :transform="'translate(' + point.x + ',' + point.y + ')'"
          :class="{ selected: selection === point.id, endpoint: point.id === source || point.id === target }"
          @click="select(point.id)">
          <title>{{ point.name }}</title>
          <circle r="20" class="hit"/>
          <circle r="10"/>
          <text v-if="selection === point.id || visible.length <= 6 || point.id === source || point.id === target"
            :text-anchor="point.x > 230 ? 'end' : 'start'" :x="point.x > 230 ? -15 : 15" y="5">{{ caption(point.name) }}</text>
        </g>
      </svg>
      <div class="entities" role="group" :aria-label="labels.list">
        <button type="button" v-for="node in visible" :key="node.uuid" :aria-pressed="selection === node.uuid"
          @click="select(node.uuid)">{{ node.name || node.uuid }}</button>
      </div>
      <nav v-if="nodes.length > limit" :aria-label="labels.list">
        <button type="button" :disabled="!page" @click="page--">{{ copy.previous }}</button>
        <span>{{ copy.range }} {{ page + 1 }} / {{ Math.ceil(nodes.length / limit) }}</span>
        <button type="button" :disabled="(page+1)*limit >= nodes.length" @click="page++">{{ copy.next }}</button>
      </nav>
      <div v-if="selected" class="selection">
        <h3>{{ labels.selected }} · {{ selected.name || selected.uuid }}</h3>
        <code>{{ selected.uuid }}</code>
        <p>{{ selected.summary }}</p><p>{{ selected.fact }}</p>
        <div class="choices">
          <button type="button" :aria-pressed="source === selected.uuid" :disabled="locked || target === selected.uuid"
            @click="choose('source', selected.uuid)">{{ pathCopy.chooseStart }}</button>
          <button type="button" :aria-pressed="target === selected.uuid" :disabled="locked || source === selected.uuid"
            @click="choose('target', selected.uuid)">{{ pathCopy.chooseDestination }}</button>
        </div>
        <details v-if="adjacent.length" :key="selection">
          <summary>{{ labels.neighbors }} · {{ adjacent.length }}</summary>
          <ul>
            <li v-for="edge in adjacent" :key="edge.uuid">
              <bdi>{{ edge.source_node_name }}</bdi> → <bdi>{{ edge.target_node_name }}</bdi>
              <p>{{ edge.name }} · {{ edge.fact }}</p><code>{{ edge.uuid }}</code>
            </li>
          </ul>
        </details>
      </div>
    </template>
  </section>
</template>
<style scoped>
.network { margin-block: 18px; min-width: 0 }
label { display: grid; gap: 6px; font-weight: 600 }
input,button { font: inherit; border: 1px solid var(--control-border); background: var(--surface); color: inherit; min-width: 0; max-width: 100%; min-height: 44px; padding: 8px 12px; border-radius: 6px }
button,summary { cursor: pointer; overflow-wrap: anywhere }
summary { padding-block: 12px }
p,code { font-size: .9rem; margin-block: 8px; color: var(--muted) }
ul { padding-left: 18px }
li + li { margin-top: 10px }
nav,.choices { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-block: 12px }
.entities { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(130px,100%),1fr)); gap: 8px; margin-top: 12px }
.entities button { font-size: .9rem; text-align: start; border-radius: 8px }
button:hover:not(:disabled),button[aria-pressed=true] { color: var(--primary); border-color: currentColor; background: var(--tint) }
button[aria-pressed=true] { font-weight: bold }
button:disabled { opacity: .6; cursor: default }
.selection { padding: 16px; background: var(--canvas); border-inline-start: 3px solid var(--primary); margin-top: 16px; border-radius: 0 10px 10px 0 }
.selection h3 { font: 600 1.18rem/1.35 var(--heading,system-ui,sans-serif); margin-bottom: 6px }
.selection code { font: .85rem/1.55 var(--identifier,Consolas,monospace); overflow-wrap: anywhere }
.map {
  width: 100%;
  display: block;
  max-height: 50vh;
  border-radius: 12px;
  border: 1px solid var(--border);
  background: radial-gradient(var(--border) 1px, transparent 1.2px) center/18px 18px, var(--canvas);
}
line { stroke: var(--control-border); stroke-width: 1; opacity: .65 }
line.active { stroke: var(--primary); stroke-width: 2.5; opacity: 1 }
g { cursor: pointer }
circle { fill: var(--tint); stroke: var(--primary); stroke-width: 1.6 }
circle.hit { fill: transparent; stroke: transparent }
g:hover circle,g.selected circle { stroke: var(--primary); stroke-width: 2 }
g.endpoint circle:not(.hit) { fill: var(--ink); stroke: var(--surface); stroke-width: 2 }
g.selected circle:not(.hit) { fill: var(--primary); stroke: var(--surface); stroke-width: 2 }
g.selected circle.hit { stroke: var(--primary); stroke-width: 1.5 }
text { font-size: 14px; font-weight: 650; fill: var(--ink); stroke: var(--canvas); stroke-width: 5px; paint-order: stroke }
@media (forced-colors: active) {
  circle,line { stroke: CanvasText }
  circle:not(.hit) { fill: Canvas }
  text { fill: CanvasText }
  line.active, g.selected circle { stroke: Highlight }
}
</style>
