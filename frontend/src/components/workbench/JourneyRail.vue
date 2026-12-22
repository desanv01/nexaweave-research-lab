<script setup>
defineProps({ labels: Object, stage: Number, home: String, recent: Boolean })
defineEmits(['navigate', 'history'])
const glyphs = [
  'M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10l-7-7Zm0 0v7h7M8 14h8M8 17h5',
  'M4 5h4m4 0h8M4 12h10m4 0h2M4 19h2m4 0h10M8 3v4h4V3H8Zm6 7v4h4v-4h-4Zm-8 7v4h4v-4H6Z',
  'M6 4v16l14-8L6 4Z',
  'M4 3v18h17M8 16v-3m5 3V6m5 10V9',
  'M19 11V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12l5-4h9a2 2 0 0 0 2-2ZM8 7h6M8 10h3m-2 7h7l5 4v-6',
]
</script>
<template>
  <nav class="rail" :aria-label="labels.navigation">
    <RouterLink to="/" :aria-label="home" :title="home" class="mirror">
      <svg width="44" height="28" viewBox="0 0 44 28" aria-hidden="true">
        <path d="M2 3C20 3 24 25 42 25M2 25C20 25 24 3 42 3M10 5C1 5 1 23 10 23M34 5C43 5 43 23 34 23"/>
      </svg>
    </RouterLink>
    <button v-for="(glyph,i) in glyphs" :key="i" type="button" :aria-current="i === stage ? 'step' : undefined"
      :aria-label="(i+1) + ' · ' + labels.stages[i]" :title="labels.stages[i]" :data-stage="i+1"
      @click="$emit('navigate', i)">
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path :d="glyph"/></svg>
      <span>{{ labels.short[i] }}</span>
    </button>
    <button class="history" type="button" aria-controls="recent-panel" :aria-expanded="recent"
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
  gap: 6px;
  align-items: stretch;
  padding: 4px 6px 16px;
  position: sticky;
  top: 0;
  height: 100dvh;
  overflow-y: auto;
  background: #0a142b;
  color: white;
}
button,.mirror {
  font: 550 .76rem/1.25 system-ui, sans-serif;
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
.mirror { min-height: 60px; margin-bottom: 6px }
svg { fill: none; stroke: currentColor; stroke-width: 1.65; stroke-linejoin: round; stroke-linecap: round }
button:hover,.mirror:hover { background: #203353 }
button[aria-current],button[aria-expanded=true] { background: #0755e0; border-color: #5188fa }
.history { margin-top: auto }
.rail :focus-visible { outline: 2px solid white; outline-offset: 2px }
@media (max-width: 840px) {
  .rail { display: grid; grid-template-columns: repeat(5,minmax(0,1fr)); position: static; height: auto; gap: 4px; padding: 6px }
  .mirror,.history { display: none }
  button { font-size: .72rem; padding: 8px 2px }
}
@media (max-width: 440px) {
  button span { display: none }
  button::after { content: attr(data-stage) }
}
@media (forced-colors: active) {
  button[aria-current],button[aria-expanded=true] { border: 3px solid Highlight }
}
</style>
