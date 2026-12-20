<template>
  <div class="main-view">
    <!-- Header -->
    <header class="app-header">
      <div class="header-left">
        <div class="brand" @click="router.push('/')">NexaWeave</div>
      </div>
      
      <div class="header-center">
        <div class="view-switcher">
          <button 
            v-for="mode in ['graph', 'split', 'workbench']" 
            :key="mode"
            class="switch-btn"
            :class="{ active: viewMode === mode }"
            @click="viewMode = mode"
          >
            {{ { graph: $t('main.layoutGraph'), split: $t('main.layoutSplit'), workbench: $t('main.layoutWorkbench') }[mode] }}
          </button>
        </div>
      </div>

      <div class="header-right">
        <LanguageSwitcher />
        <div class="step-divider"></div>
        <div class="workflow-step">
          <span class="step-num">{{ $t('main.stepCounter', { current: currentStep, total: 5 }) }}</span>
          <span class="step-name">{{ $tm('main.stepNames')[currentStep - 1] }}</span>
        </div>
        <div class="step-divider"></div>
        <span class="status-indicator" :class="statusClass">
          <span class="dot"></span>
          {{ statusText }}
        </span>
      </div>
    </header>

    <!-- Main Content Area -->
    <main class="content-area">
      <!-- Left Panel: Graph -->
      <div class="panel-wrapper left" :style="leftPanelStyle">
        <GraphPanel 
          :graphData="graphData"
          :loading="graphLoading"
          :currentPhase="currentPhase"
          @refresh="refreshGraph"
          @toggle-maximize="toggleMaximize('graph')"
        />
      </div>

      <!-- Right Panel: Step Components -->
      <div class="panel-wrapper right" :style="rightPanelStyle" :inert="viewMode === 'graph'">
        <RecoveryPanel v-if="currentStep === 1 && currentProjectId && currentProjectId !== 'new'"
          :key="currentProjectId" ref="recoveryPane" :project-id="currentProjectId" :locale="locale" @change="showGraphState" />
        <!-- Step 1: 图谱构建 -->
        <Step1GraphBuild 
          v-if="currentStep === 1"
          :currentPhase="currentPhase"
          :projectData="projectData"
          :ontologyProgress="ontologyProgress"
          :buildProgress="buildProgress"
          :graphData="graphData"
          :systemLogs="systemLogs"
          @next-step="handleNextStep"
        />
        <!-- Step 2: 环境搭建 -->
        <Step2EnvSetup
          v-else-if="currentStep === 2"
          :projectData="projectData"
          :graphData="graphData"
          :systemLogs="systemLogs"
          @go-back="handleGoBack"
          @next-step="handleNextStep"
          @add-log="addLog"
        />
      </div>
    </main>
  </div>
</template>

<script>
import { defineComponent, h, shallowRef, watch as watchProject, onBeforeUnmount, nextTick as rendered } from 'vue'
import { createGraphRecovery } from '../api/graph'

