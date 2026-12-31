<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { uiLocale } from '../i18n/index.js'
import LanguageSwitcher from '../components/LanguageSwitcher.vue'
import { theme } from '../store/workspaceTheme.js'

const personal = !!document.querySelector('meta[name="nexaweave-personal"][content="1"]')
const copy = {
  en: {
    title: 'What would change if…?', intro: 'Start with your sources. Build a graph, simulate reactions and check the evidence behind a report.',
    new: 'New project', open: 'Open recent project', inspect: 'Inspect a package', manual: 'Advanced connection',
    original: 'Original MiroFish workflow', separate: 'Uses a separate service and project history.',
    unavailableOriginal: 'The original MiroFish workflow requires a separate service. The personal launcher opens the research workspace only.',
    local: 'Local research service', check: 'Check connection', checking: 'Checking…',
    idle: 'Check the default address or choose Advanced connection for another port.',
    research_local: 'Research service detected. Sign in to check project access.',
    graphiti_readonly: 'Read-only service detected. Use Open recent project to explore the graph.',
    unavailable: 'No compatible service found here. Start the local research service or check its address.',
    entry: 'Research workspace', move: 'Move and recover research',
    help: 'Check the contents of an archive before restoring to a fresh project.',
  },
  zh: {
    title: '如果改变条件，会发生什么？', intro: '从资料出发，构建图谱、模拟反应，并核查报告背后的证据。',
    new: '新建项目', open: '打开最近的项目', inspect: '检查归档包', manual: '高级连接设置',
    original: '原版 MiroFish 工作流程', separate: '使用独立的服务和项目历史记录。',
    unavailableOriginal: '原版 MiroFish 工作流程需要独立的服务。个人启动器仅打开研究工作区。',
    local: '本地研究服务', check: '检查连接', checking: '正在检查…',
    idle: '检查默认地址，或在高级连接设置中选择其他端口。',
    research_local: '已检测到研究服务。请登录以确认项目访问权限。',
    graphiti_readonly: '已检测到只读服务。打开最近的项目即可浏览图谱。',
    unavailable: '未找到兼容的服务。请启动本地研究服务或检查地址。',
    entry: '研究工作区', move: '迁移与恢复研究', help: '在恢复到新项目前，先检查归档包的内容。',
  },
  ms: {
    title: 'Apa yang akan berubah jika…?', intro: 'Mulakan dengan sumber anda. Bina graf, simulasikan reaksi dan semak bukti bagi laporan.',
    new: 'Projek baharu', open: 'Buka projek terkini', inspect: 'Periksa pakej', manual: 'Tetapan sambungan lanjutan',
    original: 'Aliran kerja asal MiroFish', separate: 'Menggunakan perkhidmatan dan sejarah projek yang berasingan.',
    unavailableOriginal: 'Aliran kerja asal MiroFish memerlukan perkhidmatan berasingan. Pelancar peribadi hanya membuka ruang penyelidikan.',
    local: 'Perkhidmatan penyelidikan setempat', check: 'Semak sambungan', checking: 'Sedang menyemak…',
    idle: 'Semak alamat lalai atau pilih port lain dalam tetapan sambungan lanjutan.',
    research_local: 'Perkhidmatan penyelidikan dikesan. Log masuk untuk menyemak akses projek.',
    graphiti_readonly: 'Perkhidmatan baca sahaja dikesan. Buka projek terkini untuk meneroka graf.',
    unavailable: 'Perkhidmatan yang serasi tidak ditemui. Mulakan perkhidmatan setempat atau semak alamatnya.',
    entry: 'Ruang penyelidikan', move: 'Pindah dan pulihkan penyelidikan', help: 'Periksa kandungan arkib sebelum memulihkannya ke projek baharu.',
  }
}
const c = computed(() => copy[uiLocale.value] || copy.en)
const status = ref('idle')
let controller
onBeforeUnmount(() => controller?.abort())
async function probe() {
  if (status.value === 'checking') return
  status.value = 'checking'
  controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 4500)
  try {
    const result = await fetch('http://127.0.0.1:5001/health', {
      signal: controller.signal, credentials: 'omit', redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer'
    })
    if (!result.ok || Number(result.headers.get('Content-Length') || Infinity) > 4096) throw new Error()
    const data = await result.json()
    status.value = data.status === 'ok' && ['research_local', 'graphiti_readonly'].includes(data.mode) ? data.mode : 'unavailable'
  } catch { status.value = 'unavailable' } finally { clearTimeout(timeout) }
}
</script>

