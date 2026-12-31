<script setup>
import { ref } from 'vue'
const historyButton = ref(null)
defineExpose({ focusHistory: () => historyButton.value?.focus() })
defineProps({ labels: Object, stage: Number, home: String, recent: Boolean, working: Boolean })
defineEmits(['navigate', 'history'])
function moveFocus(event) {
  const options = [...event.currentTarget.querySelectorAll('button')]
  const current = options.indexOf(event.target)
  if (current < 0 || event.altKey || event.ctrlKey || event.metaKey) return
  const offset = { ArrowUp: -1, ArrowLeft: -1, ArrowRight: 1, ArrowDown: 1 }[event.key]
  if (!offset && !['Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 :
    (current + offset + options.length) % options.length
  options[next].focus()
}
const glyphs = [
  'M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10l-7-7Zm0 0v7h7M8 14h8M8 17h5',
  'M4 5h4m4 0h8M4 12h10m4 0h2M4 19h2m4 0h10M8 3v4h4V3H8Zm6 7v4h4v-4h-4Zm-8 7v4h4v-4H6Z',
  'M6 4v16l14-8L6 4Z',
  'M4 3v18h17M8 16v-3m5 3V6m5 10V9',
  'M19 11V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12l5-4h9a2 2 0 0 0 2-2ZM8 7h6M8 10h3m-2 7h7l5 4v-6',
]
</script>
<template>
  <nav class="rail" :aria-label="labels.navigation" @keydown="moveFocus">
    <RouterLink to="/" :aria-label="home" :title="home" class="mirror">
      <svg width="44" height="28" viewBox="0 0 44 28" aria-hidden="true">
        <path d="M2 3C20 3 24 25 42 25M2 25C20 25 24 3 42 3M10 5C1 5 1 23 10 23M34 5C43 5 43 23 34 23"/>
      </svg>
      <span>NexaWeave</span>
    </RouterLink>
    <div class="rail-label">{{ labels.navigation }}</div>
    <button v-for="(glyph,i) in glyphs" :key="i" type="button" :aria-current="working && i === stage ? 'step' : undefined"
      :aria-label="(i+1) + ' · ' + labels.stages[i]" :title="labels.stages[i]" :data-stage="i+1"
      @click="$emit('navigate', i)">
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path :d="glyph"/></svg>
      <span>{{ labels.short[i] }}</span><small aria-hidden="true">0{{ i + 1 }}</small>
    </button>
    <button ref="historyButton" class="history recent-toggle" type="button" :title="labels.history" aria-controls="recent-panel" :aria-expanded="recent"
      @click="$emit('history', $event.currentTarget)">
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 4v6h6M3 10a9 9 0 1 1 1 7M12 7v6l4 2"/></svg>
      <span>{{ labels.history }}</span>
    </button>
  </nav>
</template>
<style scoped>
.rail {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: stretch;
  padding: 4px 6px 16px;
  position: sticky;
  top: 0;
  height: 100dvh;
  overflow-y: auto;
  scroll-padding-block: 8px;
  background: #0c262e;
  color: #d2e1e3;
  scrollbar-color: #76909c #0c262e;
}
button,.mirror {
  font: inherit;
  font-size: .79rem;
  font-weight: 600;
  line-height: 1.35;
  color: inherit;
  border: 1px solid transparent;
  background: transparent;
  display: grid;
  justify-items: center;
  align-content: center;
  gap: 6px;
  border-radius: 7px;
  cursor: pointer;
  padding: 11px 2px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.mirror { min-height: 60px; margin-bottom: 6px; color: #7eead6; text-decoration: none }
.mirror span, .rail-label, button small { display: none }
.rail-label { padding: 20px 12px 12px; color: #a7c4c8; font-size: .78rem; letter-spacing: .07em; text-transform: uppercase; font-weight: 650 }
button small { font: .825rem/1.4 var(--identifier); margin-inline-start: auto; opacity: .87 }
button { min-height: 44px; flex-shrink: 0 }
svg { fill: none; stroke: currentColor; stroke-width: 1.65; stroke-linejoin: round; stroke-linecap: round }
button:hover,.mirror:hover { background: #183c44; color: white }
button[aria-current],button[aria-expanded=true] {
  color: #e6fffb;
  background: #15474b;
  box-shadow: inset 3px 0 #69ead2;
}
button[aria-expanded=true] { border-color: #699f9e; box-shadow: none }
button[aria-current] svg, button[aria-expanded=true] svg { color: #66e5ce }
.history { margin-top: auto }
.rail :focus-visible { outline: 2px solid white; outline-offset: 2px }
@media (min-width: 1180px) {
  .rail { padding: 0 12px 20px; gap: 4px }
  .rail-label, .mirror span, button small { display: block }
  .mirror { display: flex; gap: 10px; align-items: center; justify-content: start; padding-inline: 12px; min-height: 64px; border-bottom: 1px solid #29464d; border-radius: 0 }
  .mirror svg { width: 34px }
  .mirror span { color: #f3fafc; font-size: 1.23rem; letter-spacing: -.04em; font-weight: 650 }
  button {
    grid-template-columns: 22px minmax(0,1fr) auto; justify-items: start; align-items: center;
    text-align: start; font-size: .96rem; gap: 8px; padding: 14px 12px; border-radius: 6px;
  }
  button svg { width: 21px; height: 21px }
  button small {
    display: grid;
    place-items: center;
    min-width: 1.5rem;
    min-height: 1.5rem;
    border-radius: 5px;
    color: #b6cfda;
  }
  button[aria-current] small { color: #74f3df; opacity: 1 }
  .history { border-color: #456268 }
  .history::after { content: ""; width: 7px; height: 7px; transform: rotate(-45deg); border: solid currentColor; border-width: 0 2px 2px 0; margin-inline-end: 6px }
  .history[aria-expanded=true]::after { transform: rotate(45deg) }
}
@media (max-width: 840px) {
  .rail { display: grid; grid-template-columns: repeat(6,minmax(0,1fr)); height: auto; gap: 4px; padding: 4px; z-index: 5; overflow: visible }
  .mirror { display: none }
  .history { margin-top: 0; border-color: #456268 }
  button { font-size: .86rem; padding: 6px 2px }
  button[aria-current] { box-shadow: inset 0 -3px #66e5ce }
}
@media (max-width: 670px) {
  button span { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%) }
  button svg { width: 21px; height: 21px }
  button { border-radius: 5px }
  button[aria-current] { background: #23555a }
  .rail { position: static }
}
@media (max-height: 36rem) and (max-width: 840px) {
  .rail { position: static }
}
@media (forced-colors: active) {
  button[aria-current],button[aria-expanded=true] { border: 3px solid Highlight }
  button[aria-current] small { border: 1px solid Highlight }
}
</style>