const recoveryLabels = {
  en: {
    title: 'Graph operations', refresh: 'Check project', verify: 'Check chunk receipts', build: 'Build graph',
    recover: 'Recover existing build', replace: 'Build isolated replacement', reset: 'Reset graph links',
    published: 'Published graph', draft: 'Draft', generation: 'Generation', operation: 'Operation', batch: 'Batch',
    receipts: 'Chunk receipts', confirmed: 'Verified', unconfirmed: 'Unconfirmed', unsent: 'Never sent',
    history: 'Retained graphs', review: 'Review the exact target', confirm: 'Confirm', dismiss: 'Go back',
    waiting: 'Choose a build action when ready. Opening this project starts no work.',
    checking: 'Checking the saved operation…', running: 'The build is running. The published graph stays available.',
    completed: 'The published graph is ready.', interrupted: 'Build interrupted or task unavailable. Check the saved operation before resuming.',
    blocked: 'Submission or processing is unconfirmed. Do not resend chunks. Check the original receipts again.',
    verified: 'The displayed receipts match the original operation.', verifyFailed: 'Could not confirm the batch. Refresh the project. No chunks were sent.',
    stale: 'The project changed or could not be verified. Check the project before continuing.',
    lost: 'No confirmation arrived. Check the project for the original operation. Do not submit another build.',
    graphUnavailable: 'The published graph could not be displayed. Its link is retained.',
    dismissed: 'Review closed. Nothing was submitted.', held: 'Awaiting confirmation of the original request',
    explain: {
      build: 'Start the first graph build for this project.',
      recover: 'Resume the same operation. The server rechecks the batch and may submit only chunks never sent.',
      replace: 'Start a separate build. The published graph stays in use until the new graph is verified. Previous graphs and drafts are retained.',
      reset: 'Detach the current graph and draft from this project. They remain in history. No graph will be deleted or rebuilt.',
    },
  },
  zh: {
    title: '图谱操作', refresh: '检查项目', verify: '检查分块回执', build: '构建图谱',
    recover: '恢复原构建', replace: '独立构建替代图谱', reset: '重置图谱关联',
    published: '已发布图谱', draft: '草稿', generation: '代次', operation: '操作', batch: '批次',
    receipts: '分块回执', confirmed: '已核实', unconfirmed: '未确认', unsent: '从未发送',
    history: '保留的图谱', review: '核对操作目标', confirm: '确认', dismiss: '返回',
    waiting: '准备好后请选择构建操作。打开项目不会启动构建。',
    checking: '正在检查已保存的操作…', running: '正在构建。已发布的图谱仍可用。',
    completed: '已发布的图谱可用。', interrupted: '构建中断或任务不可用。请先检查原操作再恢复。',
    blocked: '尚未确认提交或处理结果。请勿重新发送分块，请再次检查原回执。',
    verified: '所示回执与原操作相符。', verifyFailed: '无法确认批次。请刷新项目。未发送任何分块。',
    stale: '项目已更改或无法核实。请先重新检查项目。', lost: '未收到确认。请检查项目中的原操作，切勿重复提交构建。',
    graphUnavailable: '无法显示已发布的图谱。原关联已保留。', dismissed: '已关闭审核，未提交任何操作。', held: '正在等待原请求确认',
    explain: {
      build: '为当前项目启动首次图谱构建。',
      recover: '恢复同一操作。服务器将重新核对批次，仅可提交从未发送的分块。',
      replace: '启动独立构建。新图谱通过核实之前仍使用已发布图谱。原图谱和草稿将保留。',
      reset: '解除当前项目与图谱及草稿的关联。历史记录将保留，不会删除或重建图谱。',
    },
  },
  ms: {
    title: 'Operasi graf', refresh: 'Semak projek', verify: 'Semak resit bahagian', build: 'Bina graf',
    recover: 'Pulihkan binaan asal', replace: 'Bina graf pengganti berasingan', reset: 'Tetapkan semula pautan graf',
    published: 'Graf diterbitkan', draft: 'Draf', generation: 'Generasi', operation: 'Operasi', batch: 'Kelompok',
    receipts: 'Resit bahagian', confirmed: 'Disahkan', unconfirmed: 'Belum disahkan', unsent: 'Belum pernah dihantar',
    history: 'Graf tersimpan', review: 'Semak sasaran operasi', confirm: 'Sahkan', dismiss: 'Kembali',
    waiting: 'Pilih tindakan binaan apabila bersedia. Membuka projek tidak memulakan kerja.',
    checking: 'Menyemak operasi tersimpan…', running: 'Binaan sedang berjalan. Graf yang diterbitkan masih tersedia.',
    completed: 'Graf yang diterbitkan sudah sedia.', interrupted: 'Binaan terganggu atau tugas tidak tersedia. Semak operasi asal dahulu.',
    blocked: 'Penghantaran atau pemprosesan belum disahkan. Jangan hantar semula bahagian. Semak resit asal lagi.',
    verified: 'Resit yang dipaparkan sepadan dengan operasi asal.', verifyFailed: 'Kelompok tidak dapat disahkan. Muat semula projek. Tiada bahagian dihantar.',
    stale: 'Projek berubah atau tidak dapat disahkan. Semak projek sebelum meneruskan.',
    lost: 'Pengesahan belum diterima. Semak operasi asal dalam projek. Jangan hantar binaan lain.',
    graphUnavailable: 'Graf yang diterbitkan tidak dapat dipaparkan. Pautan dikekalkan.',
    dismissed: 'Semakan ditutup. Tiada permintaan dihantar.', held: 'Menunggu pengesahan permintaan asal',
    explain: {
      build: 'Mulakan binaan graf pertama untuk projek ini.',
      recover: 'Sambung operasi yang sama. Pelayan menyemak kelompok dan hanya boleh menghantar bahagian yang belum pernah dihantar.',
      replace: 'Mulakan binaan berasingan. Graf terbitan kekal digunakan sehingga graf baharu disahkan. Graf dan draf lama disimpan.',
      reset: 'Tanggalkan pautan graf dan draf daripada projek ini. Sejarah dikekalkan. Tiada graf dipadam atau dibina semula.',
    },
  },
}
export const graphLabels = locale => recoveryLabels[locale?.split('-')[0]] || recoveryLabels.en

