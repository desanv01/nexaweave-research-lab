<script setup>
import { computed, defineAsyncComponent, getCurrentInstance, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { createAccessGuard, discoverProject, initializeProject, mayDeliver } from '../api/access14.js'
import { createQualityReader } from '../api/quality.js'
import { qualityCopy } from '../i18n/quality.js'
import { workspaceCopyFor } from '../i18n/workspace.js'
import { allowanceCopy } from '../i18n/allowance.js'
import { theme, themes, saveTheme } from '../store/workspaceTheme.js'
import { journeyCopy } from '../i18n/journey.js'
import { createRecentOperationsChannel } from '../api/recentOperations.js'
import { createRunActivityChannel } from '../api/runActivity.js'
import { observableNativeLaunch } from '../api/nativeLaunch.js'
import { labCopy } from '../i18n/experimentLab.js'
import { activityCopyFor } from '../i18n/runActivity.js'
import { createActorChannel } from '../api/actorInteractions.js'
import { actorCopyFor } from '../i18n/actorInteractions.js'
import AllowanceReview, { provideAllowance } from '../components/workbench/AllowanceReview.js'
import { operationsCopyFor } from '../i18n/recentOperations.js'
import { createWorkbenchClient, WorkbenchError, awareTimestamp } from '../api/workbench.js'
import { copyFor, safeError } from '../i18n/workbench.js'
import EvidenceResults from '../components/workbench/EvidenceResults.vue'
import TwoHopResearch from '../components/workbench/TwoHopResearch.vue'
import SourceLibrary from '../components/workbench/SourceLibrary.vue'
import SourceIngestion from '../components/workbench/SourceIngestion.vue'
import ExperimentComparison from '../components/workbench/ExperimentComparison.vue'
import PopulationWorkbench from '../components/workbench/PopulationWorkbench.vue'
import SimulationPreparation from '../components/workbench/SimulationPreparation.vue'
import NativeLaunch from '../components/workbench/NativeLaunch.vue'
import NativeObservations from '../components/workbench/NativeObservations.vue'
import ConnectedReports from '../components/workbench/ConnectedReports.vue'
import ConnectedFollowup from '../components/workbench/ConnectedFollowup.vue'
import { populationCopyFor } from '../i18n/populationWorkbench.js'
import { nativeEnsembleCopyFor } from '../i18n/nativeEnsemble.js'
import { controlledCopy } from '../i18n/controlledExperiments.js'
import { uiLocale as locale } from '../i18n/index.js'
import { createTransferChannel } from '../api/portableResearch.js'
import { transferCopy } from '../i18n/portableResearch.js'
const PortableResearch = defineAsyncComponent(() => import('../components/workbench/PortableResearch.vue'))
const PreparationRecord = defineAsyncComponent(() => import('../components/workbench/PreparationRecord.vue'))
const JourneyRail = defineAsyncComponent(() => import('../components/workbench/JourneyRail.vue'))
const JourneyGraph = defineAsyncComponent(() => import('../components/workbench/JourneyGraph.vue'))
const app = getCurrentInstance().appContext.config.globalProperties
const personal = !!document.querySelector('meta[name="nexaweave-personal"][content="1"]')
const browserOrigin = window.location.origin
const entry = computed(() => {
  const intent = app.$route ? app.$route.query.entry : new URLSearchParams(window.location.search).get('entry')
  return ['open', 'new', 'inspect'].includes(intent) ? intent : personal ? 'open' : ''
})
const journey = computed(() => !!entry.value)
const pairLabel = computed(() => ({
  en: '8-digit code from the NexaWeave launcher',
  zh: 'NexaWeave 启动器中的 8 位配对码',
  ms: 'Kod 8 digit daripada pelancar NexaWeave'
})[locale.value] || 'NexaWeave PIN')
const pairHelp = computed(() => ({
  en: 'Match the address in the launcher. Each tab needs a new code. Codes change after use or 10 minutes. Pairing again does not restart a run or extend an actor session.',
  zh: '请核对启动器中的地址。每个标签页都需要新配对码。配对码使用后或 10 分钟后更换。重新配对不会重启运行或延长角色会话。',
  ms: 'Semak alamat dalam pelancar. Setiap tab memerlukan kod baharu. Kod berubah selepas digunakan atau selepas 10 minit. Memadankan semula tidak memulakan semula larian atau melanjutkan sesi pelaku.',
})[locale.value])
const connectionHint = computed(() => ({
  en: {
    code: 'Code not accepted. Enter the current code from the launcher. Existing work is unchanged.',
    access: 'Project access could not be verified. Saved views are hidden. Reconnect with the current code, then check History for the original operation before starting anything.',
    offline: 'Connection interrupted. Work may still be running. Check the launcher, reconnect and open History to see its status.'
  },
  zh: {
    code: '未接受配对码。请输入启动器中的当前配对码。现有工作未更改。',
    access: '无法验证项目访问权限。已隐藏保存的视图。请使用当前配对码重新连接，然后在历史记录中检查原操作，切勿重复启动。',
    offline: '连接中断，任务可能仍在运行。请检查启动器、重新连接并在历史记录中查看状态。'
  },
  ms: {
    code: 'Kod tidak diterima. Masukkan kod semasa daripada pelancar. Kerja sedia ada tidak berubah.',
    access: 'Akses projek tidak dapat disahkan. Paparan disembunyikan. Sambung semula dengan kod semasa dan semak operasi asal dalam Sejarah sebelum memulakan kerja.',
    offline: 'Sambungan terputus. Kerja mungkin masih berjalan. Semak pelancar, sambung semula dan buka Sejarah untuk melihat status.'
  }
})[locale.value])
const labels = computed(() => journeyCopy[locale.value])
const ui = computed(() => workspaceCopyFor(locale.value))
const displayTools = ref(false)
const settingsOpen = ref(false)
const settingsTrigger = ref(null), toolsTrigger = ref(null)
function closeSettings() {
  if (!settingsOpen.value) return
  settingsOpen.value = false
  nextTick(() => settingsTrigger.value?.focus())
}
function closeTools() {
  if (!displayTools.value || !workspaceOpen.value) return
  displayTools.value = false
  nextTick(() => toolsTrigger.value?.focus())
}
function restoreToolFocus(trigger) {
  nextTick(() => {
    if (hidden.value) return
    trigger.value?.focus()
    if (document.activeElement !== trigger.value) toolsTrigger.value?.focus()
  })
}
function collapseProject(event) {
  const details = event.currentTarget
  if (!details.open) return
  details.open = false
  details.querySelector('summary')?.focus()
}
const historyMounted = ref(false), historyPane = ref(null)
const savedPreparation = ref(null), preparationPane = ref(null)
const showSaved = ref(false)
const lastRecord = ref(null)
function showPreparation(record) {
  if (!journey.value || !recentOpen.value || !connected.value || hidden.value || record?.state !== 'ready' ||
      record.display_graph_id !== graphData.value?.graph_id || record.scope?.project_id !== project.value?.project_id) return
  savedPreparation.value = record
  showSaved.value = true
  goTo('prepare', false)
  nextTick(() => document.getElementById('saved-preparation-title')?.focus())
}
function changeDraft(saved) {
  showSaved.value = saved
  nextTick(() => document.getElementById(saved ? 'saved-preparation-title' : 'preparation-title')?.focus())
}
function showRun() {
  if (!journey.value || !recentOpen.value || !connected.value || hidden.value || !recovered.value) return
  clearObservations()
  goTo('events', false)
  nextTick(() => document.getElementById('recovered-title')?.focus())
}
function returnToWork() {
  if (!journey.value) return
  if (transferOpen.value) transfer.cancel()
  recentOpen.value = allowanceOpen.value = qualityOpen.value = transferOpen.value = false
  displayTools.value = false
}
function switchTool(tool) {
  if (journey.value) {
    if (tool !== 'history') recentOpen.value = false
    if (tool !== 'allowance') allowanceOpen.value = false
    if (tool !== 'quality') qualityOpen.value = false
    if (tool !== 'transfer' && transferOpen.value) {
      transfer.cancel()
      transferOpen.value = false
    }
  }
}
function toggleQuality() {
  switchTool('quality')
  qualityOpen.value = !qualityOpen.value
}
const project = ref(null), manualSettings = ref(false), accessMessage = ref('')
const readOnly = computed(() => (project.value?.mode || guard.mode.value) === 'graphiti_readonly')
const guard = createAccessGuard({ denied })
const QualityResult = defineAsyncComponent(() => import('../components/workbench/QualityResult.vue'))
const qualityOpen = ref(false), qualityToggle = ref(null)
const quality = ref(null)
function closeQuality() {
  qualityOpen.value = false
  restoreToolFocus(qualityToggle)
}
const hidden = guard.hidden
// Keep the document height stable while the access guard conceals all project content.
const protectedArea = ref(null), concealedHeight = ref(0)
watch(hidden, value => {
  concealedHeight.value = value ? protectedArea.value?.offsetHeight || 0 : 0
}, { flush: 'sync' })
const stage = ref(0), detailed = ref(false), allowanceOpen = ref(false)
const panels = [
  ['library', 'indexing', 'question'], ['prepare', 'population'], ['launch', 'events', 'experiments'],
  ['report', 'review', 'investigation', 'comparisons'], ['followup', 'actors'],
]
const chosen = ref(panels.map(group => group[0]))
const layouts = ref(panels.map(() => 'work'))
const panel = computed(() => chosen.value[stage.value])
const layout = computed(() => layouts.value[stage.value])
const visible = name => !journey.value || (layout.value !== 'graph' && panel.value === name &&
  (!readOnly.value || ['question', 'population'].includes(name)))
const activeStage = ref(null)
const connectionTitle = ref(null)
const allowanceToggle = ref(null)
let discovery = null, pending = null
const prompt = ref('')

// Stage and detail changes only alter presentation. Keep exactly one instance
// of every draft, reviewed plan, conversation and transport per connection.
function navigate(index, name, focus = true) {
  if (!journey.value || !connected.value || hidden.value) return
  if (readOnly.value && !['question', 'population'].includes(name)) return
  returnToWork()
  stage.value = index
  if (name) {
    chosen.value[index] = name
    if (layouts.value[index] === 'graph') layouts.value[index] = 'work'
  }
  if (focus) nextTick(() => activeStage.value?.focus())
}
function goTo(name, focus = true) {
  const index = panels.findIndex(group => group.includes(name))
  if (index >= 0) navigate(index, name, focus)
}
// Keyboard travel previews the available topics. Only activation changes
// the visible workspace, preserving unsent drafts and explicit reads.
function focusTopic(event) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const buttons = [...event.currentTarget.querySelectorAll('button')]
  const current = buttons.indexOf(event.target)
  if (current < 0) return
  const destination = {
    ArrowLeft: (current + buttons.length - 1) % buttons.length,
    ArrowRight: (current + 1) % buttons.length,
    Home: 0, End: buttons.length - 1,
  }[event.key]
  if (!Number.isInteger(destination)) return
  event.preventDefault()
  buttons[destination].focus()
}
function selectActors(selection) {
  actorSelection.value = selection
  goTo('actors')
}
function selectFollowup(selection) {
  lastRecord.value = null
  followupSelection.value = selection
  goTo('followup')
}
function selectObservations(selection) {
  lastRecord.value = null
  observationSelection.value = selection
  goTo('events', false)
  nextTick(() => {
    const title = document.getElementById('native-observations-title')
    if (title) { title.tabIndex = -1; title.focus() }
  })
}
function addSource() {
  goTo('library', false)
  nextTick(() => document.getElementById('source-name')?.focus())
}
function openRecent(trigger) {
  if (recentOpen.value) return closeRecent()
  switchTool('history')
  recentTrigger = trigger
  recentOpen.value = true
  nextTick(() => historyPane.value?.focusRecord())
}
function closeAllowance() {
  allowanceOpen.value = false
  restoreToolFocus(allowanceToggle)
}
const ControlledExperiments = defineAsyncComponent(() => import('../components/workbench/ControlledExperiments.vue'))
const experimentsOpened = ref(false)
async function openControlled() {
  if (!connected.value || hidden.value || readOnly.value) return
  goTo('experiments', false)
  await nextTick()
  if (!workspaceOpen.value || !visible('experiments') || hidden.value) return
  const details = document.getElementById('controlled-experiments')
  if (!details) return
  details.open = true
  details.querySelector('summary')?.focus()
}
const controlled = (payload, context, signal) => ensembleRequest(() => client.controlled(payload, context, signal))
const copy = computed(() => copyFor(locale.value))
const NativeEnsemble = defineAsyncComponent(() => import('../components/workbench/NativeEnsemble.vue'))
const ensembleCopy = computed(() => nativeEnsembleCopyFor(locale.value))
const ensembleOpened = ref(false)
function openEnsemble(event) { if (event.currentTarget.open) ensembleOpened.value = true }
const origin = ref('http://127.0.0.1:5001'), graph = ref(''), token = ref(''), reveal = ref(false)
const connected = ref(false), busy = ref(false), status = ref('disconnected'), errorCode = ref('')
const ingestionRequest = ref('')
const bannerError = computed(() => {
  if (errorCode.value && ['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(errorCode.value)) return safeError(copy.value, errorCode.value)
  if (errorCode.value === 'ontology_ineligible') return ''
  if (ingestionRequest.value && (errorCode.value || status.value === 'cancelled')) return copy.value.ingestionBanner[ingestionRequest.value]
  return errorCode.value ? safeError(copy.value, errorCode.value) : ''
})
const graphData = ref(null), result = ref(null), mode = ref('research'), query = ref(''), title = ref('')
const sections = ref([{ heading: '', query: '' }]), advanced = ref(false), topK = ref(10), validAt = ref(''), recordedBefore = ref('')
const graphPage = ref(0), graphKind = ref('nodes'), twoHopReset = ref(0)
const client = createWorkbenchClient({ fetchImpl: guard.fetch })
const transfer = createTransferChannel({ denied, fetchImpl: guard.fetch })
const transferOpen = ref(false), transferToggle = ref(null), connectionForm = ref(null)
const transferLabels = computed(() => transferCopy(locale.value))
function closeTransfer() {
  transferOpen.value = false
  if (!connected.value) { transfer.clear(); guard.clear() }
  else transfer.cancel()
  restoreToolFocus(transferToggle)
}
function toggleTransfer() {
  if (transferOpen.value) return closeTransfer()
  if (!connected.value) {
    if (!connectionForm.value.reportValidity()) return
    try {
      transfer.bind({ origin: origin.value, graph: graph.value, token: token.value })
      guard.bind({ origin: origin.value, graph: graph.value, token: token.value, inspectOnly: true })
      errorCode.value = ''
    } catch {
      errorCode.value = 'invalid_connection'
      status.value = 'error'
      return
    } finally { token.value = ''; reveal.value = false }
  }
  switchTool('transfer')
  transferOpen.value = true
}
import InvestigationPanel from '../components/workbench/InvestigationPanel.vue'

async function investigate(payload) {
  if (!connected.value || !graphData.value || busy.value) throw new WorkbenchError('disconnected')
  const current = graphData.value
  try {
    const value = await client.research(payload)
    if (!connected.value || current !== graphData.value) throw new WorkbenchError('disconnected')
    return value
  } catch (error) {
    if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(error?.code)) disconnect()
    throw error
  }
}
function investigationTurn(operation, turn) {
  return investigate({ schema_version: 4, display_graph_id: graphData.value.graph_id, operation, turn })
}
const ReportReview = defineAsyncComponent(() => import('../components/workbench/ReportReview.vue'))
const reviewOpen = ref(false), reviewTarget = ref(null)
const reviewLabel = computed(() => ({
  en: 'Challenge a report', zh: '质询报告', ms: 'Semak laporan', es: 'Cuestionar un informe',
  fr: 'Examiner un rapport', pt: 'Questionar um relatório', ru: 'Проверить отчёт', de: 'Bericht prüfen'
})[locale.value] || 'Challenge a report')
function showReview(target = null) {
  goTo('review', false)
  reviewTarget.value = target
  reviewOpen.value = true
  nextTick(() => document.getElementById('report-reader')?.focus())
}
function reviewRecord(review) {
  return investigate({ schema_version: 4, display_graph_id: graphData.value.graph_id, operation: 'review', review })
}
async function reviewOriginal(item) {
  const current = graphData.value
  const view = viewVersion
  try {
    const data = await client.sourceOriginalRead({ source_revision: item.source_revision })
    if (!connected.value || current !== graphData.value || !reviewOpen.value || view !== viewVersion) return
    if (data.source.source_revision !== item.source_revision ||
        (item.source_sha256 && data.source.text_sha256 !== item.source_sha256) ||
        (item.project_id && data.source.project_id !== item.project_id)) throw new WorkbenchError('invalid_reply')
    const type = data.binary.media_type
    const bytes = Uint8Array.from(atob(data.content_base64), c => c.charCodeAt(0))
    if (!await mayDeliver() || !connected.value || current !== graphData.value || !reviewOpen.value || view !== viewVersion) return
    const url = URL.createObjectURL(new Blob([bytes], { type }))
    try {
      const a = document.createElement('a')
      a.download = item.source_revision + (type === 'application/pdf' ? '.pdf' : type.includes('wordprocessingml') ? '.docx' : '.txt')
      a.href = url
      a.click()
    } finally { setTimeout(() => URL.revokeObjectURL(url), 0) }
  } catch (error) {
    if (current !== graphData.value) return
    if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(error?.code)) disconnect()
    else if (view === viewVersion && reviewOpen.value) errorCode.value = 'evidence_unavailable'
  }
}
const RecentOperations = defineAsyncComponent(() => import('../components/workbench/RecentOperations.vue'))
const recentCopy = computed(() => operationsCopyFor(locale.value))
const recentOpen = ref(false), sourcePane = ref(null), recentToggle = ref(null), journeyRail = ref(null)
let recentTrigger = null
watch(recentOpen, open => { if (open) historyMounted.value = true }, { flush: 'sync' })
const workspaceOpen = computed(() => !journey.value || !(recentOpen.value || transferOpen.value || qualityOpen.value || allowanceOpen.value))
// Navigation retires screen notices, even on a round trip to the same panel.
// Keep the actual request, its receipt and access checks independent of this view.
let viewVersion = 0
watch([panel, layout, recentOpen, transferOpen, qualityOpen, allowanceOpen, showSaved, reviewOpen], () => {
  if (!journey.value || !connected.value) return
  viewVersion++
  errorCode.value = ingestionRequest.value = ''
  status.value = 'connected'
}, { flush: 'sync' })
// Delay the graph chunk and its node list until the first graph view.
const graphMounted = ref(false)
watch(layout, value => { if (value !== 'work') graphMounted.value = true }, { flush: 'sync' })
const elapsed = ref(0)
watch(busy, (working, _, cleanup) => {
  elapsed.value = 0
  if (!working) return
  const start = Date.now()
  const timer = setInterval(() => { elapsed.value = Math.floor((Date.now() - start) / 1000) }, 1000)
  cleanup(() => clearInterval(timer))
})
const reportsPane = ref(null), followupPane = ref(null), ingestionPane = ref(null)
function denied(code) {
  disconnect()
  errorCode.value = code
  status.value = 'denied'
  if (journey.value) accessMessage.value = personal ? 'access' : 'denied'
}
const recent = createRecentOperationsChannel({ denied, fetchImpl: guard.fetch })
const activityChannel = createRunActivityChannel({ denied, fetchImpl: guard.fetch })
const RunActivity = defineAsyncComponent(() => import('../components/workbench/RunActivity.vue'))
const ExperimentLab = defineAsyncComponent(() => import('../components/workbench/ExperimentLab.vue'))
const recoveredLabOpen = ref(false)
const activityCopy = computed(() => activityCopyFor(locale.value))
const launchPane = ref(null), recovered = ref(null), viewingRecovered = ref(false)
function clearRecovered() {
  recoveredRead?.abort()
  recoveredRead = null
  recoveredIssue.value = ''
  recoveredBusy.value = false
  client.clearRecoveredLab()
  recoveredLabOpen.value = false
  recovered.value = null
  viewingRecovered.value = false
}
let recoveredRead = null
const recoveredBusy = ref(false), recoveredIssue = ref('')
async function inspectRecovered() {
  const snapshot = recovered.value
  if (!snapshot?.row || recoveredBusy.value || busy.value || hidden.value || !observableNativeLaunch(snapshot.launch)) return
  const controller = new AbortController()
  recoveredRead = controller
  recoveredBusy.value = true
  recoveredIssue.value = ''
  try {
    await recent.verify(snapshot.row, 'open', controller.signal)
    if (!controller.signal.aborted && connected.value && !hidden.value && snapshot === recovered.value &&
        workspaceOpen.value && visible('events')) {
      selectObservations({ launch: snapshot.launch, preparation: snapshot.preparation })
    }
  } catch {
    if (recoveredRead === controller) recoveredIssue.value = 'unavailable'
  } finally {
    if (recoveredRead === controller) {
      recoveredRead = null
      recoveredBusy.value = false
    }
  }
}
function toggleRecovered() {
  launchPane.value?.closeActivity()
  viewingRecovered.value = !viewingRecovered.value
}
async function selectReport(selection) {
  lastRecord.value = null
  if (!selection.activity) { reportSelection.value = selection; goTo('report'); return }
  if (busy.value || !connected.value || !observableNativeLaunch(selection.launch)) return
  // The report pane invalidates its own previous selection. A simultaneous
  // reset would discard the newly admitted launch while its hashes resolve.
  clearFollowups()
  reportSelection.value = selection
  goTo('report', false)
  await nextTick()
  const title = document.getElementById('connected-reports-title')
  if (title) { title.tabIndex = -1; title.focus() }
}
const ActorInteractions = defineAsyncComponent(() => import('../components/workbench/ActorInteractions.vue'))
const actors = createActorChannel({ denied, fetchImpl: guard.fetch })
const actorCopy = computed(() => actorCopyFor(locale.value))
const actorSelection = ref(null), actorToggle = ref(null)
function closeActors() {
  actors.cancel()
  actorSelection.value = null
  actorToggle.value?.focus()
}
const spending = provideAllowance(locale, denied, guard.fetch)
// Keep the full refusal or error. Only routine notices have shorter wording.
const allowanceNotice = computed(() => {
  const message = spending.notice.value
  const costs = allowanceCopy(locale.value)
  if (message === costs.stale) return ui.value.stale
  if (message === costs.disabled) return ui.value.disabled
  return message
})
function toggleAllowance() {
  switchTool('allowance')
  allowanceOpen.value = !allowanceOpen.value
  if (allowanceOpen.value) spending.refresh()
}
const recentMethods = Object.freeze({
  recent: recent.recent, verify: recent.verify, cleanup: recent.cleanup,
  async status(row, action, signal) {
    if (row.kind === 'native') clearRecovered()
    const result = await recent.status(row, action, signal)
    // A recovered run is read-only and cannot re-enter the Start path.
    if (journey.value && action === 'open' && (result.preparation.scope.project_id !== project.value?.project_id ||
        result.preparation.display_graph_id !== graphData.value?.graph_id)) {
      clearRecovered()
      throw new WorkbenchError('invalid_reply')
    }
    if (!signal.aborted && connected.value && recentOpen.value && action === 'open' && result.launch) recovered.value = { ...result, row }
    return result
  },
  cancelNative: recent.cancelNative,
  async visit(row, action, stillSelected, selection, signal) {
    if (!connected.value || busy.value || !stillSelected()) return false
    const targetPanel = { source: 'library', ingestion: 'indexing', native: 'events', report: 'report', followup: 'followup' }[row.kind]
    let view = viewVersion
    const current = () => stillSelected() && view === viewVersion
    if (!journey.value || !targetPanel) return deliver()
    if (!recentOpen.value) return false
    goTo(targetPanel, false)
    view = viewVersion
    let visited = false
    try {
      await nextTick()
      if (!connected.value || hidden.value || !current()) return false
      visited = await deliver()
      if (visited && current()) lastRecord.value = { id: row.operation_id, panel: targetPanel }
      return visited
    } finally {
      if (!visited && connected.value && current() && workspaceOpen.value && panel.value === targetPanel) recentOpen.value = true
    }
    async function deliver() {
      if (row.kind === 'source' && action === 'open') {
        return await sourcePane.value?.visitRecent(row, current) ?? false
      }
      if (row.kind === 'native' && action === 'open' && selection) {
        observationSelection.value = selection
        await nextTick()
        if (!current()) return false
        const target = document.getElementById('native-observations-title')
        if (!target) return false
        target.tabIndex = -1
        target.focus()
        return true
      }
      const pane = { ingestion: ingestionPane, report: reportsPane, followup: followupPane }[row.kind]
      const verify = known => recent.verifyGraph(row, signal, known, inspectedSource.value?.source.project_id)
      return await pane?.value?.visitRecent(row, action, current, verify) ?? false
    }
  }
})
function closeRecent() {
  if (!journey.value) clearRecovered()
  recentOpen.value = false
  recent.cancel()
  const trigger = recentTrigger?.isConnected ? recentTrigger : recentToggle.value
  recentTrigger = null
  nextTick(() => {
    if (recentOpen.value || hidden.value) return
    trigger?.focus()
    if (document.activeElement !== trigger) journeyRail.value?.focusHistory()
  })
}
const sourceReset = ref(0)
const experimentCancel = ref(0)
const populationReset = ref(0)
const populationFeedback = ref('')
const populationStatus = computed(() => populationCopyFor(locale.value)[populationFeedback.value] || '')
const populationTypes = computed(() => graphData.value?.nodes.flatMap(node => node.labels) || [])
const inspectedSource = ref(null)
const sourceCatalog = ref(null)
const preparationReset = ref(0)
const nativeReady = ref(null), nativeReset = ref(0)
const observationSelection = ref(null), observationReset = ref(0)
const reportSelection = ref(null), reportReset = ref(0)
const followupSelection = ref(null), followupReset = ref(0)
function clearFollowups() { if (lastRecord.value?.panel === 'followup') lastRecord.value = null; followupSelection.value = null; followupReset.value++; client.clearConnectedFollowups() }
function clearReports() { lastRecord.value = null; clearFollowups(); reportSelection.value = null; reportReset.value++; client.clearConnectedReports() }
function clearNativeViews() { clearObservations(); clearReports() }
const reportMethods = Object.freeze(Object.fromEntries([
  ['plan', 'connectedReportPlan'], ['start', 'connectedReportStart'], ['status', 'connectedReportStatus'],
  ['cancel', 'connectedReportCancel'], ['read', 'connectedReportRead'], ['download', 'connectedReportDownload']
].map(([method, name]) => [method, async (...args) => {
  try { return await client[name](...args) }
  catch (e) { if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(e?.code)) disconnect(); throw e }
}]).concat([['clear', () => client.clearConnectedReports()]])))
const followupMethods = Object.freeze(Object.fromEntries([
  ['readParent', 'connectedFollowupParent'],
  ['plan', 'connectedFollowupPlan'], ['start', 'connectedFollowupStart'], ['status', 'connectedFollowupStatus'],
  ['cancel', 'connectedFollowupCancel'], ['read', 'connectedFollowupRead'], ['download', 'connectedFollowupDownload'],
  ['history', 'connectedFollowupHistory']
].map(([method, name]) => [method, async (...args) => {
  try { return await client[name](...args) }
  catch (e) { if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(e?.code)) disconnect(); throw e }
}]).concat([['clear', () => client.clearConnectedFollowups()]])))
function clearObservations() { observationSelection.value = null; observationReset.value++; client.clearNativeObservations() }
const observationMethods = Object.freeze({
  page: async (payload, selection, knownPage) => {
    try { return await client.nativeObservationsPage(payload, selection, knownPage) }
    catch (e) { if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(e?.code)) disconnect(); throw e }
  },
  eventStatus: async (payload, selection, knownPage) => {
    try { return await client.nativeObservationsEventStatus(payload, selection, knownPage) }
    catch (e) { if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(e?.code)) disconnect(); throw e }
  },
  clear: () => client.clearNativeObservations()
})
function protectedLabRead(read) {
  return async payload => {
    try { return await read(payload) }
    catch (e) {
      if (['unauthorized', 'origin_denied', 'disconnected', 'tombstoned'].includes(e?.code)) denied(e.code)
      throw e
    }
  }
}
watch([inspectedSource, nativeReady, nativeReset], clearNativeViews, { deep: true, flush: 'sync' })
const recoveredLabMethods = Object.freeze({
  recording: protectedLabRead(payload => client.recoveredRecording(payload, recovered.value)),
  clearLab: client.clearRecoveredLab
})
const nativeMethods = Object.freeze({
  activity: activityChannel.page,
  recording: protectedLabRead(client.nativeRecording),
  compare: protectedLabRead(client.nativeCompare),
  report: protectedLabRead(client.experimentReport),
  clearLab: client.clearLab,
  checkpointHistory: payload => operation(() => client.nativeLaunchHistory(payload), false, true),
  reopen: payload => operation(() => client.nativeLaunchReopen(payload), false, true),
  checkpointCut: payload => operation(() => client.nativeLaunchCut(payload), false, true),
  checkpointProfile: payload => operation(() => client.nativeLaunchProfile(payload), false, true),
  forkPreview: payload => operation(() => client.nativeLaunchForkPreview(payload), false, true),
  plan: (payload, ready) => operation(() => client.nativeLaunchPlan(payload, ready), false, true),
  start: payload => operation(() => client.nativeLaunchStart(payload), false, true),
  status: payload => operation(() => client.nativeLaunchStatus(payload), false, true),
  monitorStatus: async (payload, options) => {
    if (busy.value) throw new WorkbenchError('busy')
    try { return await client.nativeLaunchMonitorStatus(payload, options) }
    catch (e) {
      if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(e?.code)) {
        disconnect()
        if (e.code !== 'disconnected') { errorCode.value = e.code; status.value = 'denied' }
      }
      throw e
    }
  },
  cancel: payload => operation(() => client.nativeLaunchCancel(payload), false, true),
  clear: () => client.clearNativeLaunch()
})
const preparationMethods = Object.freeze({
  sourceGet: payload => operation(() => client.sourceReadForDossierReview(payload), false, true, { preserveProtected: true }),
  plan: (payload, source) => operation(() => client.preparationPlan(payload, source), false, true),
  start: payload => operation(() => client.preparationStart(payload), false, true),
  status: payload => operation(() => client.preparationStatus(payload), false, true),
  reopenRestored: async (locator, inspected, options) => {
    const current = inspectedSource.value
    if (!connected.value || !graphData.value) throw new WorkbenchError('disconnected')
    if (busy.value) throw new WorkbenchError('busy')
    if (!current?.source || !inspected || Object.keys(current.source).length !== Object.keys(inspected).length ||
        !Object.keys(current.source).every(key => current.source[key] === inspected[key])) {
      throw new WorkbenchError('invalid_request')
    }
    const { operation_id, plan_sha256, artifact_sha256, workbench_handoff: handoff } = locator
    const { scope, provenance_sha256, source_revision, source_sha256 } = handoff
    const identity = { schema_version: 1, operation_id, plan_sha256 }
    const pins = { artifact_sha256, scope, provenance_sha256, source_revision, source_sha256 }
    try {
      return await client.preparationColdStatus(identity, pins, current, options)
    } catch (error) {
      if (['unauthorized', 'origin_denied'].includes(error?.code)) {
        disconnect()
        errorCode.value = error.code
        status.value = 'denied'
      }
      throw error
    }
  },
  profiles: (payload, ready, options) => operation(() => client.preparationProfiles(payload, ready, options), false, true, { preserveProtected: true }),
  configuration: (payload, ready, options) => operation(() => client.preparationConfiguration(payload, ready, options), false, true, { preserveProtected: true })
})
const ensembleMethods = Object.freeze({
  declare: (seeds, ready) => ensembleRequest(() => client.ensemble.declare(seeds, ready)),
  launch: (action, index, ready) => ensembleRequest(() => client.ensemble.launch(action, index, ready)),
  pendingSeeds: ready => client.ensemble.pendingSeeds(ready),
  cancel: () => client.ensemble.cancel(),
})
async function ensembleRequest(action) {
  try { return await action() }
  catch (error) {
    if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned', 'disconnected'].includes(error?.code)) {
      disconnect()
      if (error.code !== 'disconnected') { errorCode.value = error.code; status.value = 'denied' }
    }
    throw error
  }
}
const ingestionMethods = Object.freeze({
  plan: (payload, inspected, saved) => operation(() => client.ingestionPlan(payload, inspected, saved?.scope, saved), false, true, { ingestion: 'plan' }),
  execute: (payload, known) => operation(() => client.ingestionExecute(payload, known), false, true, { ingestion: 'execute' }),
  status: (payload, known) => operation(() => client.ingestionStatus(payload, known, undefined, inspectedSource.value?.source.project_id), false, true, { ingestion: 'status' }),
  loadOntology: known => operation(() => client.sourceOntologyLoad(known, inspectedSource.value?.source.project_id), false, true, { preserveProtected: true }),
  saveOntology: (payload, known) => operation(() => client.sourceOntologySave(payload, known, inspectedSource.value?.source.project_id), false, true, { preserveProtected: true })
})
// Methods capture the single private client. Neither token nor origin is a prop.
const sourceMethods = Object.freeze({
  review: payload => operation(() => client.sourceReview(payload), false, true, { preserveProtected: true }),
  find: payload => operation(() => client.research(payload), false, true, { preserveProtected: true }),
  list: () => operation(() => client.sourceList(), false, true),
  get: payload => operation(() => client.sourceGet(payload), false, true),
  retain: payload => operation(() => client.sourceRetain(payload), false, true),
  retainOriginal: (payload, options) => operation(() => client.sourceRetainOriginal(payload, options), false, true),
  originalMetadata: (payload, options) => operation(() => client.sourceOriginalMetadata(payload, options), false, true, { preserveProtected: true }),
  originalRead: (payload, options) => operation(() => client.sourceOriginalRead(payload, options), false, true, { preserveProtected: true })
})
const experimentMethods = Object.freeze({
  status: protectedLabRead(signal => client.experimentStatus(signal)),
  catalog: signal => comparisonRequest(() => client.experimentCatalog(signal)),
  compare: (payload, catalog) => comparisonRequest(() => client.experimentCompare(payload, catalog)),
  download: (payload, catalog, known, signal) => comparisonRequest(() => client.experimentDownload(payload, catalog, known, signal)),
  citations: (payload, catalog, known, signal) => comparisonRequest(() => client.experimentCitedReport(payload, catalog, known, signal))
})
function comparisonRequest(action) {
  return operation(action, false, true, { localFeedback: true, preserveProtected: true })
}
const populationMethods = Object.freeze({
  preview: options => operation(() => client.populationPreview(options), false, true, { population: true }),
  export: (platform, options, preview) => operation(() => client.populationExport(platform, options, preview), false, true, { population: true }),
  feedback: code => { populationFeedback.value = ['ready', 'changed', 'prepared', 'requested', 'invalid', 'invalidReply', 'denied', 'cancelled', 'unavailable', 'emptySelection', 'failed'].includes(code) ? code : '' }
})
let generation = 0
const reviewReset = ref(0)
const graphEntries = computed(() => graphData.value?.[graphKind.value] || [])
const selectionDetails = computed(() => {
  const l = labels.value
  return [
    [l.project, project.value?.project_id], [l.revision, project.value?.revision],
    [copy.value.graph, graphData.value?.graph_id],
    [copy.value.revision, inspectedSource.value?.source?.source_revision],
    [l.preparation, nativeReady.value?.operation_id], [l.plan, nativeReady.value?.plan_sha256],
    [l.selectedRun, observationSelection.value?.launch?.request?.run_id],
    [l.reportRun, reportSelection.value?.launch?.request?.run_id],
    [l.event, reportSelection.value?.activity?.event_id], [l.round, reportSelection.value?.activity?.round],
    [l.parent, followupSelection.value?.report_id],
  ].filter(([, value]) => value != null && value !== '')
})
function clearProtected() {
  graphMounted.value = false
  historyMounted.value = showSaved.value = displayTools.value = settingsOpen.value = false
  savedPreparation.value = lastRecord.value = null
  qualityOpen.value = false
  quality.value = null
  recentTrigger = null
  allowanceOpen.value = false
  stage.value = 0
  chosen.value = panels.map(group => group[0])
  layouts.value = panels.map(() => 'work')
  query.value = title.value = recordedBefore.value = validAt.value = populationFeedback.value = ''
  sections.value = [{ heading: '', query: '' }]
  graphKind.value = 'nodes'
  mode.value = 'research'
  topK.value = 10
  advanced.value = false
  experimentsOpened.value = ensembleOpened.value = false
  transferOpen.value = false
  transfer.clear()
  reviewOpen.value = false; reviewTarget.value = null; clearRecovered(); activityChannel.clear(); actorSelection.value = null; actors.clear(); recentOpen.value = false; recent.clear(); spending.clear(); clearNativeViews(); sourceCatalog.value = null; sourceReset.value++; populationReset.value++; preparationReset.value++; nativeReset.value++; nativeReady.value = null; inspectedSource.value = null; graphData.value = null; result.value = null; graphPage.value = 0
}
function releaseAccess() {
  discovery?.abort()
  discovery = pending = null
  prompt.value = accessMessage.value = ''
  project.value = null
  guard.clear()
  if (journey.value) graph.value = ''
}
function focusConnection() {
  if (journey.value) nextTick(() => connectionTitle.value?.focus())
}
function disconnect() {
  generation++
  releaseAccess()
  client.disconnect()
  token.value = ''
  reveal.value = connected.value = busy.value = false
  clearProtected()
  errorCode.value = ingestionRequest.value = ''
  status.value = 'disconnected'
  focusConnection()
}
function cancel() {
  const creating = prompt.value === 'empty'
  generation++; twoHopReset.value++; reviewReset.value++; experimentCancel.value++; populationReset.value++
  client.ensemble.cancel()
  client.cancel()
  if (!connected.value) {
    disconnect()
    if (creating) accessMessage.value = 'uncertain'
  }
  busy.value = false
  status.value = 'cancelled'
  errorCode.value = ''
}
async function operation(action, connecting = false, source = false, options = {}) {
  const { ingestion = '', population = false, preserveProtected = false, graphRefresh = false, localFeedback = population } = options
  const epoch = ++generation
  const view = viewVersion
  if (!population) populationReset.value++
  if (preserveProtected) client.cancelShared(population)
  else client.cancel(population)
  busy.value = true; errorCode.value = ''; ingestionRequest.value = ingestion; status.value = connecting ? 'connecting' : 'loading'
  if (connecting) { connected.value = false; clearProtected() } else if (!source) result.value = null
  try {
    const data = await action()
    if (epoch !== generation) { if (source && !graphRefresh) throw new WorkbenchError('cancelled'); return }
    if (graphRefresh) { graphData.value = data; graphPage.value = 0; result.value = null; status.value = 'connected' }
    else if (connecting) { graphData.value = data; connected.value = true; status.value = 'connected' }
    else if (!source) {
      // A layout change or a visit to History retires notices only. The
      // epoch above still fences cancelled, replaced and disconnected work.
      result.value = data
      status.value = view === viewVersion ? 'success' : 'connected'
    } else status.value = 'connected'
    return data
  } catch (e) {
    if (epoch !== generation) { if (source && !graphRefresh) throw e; return }
    const code = e instanceof WorkbenchError ? e.code : 'invalid_request'
    const refused = ['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(code)
    if (!connecting && !refused && code !== 'disconnected' && (localFeedback || view !== viewVersion)) {
      status.value = 'connected'
      if (source && !graphRefresh) throw e
      return
    }
    errorCode.value = code
    status.value = code === 'cancelled' ? 'cancelled' : refused ? 'denied' : 'error'
    if (connecting || refused || graphRefresh && code === 'disconnected') {
      releaseAccess()
      client.disconnect()
      connected.value = false; token.value = ''; reveal.value = false
      clearProtected()
      if (journey.value && status.value === 'denied') accessMessage.value = 'denied'
      focusConnection()
    }
    if (source && !graphRefresh) throw e
  } finally { if (epoch === generation) busy.value = false }
}
async function connect() {
  if (busy.value || connected.value || prompt.value) return
  if (journey.value) return checkAccess()
  const credentials = { origin: origin.value, graph: graph.value, token: token.value }
  token.value = ''; reveal.value = false
  return readProject(credentials)
}
async function checkAccess(confirmation = false) {
  if (busy.value || connected.value || (confirmation && (!pending || entry.value !== 'new'))) return
  const credentials = confirmation ? pending.credentials : { origin: origin.value, token: token.value }
  const creating = confirmation && prompt.value === 'empty'
  token.value = ''; reveal.value = false
  busy.value = true
  status.value = 'connecting'
  accessMessage.value = errorCode.value = ''
  const controller = new AbortController()
  discovery = controller
  const options = { ...credentials, signal: controller.signal }
  try {
    if (personal && !confirmation) {
      if (!/^[0-9]{8}$/.test(credentials.token)) throw { code: 'pair_rejected' }
      const pairing = await fetch('/_local/pair', {
        method: 'POST', headers: { 'X-NexaWeave-Pair': '1' }, body: credentials.token,
        redirect: 'error', cache: 'no-store', credentials: 'omit', signal: controller.signal
      })
      if (!pairing.ok) throw { code: pairing.status === 403 ? 'pair_rejected' : 'pair_offline' }
      const session = await pairing.json()
      if (discovery !== controller) return
      credentials.token = options.token = session.token
      credentials.origin = options.origin = session.origin
      origin.value = session.origin
    }
    const binding = creating
      ? await initializeProject({ ...options, revision: pending.revision })
      : await discoverProject(options)
    if (discovery !== controller) return
    if (binding.mode === 'research_local' && entry.value === 'new' && !confirmation) {
      // A second, explicit decision is required for an empty slot. No
      // protected project content is displayed while awaiting confirmation.
      pending = { credentials, revision: binding.revision }
      prompt.value = binding.can_initialize ? 'empty' : 'occupied'
      status.value = 'disconnected'
      focusConnection()
      return
    }
    if (binding.can_initialize) {
      pending = null
      prompt.value = ''
      accessMessage.value = creating ? 'uncertain' : 'noProject'
      status.value = 'disconnected'
      focusConnection()
      return
    }
    if (confirmation && !creating && pending.revision !== binding.revision) return denied('unauthorized')
    pending = discovery = null
    prompt.value = ''
    project.value = binding
    graph.value = binding.graph_id
    const connection = { ...credentials, graph: binding.graph_id, revision: binding.revision }
    guard.bind(connection)
    return await readProject(connection)
  } catch (error) {
    if (controller.signal.aborted) return
    disconnect()
    if (personal && !creating && error?.code === 'pair_rejected') {
      status.value = 'denied'
      accessMessage.value = 'code'
      nextTick(() => document.getElementById('bearer-token')?.focus())
    } else if (['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(error?.code)) {
      errorCode.value = error.code
      status.value = 'denied'
      if (personal) accessMessage.value = 'access'
    } else {
      accessMessage.value = creating ? 'uncertain' : personal ? 'offline' : 'setup'
      status.value = 'error'
    }
  } finally {
    if (discovery === controller) {
      discovery = null
      busy.value = false
    }
  }
}
async function readProject(credentials) {
  const epoch = generation + 1
  const data = await operation(() => client.connect(credentials), true)
  if (epoch === generation && connected.value && data) {
    if (!journey.value) guard.bind(credentials)
    quality.value = createQualityReader(credentials, guard.fetch)
    if (readOnly.value) {
      layouts.value[0] = 'graph'
      chosen.value[0] = 'question'
      nextTick(() => activeStage.value?.focus())
      return data
    }
    transfer.bind(credentials)
    recent.bind(credentials, data.graph_id)
    activityChannel.bind(credentials, data.graph_id)
    actors.bind(credentials, data.graph_id)
    spending.bind(credentials, data.graph_id)
    if (entry.value === 'inspect') transferOpen.value = true
    else if (entry.value === 'open') recentOpen.value = true
    else if (journey.value) nextTick(() => activeStage.value?.focus())
  }
  return data
}
function refreshGraph() {
  if (!connected.value || busy.value) return
  twoHopReset.value++
  return operation(() => client.refreshGraph(), false, true, { preserveProtected: true, graphRefresh: true })
}
function readTwoHop(payload, signal) {
  return operation(() => client.twoHop(payload, { signal }), false, true, { preserveProtected: true })
}
function verifyDossierSource(payload, dossier) {
  const graphId = graphData.value?.graph_id
  if (!connected.value || !graphId || result.value !== dossier || dossier.mode !== 'model_free_evidence_dossier' ||
      dossier.request.display_graph_ids.length !== 1 || dossier.request.display_graph_ids[0] !== graphId) {
    throw new WorkbenchError('invalid_request')
  }
  if (busy.value) throw new WorkbenchError('busy')
  return operation(() => client.sourceReadForDossierReview(payload), false, true, { preserveProtected: true })
}
function submit() {
  return operation(() => {
    if (!connected.value || !graphData.value) throw new WorkbenchError('disconnected')
    const options = { schema_version: 1, display_graph_ids: [graphData.value.graph_id] }
    for (const [key, value] of [['valid_at', validAt.value], ['recorded_before', recordedBefore.value]]) {
      if (value) { if (!value.endsWith('Z')) throw new WorkbenchError('invalid_request'); options[key] = awareTimestamp(value) }
    }
    if (mode.value === 'research') return client.research({ ...options, text: query.value, top_k: topK.value })
    return client.dossier({ ...options, title: title.value, sections: sections.value.map(s => ({ heading: s.heading, query: s.query, top_k: topK.value })) })
  })
}
watch(entry, () => {
  disconnect()
  graph.value = ''
  manualSettings.value = false
})
onBeforeUnmount(disconnect)
</script>
<template>
  <div class="workbench" :data-theme="journey ? theme : undefined" :class="{ journey, 'has-project': connected, 'with-rail': journey && connected && !readOnly, revalidating: hidden }" :lang="locale">
    <a class="skip" href="#research-main">{{ copy.skip }}</a>
    <JourneyRail v-if="journey && connected && !readOnly" ref="journeyRail" :labels="labels" :stage="stage" :home="copy.home"
      :recent="recentOpen" :inert="hidden" :working="workspaceOpen" @navigate="navigate" @history="openRecent" />
    <div class="workspace">
    <header class="header" @keydown.esc="closeSettings">
      <RouterLink to="/" class="brand">NexaWeave <span>{{ copy.home }}</span></RouterLink>
      <details v-if="journey && connected && !hidden" class="project" @keydown.esc="collapseProject">
        <summary :title="ui.details">
          <span class="project-name">{{ labels.project }}</span>
          <span class="project-state">{{ ui.connected }}</span>
        </summary>
        <dl class="selection" :aria-label="ui.details">
          <div v-for="[key, value] in selectionDetails" :key="key"><dt>{{ key }}</dt><dd><bdi>{{ value }}</bdi></dd></div>
        </dl>
        <RouterLink to="/" class="project-home">NexaWeave · {{ copy.home }}</RouterLink>
      </details>
      <button v-if="journey && connected && graphData && !readOnly && !hidden" ref="toolsTrigger" class="tools-trigger"
        type="button" aria-controls="operations-entry" :aria-label="labels.tools" :aria-expanded="displayTools"
        @click="displayTools = !displayTools; settingsOpen = false" @keydown.esc="closeTools">{{ ui.tools }}</button>
      <button v-if="journey && connected" ref="settingsTrigger" class="settings-trigger" type="button" aria-controls="display-settings"
        :aria-label="ui.settings" :aria-expanded="settingsOpen" @click="settingsOpen = !settingsOpen; displayTools = false">{{ ui.display }}</button>
      <div id="display-settings" :class="{ 'display-closed': journey && connected && !settingsOpen }">
      <div v-if="journey && connected && !readOnly" class="segments" role="group" :aria-label="labels.mode">
        <button type="button" data-mode="guided" :aria-pressed="!detailed" @click="detailed = false">{{ labels.guided }}</button>
        <button type="button" data-mode="advanced" :aria-pressed="detailed" @click="detailed = true">{{ labels.advanced }}</button>
      </div>
      <label for="workbench-language"><span>{{ copy.language }}</span>
        <select id="workbench-language" v-model="locale"><option value="en" lang="en">English</option><option value="zh" lang="zh-Hans">简体中文</option><option value="ms" lang="ms">Bahasa Melayu</option></select>
      </label>
      <label v-if="journey" for="workspace-theme"><span>{{ recentCopy.theme }}</span>
        <select id="workspace-theme" v-model="theme" @change="saveTheme">
          <option v-for="value in themes" :key="value" :value="value">{{ recentCopy[value] }}</option>
        </select>
      </label>
      <button v-if="journey && connected" type="button" @click="disconnect">{{ copy.disconnect }}</button>
      </div>
    </header>
    <div v-if="hidden" :style="{ minHeight: concealedHeight + 'px' }">
      <p class="checking" role="status">{{ labels.checking }}</p>
    </div>
    <div ref="protectedArea" v-show="!hidden" :inert="hidden">
    <main id="research-main" tabindex="-1">
      <div v-if="!journey" class="intro"><p class="eyebrow">NEXAWEAVE RESEARCH LAB</p><h1>{{ copy.title }}</h1><p>{{ copy.intro }}</p></div>
      <section class="connection" :class="{ onboarding: journey && !connected, compact: journey && connected }"
        :aria-labelledby="!journey || !connected ? 'connection-title' : undefined">
        <template v-if="!journey || !connected">
          <h1 v-if="journey" id="connection-title" ref="connectionTitle" tabindex="-1">{{ labels.entry[entry] }}</h1>
          <h2 v-else id="connection-title">{{ copy.connection }}</h2>
          <p v-if="journey" class="endpoint">{{ labels.endpoint }} · <bdi>{{ personal ? browserOrigin : origin }}</bdi></p>
          <div v-if="prompt" class="confirmation" @keydown.esc.prevent="!busy && disconnect()">
            <p>{{ labels[prompt] }}</p>
            <div class="actions">
              <button type="button" class="primary confirm-project" :disabled="busy" @click="checkAccess(true)">
                {{ prompt === 'empty' ? labels.create : labels.openExisting }}
              </button>
              <button type="button" :disabled="busy" @click="disconnect">{{ labels.back }}</button>
            </div>
          </div>
          <form v-else v-show="connected || !transferOpen" ref="connectionForm" @submit.prevent="connect" class="connection-form">
            <p v-if="journey && !personal">{{ labels.prompt }}</p>
            <button v-if="journey && !personal" type="button" class="settings-toggle" :disabled="busy" :aria-expanded="manualSettings"
              aria-controls="service-origin" @click="manualSettings = !manualSettings">{{ labels.manual }}</button>
            <label v-if="!personal" id="service-origin" v-show="!journey || manualSettings" for="api-origin">{{ copy.origin }}
              <input id="api-origin" v-model="origin" :disabled="connected || busy" required spellcheck="false"
                autocomplete="off" aria-describedby="connection-help connection-status" @invalid="manualSettings = true">
            </label>
            <RouterLink v-if="journey && manualSettings" to="/research">{{ copy.connection }} · {{ copy.graph }}</RouterLink>
            <label v-if="!journey" for="graph-id">{{ copy.graph }}<input id="graph-id" v-model="graph" :disabled="connected || busy" required maxlength="128" spellcheck="false" autocomplete="off"></label>
            <label for="bearer-token">{{ personal && journey ? pairLabel : journey ? labels.token : copy.token }}
              <input id="bearer-token" v-model="token" :type="reveal ? 'text' : 'password'" :disabled="connected || busy"
                required :maxlength="personal ? 8 : 505" :inputmode="personal ? 'numeric' : undefined" :autocomplete="journey ? 'off' : 'current-password'" spellcheck="false"
                :aria-invalid="errorCode === 'unauthorized' || undefined" aria-describedby="connection-help connection-status">
            </label>
            <button type="button" :disabled="connected || busy" :aria-pressed="reveal" @click="reveal = !reveal">{{ reveal ? copy.hide : copy.reveal }}</button>
            <button v-if="!connected" class="primary" type="submit" :disabled="busy">{{ journey ? labels.authenticate : copy.connect }}</button>
            <button v-else type="button" @click="disconnect">{{ copy.disconnect }}</button>
          </form>
          <p id="connection-help" class="help">{{ personal ? pairHelp : copy.privacy }}</p>
        </template>
        <p id="connection-status" class="status" :class="{ problem: bannerError || accessMessage, 'quiet-status': journey && connected && status === 'connected' && !bannerError && !accessMessage }" role="status" aria-live="polite" aria-atomic="true">
          {{ accessMessage ? (connectionHint[accessMessage] ?? labels[accessMessage]) : journey && status === 'connecting' ? labels.checking : copy.status[status] }}
          <span v-if="bannerError && !accessMessage"> · {{ bannerError }}</span><span v-if="!journey && populationStatus && !bannerError"> · {{ populationStatus }}</span>
        </p>
        <button v-if="busy" type="button" @click="cancel">{{ journey ? labels.waitOnly : copy.cancel }}</button>
        <p v-if="journey && busy && connected" class="help">{{ labels.waitingHint }} <span v-if="elapsed >= 10">{{ ui.waiting }}</span></p>
        <span v-if="journey && busy && elapsed" role="timer">{{ ui.time }} · {{ elapsed }} s</span>
        <RouterLink v-if="accessMessage === 'noProject'" to="/research?entry=new">{{ labels.entry.new }}</RouterLink>
      </section>
      <div v-if="!connected && !journey" class="operations-entry">
        <button ref="transferToggle" type="button" class="inspect-package" :disabled="busy" :aria-expanded="transferOpen"
          aria-controls="portable-panel" @click="toggleTransfer">{{ transferOpen ? transferLabels.close : transferLabels.inspect }}</button>
        <span v-if="!transferOpen" class="help">{{ transferLabels.entry }}</span>
      </div>
      <div v-if="connected && graphData && !readOnly" class="operations-entry" :class="{ 'with-tools': displayTools || allowanceOpen || transferOpen || qualityOpen }" id="operations-entry" role="group" :aria-label="labels.tools" @keydown.esc="!$event.defaultPrevented && closeTools()">
        <button v-if="!journey" ref="recentToggle" class="recent-toggle" type="button" :aria-expanded="recentOpen" aria-controls="recent-panel"
          @click="openRecent($event.currentTarget)">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 4v6h6M3 10a9 9 0 1 1 1 7M12 7v6l4 2"/></svg>
          {{ recentOpen ? recentCopy.close : recentCopy.title }}
        </button>
        <span v-if="!journey" class="help">{{ recentCopy.intro }}</span>
        <button v-if="journey" ref="qualityToggle" type="button" :aria-expanded="qualityOpen" aria-controls="quality-panel"
          @click="toggleQuality">{{ qualityCopy(locale).title }}</button>
        <button v-if="journey" ref="allowanceToggle" type="button" :aria-expanded="allowanceOpen"
          aria-controls="project-allowance" @click="toggleAllowance">{{ labels.allowance }}</button>
        <button ref="transferToggle" type="button" class="move-research" :aria-expanded="transferOpen"
          aria-controls="portable-panel" @click="toggleTransfer">{{ transferOpen ? transferLabels.close : transferLabels.move }}</button>
        <button type="button" class="actor-recent" @click="selectActors({ history: true })">{{ actorCopy.history }}</button>
        <span v-if="journey && !allowanceOpen" class="help allowance-notice" role="status" aria-atomic="true" :title="spending.notice.value">{{ allowanceNotice }}</span>
        <div id="project-allowance" v-show="!journey || allowanceOpen" @keydown.esc="journey && !$event.defaultPrevented && closeAllowance()">
          <AllowanceReview header />
        </div>
        <div id="recent-panel" v-show="recentOpen">
          <RecentOperations v-if="journey ? historyMounted : recentOpen" :active="recentOpen" ref="historyPane" @preparation="showPreparation" @run="showRun" :methods="recentMethods" :graph="graphData.graph_id"
            :locale="locale" :busy="busy" :context="graphData" :reset-version="sourceReset" @close="closeRecent" />
        </div>
      </div>
      <div v-if="connected && graphData && quality" class="operations-entry">
        <button v-if="!journey || readOnly" ref="qualityToggle" type="button" :aria-expanded="qualityOpen" aria-controls="quality-panel"
          @click="toggleQuality">{{ qualityCopy(locale).title }}</button>
        <div id="quality-panel">
          <QualityResult v-if="qualityOpen && quality" :read="quality" :locale="locale"
            :review-label="connected && graphData ? reviewLabel : undefined" @review="showReview()"
            :advanced="!journey || detailed" @close="closeQuality" />
        </div>
      </div>
      <div id="portable-panel">
        <PortableResearch v-if="transferOpen" :request="transfer.request" :graph="graph" :locale="locale"
          :connected="connected" @close="closeTransfer" />
      </div>
      <button v-if="journey && connected && !workspaceOpen" class="return-work" type="button"
        @click="readOnly ? closeQuality() : navigate(stage, panel)">← {{ ui.return }} · {{ labels.short[stage] }}</button>
      <div v-show="workspaceOpen" class="working-surface" :data-workspace="journey ? panel : undefined">
      <div v-if="journey && connected && graphData" class="stage-heading">
        <div class="stage-title">
          <h1 tabindex="-1" ref="activeStage" id="stage-title">
            <small v-if="!readOnly">{{ stage + 1 }} / {{ panels.length }} · {{ labels.stages[stage] }}</small>
            {{ readOnly ? labels.graph : visible('prepare') && showSaved ? ui.saved : ui.taskTitles[layout === 'graph' ? 'graph' : panel] }}
          </h1>
          <button v-if="!readOnly && visible('library')" type="button" class="add-source" :class="{ primary: !inspectedSource?.source }" :disabled="busy" @click="addSource">{{ labels.add }}</button>
          <button v-if="!readOnly && stage === 0 && inspectedSource?.source && layout !== 'graph'" type="button"
            class="primary" :disabled="busy" @click="panel === 'question' ? (showSaved = false, goTo('prepare')) : goTo('question')">
            {{ panel === 'question' ? ui.prepare : ui.evidence }}
          </button>
          <div v-if="!readOnly && stage <= 2" class="segments" role="group" :aria-label="labels.layout">
            <button v-for="view in ['graph','split','work']" :key="view" type="button" :data-layout="view"
              :aria-pressed="layout === view" @click="layouts[stage] = view">{{ labels[view] }}</button>
          </div>
        </div>
        <div v-if="!readOnly" class="compact-navigation">
          <label for="task-switcher">
            <span>{{ ui.task }}</span>
            <select id="task-switcher" :value="layout === 'graph' ? 'graph' : panel" :title="layout === 'graph' ? labels.graph : labels.panels[panel]" @change="goTo($event.target.value, false)">
              <option v-if="layout === 'graph'" disabled value="graph">{{ labels.graph }}</option>
              <option v-for="item in panels[stage]" :key="item" :value="item">{{ ui.shortTasks[item] || labels.panels[item] }}</option>
            </select>
          </label>
          <label v-if="stage <= 2" for="layout-switcher">
            <span>{{ labels.layout }}</span>
            <select id="layout-switcher" v-model="layouts[stage]">
              <option v-for="view in ['graph','split','work']" :key="view" :value="view">{{ labels[view] }}</option>
            </select>
          </label>
        </div>
        <template v-if="readOnly">
          <p>{{ labels.readOnly }}</p>
          <nav class="topics" :aria-label="labels.graph" @keydown="focusTopic">
            <button type="button" :aria-current="layout === 'graph' ? 'page' : undefined"
              @click="layouts[stage] = 'graph'">{{ labels.graph }}</button>
            <button v-for="item in ['question','population']" :key="item" type="button" :data-panel="item"
              :aria-current="visible(item) ? 'page' : undefined" @click="goTo(item, false)">{{ labels.panels[item] }}</button>
          </nav>
        </template>
        <template v-else>
          <nav class="topics task-topics" :aria-label="labels.stages[stage]" @keydown="focusTopic">
            <button v-for="item in panels[stage]" :key="item" type="button" :data-panel="item"
              :aria-current="visible(item) ? 'page' : undefined" @click="goTo(item, false)">{{ labels.panels[item] }}</button>
          </nav>
          <div class="scope-line">
            <span v-if="inspectedSource?.source && stage < 2 && !(visible('prepare') && showSaved)">{{ ui.selection }} · <bdi>{{ inspectedSource.source.source_name }}</bdi></span>
            <span v-if="lastRecord?.panel === panel && !['library', 'indexing'].includes(panel)">{{ labels.history }} · {{ lastRecord.id.slice(0, 8) }}</span>
            <span v-else-if="stage === 2 && nativeReady && panel === 'launch'">{{ labels.preparation }} · {{ nativeReady.operation_id.slice(0, 8) }}</span>
            <span v-else-if="stage === 3 && reportSelection?.launch">{{ labels.reportRun }} · {{ reportSelection.launch.request.run_id.slice(0, 8) }}</span>
            <span v-else-if="stage === 4 && followupSelection?.report_id">{{ labels.parent }} · {{ followupSelection.report_id.slice(0, 8) }}</span>
          </div>
          <details v-if="detailed" class="advanced-scope">
            <summary>{{ labels.scope }}</summary>
            <dl class="selection" :aria-label="labels.scope">
              <div v-for="[key, value] in selectionDetails" :key="key"><dt>{{ key }}</dt><dd><bdi>{{ value }}</bdi></dd></div>
            </dl>
          </details>
          <details v-else-if="!visible('prepare') || !showSaved" :key="panel" class="guide">
            <summary>{{ ui.nextHelp }}</summary>
            <p>{{ layout === 'graph' ? labels.graphHint : labels.guide[panel] }}</p>
          </details>
        </template>
      </div>
      <section v-if="recovered && connected" v-show="!journey || visible('events') && (!observationSelection || observationSelection.launch?.request.run_id === recovered.launch.request.run_id)" class="connection saved-run">
        <h2 id="recovered-title" tabindex="-1">{{ activityCopy.recovered }}</h2>
        <details v-if="journey"><summary>{{ labels.selectedRun }}</summary><p class="mono">{{ recovered.launch.request.run_id }}</p></details>
        <p v-else class="mono">{{ recovered.launch.request.run_id }}</p>
        <button v-if="journey && observableNativeLaunch(recovered.launch)" type="button" @click="inspectRecovered" :disabled="busy || recoveredBusy">{{ recentCopy.inspect }}</button>
        <p v-if="recoveredBusy || recoveredIssue" role="status">{{ recoveredBusy ? recentCopy.loading : recentCopy[recoveredIssue] }}</p>
        <button class="recovered-activity-toggle" type="button" :aria-expanded="viewingRecovered" @click="toggleRecovered">
          {{ viewingRecovered ? activityCopy.close : activityCopy.open }}
        </button>
        <button v-if="recovered.launch.schema_version === 1 && observableNativeLaunch(recovered.launch)"
          class="recovered-lab-toggle" type="button" :aria-expanded="recoveredLabOpen"
          @click="recoveredLabOpen = !recoveredLabOpen">{{ labCopy(locale).title }}</button>
        <ExperimentLab v-if="recoveredLabOpen" :key="recovered.launch.launch_sha256"
          :record="{ value: recovered.launch, preparation: recovered.preparation }"
          :methods="recoveredLabMethods" :locale="locale" :locked="busy" @close="recoveredLabOpen = false" />
        <RunActivity v-if="viewingRecovered" :launch="recovered.launch" :read="activityChannel.page" :locale="locale"
          :reportable="observableNativeLaunch(recovered.launch)" :busy="busy"
          @report="selectReport({ launch: recovered.launch, preparation: recovered.preparation, activity: $event })" @invalidated="clearReports" />
      </section>
      <div v-if="!journey || connected" class="panes" :class="{ split: journey && layout === 'split' }">
      <section v-if="graphData && (!journey || graphMounted)" v-show="!journey || layout !== 'work'" class="graph-overview">
        <h2>{{ copy.graphOverview }} <span v-if="!journey" class="mono">{{ graphData.graph_id }}</span></h2>
        <p class="graph-counts">{{ copy.nodes }}: {{ graphData.node_count }} · {{ copy.edges }}: {{ graphData.edge_count }}</p>
        <button class="graph-refresh" type="button" :disabled="!connected || busy" aria-describedby="graph-refresh-help" @click="refreshGraph">{{ copy.refreshGraph }}</button><p id="graph-refresh-help" class="help">{{ copy.refreshGraphHint }}</p>
        <TwoHopResearch :graph-data="graphData" :read-path="readTwoHop" :disabled="!connected || busy" :reset-version="twoHopReset" :locale="locale">
          <template #nodes="{ choose, source, target, copy: pathCopy, locked }">
            <JourneyGraph v-if="journey" :graph="graphData" :locale="locale" :path-copy="pathCopy"
              :locked="locked" :source="source" :target="target" :choose="choose" />
            <details>
              <summary>{{ copy.overview }}</summary>
              <div class="choices">
                <label><input v-model="graphKind" value="nodes" type="radio" @change="graphPage = 0">{{ copy.nodes }}</label>
                <label><input v-model="graphKind" value="edges" type="radio" @change="graphPage = 0">{{ copy.edges }}</label>
              </div>
              <ul>
                <li v-for="entry in graphEntries.slice(graphPage * 10, (graphPage + 1) * 10)" :key="entry.uuid">
                  <details>
                    <summary>{{ entry.name || entry.uuid }}</summary>
                    <p class="mono">{{ entry.uuid }}</p>
                    <p>{{ entry.summary }}</p>
                    <p>{{ entry.fact }}</p>
                    <p v-if="graphKind === 'edges'">{{ entry.source_node_name }} → {{ entry.target_node_name }}</p>
                  </details>
                  <div v-if="graphKind === 'nodes'" class="two-hop-node-actions" role="group" :aria-label="entry.name || entry.uuid">
                    <button type="button" :aria-pressed="source === entry.uuid" :disabled="locked || target === entry.uuid" @click="choose('source', entry.uuid)">{{ pathCopy.chooseStart }}</button>
                    <button type="button" :aria-pressed="target === entry.uuid" :disabled="locked || source === entry.uuid" @click="choose('target', entry.uuid)">{{ pathCopy.chooseDestination }}</button>
                  </div>
                </li>
              </ul>
              <nav v-if="graphEntries.length > 10" class="actions" :aria-label="copy.graphOverview">
                <button type="button" :disabled="!graphPage" @click="graphPage--">{{ copy.previous }}</button>
                <span>{{ copy.range }} {{ graphPage + 1 }} / {{ Math.ceil(graphEntries.length / 10) }}</span>
                <button type="button" :disabled="(graphPage + 1) * 10 >= graphEntries.length" @click="graphPage++">{{ copy.next }}</button>
              </nav>
            </details>
          </template>
        </TwoHopResearch>
      </section>
      <div v-show="!journey || layout !== 'graph'" class="editor" :role="journey ? 'region' : undefined"
        :aria-label="journey ? labels.panels[panel] : undefined">
      <template v-if="!readOnly">
      <div v-show="visible('library')">
      <SourceLibrary ref="sourcePane" :methods="sourceMethods" :connected="connected" :busy="busy" :reset-version="sourceReset" :locale="locale"
        :active="workspaceOpen && visible('library')" @inspected="inspectedSource = $event" @catalog="sourceCatalog = $event" />
      </div>
      <div v-show="visible('indexing')">
      <SourceIngestion ref="ingestionPane" :methods="ingestionMethods" :inspected="inspectedSource" :connected="connected" :busy="busy" :reset-version="sourceReset" :locale="locale" />
      </div>
      <div v-show="visible('comparisons')">
      <ExperimentComparison :methods="experimentMethods" :connected="connected" :busy="busy" :reset-version="sourceReset" :cancel-version="experimentCancel" :locale="locale"
        :active="journey ? workspaceOpen && visible('comparisons') : undefined" @open-controlled="openControlled" />
      </div>
      </template>
      <div v-show="visible('population')">
      <PopulationWorkbench :methods="populationMethods" :connected="connected" :busy="busy" :reset-version="populationReset" :locale="locale" :type-labels="populationTypes"
        :active="workspaceOpen && visible('population')" :local-status="journey" />
      </div>
      <template v-if="!readOnly">
      <div v-show="visible('prepare')">
      <div v-if="journey && savedPreparation" class="segments record-switch" role="group" :aria-label="labels.preparation">
        <button type="button" :aria-pressed="!showSaved" @click="changeDraft(false)">{{ ui.draft }}</button>
        <button type="button" :aria-pressed="showSaved" @click="changeDraft(true)">{{ ui.saved }}</button>
      </div>
      <PreparationRecord v-if="journey && showSaved && savedPreparation" :record="savedPreparation" :locale="locale"
        :draft="preparationPane?.summary" :inspected="inspectedSource?.source" @draft="changeDraft(false)" />
      <div v-if="journey && !showSaved && !inspectedSource?.source" class="task-start">
        <p>{{ ui.needSource }}</p>
        <button class="primary" type="button" @click="goTo('library')">{{ ui.source }}</button>
        <button type="button" @click="openRecent($event.currentTarget)">{{ labels.history }}</button>
      </div>
      <SimulationPreparation v-show="!journey || !showSaved" ref="preparationPane" :journey="journey" :methods="preparationMethods" :connected="connected" :busy="busy" :reset-version="preparationReset" :locale="locale" :source="inspectedSource?.source || null" :inspected="inspectedSource" :source-catalog="sourceCatalog" :display-graph-id="graphData?.graph_id || ''" :type-labels="populationTypes" @ready="nativeReady = $event" @cleared="nativeReset++" />
      </div>
      <div v-show="visible('launch')">
      <div v-if="journey && !nativeReady" class="task-start">
        <p>{{ ui.needPlan }}</p>
        <button type="button" class="primary" @click="showSaved = false; goTo('prepare')">{{ labels.panels.prepare }}</button>
        <button type="button" @click="openRecent($event.currentTarget)">{{ ui.openRun }}</button>
      </div>
      <NativeLaunch ref="launchPane" :methods="nativeMethods" :ready="nativeReady" :connected="connected" :busy="busy" :reset-version="nativeReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" @inspect="selectObservations" @report="selectReport" @actors="selectActors" @cleared="clearNativeViews" @activity-open="viewingRecovered = false" @activity-invalidated="clearReports" />
      </div>
      <div v-if="connected && graphData" v-show="visible('actors')" class="actor-entry">
        <div v-if="journey && !actorSelection" class="panel-intro">
          <h2>{{ labels.panels.actors }}</h2>
          <p>{{ actorCopy.intro }}</p>
        </div>
        <button type="button" ref="actorToggle" class="actor-toggle" :class="{ primary: journey && !actorSelection }"
          :aria-expanded="!!actorSelection" @click="actorSelection ? closeActors() : (actorSelection = {})">
          {{ actorSelection ? actorCopy.close : actorCopy.open }}
        </button>
        <ActorInteractions v-if="actorSelection" :channel="actors" :locale="locale" :selection="actorSelection" />
      </div>
      <div v-show="visible('experiments')">
      <details id="controlled-experiments" class="controlled-panel" @toggle="experimentsOpened = $event.currentTarget.open">
        <summary>{{ controlledCopy(locale).title }}</summary>
        <ControlledExperiments v-if="experimentsOpened" :request="controlled" :ready="nativeReady"
          :source="inspectedSource?.source || null" :display-graph-id="graphData?.graph_id || ''"
          :connected="connected" :busy="busy" :reset-version="nativeReset" :locale="locale" />
      </details>
      <details class="ensemble-panel" @toggle="openEnsemble">
        <summary>{{ ensembleCopy.title }}</summary>
        <NativeEnsemble v-if="ensembleOpened" :methods="ensembleMethods" :ready="nativeReady"
          :source="inspectedSource?.source || null" :display-graph-id="graphData?.graph_id || ''"
          :connected="connected" :busy="busy" :reset-version="nativeReset" :locale="locale" />
      </details>
      </div>
      <div v-show="visible('events')">
      <div v-if="journey && !observationSelection && !recovered" class="task-start">
        <p>{{ ui.needRun }}</p>
        <button class="primary" type="button" @click="openRecent($event.currentTarget)">{{ ui.openRun }}</button>
        <button type="button" @click="goTo('launch')">{{ labels.panels.launch }}</button>
      </div>
      <NativeObservations :methods="observationMethods" :selection="observationSelection" :connected="connected" :busy="busy" :reset-version="observationReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" />
      </div>
      <div v-show="visible('report')">
      <div v-if="journey && !reportSelection && lastRecord?.panel !== 'report'" class="task-start">
        <p>{{ ui.needReport }}</p>
        <button class="primary" type="button" @click="openRecent($event.currentTarget)">{{ ui.report }}</button>
        <button type="button" @click="goTo('launch')">{{ labels.panels.launch }}</button>
      </div>
      <ConnectedReports :review-label="reviewLabel" @review="showReview" ref="reportsPane" :methods="reportMethods" :selection="reportSelection" :source-catalog="sourceCatalog" :connected="connected" :busy="busy" :reset-version="reportReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" @followup="selectFollowup" />
      </div>
      <div v-show="visible('followup')">
      <div v-if="journey && !followupSelection && lastRecord?.panel !== 'followup'" class="recipient-picker task-start">
        <p>{{ ui.needParent }}</p>
        <button type="button" class="primary" @click="goTo('report')">{{ ui.openReport }}</button>
        <button type="button" @click="selectActors(actorSelection || {})">{{ ui.actor }}</button>
      </div>
      <ConnectedFollowup :review-label="reviewLabel" @review="showReview" ref="followupPane" :methods="followupMethods" :selection="followupSelection" :connected="connected" :busy="busy" :reset-version="followupReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" />
      </div>
    <section v-if="connected && graphData" v-show="visible('review')" class="query-section" id="report-reader" tabindex="-1">
      <div v-if="journey && !reviewOpen" class="panel-intro">
        <h2>{{ labels.panels.review }}</h2>
        <p>{{ labels.guide.review }}</p>
      </div>
      <button type="button" id="open-report-review" :class="{ primary: journey && !reviewOpen }"
        :aria-expanded="reviewOpen" @click="reviewOpen ? (reviewOpen = false) : showReview()">{{ reviewLabel }}</button>
      <ReportReview v-if="reviewOpen" :key="graphData.graph_id" :locale="locale" :review="reviewRecord"
        :target="reviewTarget" :source-methods="{ originalMetadata: sourceMethods.originalMetadata, get: preparationMethods.sourceGet }" :connected="connected" :reset="reviewReset" :graph-id="graphData.graph_id"
        @open-original="reviewOriginal" />
    </section>
    <div v-show="visible('investigation')">
    <InvestigationPanel :review-label="reviewLabel" @review="showReview" v-if="connected && graphData" :key="graphData.graph_id" :locale="locale"
      :request="investigate" :graph-id="graphData.graph_id" :graph-data="graphData" :inspected="inspectedSource"
      :disabled="!connected || busy" :original="protectedLabRead(payload => client.sourceOriginalRead(payload))"
      :discuss="turn => investigationTurn('discuss', turn)" :discussion="turn => investigationTurn('discussion', turn)" />
    </div>
    </template>
    <div v-show="visible('question')">
      <section class="query-section" aria-labelledby="query-title"><h2 id="query-title">{{ copy.research }}</h2>
        <form @submit.prevent="submit"><fieldset :disabled="!connected || busy"><legend>{{ copy.scope }}</legend><div class="choices"><label><input v-model="mode" type="radio" value="research">{{ copy.research }}</label><label><input v-model="mode" type="radio" value="dossier">{{ copy.dossier }}</label></div>
          <label v-if="mode === 'research'" for="question">{{ copy.query }}<textarea id="question" v-model="query" required rows="3" maxlength="4000"></textarea></label>
          <template v-else><label for="dossier-title">{{ copy.dossierTitle }}<input id="dossier-title" v-model="title" required maxlength="512"></label><div v-for="(section, i) in sections" :key="i" class="dossier-section"><label :for="`heading-${i}`">{{ copy.heading }} {{ i + 1 }}<input :id="`heading-${i}`" v-model="section.heading" required maxlength="512"></label><label :for="`query-${i}`">{{ copy.query }} {{ i + 1 }}<textarea :id="`query-${i}`" v-model="section.query" required rows="2" maxlength="4000"></textarea></label><button v-if="sections.length > 1" type="button" @click="sections.splice(i, 1)">{{ copy.remove }} {{ i + 1 }}</button></div><button type="button" :disabled="sections.length >= 6" @click="sections.push({ heading: '', query: '' })">{{ copy.add }}</button></template>
          <button type="button" class="advanced-button" :aria-expanded="advanced" aria-controls="advanced-options" @click="advanced = !advanced">{{ copy.advanced }}</button>
          <div v-show="advanced" id="advanced-options" class="advanced"><label for="top-k">{{ copy.topK }}<input id="top-k" v-model.number="topK" type="number" min="1" max="100" required></label><label for="valid-at">{{ copy.validAt }}<input id="valid-at" v-model="validAt" type="text" placeholder="2026-10-01T00:00:00Z" aria-describedby="utc-help"></label><label for="recorded-before">{{ copy.recordedBefore }}<input id="recorded-before" v-model="recordedBefore" type="text" placeholder="2026-10-01T00:00:00Z" aria-describedby="utc-help"></label><p id="utc-help" class="help">{{ copy.utcHint }}</p></div><div class="actions"><button class="primary" type="submit">{{ copy.submit }}</button></div>
        </fieldset></form>
      </section>
      <button v-if="!readOnly && result?.mode === 'model_free_evidence_dossier'" type="button"
        @click="showReview({ kind: 'dossier', request: result.request, input_sha256: result.input_sha256, records_sha256: result.records_sha256 })">{{ reviewLabel }}</button>
      <EvidenceResults :result="result" :locale="locale" :review-source="readOnly ? undefined : verifyDossierSource" :review-reset="reviewReset" :display-graph-id="graphData?.graph_id || ''" />
    </div>
      </div>
      </div>
      <nav v-if="journey && connected && !readOnly" class="stage-footer" :aria-label="labels.navigation">
        <button type="button" v-if="stage > 0" @click="navigate(stage - 1)">← {{ labels.stages[stage - 1] }}</button>
        <button type="button" v-if="stage < panels.length - 1" @click="navigate(stage + 1)">{{ labels.stages[stage + 1] }} →</button>
      </nav>
      </div>
    </main>
    </div>
    </div>
  </div>
</template>
<style scoped>
.workbench{--canvas:#f4f6f9;--surface:#fff;--ink:#172638;--muted:#526174;--primary:#174d96;--border:#b9c4d2;--control-border:#7b8797;--accent:#a9650c;background:var(--canvas);color:var(--ink);min-height:100vh;font:16px/1.5 system-ui,sans-serif;overflow-wrap:anywhere}.workbench *{box-sizing:border-box}.header{background:var(--surface);border-bottom:1px solid var(--border);padding:16px clamp(16px,4vw,48px);display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:16px}.brand{font-weight:750;letter-spacing:.08em;text-decoration:none;color:var(--ink);min-height:44px;display:flex;align-items:center;flex-wrap:wrap;gap:16px}.brand span{letter-spacing:0;font-weight:500;color:var(--primary)}main{max-width:1320px;margin:0 auto;padding:32px clamp(16px,4vw,48px) 64px}.intro{margin-bottom:24px}h1{font-size:clamp(1.7rem,4vw,2.4rem);line-height:1.2;margin:8px 0 12px}h2{font-size:1.25rem;margin:0 0 16px}p{margin:8px 0}.eyebrow{font-size:.8rem;letter-spacing:.1em;color:var(--muted)}.connection,.query-section,.graph-overview{background:var(--surface);padding:24px;border:1px solid var(--border);border-radius:8px;margin-bottom:24px;min-width:0}label{display:flex;flex-direction:column;gap:6px;font-weight:550;min-width:0}input,textarea,select{width:100%;min-width:0;background:var(--surface);color:var(--ink);border:1px solid var(--control-border);border-radius:5px;font:inherit;padding:10px 12px;min-height:44px}textarea{resize:vertical}button{min-height:44px;max-width:100%;padding:10px 16px;border:1px solid var(--border);border-radius:5px;background:var(--surface);color:var(--primary);font:inherit;font-weight:550;cursor:pointer;overflow-wrap:anywhere}.primary{background:var(--primary);color:white;border-color:var(--primary)}button:hover:not(:disabled){filter:brightness(.92)}button:disabled,fieldset:disabled{opacity:.65}button:disabled{cursor:default}input:disabled,textarea:disabled{background:var(--canvas)}button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible,a:focus-visible,summary:focus-visible{outline:3px solid var(--primary);outline-offset:3px}.connection-form{display:grid;gap:12px;align-items:end}.help{font-size:.875rem;color:var(--muted);margin-top:12px}.status{border-left:3px solid var(--primary);padding:8px 12px;margin-top:16px}fieldset{border:0;padding:0;margin:0;min-width:0}legend{color:var(--muted);font-size:.875rem}.choices{display:flex;flex-wrap:wrap;gap:16px;margin:12px 0 20px}.choices label{flex-direction:row;align-items:center;min-height:44px}.choices input{width:20px;min-height:20px;margin-right:4px}.actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-top:20px}.advanced-button{display:block;margin:20px 0 12px}.advanced{display:grid;gap:12px}.dossier-section{border-top:1px solid var(--border);margin-top:16px;padding:16px 0;display:grid;gap:12px}.dossier-section button{justify-self:start}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}summary{cursor:pointer;min-height:44px;padding:10px 0}ul{padding-left:20px}.skip{position:absolute;left:16px;top:-100px;padding:12px;background:var(--surface);color:var(--primary);z-index:2}.skip:focus{top:8px}@media(min-width:768px){.connection-form{grid-template-columns:repeat(3,minmax(0,1fr))}.advanced{grid-template-columns:repeat(3,minmax(0,1fr))}.advanced .help{grid-column:1/-1}}@media(max-width:480px){.connection,.query-section,.graph-overview{padding:16px}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}}
.two-hop-node-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.two-hop-node-actions [aria-pressed="true"] { background: var(--primary); color: white; }
.actor-entry{margin-block:1.5rem}.actor-toggle{margin-block-end:.75rem}
.controlled-panel, .ensemble-panel { background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 12px clamp(16px, 3vw, 24px); margin-bottom: 24px; }
.controlled-panel > summary, .ensemble-panel > summary { font-weight: 650; }
.operations-entry{margin-bottom:24px;display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap}
.operations-entry .help{margin:0}.operations-entry #recent-panel{flex-basis:100%;min-width:0}
.recent-toggle{display:inline-flex;align-items:center;gap:10px}.recent-toggle[aria-expanded=true]{border-color:var(--primary)}
.workbench :deep(.allowance){min-width:0;overflow-wrap:anywhere;border-inline-start:3px solid var(--blue,var(--primary));padding:8px 14px;margin:16px 0;background:var(--paper,var(--canvas));color:var(--text,var(--ink))}
.workbench :deep(.allowance-header){padding:20px;margin:0 0 24px;background:var(--surface);border:1px solid var(--border);border-radius:8px}
.workbench :deep(.allowance-metrics),.workbench :deep(.allowance-buttons){display:flex;align-items:center;flex-wrap:wrap;gap:8px 18px;font-variant-numeric:tabular-nums}
.workbench :deep(.allowance-buttons){margin:10px 0}
.workbench :deep(.allowance-buttons button){background:transparent;color:var(--blue,var(--primary));border:1px solid currentColor;border-radius:5px;max-width:100%;font:inherit;padding:8px 12px;min-height:44px;cursor:pointer}
.workbench :deep(.allowance-buttons button:focus-visible){outline:3px solid currentColor;outline-offset:3px}
@media(prefers-color-scheme:dark){
  .workbench:not(.journey) :deep(.allowance-header),.workbench:not(.journey) :deep(.allowance:not(.recent-operations *)){--ink:#eef4f5;--primary:#9abdfb;--border:#39494e;--surface:#1a2328;--canvas:#12191d;color-scheme:dark}
}
.workspace, #project-allowance, .panes, .editor, .editor > * { min-width: 0 }
#project-allowance { flex-basis: 100% }
#quality-panel:not(:empty) { flex-basis: 100%; min-width: 0 }
#quality-panel:empty { display: none }
.revalidating :deep(dialog), .revalidating :deep(dialog::backdrop) { visibility: hidden !important }
.checking { position: sticky; top: 40vh; padding: 1rem; text-align: center }
.journey {
  --canvas: #f2f6f5;
  --surface: #fff;
  --ink: #132c32;
  --muted: #48616a;
  --border: #cfdddc;
  --control-border: #738889;
  --primary: #00685f;
  --accent: #854506;
  --tint: #dcf4ef;
  --focus: #125eae;
  --gutter: clamp(12px, 2.2vw, 32px);
  --inset: clamp(12px, 1.7vw, 24px);
  --heading: "Segoe UI Variable Display", "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
  --identifier: "Cascadia Mono", Consolas, monospace;
  --elevation: 0 2px 4px #08293406, 0 8px 20px #08293406;
  font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei", "Noto Sans SC", system-ui, sans-serif;
  background: var(--canvas);
  min-height: 100dvh;
  accent-color: var(--primary);
}
.with-rail { display: grid; grid-template-columns: 98px minmax(0,1fr); align-items: start }
@media(min-width: 1180px) {
  .with-rail { grid-template-columns: clamp(208px, 15vw, 244px) minmax(0,1fr) }
  .with-rail .header .brand { display: none }
  .with-rail .header { justify-content: flex-end }
}
.journey .header {
  gap: 8px 18px;
  padding: 11px var(--gutter);
  justify-content: flex-start;
}
.journey .brand { font: 650 1.48rem/1.2 var(--heading); letter-spacing: -.045em; margin-right: auto; min-width: 0 }
.journey .brand span { font-size: .95rem; border-inline-start: 1px solid var(--border); padding-inline-start: 14px }
.journey .header label { font-size: .85rem; color: var(--muted); flex-direction: row; align-items: center; flex-wrap: wrap }
.journey .header select { width: auto; max-width: 100%; padding: 6px 10px; font-size: .95rem; color: var(--ink) }
.journey main { max-width: 1580px; padding: 0 var(--gutter) 52px }
.journey a:not(.brand) { color: var(--primary) }
.journey .skip { z-index: 10 }
.journey button { padding: 8px 14px; font-size: .94rem; font-weight: 600; border-radius: 9px }
.journey :is(input, select, textarea) { border-radius: 8px }
.journey button:hover:not(:disabled) { filter: none; background: var(--tint); color: var(--primary) }
.journey button.primary:hover:not(:disabled) { background: var(--primary); color: var(--surface); filter: brightness(.92) }
.journey .primary { color: var(--surface) }
.journey .connection:not(.compact), .journey .panes {
  padding: var(--inset);
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 15px;
  box-shadow: var(--elevation);
}
.journey .onboarding {
  margin: clamp(26px, 8vh, 96px) auto;
  max-width: 620px;
  padding: clamp(18px, 3vw, 40px);
}
.onboarding bdi { font: .85rem/1.55 var(--identifier); user-select: all }
.journey .onboarding .status { background: var(--canvas); border-radius: 0 8px 8px 0 }
.journey .onboarding .connection-form > [aria-pressed] { border-color: var(--control-border) }
.onboarding .endpoint { color: var(--muted); margin-block: 12px 24px }
.onboarding .connection-form { grid-template-columns: minmax(0,1fr) auto; gap: 14px 8px }
.onboarding .connection-form > :not([for=bearer-token], [aria-pressed]) { grid-column: 1 / -1 }
.onboarding .connection-form > [type=submit] { margin-top: 4px; min-height: 48px }
.onboarding .settings-toggle { justify-self: start; border: none; padding-inline: 0; text-align: start }
.onboarding .settings-toggle::before { content: "+"; margin-right: 8px }
.onboarding .settings-toggle[aria-expanded=true]::before { content: "−" }
.confirmation { border-block: 1px solid var(--border); padding-block: 14px 24px }
.journey .compact {
  padding: 14px 0 8px;
  border: none;
  background: transparent;
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 16px;
}
.compact .status { margin: 0; font-size: .9rem; min-width: 0; color: var(--muted); border-inline-start: 2px solid var(--control-border); padding: 0 0 0 12px }
.journey .status.problem { color: var(--accent); border-color: currentColor; font-weight: 600 }
.journey .operations-entry { gap: 5px 8px; padding-block: 2px 8px; margin: 0 }
.journey .operations-entry > button { padding: 6px 12px; font-size: .9rem }
.journey .operations-entry > button[aria-expanded=true] { background: var(--tint); border-color: var(--primary) }
.journey #recent-panel:empty { display: none }
.journey .operations-entry:has(> #quality-panel:empty):not(:has(> button)) { display: none }
.journey #project-allowance { margin-top: 10px }
.journey :deep(.allowance-header) { margin-block: 0 10px; background: var(--canvas); border: none; padding: 16px }
.journey #recent-panel :deep(.recent-operations) { margin-block: 8px 4px; box-shadow: var(--elevation) }
.stage-title, .stage-footer { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 18px }
.stage-title { padding-block: 20px 14px }
.stage-title h1, .journey .onboarding h1 {
  font-family: var(--heading);
  font-size: clamp(1.6rem, 2.45vw, 2.22rem);
  font-weight: 620;
  letter-spacing: -.028em;
  line-height: 1.16;
  margin: 0 auto 0 0;
}
.stage-title h1 small { color: var(--primary) }
.segments {
  display: flex; flex-wrap: wrap; max-width: 100%; min-width: 0; gap: 3px;
  border: 1px solid var(--border); background: var(--canvas); border-radius: 11px; padding: 3px;
}
.journey .segments button { flex: 1 1 auto; min-width: 0; padding: 6px 14px; border: none; color: var(--muted); min-height: 38px; background: transparent; border-radius: 7px }
.journey .segments button[aria-pressed=true] { background: var(--surface); color: var(--primary); font-weight: 700; box-shadow: 0 1px 4px #10263425, 0 0 0 1px var(--border) }
.topics { display: flex; flex-wrap: wrap; gap: 4px 8px; border-bottom: 1px solid var(--border) }
.journey .topics button { color: var(--ink); border: none; border-radius: 0; border-bottom: 3px solid transparent }
.journey .topics [aria-current] { color: var(--primary); border-bottom-color: currentColor; font-weight: 700 }
.journey .topics button { background: transparent }
.guide, .selection { margin: 0; padding: 13px 0 17px; color: var(--muted) }
.journey .stage-heading:has(.topics:last-child) { margin-bottom: 16px }
.guide p { max-width: 82ch; margin: 0 }
.guide .selected-source { margin-top: 8px; font-size: .9rem; color: var(--ink) }
.selection { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,19rem),1fr)); gap: 8px 24px; font-size: .85rem }
.selection dd { color: var(--ink); margin: 2px 0; font-family: ui-monospace,Consolas,monospace }
.selection dt { font-weight: 650 }
.journey .graph-overview, .journey .query-section, .journey .editor :deep(:is(.source-library, .source-ingestion,
  .preparation-workbench, .population-workbench, .native-launch, .native-observations, .connected-reports,
  .connected-followup, .actors, .experiment-comparison, .investigation)) {
  border: 0;
  border-radius: 0;
  margin: 0;
  padding: 0;
}
.journey .editor :deep(h2), .journey .graph-overview h2 {
  font: 600 1.46rem/1.25 var(--heading);
  letter-spacing: -.018em;
}
.journey .editor :deep(.source-list) { grid-template-columns: repeat(auto-fit,minmax(min(100%,24rem),1fr)) }
.journey .editor :deep(.source-list li), .journey .editor :deep(.source-inspector) { border-radius: 11px }
.journey .editor :deep(.source-library > .help) { max-width: 82ch; line-height: 1.6 }
.journey .editor :deep(.source-library :is(input,textarea,select,button)) { border-radius: 8px }
.journey .graph-overview .mono { display: block; margin-top: 6px; font-weight: 400; color: var(--muted) }
.journey .editor :deep(.source-list li) { background: var(--canvas); border-color: transparent }
.journey .editor :deep(.source-list li:focus-within) { background: var(--tint); border-color: var(--primary) }
.journey .editor :deep(.source-inspector), .journey .editor :deep(.narrative) {
  background: var(--surface);
  padding: clamp(16px,3vw,44px);
  margin: 24px 0;
  border: 1px solid var(--border);
  box-shadow: 0 4px 18px rgb(12 21 40 / .09);
}
.journey .editor :deep(.narrative .markdown), .journey .editor :deep(.narrative .literal) {
  max-width: 72ch; margin-inline: auto; font-size: 1.09rem; line-height: 1.75;
}
.journey .editor :deep(.source-inspector > h3), .journey .editor :deep(.narrative .markdown :is(h1,h2,h3)) {
  font: 700 clamp(1.5rem,2.3vw,2.15rem)/1.25 Georgia,"Noto Serif SC",serif;
  margin-block: 1rem;
  letter-spacing: -.02em;
}
.journey .editor :deep(blockquote), .journey .editor :deep(.source-inspector pre) {
  font-family: Georgia,"Noto Serif SC",serif;
  font-size: 1.12rem;
  line-height: 1.65;
}
.journey .editor :deep(.preparation-workbench .platforms) { display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0 }
.journey .editor :deep(.preparation-workbench .platforms label) { border: 1px solid var(--border); border-radius: 7px; flex: 1 1 130px; padding: 10px }
.journey .editor :deep(.platforms label:has(:checked)) { background: var(--tint); border-color: var(--primary) }
.journey .editor :deep(.native-monitor-status), .journey .editor :deep(.native-run-progress) { background: var(--canvas); padding: 10px 12px; font-variant-numeric: tabular-nums }
.journey .editor :deep(.run-activity progress) { max-width: 100%; accent-color: var(--primary) }
.journey .editor :deep(:is(input,select,textarea,button,fieldset,pre,progress,dialog)) { max-width: 100%; min-width: 0 }
.journey .editor :deep(:is(fieldset,section,article,form,li,dd)) { min-width: 0; overflow-wrap: anywhere }
.journey .editor :deep(pre) { white-space: pre-wrap; overflow-wrap: anywhere }
.journey :deep(:focus-visible) { outline: 3px solid var(--focus); outline-offset: 3px }
.journey :deep(.recent-operations :focus-visible) { outline-color: var(--blue) }
.journey :deep(.recent-operations .operation-row:focus-visible) { outline-offset: -4px }
.journey .segments button:focus-visible { outline-offset: 0; position: relative }
.journey .two-hop-node-actions [aria-pressed=true] { color: var(--surface) }
.journey :deep(.rail :focus-visible) { outline-color: white; outline-offset: 1px }
.journey :deep(:is(h1,h2,h3,[tabindex])) { scroll-margin-block: 1rem }
.stage-footer { justify-content: space-between; margin-top: 28px; padding-top: 18px; border-top: 1px solid var(--border) }
.stage-footer button:last-child:not(:only-child),.stage-footer button:only-child { margin-left: auto }
@media(min-width: 1120px) {
  .split { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0,1fr); align-items: start }
  .split .editor { grid-area: 1 / 1; padding-inline-end: var(--gutter) }
  .journey .split .graph-overview { grid-area: 1 / 2; position: sticky; top: 8px; max-height: calc(100dvh - 16px); overflow: auto; padding: 6px 6px 24px var(--gutter); border-inline-start: 1px solid var(--border) }
}
@media(max-width: 1119px) {
  .journey .split .graph-overview { border-block-start: 1px solid var(--border); padding-top: 16px; margin-top: 20px; order: 1 }
  .journey .split { display: flex; flex-direction: column }
  .journey .split > * { width: 100% }
}
@media(max-width: 840px) {
  .with-rail { display: block }
  .journey .header { gap: 6px 12px }
  .journey .header label { max-width: 100% }
  .journey .segments button { padding: 6px 10px }
}
@media(max-width: 520px) {
  .journey .header { padding-block: 12px; gap: 10px }
  .journey .header .segments { flex: 1 1 100% }
  .journey .header label { flex: 1 1 10rem }
  .journey .header label select { width: 100% }
  .journey .segments button { padding-inline: 7px; min-height: 44px; font-size: .88rem }
  .journey .operations-entry > button { flex: 1 1 8rem; justify-content: center }
  .journey .compact { gap: 6px }
  .journey .compact .status { padding-inline-start: 8px }
  .journey .header label { font-size: .8rem; gap: 4px }
  .onboarding .connection-form { grid-template-columns: minmax(0,1fr) }
  .stage-title .segments { flex: 1 1 100% }
  .stage-title h1 { flex-basis: 100% }
  .journey .operations-entry, .journey .topics { gap: 6px }
  .journey .operations-entry > button, .journey .topics button { padding-inline: 5px }
  .journey .editor :deep(dl) { grid-template-columns: minmax(0,1fr) }
}
@media(prefers-color-scheme:dark) {
  .journey:not([data-theme=light]) {
    color-scheme: dark;
    --canvas: #0c1822;
    --surface: #152633;
    --ink: #f0f7fa;
    --muted: #b1c5cf;
    --border: #344e5d;
    --control-border: #869faa;
    --primary: #80e3cf;
    --accent: #ffbe70;
    --tint: #174440;
    --focus: #95cfff;
  }
  .journey :deep(:is(.population-workbench,.two-hop-research,.report-review,.investigation) button.primary),
  .journey :deep(.investigation button[aria-pressed=true]) { color: var(--surface) }
}
.journey[data-theme=dark] {
  color-scheme: dark;
  --canvas: #0c1822;
  --surface: #152633;
  --ink: #f0f7fa;
  --muted: #b1c5cf;
  --border: #344e5d;
  --control-border: #869faa;
  --primary: #80e3cf;
  --accent: #ffbe70;
  --tint: #174440;
  --focus: #95cfff;
}
@media(forced-colors:active) {
  .journey :deep(:focus-visible) { outline-color: Highlight }
  .journey :deep(button[aria-pressed=true]), .journey .topics [aria-current] { outline: 2px solid Highlight; outline-offset: -3px }
}
@media(prefers-reduced-motion:reduce) {
  .journey :deep(*) { animation: none !important; transition: none !important; scroll-behavior: auto !important }
}
</style>
<style scoped src="./workspace.css"></style>