<template>
  <div class="start" :data-theme="theme">
    <header><strong><img src="/icon.png" alt="" width="32" height="32">NexaWeave</strong><LanguageSwitcher /></header>
    <main>
      <section class="lead">
        <div>
          <div class="kicker">{{ c.entry }}</div>
          <h1>{{ c.title }}</h1>
          <p>{{ c.intro }}</p>
          <div class="actions">
            <RouterLink to="/research?entry=open" class="primary">{{ c.open }} <span aria-hidden="true">→</span></RouterLink>
            <RouterLink to="/research?entry=new">{{ c.new }}</RouterLink>
          </div>
        </div>
        <svg viewBox="0 0 396 278" aria-hidden="true">
          <defs>
            <linearGradient id="fin" x2="0" y2="1"><stop stop-color="#48bdb3"/><stop offset="1" stop-color="#164678"/></linearGradient>
            <pattern id="shoal" width="36" height="26" patternUnits="userSpaceOnUse">
              <path d="M4 13Q16 1 27 13Q16 25 4 13M27 13L34 7V19Z" fill="#297999"/><circle cx="11" cy="12" r="1.5" fill="white"/>
            </pattern>
          </defs>
          <ellipse cx="280" cy="139" rx="102" ry="125" fill="#d4ebf4" stroke="#27608b" stroke-width="2"/>
          <ellipse cx="280" cy="139" rx="96" ry="119" fill="white" stroke="#6d9fba" stroke-width="4"/>
          <ellipse cx="284" cy="139" rx="86" ry="109" fill="url(#shoal)"/>
          <g stroke="#124e72" stroke-width="1.8" fill="url(#fin)">
            <path d="M82 128C64 81 24 108 8 63C74 95 88 32 139 104M93 157Q76 238 16 235Q58 217 57 168Z"/>
            <path d="M43 185C61 86 147 70 212 138Q183 173 153 167Q126 201 102 207L121 170Q69 153 43 185Z"/>
            <path d="M165 164Q185 162 188 125M52 166Q102 103 184 129M29 80Q66 99 104 82" fill="none" stroke="#abe7de" stroke-width="3"/>
            <circle cx="191" cy="136" r="5" fill="#102d4c"/><circle cx="192" cy="134" r="1.7" fill="white" stroke="none"/>
          </g>
        </svg>
      </section>
      <section v-if="!personal" class="row">
        <div><h2>{{ c.local }}</h2><code>127.0.0.1:5001</code><p role="status">{{ c[status] }}</p></div>
        <div class="actions"><button type="button" :disabled="status === 'checking'" @click="probe">{{ c.check }}</button><RouterLink to="/research">{{ c.manual }}</RouterLink></div>
      </section>
      <section class="row"><div><h2>{{ c.move }}</h2><p>{{ c.help }}</p></div><RouterLink to="/research?entry=inspect">{{ c.inspect }} <span aria-hidden="true">↗</span></RouterLink></section>
      <footer v-if="personal">{{ c.unavailableOriginal }}</footer>
      <footer v-else><RouterLink to="/original">{{ c.original }}</RouterLink> · {{ c.separate }}</footer>
    </main>
  </div>
</template>

<style scoped>
.start { min-height:100dvh; color:#142934; background:#f7f7f3; font:16px/1.55 system-ui,sans-serif; overflow-wrap:anywhere }
header,header strong,.lead,.row,.actions { display:flex; align-items:center; gap:1rem; justify-content:space-between }
header { background:white; border-bottom:1px solid #d8dedd; padding:1rem 5vw }
header strong { font-size:1.25rem; gap:.6rem; letter-spacing:-.06em }
header img { border-radius:8px }
main { margin:auto; width:min(90%,1120px); padding:clamp(2rem,7vh,6rem) 0 }
.lead { padding-bottom:clamp(2rem,7vh,6rem) }
.lead svg { width:35%; flex-shrink:0 }
.kicker, code { font:500 .875rem/1.5 ui-monospace,monospace; color:#20546d }
.kicker { letter-spacing:.1em; text-transform:uppercase }
h1 { margin:.35em 0; max-width:16ch; font-size:clamp(2.3rem,5vw,4.7rem); line-height:1.06; letter-spacing:-.055em; text-wrap:balance }
p,footer { color:#425762; max-width:60ch }
h2 { font-size:1.15rem; letter-spacing:-.025em; margin-bottom:.3rem }
.lead p { font-size:1.125rem; margin-bottom:1.6rem }
.row, footer { border-top:1px solid #cbd6d9; padding:1.65rem 0 }
.row p { margin-top:.25rem }
.actions,header { flex-wrap:wrap }
.actions { justify-content:flex-start }
a,button { color:#005e58; font-weight:600; text-underline-offset:.2em }
button,.lead a,.row>a { display:inline-flex; align-items:center; gap:1rem; padding:.75rem 1.2rem; border:1px solid #9dafb3; border-radius:.5rem; background:white; text-decoration:none; cursor:pointer }
.lead a.primary { background:#00695d; color:white; border-color:#00695d }
a:hover,button:hover { text-decoration:underline }
:focus-visible { outline:3px solid #155fd2; outline-offset:4px }
@media(max-width:850px){.row{align-items:flex-start;flex-direction:column}.lead svg{width:29%}}
@media(max-width:640px){.lead{align-items:flex-start;flex-direction:column-reverse}.lead svg{width:38%}header{gap:.5rem}header strong{font-size:1rem}}
@media(prefers-color-scheme:dark) {
  .start[data-theme=system] { color-scheme:dark }
}
.start[data-theme=dark] { color-scheme:dark }
.start { --paper: light-dark(#fff,#152633); --teal: light-dark(#005e58,#80e3cf); --quiet: light-dark(#425762,#b1c5cf); color:light-dark(#142934,#f0f7fa); background:light-dark(#f7f7f3,#0c1822) }
header,button,.lead a,.row>a { background:var(--paper); border-color:light-dark(#9dafb3,#526d7b) }
a,button,.kicker,code { color:var(--teal) }
.lead a.primary { color:var(--paper); background:var(--teal); border-color:var(--teal) }
.row,footer { border-color:light-dark(#cbd6d9,#344e5d) }
p,footer { color:var(--quiet) }
:focus-visible { outline-color:light-dark(#155fd2,#95cfff) }
</style>