// Shared by both inherited layouts. Only the confirmation button can submit a build action.
export const GraphRecoveryPanel = defineComponent({
  name: 'GraphRecoveryPanel',
  props: { projectId: String, locale: String },
  emits: ['change'],
  setup(props, { emit, expose }) {
    const view = shallowRef({}), panel = shallowRef(null), status = shallowRef(null)
    let trigger
    const session = createGraphRecovery(state => {
      view.value = state
      emit('change', state)
    })
    watchProject(() => props.projectId, id => { void session.open(id) }, { immediate: true, flush: 'sync' })
    onBeforeUnmount(session.dispose)
    expose({ refresh: session.refresh })
    async function focusStatus(action) {
      await action()
      await rendered()
      status.value?.focus()
    }
    function dismiss() {
      session.dismiss()
      rendered(() => (panel.value?.querySelector('[data-graph-action="' + trigger + '"]') || status.value)?.focus())
    }
    return () => {
      const c = graphLabels(props.locale), v = view.value, s = v.snapshot?.state, proof = v.evidence
      const button = (name, click, primary = false) => h('button', {
        type: 'button', class: primary ? 'gr-primary' : '', disabled: !!v.pending,
        'data-graph-action': name, onClick: click,
      }, c[name])
      const propose = name => button(name, () => {
        trigger = name
        session.propose(name)
        rendered(() => panel.value?.querySelector('.gr-review')?.focus())
      }, name === 'recover' || name === 'build')
      const field = (label, value) => [h('dt', label), h('dd', String(value ?? '—'))]
      const facts = s && h('dl', [
        ...field(c.generation, s.generation), ...field(c.published, s.graph_id), ...field(c.draft, s.draft_id),
        ...(s.operation_id ? field(c.operation, s.operation_id) : []),
        ...(proof?.batch_id || s.batch_id ? field(c.batch, proof?.batch_id || s.batch_id) : []),
      ])
      const evidence = proof && h('div', { class: 'gr-proof' }, [
        h('p', c.confirmed + ' · ' + proof.verified + ' / ' + proof.expected),
        h('progress', { max: proof.expected, value: proof.verified, 'aria-label': c.confirmed }),
        h('p', c.unconfirmed + ' · ' + proof.unconfirmed + '   /   ' + c.unsent + ' · ' + proof.unsent),
        h('details', [h('summary', c.receipts + ' (' + proof.verified + ')'),
          h('ol', proof.receipts.map(row => h('li', { key: row.item_id }, [
            h('code', row.item_id), h('code', row.episode_uuid), h('code', row.chunk_sha256),
          ]))),
        ]),
      ])
      const actions = v.review ? h('section', { class: 'gr-review', tabindex: -1,
        'aria-labelledby': 'graph-review-title', onKeydown: event => { if (event.key === 'Escape') dismiss() } }, [
        h('h3', { id: 'graph-review-title' }, c.review + ' · ' + c[v.review.action]),
        h('code', props.projectId),
        v.review.payload.operation_id && h('code', v.review.payload.operation_id),
        h('p', c.explain[v.review.action]),
        h('div', { class: 'gr-actions' }, [button('dismiss', dismiss), button('confirm', () => focusStatus(session.confirm), true)]),
      ]) : h('div', { class: 'gr-actions' }, [
        button('refresh', () => focusStatus(session.refresh)),
        v.canVerify && button('verify', () => focusStatus(session.verify)),
        v.canBuild && propose('build'), v.canRecover && propose('recover'),
        v.canReplace && propose('replace'), v.canReset && propose('reset'),
      ])
      return h('section', { ref: panel, class: 'graph-recovery', 'aria-labelledby': 'graph-recovery-title', 'aria-busy': !!v.pending }, [
        h('h2', { id: 'graph-recovery-title' }, c.title),
        h('p', { role: 'status', tabindex: -1, ref: status, 'aria-live': 'polite', 'aria-atomic': 'true' }, c[v.notice]),
        v.uncertain && h('p', { class: 'gr-held' }, [c.held, h('code', v.uncertain)]),
        s && h('details', { open: !!v.review || !!proof || !!s.draft_id || v.notice === 'interrupted' }, [
          h('summary', c.generation + ' ' + s.generation + ' · ' + (s.draft_id ? c.draft : c.published)),
          facts, evidence,
          s.history.length > 0 && h('details', [h('summary', c.history),
            h('ul', s.history.filter(item => !item.deleted).map(item =>
              h('li', [c.generation + ' ' + item.generation + ' · ' + (item.draft ? c.draft : c.published), h('code', item.graph_id)])))]),
        ]),
        actions,
      ])
    }
  },
})
</script>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import GraphPanel from '../components/GraphPanel.vue'
import Step1GraphBuild from '../components/Step1GraphBuild.vue'
import Step2EnvSetup from '../components/Step2EnvSetup.vue'
import { generateOntology } from '../api/graph'
import { getPendingUpload, clearPendingUpload } from '../store/pendingUpload'
import LanguageSwitcher from '../components/LanguageSwitcher.vue'

