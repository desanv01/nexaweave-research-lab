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
          <span class="step-num">{{ $t('main.stepCounter', { current: 4, total: 5 }) }}</span>
          <span class="step-name">{{ $tm('main.stepNames')[3] }}</span>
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
          v-if="graphData || graphLoading"
          :key="currentReportId"
          :graphData="graphData"
          :loading="graphLoading"
          :currentPhase="4"
          :isSimulating="false"
          @refresh="refreshGraph"
          @toggle-maximize="toggleMaximize('graph')"
        />
        <div v-else class="read-state" role="status">
          <template v-if="graphId || currentStatus === 'completed' || readError">
            <p>{{ t('log.graphLoadFailed', { error: t('common.noData') }) }}</p>
            <code v-if="graphId">{{ graphId }}</code>
            <button v-if="graphId" type="button" @click="refreshGraph">{{ t('graph.refreshGraph') }}</button>
          </template>
          <p v-else>{{ t('common.loading') }}</p>
        </div>
      </div>

      <!-- Right Panel: Step4 报告生成 -->
      <div class="panel-wrapper right" :style="rightPanelStyle">
        <div v-if="readError" class="read-state" role="alert">
          <p>{{ readError === 'failed' ? t('api.reportGenerateFailed') : t('api.reportProgressNotAvail', { id: currentReportId }) }}</p>
          <button type="button" @click="openReport">{{ t('common.retry') }}</button>
        </div>
        <Step4Report
          v-else-if="reportData"
          :key="currentReportId"
          :reportId="currentReportId"
          :simulationId="reportData.simulation_id"
          :report="reportData"
          :systemLogs="systemLogs"
          @add-log="addLog"
        />
        <div v-else class="read-state" role="status">{{ t('common.loading') }}</div>
      </div>
    </main>
  </div>
</template>

<script setup>
import { ref, shallowRef, computed, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import GraphPanel from '../components/GraphPanel.vue'
import Step4Report from '../components/Step4Report.vue'
import { getGraphData } from '../api/graph'
import { getReport, getReportStatus } from '../api/report'
import LanguageSwitcher from '../components/LanguageSwitcher.vue'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()

// Props
const props = defineProps({
  reportId: String
})

// Layout State - 默认切换到工作台视角
const viewMode = ref('workbench')

// Data State
const currentReportId = computed(() => route.params.reportId)
const reportData = shallowRef(null)
const readError = ref(null)
const graphId = ref(null)
const graphData = ref(null)
const graphLoading = ref(false)
const systemLogs = ref([])
const currentStatus = ref('processing') // processing | completed | error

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
  return currentStatus.value
})

const statusText = computed(() => {
  if (currentStatus.value === 'error') return t('common.error')
  if (currentStatus.value === 'completed') return t('common.completed')
  return t('common.processing')
})

// --- Helpers ---
const addLog = (msg) => {
  const time = new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }) + '.' + new Date().getMilliseconds().toString().padStart(3, '0')
  systemLogs.value.push({ time, msg })
  if (systemLogs.value.length > 200) {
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

// Keep the selected report and its graph independent of the project's latest revision.
const resourceId = value => typeof value === 'string' && /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$/.test(value)
let generation = 0
let pollTimer
let graphRequest = 0

function invalidate() {
  generation++
  graphRequest++
  clearTimeout(pollTimer)
  graphData.value = null
  graphId.value = null
  graphLoading.value = false
  reportData.value = null
}

async function refreshGraph() {
  const id = graphId.value
  if (!id || graphLoading.value) return
  const request = ++graphRequest
  graphLoading.value = true
  try {
    const res = await getGraphData(id)
    if (request !== graphRequest) return
    const graph = res?.data
    graphData.value = res?.success === true && graph?.graph_id === id &&
      Array.isArray(graph.nodes) && Array.isArray(graph.edges) ? graph : null
    if (graphData.value) addLog(t('log.graphDataLoadSuccess'))
  } catch {
    if (request === graphRequest) graphData.value = null
  } finally {
    if (request === graphRequest) graphLoading.value = false
  }
}

function openReport() {
  invalidate()
  const ticket = generation
  const id = currentReportId.value
  const current = () => ticket === generation && id === currentReportId.value
  systemLogs.value = []
  readError.value = null
  currentStatus.value = 'processing'

  function fail(reason = 'unavailable') {
    invalidate()
    readError.value = reason
    currentStatus.value = 'error'
  }

  if (!resourceId(id)) return fail()
  addLog(t('log.loadReportData', { id }))

  function matching(res) {
    const row = res?.data
    if (res?.success !== true || row?.report_id !== id || !resourceId(row.simulation_id) ||
        (reportData.value && reportData.value.simulation_id !== row.simulation_id) ||
        (graphId.value && row.graph_id != null && row.graph_id !== graphId.value)) {
      throw new Error('Report identity mismatch')
    }
    return row
  }

  async function check() {
    try {
      // A generation claim may exist before its first metadata file. Status
      // can establish that it is pending, but only the saved report has text.
      let row
      if (!reportData.value || !graphId.value) {
        try {
          const res = await getReport(id)
          if (!current()) return
          row = matching(res)
        } catch (error) {
          if (!current() || error.response?.status !== 404) throw error
        }
      }
      if (!row) {
        const status = await getReportStatus(id)
        if (!current()) return
        row = matching(status)
        if (row.status === 'completed') {
          const res = await getReport(id)
          if (!current()) return
          const saved = matching(res)
          if (saved.simulation_id !== row.simulation_id || saved.status !== 'completed' ||
              (row.graph_id != null && saved.graph_id !== row.graph_id)) return fail()
          row = saved
        }
      }
      if (row.status === 'failed') return fail('failed')
      if (!['pending', 'planning', 'generating', 'processing', 'completed'].includes(row.status)) return fail()
      if (row.status === 'completed') {
        const sections = row.outline?.sections
        const completeSections = Array.isArray(sections) && sections.length > 0 && sections.every(section =>
          typeof section?.title === 'string' && typeof section.content === 'string' && section.content.trim())
        if (!completeSections && !(typeof row.markdown_content === 'string' && row.markdown_content.trim())) {
          return fail()
        }
        if (graphId.value && row.graph_id !== graphId.value) return fail()
        currentStatus.value = 'completed'
      }
      reportData.value = row
      if (!graphId.value && resourceId(row.graph_id)) {
        graphId.value = row.graph_id
        refreshGraph()
      }
      if (row.status !== 'completed') pollTimer = setTimeout(check, 3000)
    } catch {
      if (current()) fail()
    }
  }
  check()
}

watch(currentReportId, openReport, { immediate: true, flush: 'sync' })
onBeforeUnmount(invalidate)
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

.status-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #666;
  font-weight: 500;
}

.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #CCC;
}

.status-indicator.processing .dot { background: #FF9800; animation: pulse 1s infinite; }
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

.panel-wrapper.left {
  border-right: 1px solid #EAEAEA;
}

.read-state {
  display: grid;
  align-content: center;
  justify-items: center;
  text-align: center;
  height: 100%;
  padding: 0 24px;
  gap: 12px;
  overflow-wrap: anywhere;
}

.read-state button {
  min-height: 44px;
  background: #222;
  color: white;
  padding: 8px 16px;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
}
</style>
