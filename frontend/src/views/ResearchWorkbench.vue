<script setup>
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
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
const ControlledExperiments = defineAsyncComponent(() => import('../components/workbench/ControlledExperiments.vue'))
const experimentsOpened = ref(false)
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
const client = createWorkbenchClient()
const transfer = createTransferChannel({ denied })
const transferOpen = ref(false), transferToggle = ref(null), connectionForm = ref(null)
const transferLabels = computed(() => transferCopy(locale.value))
function closeTransfer() {
  transferOpen.value = false
  if (!connected.value) transfer.clear()
  else transfer.cancel()
  nextTick(() => transferToggle.value?.focus())
}
function toggleTransfer() {
  if (transferOpen.value) return closeTransfer()
  if (!connected.value) {
    if (!connectionForm.value.reportValidity()) return
    try {
      transfer.bind({ origin: origin.value, graph: graph.value, token: token.value })
      errorCode.value = ''
    } catch {
      errorCode.value = 'invalid_connection'
      status.value = 'error'
      return
    } finally { token.value = ''; reveal.value = false }
  }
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
  reviewTarget.value = target
  reviewOpen.value = true
  nextTick(() => document.getElementById('report-reader')?.focus())
}
function reviewRecord(review) {
  return investigate({ schema_version: 4, display_graph_id: graphData.value.graph_id, operation: 'review', review })
}
async function reviewOriginal(item) {
  const current = graphData.value
  try {
    const data = await client.sourceOriginalRead({ source_revision: item.source_revision })
    if (!connected.value || current !== graphData.value || !reviewOpen.value) return
    if (data.source.source_revision !== item.source_revision ||
        (item.source_sha256 && data.source.text_sha256 !== item.source_sha256) ||
        (item.project_id && data.source.project_id !== item.project_id)) throw new WorkbenchError('invalid_reply')
    const type = data.binary.media_type
    const bytes = Uint8Array.from(atob(data.content_base64), c => c.charCodeAt(0))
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
    else errorCode.value = 'evidence_unavailable'
  }
}
const RecentOperations = defineAsyncComponent(() => import('../components/workbench/RecentOperations.vue'))
const recentCopy = computed(() => operationsCopyFor(locale.value))
const recentOpen = ref(false), sourcePane = ref(null), recentToggle = ref(null)
const reportsPane = ref(null), followupPane = ref(null), ingestionPane = ref(null)
function denied(code) {
  disconnect()
  errorCode.value = code
  status.value = 'denied'
}
const recent = createRecentOperationsChannel({ denied })
const activityChannel = createRunActivityChannel({ denied })
const RunActivity = defineAsyncComponent(() => import('../components/workbench/RunActivity.vue'))
const ExperimentLab = defineAsyncComponent(() => import('../components/workbench/ExperimentLab.vue'))
const recoveredLabOpen = ref(false)
const activityCopy = computed(() => activityCopyFor(locale.value))
const launchPane = ref(null), recovered = ref(null), viewingRecovered = ref(false)
function clearRecovered() {
  client.clearRecoveredLab()
  recoveredLabOpen.value = false
  recovered.value = null
  viewingRecovered.value = false
}
function toggleRecovered() {
  launchPane.value?.closeActivity()
  viewingRecovered.value = !viewingRecovered.value
}
async function selectReport(selection) {
  if (!selection.activity) { reportSelection.value = selection; return }
  if (busy.value || !connected.value || !observableNativeLaunch(selection.launch)) return
  // The report pane invalidates its own previous selection. A simultaneous
  // reset would discard the newly admitted launch while its hashes resolve.
  clearFollowups()
  reportSelection.value = selection
  await nextTick()
  const title = document.getElementById('connected-reports-title')
  if (title) { title.tabIndex = -1; title.focus() }
}
const ActorInteractions = defineAsyncComponent(() => import('../components/workbench/ActorInteractions.vue'))
const actors = createActorChannel({ denied })
const actorCopy = computed(() => actorCopyFor(locale.value))
const actorSelection = ref(null), actorToggle = ref(null)
function closeActors() {
  actors.cancel()
  actorSelection.value = null
  actorToggle.value?.focus()
}
const spending = provideAllowance(locale, denied)
const recentMethods = Object.freeze({
  recent: recent.recent, verify: recent.verify, cleanup: recent.cleanup,
  async status(row, action, signal) {
    clearRecovered()
    const result = await recent.status(row, action, signal)
    // A recovered run is read-only and cannot re-enter the Start path.
    if (!signal.aborted && connected.value && result.launch) recovered.value = result
    return result
  },
  cancelNative: recent.cancelNative,
  async visit(row, action, current, selection, signal) {
    if (!connected.value || busy.value || !current()) return false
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
})
function closeRecent() {
  clearRecovered()
  recentOpen.value = false
  recent.cancel()
  recentToggle.value?.focus()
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
function clearFollowups() { followupSelection.value = null; followupReset.value++; client.clearConnectedFollowups() }
function clearReports() { clearFollowups(); reportSelection.value = null; reportReset.value++; client.clearConnectedReports() }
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
  sourceGet: payload => operation(() => client.sourceReadForDossierReview(payload), false, true, '', false, true),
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
  profiles: (payload, ready, options) => operation(() => client.preparationProfiles(payload, ready, options), false, true, '', false, true),
  configuration: (payload, ready, options) => operation(() => client.preparationConfiguration(payload, ready, options), false, true, '', false, true)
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
  plan: (payload, inspected, saved) => operation(() => client.ingestionPlan(payload, inspected, saved?.scope, saved), false, true, 'plan'),
  execute: (payload, known) => operation(() => client.ingestionExecute(payload, known), false, true, 'execute'),
  status: (payload, known) => operation(() => client.ingestionStatus(payload, known, undefined, inspectedSource.value?.source.project_id), false, true, 'status'),
  loadOntology: known => operation(() => client.sourceOntologyLoad(known, inspectedSource.value?.source.project_id), false, true, '', false, true),
  saveOntology: (payload, known) => operation(() => client.sourceOntologySave(payload, known, inspectedSource.value?.source.project_id), false, true, '', false, true)
})
// Methods capture the single private client. Neither token nor origin is a prop.
const sourceMethods = Object.freeze({
  review: payload => operation(() => client.sourceReview(payload), false, true, '', false, true),
  find: payload => operation(() => client.research(payload), false, true, '', false, true),
  list: () => operation(() => client.sourceList(), false, true),
  get: payload => operation(() => client.sourceGet(payload), false, true),
  retain: payload => operation(() => client.sourceRetain(payload), false, true),
  retainOriginal: (payload, options) => operation(() => client.sourceRetainOriginal(payload, options), false, true),
  originalMetadata: (payload, options) => operation(() => client.sourceOriginalMetadata(payload, options), false, true, '', false, true),
  originalRead: (payload, options) => operation(() => client.sourceOriginalRead(payload, options), false, true, '', false, true)
})
const experimentMethods = Object.freeze({
  catalog: () => operation(() => client.experimentCatalog(), false, true),
  compare: (payload, catalog) => operation(() => client.experimentCompare(payload, catalog), false, true),
  download: (payload, catalog, known, signal) => operation(() => client.experimentDownload(payload, catalog, known, signal), false, true),
  citations: (payload, catalog, known, signal) => operation(() => client.experimentCitedReport(payload, catalog, known, signal), false, true)
})
const populationMethods = Object.freeze({
  preview: options => operation(() => client.populationPreview(options), false, true, '', true),
  export: (platform, options, preview) => operation(() => client.populationExport(platform, options, preview), false, true, '', true),
  feedback: code => { populationFeedback.value = ['ready', 'changed', 'prepared', 'requested', 'invalid', 'invalidReply', 'denied', 'cancelled', 'unavailable', 'emptySelection', 'failed'].includes(code) ? code : '' }
})
let generation = 0
const reviewReset = ref(0)
const graphEntries = computed(() => graphData.value?.[graphKind.value] || [])
function clearProtected() {
  transferOpen.value = false
  transfer.clear()
  reviewOpen.value = false; reviewTarget.value = null; clearRecovered(); activityChannel.clear(); actorSelection.value = null; actors.clear(); recentOpen.value = false; recent.clear(); spending.clear(); clearNativeViews(); sourceCatalog.value = null; sourceReset.value++; populationReset.value++; preparationReset.value++; nativeReset.value++; nativeReady.value = null; inspectedSource.value = null; graphData.value = null; result.value = null; graphPage.value = 0
}
function disconnect() { generation++; client.disconnect(); token.value = ''; reveal.value = false; connected.value = false; busy.value = false; clearProtected(); errorCode.value = ''; ingestionRequest.value = ''; status.value = 'disconnected' }
function cancel() { generation++; twoHopReset.value++; reviewReset.value++; experimentCancel.value++; populationReset.value++; client.ensemble.cancel(); client.cancel(); busy.value = false; status.value = 'cancelled'; errorCode.value = ''; if (!connected.value) { client.disconnect(); token.value = ''; clearProtected() } }
async function operation(action, connecting = false, source = false, ingestion = '', population = false, preserveProtected = false, graphRefresh = false) {
  const epoch = ++generation
  if (!population) populationReset.value++
  if (preserveProtected) client.cancelShared(population)
  else client.cancel(population)
  busy.value = true; errorCode.value = ''; ingestionRequest.value = ingestion; status.value = connecting ? 'connecting' : 'loading'
  if (connecting) { connected.value = false; clearProtected() } else if (!source) result.value = null
  try {
    const data = await action()
    if (epoch !== generation) { if (source && !graphRefresh) throw new WorkbenchError('cancelled'); return }
    if (graphRefresh) { graphData.value = data; graphPage.value = 0; result.value = null; status.value = 'connected' }
    else if (connecting) { graphData.value = data; connected.value = true; status.value = 'connected' } else if (!source) { result.value = data; status.value = 'success' } else status.value = 'connected'
    return data
  } catch (e) {
    if (epoch !== generation) { if (source && !graphRefresh) throw e; return }
    errorCode.value = e instanceof WorkbenchError ? e.code : 'invalid_request'
    status.value = errorCode.value === 'cancelled' ? 'cancelled' : ['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(errorCode.value) ? 'denied' : 'error'
    if (connecting || ['unauthorized', 'origin_denied', 'source_denied', 'tombstoned'].includes(errorCode.value) || graphRefresh && errorCode.value === 'disconnected') { client.disconnect(); connected.value = false; token.value = ''; reveal.value = false; clearProtected() }
    if (source && !graphRefresh) throw e
  } finally { if (epoch === generation) busy.value = false }
}
async function connect() {
  const credentials = { origin: origin.value, graph: graph.value, token: token.value }
  token.value = ''; reveal.value = false
  const epoch = generation + 1
  const data = await operation(() => client.connect(credentials), true)
  if (epoch === generation && connected.value && data) {
    transfer.bind(credentials)
    recent.bind(credentials, data.graph_id)
    activityChannel.bind(credentials, data.graph_id)
    actors.bind(credentials, data.graph_id)
    spending.bind(credentials, data.graph_id)
  }
  return data
}
function refreshGraph() {
  if (!connected.value || busy.value) return
  twoHopReset.value++
  return operation(() => client.refreshGraph(), false, true, '', false, true, true)
}
function readTwoHop(payload, signal) {
  return operation(() => client.twoHop(payload, { signal }), false, true, '', false, true)
}
function verifyDossierSource(payload, dossier) {
  const graphId = graphData.value?.graph_id
  if (!connected.value || !graphId || result.value !== dossier || dossier.mode !== 'model_free_evidence_dossier' ||
      dossier.request.display_graph_ids.length !== 1 || dossier.request.display_graph_ids[0] !== graphId) {
    throw new WorkbenchError('invalid_request')
  }
  if (busy.value) throw new WorkbenchError('busy')
  return operation(() => client.sourceReadForDossierReview(payload), false, true, '', false, true)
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
onBeforeUnmount(disconnect)
</script>
<template>
  <div class="workbench" :lang="locale">
    <a class="skip" href="#research-main">{{ copy.skip }}</a>
    <header class="header"><RouterLink to="/" class="brand">NexaWeave <span>{{ copy.home }}</span></RouterLink><label for="workbench-language">{{ copy.language }}<select id="workbench-language" v-model="locale"><option value="en">English</option><option value="zh">中文</option><option value="ms">Bahasa Melayu</option></select></label></header>
    <main id="research-main" tabindex="-1">
      <div class="intro"><p class="eyebrow">NEXAWEAVE RESEARCH LAB</p><h1>{{ copy.title }}</h1><p>{{ copy.intro }}</p></div>
      <section class="connection" aria-labelledby="connection-title"><h2 id="connection-title">{{ copy.connection }}</h2>
        <form v-show="connected || !transferOpen" ref="connectionForm" @submit.prevent="connect" class="connection-form">
          <label for="api-origin">{{ copy.origin }}<input id="api-origin" v-model="origin" :disabled="connected || busy" required spellcheck="false" autocomplete="off" aria-describedby="connection-help"></label>
          <label for="graph-id">{{ copy.graph }}<input id="graph-id" v-model="graph" :disabled="connected || busy" required maxlength="128" spellcheck="false" autocomplete="off"></label>
          <label for="bearer-token">{{ copy.token }}<input id="bearer-token" v-model="token" :type="reveal ? 'text' : 'password'" :disabled="connected || busy" required maxlength="505" autocomplete="current-password" spellcheck="false" aria-describedby="connection-help"></label>
          <button type="button" :disabled="connected || busy" :aria-pressed="reveal" @click="reveal = !reveal">{{ reveal ? copy.hide : copy.reveal }}</button>
          <button v-if="!connected" class="primary" type="submit" :disabled="busy">{{ copy.connect }}</button><button v-else type="button" @click="disconnect">{{ copy.disconnect }}</button>
        </form><p id="connection-help" class="help">{{ copy.privacy }}</p>
        <p class="status" role="status" aria-live="polite" aria-atomic="true">{{ copy.status[status] }}<span v-if="bannerError"> · {{ bannerError }}</span><span v-if="populationStatus"> · {{ populationStatus }}</span></p><button v-if="busy" type="button" @click="cancel">{{ copy.cancel }}</button>
      </section>
      <div v-if="!connected" class="operations-entry">
        <button ref="transferToggle" type="button" class="inspect-package" :disabled="busy" :aria-expanded="transferOpen"
          aria-controls="portable-panel" @click="toggleTransfer">{{ transferOpen ? transferLabels.close : transferLabels.inspect }}</button>
        <span v-if="!transferOpen" class="help">{{ transferLabels.entry }}</span>
      </div>
      <AllowanceReview v-if="connected && graphData" header />
      <div v-if="connected && graphData" class="operations-entry" id="operations-entry">
        <button ref="recentToggle" class="recent-toggle" type="button" :aria-expanded="recentOpen" aria-controls="recent-panel"
          @click="recentOpen ? closeRecent() : (recentOpen = true)">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 4v6h6M3 10a9 9 0 1 1 1 7M12 7v6l4 2"/></svg>
          {{ recentOpen ? recentCopy.close : recentCopy.title }}
        </button>
        <span class="help">{{ recentCopy.intro }}</span>
        <button ref="transferToggle" type="button" class="move-research" :aria-expanded="transferOpen"
          aria-controls="portable-panel" @click="toggleTransfer">{{ transferOpen ? transferLabels.close : transferLabels.move }}</button>
        <button type="button" class="actor-recent" @click="actorSelection = { history: true }">{{ actorCopy.history }}</button>
        <div id="recent-panel">
          <RecentOperations v-if="recentOpen" :methods="recentMethods" :graph="graphData.graph_id"
            :locale="locale" :busy="busy" :context="graphData" :reset-version="sourceReset" @close="closeRecent" />
        </div>
      </div>
      <div id="portable-panel">
        <PortableResearch v-if="transferOpen" :request="transfer.request" :graph="graph" :locale="locale"
          :connected="connected" @close="closeTransfer" />
      </div>
      <section v-if="recovered && connected && recentOpen" class="connection">
        <h2>{{ activityCopy.recovered }}</h2>
        <p class="mono">{{ recovered.launch.request.run_id }}</p>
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
          @report="selectReport({ ...recovered, activity: $event })" @invalidated="clearReports" />
      </section>
      <section v-if="graphData" class="graph-overview"><h2>{{ copy.graphOverview }} <span class="mono">{{ graphData.graph_id }}</span></h2><p>{{ copy.nodes }}: {{ graphData.node_count }} · {{ copy.edges }}: {{ graphData.edge_count }}</p>
        <button class="graph-refresh" type="button" :disabled="!connected || busy" aria-describedby="graph-refresh-help" @click="refreshGraph">{{ copy.refreshGraph }}</button><p id="graph-refresh-help" class="help">{{ copy.refreshGraphHint }}</p>
        <TwoHopResearch :graph-data="graphData" :read-path="readTwoHop" :disabled="!connected || busy" :reset-version="twoHopReset" :locale="locale">
          <template #nodes="{ choose, source, target, copy: pathCopy, locked }">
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
      <SourceLibrary ref="sourcePane" :methods="sourceMethods" :connected="connected" :busy="busy" :reset-version="sourceReset" :locale="locale" @inspected="inspectedSource = $event" @catalog="sourceCatalog = $event" />
      <SourceIngestion ref="ingestionPane" :methods="ingestionMethods" :inspected="inspectedSource" :connected="connected" :busy="busy" :reset-version="sourceReset" :locale="locale" />
      <ExperimentComparison :methods="experimentMethods" :connected="connected" :busy="busy" :reset-version="sourceReset" :cancel-version="experimentCancel" :locale="locale" />
      <PopulationWorkbench :methods="populationMethods" :connected="connected" :busy="busy" :reset-version="populationReset" :locale="locale" :type-labels="populationTypes" />
      <SimulationPreparation :methods="preparationMethods" :connected="connected" :busy="busy" :reset-version="preparationReset" :locale="locale" :source="inspectedSource?.source || null" :inspected="inspectedSource" :source-catalog="sourceCatalog" :display-graph-id="graphData?.graph_id || ''" :type-labels="populationTypes" @ready="nativeReady = $event" @cleared="nativeReset++" />
      <NativeLaunch ref="launchPane" :methods="nativeMethods" :ready="nativeReady" :connected="connected" :busy="busy" :reset-version="nativeReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" @inspect="observationSelection = $event" @report="selectReport" @actors="actorSelection = $event" @cleared="clearNativeViews" @activity-open="viewingRecovered = false" @activity-invalidated="clearReports" />
      <div v-if="connected && graphData" class="actor-entry">
        <button type="button" ref="actorToggle" class="actor-toggle" :aria-expanded="!!actorSelection" @click="actorSelection ? closeActors() : (actorSelection = {})">
          {{ actorSelection ? actorCopy.close : actorCopy.open }}
        </button>
        <ActorInteractions v-if="actorSelection" :channel="actors" :locale="locale" :selection="actorSelection" />
      </div>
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
      <NativeObservations :methods="observationMethods" :selection="observationSelection" :connected="connected" :busy="busy" :reset-version="observationReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" />
      <ConnectedReports :review-label="reviewLabel" @review="showReview" ref="reportsPane" :methods="reportMethods" :selection="reportSelection" :source-catalog="sourceCatalog" :connected="connected" :busy="busy" :reset-version="reportReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" @followup="followupSelection = $event" />
      <ConnectedFollowup :review-label="reviewLabel" @review="showReview" ref="followupPane" :methods="followupMethods" :selection="followupSelection" :connected="connected" :busy="busy" :reset-version="followupReset" :locale="locale" :display-graph-id="graphData?.graph_id || ''" />
    <section v-if="connected && graphData" class="query-section" id="report-reader" tabindex="-1">
      <button type="button" id="open-report-review" :aria-expanded="reviewOpen" @click="reviewOpen ? (reviewOpen = false) : showReview()">{{ reviewLabel }}</button>
      <ReportReview v-if="reviewOpen" :key="graphData.graph_id" :locale="locale" :review="reviewRecord"
        :target="reviewTarget" :connected="connected" :reset="reviewReset" :graph-id="graphData.graph_id"
        @open-original="reviewOriginal" />
    </section>
    <InvestigationPanel :review-label="reviewLabel" @review="showReview" v-if="connected && graphData" :key="graphData.graph_id" :locale="locale"
      :request="investigate" :graph-id="graphData.graph_id" :graph-data="graphData" :inspected="inspectedSource"
      :disabled="!connected || busy" :original="payload => client.sourceOriginalRead(payload)"
      :discuss="turn => investigationTurn('discuss', turn)" :discussion="turn => investigationTurn('discussion', turn)" />
      <section class="query-section" aria-labelledby="query-title"><h2 id="query-title">{{ copy.research }}</h2>
        <form @submit.prevent="submit"><fieldset :disabled="!connected || busy"><legend>{{ copy.scope }}</legend><div class="choices"><label><input v-model="mode" type="radio" value="research">{{ copy.research }}</label><label><input v-model="mode" type="radio" value="dossier">{{ copy.dossier }}</label></div>
          <label v-if="mode === 'research'" for="question">{{ copy.query }}<textarea id="question" v-model="query" required rows="3" maxlength="4000"></textarea></label>
          <template v-else><label for="dossier-title">{{ copy.dossierTitle }}<input id="dossier-title" v-model="title" required maxlength="512"></label><div v-for="(section, i) in sections" :key="i" class="dossier-section"><label :for="`heading-${i}`">{{ copy.heading }} {{ i + 1 }}<input :id="`heading-${i}`" v-model="section.heading" required maxlength="512"></label><label :for="`query-${i}`">{{ copy.query }} {{ i + 1 }}<textarea :id="`query-${i}`" v-model="section.query" required rows="2" maxlength="4000"></textarea></label><button v-if="sections.length > 1" type="button" @click="sections.splice(i, 1)">{{ copy.remove }} {{ i + 1 }}</button></div><button type="button" :disabled="sections.length >= 6" @click="sections.push({ heading: '', query: '' })">{{ copy.add }}</button></template>
          <button type="button" class="advanced-button" :aria-expanded="advanced" aria-controls="advanced-options" @click="advanced = !advanced">{{ copy.advanced }}</button>
          <div v-show="advanced" id="advanced-options" class="advanced"><label for="top-k">{{ copy.topK }}<input id="top-k" v-model.number="topK" type="number" min="1" max="100" required></label><label for="valid-at">{{ copy.validAt }}<input id="valid-at" v-model="validAt" type="text" placeholder="2026-10-01T00:00:00Z" aria-describedby="utc-help"></label><label for="recorded-before">{{ copy.recordedBefore }}<input id="recorded-before" v-model="recordedBefore" type="text" placeholder="2026-10-01T00:00:00Z" aria-describedby="utc-help"></label><p id="utc-help" class="help">{{ copy.utcHint }}</p></div><div class="actions"><button class="primary" type="submit">{{ copy.submit }}</button></div>
        </fieldset></form>
      </section>
      <button v-if="result?.mode === 'model_free_evidence_dossier'" type="button"
        @click="showReview({ kind: 'dossier', request: result.request, input_sha256: result.input_sha256, records_sha256: result.records_sha256 })">{{ reviewLabel }}</button>
      <EvidenceResults :result="result" :locale="locale" :review-source="verifyDossierSource" :review-reset="reviewReset" :display-graph-id="graphData?.graph_id || ''" />
    </main>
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
  .workbench :deep(.allowance-header),.workbench :deep(.allowance:not(.recent-operations *)){--ink:#eef4f5;--primary:#9abdfb;--border:#39494e;--surface:#1a2328;--canvas:#12191d;color-scheme:dark}
}
</style>