const route = useRoute()
const router = useRouter()
const { t, tm, locale } = useI18n()
const RecoveryPanel = GraphRecoveryPanel

// Layout State
const viewMode = ref('split') // graph | split | workbench

// Step State
const currentStep = ref(1) // 1: 图谱构建, 2: 环境搭建, 3: 开始模拟, 4: 报告生成, 5: 深度互动
const stepNames = computed(() => tm('main.stepNames'))

// Data State
const currentProjectId = ref(route.params.projectId)
const loading = ref(false)
const graphLoading = ref(false)
const error = ref('')
const projectData = ref(null)
const graphData = ref(null)
const currentPhase = ref(-1) // -1: Upload, 0: Ontology, 1: Build, 2: Complete
const ontologyProgress = ref(null)
const buildProgress = ref(null)
const systemLogs = ref([])


// --- Computed Layout Styles ---
const leftPanelStyle = computed(() => {
  if (viewMode.value === 'graph') return { width: '100%', opacity: 1, transform: 'translateX(0)' }
  if (viewMode.value === 'workbench') return { width: '0%', opacity: 0, transform: 'translateX(-20px)' }
  return { width: '50%', opacity: 1, transform: 'translateX(0)' }
})

const rightPanelStyle = computed(() => {
  if (viewMode.value === 'workbench') return { width: '100%', opacity: 1, transform: 'translateX(0)' }
  if (viewMode.value === 'graph') return { width: '0%', opacity: 0, transform: 'translateX(20px)' }
  return { width: '50%', opacity: 1, transform: 'translateX(0)' }
})

// --- Status Computed ---
const statusClass = computed(() => {
  if (error.value) return 'error'
  if (currentPhase.value >= 2) return 'completed'
  return 'processing'
})

const statusText = computed(() => {
  if (operationMessage.value && currentPhase.value < 2) return recoveryText.value.title
  if (error.value) return t('common.error')
  if (currentPhase.value >= 2) return t('common.ready')
  if (currentPhase.value === 1) return t('main.statusBuildingGraph')
  if (currentPhase.value === 0) return t('main.statusGeneratingOntology')
  return t('step2.initializing')
})

// --- Helpers ---
const addLog = (msg) => {
  const time = new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }) + '.' + new Date().getMilliseconds().toString().padStart(3, '0')
  systemLogs.value.push({ time, msg })
  // Keep last 100 logs
  if (systemLogs.value.length > 100) {
    systemLogs.value.shift()
  }
}

