<template>
  <router-view />
  <footer class="legal">
    <details>
      <summary>{{ legal.title }} · GNU AGPL v3</summary>
      <p>© MiroFish {{ legal.and }} NexaWeave {{ legal.contributors }} · 2026-12-23</p>
      <p>{{ legal.terms }}</p>
      <details>
        <summary>GNU Affero General Public License v3</summary>
        <pre tabindex="0" lang="en" aria-label="GNU AGPL v3">{{ license }}</pre>
      </details>
      <details>
        <summary>{{ legal.notices }}</summary>
        <pre tabindex="0" lang="en" :aria-label="legal.notices">{{ notices }}</pre>
      </details>
    </details>
  </footer>
</template>

<script setup>
import { computed } from 'vue'
import { uiLocale } from './i18n/index.js'
import license from '../../LICENSE?raw'
import notices from '../../THIRD_PARTY_NOTICES.md?raw'

const legal = computed(() => ({
  en: { title: 'Legal notices', and: 'and', contributors: 'contributors',
    terms: 'NexaWeave is a modified version of MiroFish. You may redistribute and modify it under the GNU AGPL v3. It comes without warranty to the extent permitted by law.',
    notices: 'Third-party notices' },
  zh: { title: '法律声明', and: '和', contributors: '贡献者',
    terms: 'NexaWeave 由 MiroFish 修改而来。你可以按照 GNU AGPL 第 3 版的条款重新发布和修改本软件。在法律允许的范围内，本软件不提供任何担保。',
    notices: '第三方声明' },
  ms: { title: 'Notis undang-undang', and: 'dan', contributors: '· penyumbang',
    terms: 'NexaWeave ialah versi MiroFish yang diubah suai. Anda boleh mengedar semula dan mengubah suainya di bawah GNU AGPL v3. Tiada jaminan diberikan setakat yang dibenarkan oleh undang-undang.',
    notices: 'Notis pihak ketiga' }
})[uiLocale.value])
</script>

<style scoped>
.legal { background: #f7f7f3; color: #183944; padding: 12px clamp(16px, 5vw, 72px); font: 0.875rem/1.6 system-ui, sans-serif; }
.legal summary { padding: 8px 0; cursor: pointer; font-weight: 600; }
.legal p { max-width: 75ch; margin-block: 6px; }
.legal pre { max-height: 45vh; padding: 12px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; background: #fff; color: #172f39; }
.legal :focus-visible { outline: 3px solid #17656b; outline-offset: 2px; }
@media(prefers-color-scheme:dark) {
  .legal { background:#0c1822; color:#b1c5cf }
  .legal pre { background:#152633; color:#f0f7fa }
  .legal :focus-visible { outline-color:#95cfff }
}
</style>

<style>
/* 全局样式重置 */
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

#app {
  font-family: 'JetBrains Mono', 'Space Grotesk', 'Noto Sans SC', monospace;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  color: #000000;
  background-color: #ffffff;
}

.journey, .start { scrollbar-color: #748993 transparent; scrollbar-width: auto }
.journey *, .start * { scrollbar-color: inherit }
/* 滚动条样式 */
::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

::-webkit-scrollbar-track {
  background: #f1f1f1;
}

::-webkit-scrollbar-thumb {
  background: #000000;
}

::-webkit-scrollbar-thumb:hover {
  background: #333333;
}

/* 全局按钮样式 */
button {
  font-family: inherit;
}
</style>