// --- Layout Methods ---
const toggleMaximize = (target) => {
  if (viewMode.value === target) {
    viewMode.value = 'split'
  } else {
    viewMode.value = target
  }
}

const handleNextStep = (params = {}) => {
  if (currentStep.value < 5) {
    currentStep.value++
    addLog(t('log.enterStep', { step: currentStep.value, name: stepNames.value[currentStep.value - 1] }))
    
    // 如果是从 Step 2 进入 Step 3，记录模拟轮数配置
    if (currentStep.value === 3 && params.maxRounds) {
      addLog(t('log.customSimRounds', { rounds: params.maxRounds }))
    }
  }
}

const handleGoBack = () => {
  if (currentStep.value > 1) {
    currentStep.value--
    addLog(t('log.returnToStep', { step: currentStep.value, name: stepNames.value[currentStep.value - 1] }))
  }
}

// --- Data Logic ---

const handleNewProject = async () => {
  const life = ++uploadEpoch
  const pending = getPendingUpload()
  if (!pending.isPending || pending.files.length === 0) {
    error.value = 'No pending files found.'
    addLog('Error: No pending files found for new project.')
    return
  }
  
  try {
    loading.value = true
    currentPhase.value = 0
    ontologyProgress.value = { message: 'Uploading and analyzing docs...' }
    addLog('Starting ontology generation: Uploading files...')
    
    const formData = new FormData()
    pending.files.forEach(f => formData.append('files', f))
    formData.append('simulation_requirement', pending.simulationRequirement)
    
    const res = await generateOntology(formData)
    if (life !== uploadEpoch) return
    if (res.success) {
      clearPendingUpload()
      currentProjectId.value = res.data.project_id
      projectData.value = res.data
      
      router.replace({ name: 'Process', params: { projectId: res.data.project_id } })
      ontologyProgress.value = null
      addLog(`Ontology generated successfully for project ${res.data.project_id}`)
      // Graph creation requires a separate reviewed action.
    } else {
      error.value = res.error || 'Ontology generation failed'
      addLog(`Error generating ontology: ${error.value}`)
    }
  } catch (err) {
    if (life !== uploadEpoch) return
    error.value = err.message
    addLog(`Exception in handleNewProject: ${err.message}`)
  } finally {
    if (life === uploadEpoch) loading.value = false
  }
}

const recoveryPane = ref(null)
const operationMessage = ref('')
const recoveryText = computed(() => graphLabels(locale.value))
let uploadEpoch = 0

function showGraphState(state) {
  const project = state.snapshot?.project
  if (project && project.project_id !== currentProjectId.value) return
  loading.value = false
  graphLoading.value = state.pending
  projectData.value = project || null
  graphData.value = state.graph || null
  operationMessage.value = state.notice
  error.value = state.stale || state.notice === 'interrupted' || state.notice === 'blocked'
    ? recoveryText.value[state.notice] : ''
  currentPhase.value = project?.status === 'graph_completed' && !state.active && !state.uncertain &&
    !state.stale && !state.review && !state.pending ? 2
    : state.active || state.snapshot?.state.draft_id || project?.ontology ? 1 : 0
  buildProgress.value = state.active ? { progress: state.progress || 0, message: recoveryText.value.running } : null
}
function refreshGraph() { return recoveryPane.value?.refresh() }

watch(() => route.params.projectId, id => {
  if (id === currentProjectId.value) return
  uploadEpoch++
  currentProjectId.value = id
  graphData.value = projectData.value = buildProgress.value = ontologyProgress.value = null
  currentPhase.value = -1
  loading.value = graphLoading.value = false
  operationMessage.value = error.value = ''
  currentStep.value = 1
}, { flush: 'sync' })

onMounted(() => {
  if (currentProjectId.value === 'new') void handleNewProject()
})
onUnmounted(() => { uploadEpoch++ })
</script>

<style scoped>
.main-view {
  height: 100vh;
  display: flex;
  flex-direction: column;
  background: #FFF;
  overflow: hidden;
  font-family: 'Space Grotesk', 'Noto Sans SC', system-ui, sans-serif;
}

/* Header */
.app-header {
  height: 60px;
  border-bottom: 1px solid #EAEAEA;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  background: #FFF;
  z-index: 100;
  position: relative;
}

.header-center {
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
}

.brand {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 800;
  font-size: 18px;
  letter-spacing: 1px;
  cursor: pointer;
}

.view-switcher {
  display: flex;
  background: #F5F5F5;
  padding: 4px;
  border-radius: 6px;
  gap: 4px;
}

.switch-btn {
  border: none;
  background: transparent;
  padding: 6px 16px;
  font-size: 12px;
  font-weight: 600;
  color: #666;
  border-radius: 4px;
  cursor: pointer;
  transition: all 0.2s;
}

.switch-btn.active {
  background: #FFF;
  color: #000;
  box-shadow: 0 2px 4px rgba(0,0,0,0.05);
}

.status-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #666;
  font-weight: 500;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 16px;
}

.workflow-step {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}

.step-num {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  color: #999;
}

.step-name {
  font-weight: 700;
  color: #000;
}

.step-divider {
  width: 1px;
  height: 14px;
  background-color: #E0E0E0;
}

.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #CCC;
}

.status-indicator.processing .dot { background: #FF5722; animation: pulse 1s infinite; }
.status-indicator.completed .dot { background: #4CAF50; }
.status-indicator.error .dot { background: #F44336; }

@keyframes pulse { 50% { opacity: 0.5; } }

/* Content */
.content-area {
  flex: 1;
  display: flex;
  position: relative;
  overflow: hidden;
}

.panel-wrapper {
  height: 100%;
  overflow: hidden;
  transition: width 0.4s cubic-bezier(0.25, 0.8, 0.25, 1), opacity 0.3s ease, transform 0.3s ease;
  will-change: width, opacity, transform;
}

.panel-wrapper.right { display:flex; flex-direction:column; min-height:0 }
.panel-wrapper.right > :not(.graph-recovery) { flex:1 1 auto; min-height:0 }
.panel-wrapper.left {
  border-right: 1px solid #EAEAEA;
}
</style>
<style>
.graph-recovery{flex:none;overflow:auto;max-height:42vh;background:#f6f6f2;color:#151d23;border-bottom:1px solid #d6deda;font:15px/1.5 system-ui,sans-serif;overflow-wrap:anywhere;padding:16px 20px;box-sizing:border-box}
.graph-recovery h2,.graph-recovery h3{font-size:1rem;font-weight:650;line-height:1.3;margin:0 0 6px}
.graph-recovery p{margin:6px 0}
.graph-recovery .gr-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.graph-recovery button,.graph-recovery summary{font:inherit;cursor:pointer;min-height:44px;max-width:100%;box-sizing:border-box}
.graph-recovery button{border:1px solid #869398;border-radius:7px;background:#fff;color:#174b90;padding:8px 14px;text-align:start}
.graph-recovery button.gr-primary{background:#076959;color:#fff;border-color:#076959}
.graph-recovery button:disabled{opacity:.55;cursor:default}
.graph-recovery summary{padding:10px 0;color:#2459ae}
.graph-recovery :focus-visible,.graph-recovery [tabindex="-1"]:focus{outline:3px solid #2459ae;outline-offset:2px}
.graph-recovery dl{display:grid;grid-template-columns:minmax(84px,30%) minmax(0,1fr);gap:6px 12px;margin:8px 0}
.graph-recovery dd,.graph-recovery code{display:block;font:13px/1.55 ui-monospace,monospace;overflow-wrap:anywhere;margin:0}
.graph-recovery dt{color:#52616b}
.graph-recovery .gr-review,.graph-recovery .gr-held{padding:12px;background:#fff0d4;color:#723e05;border-inline-start:3px solid #8f5006;margin-top:10px}
.graph-recovery progress{width:100%;accent-color:#076959}
.graph-recovery li{margin-bottom:10px}
.graph-recovery ol,.graph-recovery ul{margin:6px 0;padding-inline-start:24px}
@media(max-width:600px){.graph-recovery{padding:12px;max-height:50vh}.graph-recovery dl{grid-template-columns:1fr}}
</style>
