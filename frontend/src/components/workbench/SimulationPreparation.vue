<script setup>
import AllowanceReview, { useAllowanceGate } from './AllowanceReview.js'
import { uniqueJson } from '../../api/workbench.js'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { allRoundQuotasZero, configurationIdentity, LIVE_EVENTS, liveBridgeDraft, MAX_SELECTED_PREPARATION_EVIDENCE, pairedCheckpointRound, preparationIdentity, preparationInteger, preparationOptions, preparationSource, redditCheckpointText, newPreparationId, validatePreparationResult } from '../../api/simulationPreparation.js'
import { workspaceCopyFor } from '../../i18n/workspace.js'
import { populationTypeLabels } from '../../api/populationWorkbench.js'
import { preparationCopyFor, preparationError, suggestedPlatforms } from '../../i18n/simulationPreparation.js'
const props = defineProps({ journey: Boolean, methods: { type: Object, required: true }, connected: Boolean, busy: Boolean, resetVersion: { type: Number, default: 0 }, locale: { type: String, default: 'en' }, source: { type: Object, default: null }, inspected: { type: Object, default: null }, sourceCatalog: { type: Array, default: null }, displayGraphId: { type: String, default: '' }, typeLabels: { type: Array, default: () => [] } })
const emit = defineEmits(['ready', 'cleared'])
const copy = computed(() => preparationCopyFor(props.locale)), labels = computed(() => populationTypeLabels(props.typeLabels))
const selected = ref([]), maximum = ref('10'), seed = ref('0'), rounds = ref('10'), requirement = ref(''), twitter = ref(true), reddit = ref(false)
const selectedExtras = ref([])
const ui = computed(() => workspaceCopyFor(props.locale))
const draftName = ref(''), advancedSettings = ref(null)
const summary = computed(() => ({
  platforms: redditCheckpoint.value ? ['reddit'] : [twitter.value && 'twitter', reddit.value && 'reddit'].filter(Boolean),
  max_agents: maximum.value, max_rounds: redditCheckpoint.value ? '1' : rounds.value,
  seed: seed.value, simulation_requirement: requirement.value,
}))
defineExpose({ summary })
const redditCheckpoint = ref(false), poster = ref('0'), seedPost = ref(''), comment = ref('')
const checkpointReviewed = ref(false), reviewForm = ref(null)
const seedTransfer = ref(false), seedOrdinal = ref(''), seedTransferReviewed = ref(false)
const seedDelay = ref('0')
const controlled = computed(() => seedTransfer.value === 'controlled')
const bridgeDefaults = () => ({ source: 'twitter', distribution: 'shared', enabled: false, transform: 'verbatim' })
const bridge = ref(bridgeDefaults())
const transferCopy = computed(() => controlled.value ? copy.value.bridge : copy.value.seedTransfer)
const canTransferSeed = computed(() => !redditCheckpoint.value && twitter.value && reddit.value)
const pairedCut = ref('')
const freshControls = () => ({ enabled: false, ranked: false, positiveQuotaFloor: false, twitter: '', reddit: '', follows: [], actors: [] })
const controls = ref(freshControls())
const quotaLabels = {
  en: {
    label: 'Round positive quotas below 1 up to one sampling slot',
    help: 'The quota is the base draw times the period multiplier. Zero stays zero. This adds no candidates, changes no eligibility rules and never forces a reaction.',
    on: 'On', off: 'Off',
    warning: 'Warning — Even the maximum quota gives zero sampling slots in every planned round. Check the activity range and time multipliers before launching.'
  },
  zh: {
    label: '将大于 0 且小于 1 的配额上调为一个抽样名额',
    help: '配额为随机抽取的基础值乘以时段系数。零配额保持为零。此设置不会添加候选角色、改变参与资格或强制角色作出反应。',
    on: '已开启', off: '已关闭',
    warning: '注意　所有计划轮次即使按最高配额计算，抽样名额也为零。请在启动前检查活跃人数范围和时段系数。'
  },
  ms: {
    label: 'Bundarkan kuota positif di bawah 1 kepada satu slot pensampelan',
    help: 'Kuota ialah nilai asas yang diundi secara rawak didarab dengan pengganda tempoh. Sifar kekal sifar. Tetapan ini tidak menambah calon, mengubah kelayakan atau memaksa reaksi.',
    on: 'Aktif', off: 'Tidak aktif',
    warning: 'Amaran — Kuota maksimum sekalipun menghasilkan sifar slot pensampelan bagi setiap pusingan yang dirancang. Semak julat aktiviti dan pengganda masa sebelum memulakan simulasi.'
  }
}
const quotaCopy = computed(() => quotaLabels[props.locale] || quotaLabels.en)
const controlLabels = computed(() => ({
  en: ['Feed and activity settings', 'Customize this run. Checkpoint capture will be unavailable.', 'Native defaults', 'Balanced random', 'Following only', 'Compact popularity', 'Broad popularity', 'Apply feed weights and morning and work periods', 'Initial follow', 'Actor schedule', 'Account ID (from 0)', 'Follows account', 'Local hours (0–23, comma-separated)', 'UTC offset in minutes', 'Chance of activity (%)', 'Remove', 'Add', 'After native sampling, order posts by creation order, engagement relative to the viral threshold, topic overlap and follows.'],
  zh: ['动态与活跃设置', '使用自定义设置。此模式不支持保存检查点。', '原生默认值', '均衡随机', '仅关注', '精简热度', '广泛热度', '按建议权重排列帖子并启用早间与工作时段', '初始关注', '角色时间表', '账号编号（从 0 开始）', '关注的账号', '当地小时（0–23，逗号分隔）', 'UTC 偏移分钟', '活跃概率（%）', '移除', '添加', '原生采样后，按发布时间、互动与传播阈值、话题匹配及关注关系排序。'],
  ms: ['Tetapan suapan dan aktiviti', 'Sesuaikan simulasi ini. Simpanan titik semak tidak tersedia.', 'Lalai asal', 'Rawak seimbang', 'Mengikuti sahaja', 'Populariti terhad', 'Populariti luas', 'Susun ikut pemberat dan gunakan waktu pagi serta bekerja', 'Ikutan awal', 'Jadual pelaku', 'ID akaun (dari 0)', 'Mengikuti akaun', 'Jam tempatan (0–23, pisahkan dengan koma)', 'Ofset UTC dalam minit', 'Kebarangkalian aktif (%)', 'Buang', 'Tambah', 'Selepas pensampelan, susun mengikut urutan masa, interaksi relatif kepada ambang tular, topik dan ikutan.']
})[props.locale] || [])
function executionOptions(platforms) {
  const c = controls.value
  const recommendation_presets = {}, initial_follows = {}
  for (const p of platforms) if (c[p]) recommendation_presets[p] = c[p]
  for (const edge of c.follows) {
    const links = initial_follows[edge.platform] ||= []
    links.push({ follower_agent_id: edge.from, followee_agent_id: edge.to })
  }
  const agent_activity = c.actors.map(a => ({
    agent_id: a.id, timezone_offset_minutes: a.offset, probability_percent: a.probability,
    active_hours: a.hours.trim() ? a.hours.split(',').map(h => preparationInteger(h.trim(), 23)) : []
  }))
  return { schema_version: 1, ranked: c.ranked, recommendation_presets, initial_follows, agent_activity,
    ...(c.positiveQuotaFloor ? { positive_quota_floor: true } : {}) }
}
const pairedLimit = computed(() => {
  if (!canTransferSeed.value || seedTransfer.value) return 0
  try {
    preparationInteger(maximum.value, 8, 2)
    return preparationInteger(rounds.value, 24, 2) - 1
  } catch { return 0 }
})
const invalidCut = computed(() => {
  if (!pairedCut.value) return false
  try { preparationInteger(pairedCut.value, pairedLimit.value, 1); return false } catch { return true }
})
function frozenCut(value) {
  const cut = pairedCheckpointRound(value.options, value.actors.length)
  const labels = copy.value.pairedCheckpoint
  return cut === null ? labels.unavailable : labels.preview(cut, value.options.max_rounds, value.actors.length)
}
const liveMode = ref(false), liveReviewed = ref(false)
const liveDefaults = () => ({
  enabled: true, direction: 'both', events: ['CREATE_POST'], actors: '', transform: 'verbatim',
  delay_rounds: '1', max_per_round: '1', max_hops: '1',
})
const live = ref(liveDefaults())
const liveDraft = computed(() => liveBridgeDraft(live.value, maximum.value, rounds.value))
const liveError = key => liveReviewed.value && liveDraft.value.errors[key]
const seedOrdinalError = computed(() => {
  if (!seedTransfer.value || !seedTransferReviewed.value) return false
  try { preparationInteger(seedOrdinal.value, Number.MAX_SAFE_INTEGER, 1); return false } catch { return true }
})
const checkpointInvalid = computed(() => {
  if (!redditCheckpoint.value) return {}
  let max, posterId
  try { max = preparationInteger(maximum.value, 8, 2) } catch { /* invalid actor bound */ }
  try { posterId = preparationInteger(poster.value, 7) } catch { /* invalid poster index */ }
  const invalid = { maximum: max === undefined, poster: posterId === undefined || max !== undefined && posterId >= max }
  for (const [field, value] of [['post', seedPost.value], ['comment', comment.value]]) {
    try { redditCheckpointText(value) } catch { invalid[field] = true }
  }
  return invalid
})
const checkpointError = field => checkpointReviewed.value && !!checkpointInvalid.value[field]
const seedDelayError = computed(() => {
  if (!seedTransfer.value || !seedTransferReviewed.value) return false
  try {
    const delay = preparationInteger(seedDelay.value, 23)
    return delay > 0 && delay >= Number(rounds.value)
  } catch { return true }
})
const additionalSources = computed(() => {
  const anchor = props.source, seen = new Set(anchor ? [anchor.source_revision] : [])
  return (props.sourceCatalog || []).filter(source => {
    if (!anchor || !source || source.project_id !== anchor.project_id || seen.has(source.source_revision)) return false
    seen.add(source.source_revision); return true
  })
})
const sourceMode = ref('whole'), passageDisclosure = ref(null), passageReviewed = ref(false)
const passageChoices = ref({}), extraPassages = ref({})
let passageOwner = null
const includedSources = computed(() => props.source
  ? [props.source, ...additionalSources.value.filter(item => selectedExtras.value.includes(item.source_revision))]
  : [])
const sourcePin = source => source ? JSON.stringify([source.project_id, source.source_revision, source.text_sha256,
  source.source_name, source.byte_length, source.codepoint_length, source.recorded_at]) : ''
function passageRows(inspected, source) {
  if (!source || !inspected || sourcePin(inspected.source) !== sourcePin(source) ||
      typeof inspected.text !== 'string' || !Array.isArray(inspected.passages)) return null
  const points = Array.from(inspected.text)
  if (points.length !== source.codepoint_length) return null
  return inspected.passages.map(({ evidence_id, start, end, page }, index) => ({
    evidence_id, page, ordinal: index + 1, count: inspected.passages.length,
    excerpt: points.slice(start, end).join(''),
  }))
}
const anchorPassages = computed(() => passageRows(props.inspected, props.source))
const passageGroups = computed(() => {
  if (sourceMode.value !== 'selected') return []
  return includedSources.value.map((source, index) => {
    const key = sourcePin(source), extra = extraPassages.value[key]
    const rows = index === 0 ? anchorPassages.value : extra?.rows ?? null
    const selectedIds = passageChoices.value[key] ?? []
    // Match the operator's explicit order, even when the last page is picked first.
    const current = new Set((rows ?? []).map(row => row.evidence_id))
    return { source, key, rows, phase: extra?.phase, evidenceIds: selectedIds.filter(id => current.has(id)) }
  })
})
const passageTotal = computed(() => passageGroups.value.reduce((total, group) => total + group.evidenceIds.length, 0))
const passagesIncomplete = computed(() => sourceMode.value === 'selected' &&
  (!passageGroups.value.length || passageGroups.value.some(group => !group.evidenceIds.length)))
function selectPassage(group, id, checked) {
  const current = passageGroups.value.find(item => item.key === group.key)
  if (!current?.rows?.some(row => row.evidence_id === id) || (checked && passageTotal.value >= MAX_SELECTED_PREPARATION_EVIDENCE)) return
  const ids = current.evidenceIds.filter(value => value !== id)
  passageChoices.value[group.key] = checked ? [...ids, id] : ids
}
async function loadPassages(group) {
  if (locked.value || passageOwner || !props.methods.sourceGet || !passageGroups.value.slice(1).some(item => item.key === group.key)) return
  const { source, key } = group
  const owner = { key }
  passageOwner = owner
  extraPassages.value[key] = { phase: 'loading' }
  const current = () => props.connected && passageOwner === owner && passageGroups.value.slice(1).some(item => item.key === key)
  try {
    const inspected = await props.methods.sourceGet({ source_revision: source.source_revision, project_id: source.project_id })
    if (!current()) return
    const rows = passageRows(inspected, source)
    if (rows === null) throw { code: 'invalid_reply' }
    extraPassages.value[key] = { phase: 'loaded', rows }
  } catch {
    if (current()) extraPassages.value[key] = { phase: 'failed' }
  } finally {
    if (passageOwner === owner) passageOwner = null
  }
}
const plan = ref(null), durable = ref(null), pending = ref(false), attempted = ref(false), error = ref(''), notice = ref(''), feedback = ref(null)
const restoreInput = ref(null), restorePending = ref(false), restoreError = ref(''), restoredReceipt = ref(null)
const restoreInputLimit = 2048
const restoreSource = computed(() => {
  const inspected = props.inspected?.source
  if (!inspected || sourcePin(inspected) !== sourcePin(props.source)) return null
  try { return preparationSource(inspected, true) } catch { return null }
})
let restoreOwner = null
function clearRestore(clearInput = true) {
  restoreOwner?.abort()
  restoreOwner = null
  restorePending.value = false
  restoreError.value = ''
  restoredReceipt.value = null
  if (clearInput && restoreInput.value) restoreInput.value.value = ''
}
watch(restoreSource, () => clearRestore(), { flush: 'sync' })
function limitRestorePaste(event) {
  const field = event.currentTarget
  const remaining = restoreInputLimit - field.value.length + (field.selectionEnd - field.selectionStart)
  if ((event.clipboardData?.getData('text/plain').length ?? 0) <= remaining) return
  event.preventDefault()
  clearRestore()
  restoreError.value = 'invalid'
}
function parseRestoreLocator(raw) {
  if (!raw || raw.length > restoreInputLimit) return null
  let value
  try { value = uniqueJson(raw) } catch { return null }
  const hasKeys = (object, keys) => object && typeof object === 'object' && !Array.isArray(object) &&
    Object.keys(object).length === keys.length && keys.every(key => Object.hasOwn(object, key))
  if (hasKeys(value, ['ok', 'result']) && value.ok === true) value = value.result
  if (!hasKeys(value, ['operation_id', 'plan_sha256', 'artifact_sha256', 'workbench_handoff'])) return null
  const { operation_id, plan_sha256, artifact_sha256, workbench_handoff } = value
  const uuid = id => typeof id === 'string' && id.length === 36 &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)
  const digest = pin => typeof pin === 'string' && pin.length === 64 && /^[0-9a-f]{64}$/.test(pin)
  if (!uuid(operation_id) || !digest(plan_sha256) || !digest(artifact_sha256) ||
      !hasKeys(workbench_handoff, ['schema_version', 'scope', 'provenance_sha256', 'source_revision', 'source_sha256'])) return null
  const { schema_version, scope, provenance_sha256, source_revision, source_sha256 } = workbench_handoff
  if (schema_version !== 1 || !digest(provenance_sha256) || !uuid(source_revision) || !digest(source_sha256) ||
      !hasKeys(scope, ['schema_version', 'workspace_id', 'project_id', 'graph_id', 'run_id', 'branch_id', 'layer']) ||
      scope.schema_version !== 1 || scope.layer !== 'source' || scope.run_id !== null || scope.branch_id !== null ||
      ![scope.workspace_id, scope.project_id, scope.graph_id].every(uuid)) return null
  return value
}
async function reopenRestored() {
  const source = restoreSource.value
  if (locked.value || restorePending.value || !source || !props.methods.reopenRestored) return
  const locator = parseRestoreLocator(restoreInput.value?.value)
  clearRestore()
  if (!locator) {
    restoreError.value = 'invalid'
    restoreInput.value?.focus()
    return
  }
  const handoff = locator.workbench_handoff
  if (handoff.scope.project_id !== source.project_id || handoff.source_revision !== source.source_revision ||
      handoff.source_sha256 !== source.text_sha256) {
    restoreError.value = 'sourceMismatch'
    return
  }
  const owner = new AbortController()
  restoreOwner = owner
  restorePending.value = true
  try {
    const result = await props.methods.reopenRestored(JSON.parse(JSON.stringify(locator)), { ...source }, { signal: owner.signal })
    if (restoreOwner !== owner) return
    if (result?.state !== 'ready' || result.ready_origin?.provenance_sha256 !== handoff.provenance_sha256 || result.display_graph_id !== props.displayGraphId ||
        result.operation_id !== locator.operation_id || result.plan_sha256 !== locator.plan_sha256 ||
        result.receipt?.artifact_sha256 !== locator.artifact_sha256 ||
        !Object.keys(handoff.scope).every(key => result.scope?.[key] === handoff.scope[key]) ||
        result.source?.source_revision !== source.source_revision || result.source.source_name !== source.source_name ||
        result.source.source_sha256 !== source.text_sha256 || !Array.isArray(result.receipt.files)) {
      restoreError.value = 'failed'
      return
    }
    restoredReceipt.value = { operation: result.operation_id, source: source.source_name, revision: source.source_revision,
      provenance: handoff.provenance_sha256, artifact: result.receipt.artifact_sha256, files: result.receipt.files.map(({ name, size }) => ({ name, size })) }
  } catch {
    if (restoreOwner === owner) restoreError.value = 'failed'
  } finally {
    if (restoreOwner === owner) { restorePending.value = false; restoreOwner = null }
  }
}
const suggestion = ref('')
const profileActor = ref(''), profileResult = ref(null), profileError = ref(''), profilePending = ref(false)
const inspectionReady = computed(() => {
  const current = plan.value || durable.value
  return current?.state === 'ready' && current.receipt ? current : null
})
const profileReady = computed(() => props.methods.profiles ? inspectionReady.value : null)
const configurationReady = computed(() => {
  const ready = inspectionReady.value, source = props.source
  return props.methods.configuration && ready && source && ready.source.source_revision === source.source_revision &&
    ready.scope.project_id === source.project_id && ready.display_graph_id === props.displayGraphId ? ready : null
})
const configurationResult = ref(null), configurationError = ref(''), configurationPending = ref(false)
const zeroQuota = computed(() => allRoundQuotasZero(configurationResult.value, configurationReady.value?.options.execution_controls))
const timeFields = ['total_simulation_hours', 'minutes_per_round', 'agents_per_hour_min', 'agents_per_hour_max']
const activityPeriods = ['peak', 'off_peak', 'morning', 'work']
const platformFields = ['viral_threshold', 'recency_weight', 'popularity_weight', 'relevance_weight', 'echo_chamber_strength']
const platformName = platform => platform === 'twitter' ? 'Twitter' : 'Reddit'
let configurationOwner = null
function clearConfiguration() {
  configurationOwner?.abort()
  configurationOwner = null
  configurationResult.value = null
  configurationError.value = ''
  configurationPending.value = false
}
watch(configurationReady, clearConfiguration, { flush: 'sync' })
let profileOwner = null
function clearProfile(clearActor = true) {
  profileOwner?.abort()
  profileOwner = null
  profileResult.value = null
  profileError.value = ''
  profilePending.value = false
  if (clearActor) profileActor.value = ''
}
watch(profileReady, () => clearProfile(), { flush: 'sync' })
watch(profileActor, () => clearProfile(false), { flush: 'sync' })
let lifetime = 0, reviewEpoch = 0, updatingCatalog = false
// An interrupted review may already have committed a plan. Keep its identity
// only for the same inputs, evidence pins, graph and component lifetime.
let pendingReview = null
const locked = computed(() => !props.connected || props.busy || pending.value)
const gate = useAllowanceGate('preparation')
const canStart = computed(() => gate.ready.value && !locked.value && !passagesIncomplete.value && plan.value?.state === 'planned' && plan.value.authorization.model_calls_enabled && !!plan.value.authorization.ceiling_microusd && !(attempted.value && durable.value?.operation_id === plan.value.operation_id))
const records = computed(() => [plan.value && { key: 'plan', value: plan.value }, durable.value && durable.value.operation_id !== plan.value?.operation_id && { key: 'durable', value: durable.value }].filter(Boolean))
function changed() { clearProfile(); clearConfiguration(); reviewEpoch++; if (plan.value) notice.value = 'changed'; plan.value = null; error.value = ''; suggestion.value = ''; emit('ready', null) }
watch(canTransferSeed, available => {
  if (!available) { seedTransfer.value = false; liveMode.value = false; pairedCut.value = '' }
}, { flush: 'sync' })
watch(pairedCut, changed, { flush: 'sync' })
watch(controls, changed, { deep: true, flush: 'sync' })
watch(liveMode, () => {
  liveReviewed.value = false
  live.value = liveDefaults()
}, { flush: 'sync' })
watch([liveMode, live], changed, { deep: true, flush: 'sync' })
watch(seedTransfer, () => {
  bridge.value = bridgeDefaults()
  seedOrdinal.value = ''; seedDelay.value = '0'; seedTransferReviewed.value = false
}, { flush: 'sync' })
watch(() => bridge.value.enabled, enabled => {
  if (!enabled) seedDelay.value = '0'
}, { flush: 'sync' })
watch([selected, maximum, seed, rounds, requirement, twitter, reddit, redditCheckpoint, poster, seedPost, comment, seedTransfer, seedOrdinal, seedDelay, bridge], changed, { deep: true, flush: 'sync' })
watch(redditCheckpoint, () => { checkpointReviewed.value = false }, { flush: 'sync' })
watch(selectedExtras, () => { if (!updatingCatalog && sourceMode.value === 'whole') changed() }, { deep: true, flush: 'sync' })
watch(() => sourcePin(props.source), () => {
  selectedExtras.value = []
  if (sourceMode.value === 'whole') changed()
}, { flush: 'sync' })
watch(() => props.sourceCatalog, () => {
  if (sourceMode.value === 'selected') {
    const valid = new Set(additionalSources.value.map(item => item.source_revision))
    selectedExtras.value = selectedExtras.value.filter(revision => valid.has(revision))
    return
  }
  const hadExtras = selectedExtras.value.length > 0
  updatingCatalog = true
  try { selectedExtras.value = [] } finally { updatingCatalog = false }
  if (hadExtras) {
    reviewEpoch++; error.value = ''
    if (plan.value?.state === 'planned' && !(attempted.value && durable.value?.operation_id === plan.value.operation_id)) {
      plan.value = null; notice.value = 'changed'
    }
  }
  // Library metadata is a draft input. Existing READY/native/report handoffs
  // retain their frozen identity until an intentional source/option/reset edit.
}, { deep: true, flush: 'sync' })
watch(() => JSON.stringify(includedSources.value.map(sourcePin)), () => {
  const retained = new Set(includedSources.value.map(sourcePin))
  for (const data of [passageChoices.value, extraPassages.value]) {
    for (const key of Object.keys(data)) if (!retained.has(key)) delete data[key]
  }
  if (passageOwner && !retained.has(passageOwner.key)) passageOwner = null
}, { flush: 'sync' })
watch(sourceMode, () => {
  passageReviewed.value = false
  if (passageOwner) {
    delete extraPassages.value[passageOwner.key]
    passageOwner = null
  }
}, { flush: 'sync' })
watch(() => JSON.stringify([sourceMode.value, passageGroups.value.map(group => [group.key, group.evidenceIds])]),
  changed, { flush: 'sync' })
// Canonical labels are detached, so in-place prop edits retain an old snapshot.
// Batch array edits before comparing their final semantic choices.
watch(labels, (current, previous) => {
  if (current.length !== previous.length || current.some((label, index) => label !== previous[index])) changed()
}, { flush: 'pre' })
function clear() {
  pendingReview = null
  clearRestore()
  clearProfile()
  clearConfiguration()
  lifetime++; reviewEpoch++; plan.value = null; durable.value = null; attempted.value = false; pending.value = false
  draftName.value = ''
  selected.value = []; selectedExtras.value = []; maximum.value = '10'; seed.value = '0'; rounds.value = '10'; requirement.value = ''; twitter.value = true; reddit.value = false
  redditCheckpoint.value = false; poster.value = '0'; seedPost.value = ''; comment.value = ''; checkpointReviewed.value = false
  seedTransfer.value = false; seedOrdinal.value = ''; seedTransferReviewed.value = false
  liveMode.value = false
  pairedCut.value = ''
  controls.value = freshControls()
  passageOwner = null; passageChoices.value = {}; extraPassages.value = {}; sourceMode.value = 'whole'; passageReviewed.value = false
  if (passageDisclosure.value) passageDisclosure.value.open = false
  error.value = ''; notice.value = ''; suggestion.value = ''
  emit('ready', null); emit('cleared')
}
watch(() => props.resetVersion, clear, { flush: 'sync' })
watch(() => props.connected, connected => { if (!connected) clear() }, { flush: 'sync' })
watch(() => props.displayGraphId, clear, { flush: 'sync' })
onBeforeUnmount(clear)
async function announce() { await nextTick(); feedback.value?.focus() }
function suggest() {
  if (locked.value || !props.source || !requirement.value.trim() || redditCheckpoint.value) return
  const platforms = suggestedPlatforms(requirement.value)
  if (platforms) {
    twitter.value = platforms.has('twitter')
    reddit.value = platforms.has('reddit')
  }
  suggestion.value = platforms ? 'suggested' : 'suggestionUnclear'
}

function options(version, sourceContext, revisions) {
  const checkpoint = redditCheckpoint.value
  const draft = {
    types: selected.value.length ? [...selected.value] : null,
    max_agents: preparationInteger(maximum.value, checkpoint ? 8 : 100, checkpoint ? 2 : 1),
    seed: preparationInteger(seed.value, 4294967295),
    platforms: checkpoint ? ['reddit'] : [...(twitter.value ? ['twitter'] : []), ...(reddit.value ? ['reddit'] : [])],
    max_rounds: checkpoint ? 1 : preparationInteger(rounds.value, 24, 1),
    simulation_requirement: requirement.value,
  }
  if (checkpoint) draft.reddit_checkpoint = {
    seed_post: { poster_agent_id: preparationInteger(poster.value, draft.max_agents - 1), content: seedPost.value },
    comment: comment.value,
  }
  if (sourceContext) draft.source_context = sourceContext
  if (controls.value.enabled && !checkpoint && !pairedCut.value) draft.execution_controls = executionOptions(draft.platforms)
  if (pairedCut.value) draft.paired_checkpoint_round = preparationInteger(pairedCut.value, pairedLimit.value, 1)
  if (liveMode.value) draft.dynamic_bridge = liveDraft.value.policy
  if (canTransferSeed.value && seedTransfer.value) {
    const index = preparationInteger(seedOrdinal.value, Number.MAX_SAFE_INTEGER, 1) - 1
    const delay = preparationInteger(seedDelay.value, 23)
    if (controlled.value) draft.information_bridge = { ...bridge.value, seed_index: index, delay_rounds: delay }
    else {
      draft.twitter_to_reddit_seed_index = index
      if (delay) draft.twitter_to_reddit_seed_delay_rounds = delay
    }
  }
  return preparationOptions(draft, version, revisions)
}
async function review() {
  if (locked.value) return
  if (passagesIncomplete.value) {
    passageReviewed.value = true
    if (passageDisclosure.value) passageDisclosure.value.open = true
    await nextTick()
    passageDisclosure.value?.querySelector('.preparation-passage-group[aria-invalid="true"]')?.focus()
    return
  }
  if (redditCheckpoint.value) checkpointReviewed.value = true
  if (seedTransfer.value) seedTransferReviewed.value = true
  if (liveMode.value) liveReviewed.value = true
  if (invalidCut.value || Object.values(checkpointInvalid.value).some(Boolean) || seedOrdinalError.value || seedDelayError.value ||
      liveMode.value && Object.keys(liveDraft.value.errors).length) {
    await nextTick()
    const issue = reviewForm.value?.querySelector('[aria-invalid="true"]')
    if (advancedSettings.value?.contains(issue)) advancedSettings.value.open = true
    issue?.focus()
    return
  }
  clearProfile()
  clearConfiguration()
  const life = lifetime, epoch = ++reviewEpoch
  plan.value = null; error.value = ''; notice.value = ''; suggestion.value = ''; pending.value = true
  emit('ready', null)
  try {
    const selectedMode = sourceMode.value === 'selected'
    const version = selectedMode || redditCheckpoint.value || selectedExtras.value.length ? 2 : 1
    const sources = includedSources.value.map(item => preparationSource(item, selectedMode))
    if (sources.length !== selectedExtras.value.length + 1 || sources.length > 100) throw { code: 'invalid_request' }
    const revisions = sources.map(item => item.source_revision)
    const context = selectedMode ? { schema_version: 1, kind: 'selected_passages',
      sources: passageGroups.value.map((group, index) => ({ source_revision: revisions[index], evidence_ids: group.evidenceIds })),
    } : null
    const payload = { schema_version: version, source_revision: revisions[0],
      options: options(version, context, revisions) }
    if (version === 2) payload.source_revisions = revisions
    const source = version === 2 ? sources : sources[0]
    const key = JSON.stringify([props.displayGraphId, sources.map(sourcePin), payload])
    if (pendingReview?.key !== key) pendingReview = { key, id: newPreparationId() }
    payload.operation_id = pendingReview.id
    const value = await props.methods.plan(JSON.parse(JSON.stringify(payload)), JSON.parse(JSON.stringify(source)))
    const admitted = await validatePreparationResult(value, { graph: props.displayGraphId, payload, source, planning: true })
    if (life !== lifetime || epoch !== reviewEpoch) return
    pendingReview = null
    plan.value = admitted
  } catch (e) {
    if (life === lifetime && epoch === reviewEpoch) {
      if (!['deadline', 'timeout', 'transport_failure', 'preparation_unavailable', 'invalid_reply', 'preparation_uncertain', 'busy'].includes(e?.code)) pendingReview = null
      if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) clear()
      error.value = e?.code || 'invalid_request'
    }
  }
  finally { if (life === lifetime) { pending.value = false; await announce() } }
}
async function durableRequest(starting) {
  if (locked.value || starting && !canStart.value || !starting && !durable.value) return
  const selected = plan.value
  if (starting && (!await gate.verify() || selected !== plan.value || !canStart.value)) return
  clearProfile()
  clearConfiguration()
  const life = lifetime, epoch = reviewEpoch
  const known = JSON.parse(JSON.stringify(starting ? plan.value : durable.value)), payload = preparationIdentity(known)
  if (starting) { durable.value = known; attempted.value = true }
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const value = await (starting ? props.methods.start(payload) : props.methods.status(payload))
    const admitted = await validatePreparationResult(value, { graph: props.displayGraphId, payload, known })
    if (life !== lifetime) return
    durable.value = admitted
    const currentPlan = plan.value?.operation_id === admitted.operation_id && plan.value.plan_sha256 === admitted.plan_sha256
    if (currentPlan) plan.value = admitted
    const requiresCurrentDraft = pairedCut.value || pairedCheckpointRound(admitted.options, admitted.actors.length) !== null ||
      liveMode.value || admitted.options.dynamic_bridge || controlled.value || admitted.options.source_context ||
      admitted.options.information_bridge || admitted.options.twitter_to_reddit_seed_index !== undefined
    if (admitted.state === 'ready' &&
        (!requiresCurrentDraft || (epoch === reviewEpoch && currentPlan)) && (!admitted.options.reddit_checkpoint ||
        (epoch === reviewEpoch && props.source?.project_id === admitted.scope.project_id &&
          props.source?.source_revision === admitted.source.source_revision &&
          props.source?.text_sha256 === admitted.source.source_sha256))) emit('ready', JSON.parse(JSON.stringify(admitted)))
  } catch (e) {
    if (life === lifetime) {
      if (['unauthorized', 'origin_denied', 'disconnected'].includes(e?.code)) { clear(); error.value = e.code }
      else { error.value = e?.code || 'transport_failure'; if (starting && !['model_calls_disabled', 'budget_denied'].includes(error.value)) notice.value = 'lost' }
    }
  } finally { if (life === lifetime) { pending.value = false; gate.refresh(); await announce() } }
}
async function inspectProfile(event) {
  const ready = profileReady.value, actor = profileActor.value
  if (locked.value || profilePending.value || configurationPending.value || !ready?.actors.some(item => item.source_entity_uuid === actor)) return
  clearProfile(false)
  const trigger = event.currentTarget
  const feedback = trigger.closest('.prepared-profiles')?.querySelector('.feedback')
  const owner = new AbortController()
  profileOwner = owner
  profilePending.value = true
  const current = () => props.connected && profileOwner === owner && !owner.signal.aborted &&
    profileReady.value === ready && profileActor.value === actor
  try {
    const selector = { ...preparationIdentity(ready), source_entity_uuid: actor }
    const value = await props.methods.profiles(selector, ready, { signal: owner.signal })
    if (current()) profileResult.value = value
  } catch (e) {
    if (current() && e?.code !== 'cancelled') profileError.value = e?.code || 'transport_failure'
  } finally {
    if (current()) {
      profilePending.value = false
      await nextTick()
      if (current() && (profileResult.value || profileError.value) &&
          (document.activeElement === trigger || document.activeElement === document.body)) feedback?.focus()
      if (profileOwner === owner) profileOwner = null
    }
  }
}
async function inspectConfiguration(event) {
  const ready = configurationReady.value
  if (locked.value || configurationPending.value || profilePending.value || !ready) return
  clearConfiguration()
  const trigger = event.currentTarget
  const feedback = trigger.closest('.prepared-configuration')?.querySelector('.feedback')
  const owner = new AbortController()
  configurationOwner = owner
  configurationPending.value = true
  const current = () => props.connected && configurationOwner === owner && !owner.signal.aborted &&
    configurationReady.value === ready
  try {
    const value = await props.methods.configuration(configurationIdentity(ready), ready, { signal: owner.signal })
    if (current()) configurationResult.value = value
  } catch (e) {
    if (current() && e?.code !== 'cancelled') configurationError.value = e?.code || 'transport_failure'
  } finally {
    if (current()) {
      configurationPending.value = false
      await nextTick()
      if (current() && (configurationResult.value || configurationError.value) &&
          (document.activeElement === trigger || document.activeElement === document.body)) feedback?.focus()
      if (configurationOwner === owner) configurationOwner = null
    }
  }
}
</script>
<template>
  <section class="preparation-workbench" :lang="locale" aria-labelledby="preparation-title">
    <h2 id="preparation-title" tabindex="-1">{{ copy.title }}</h2><p>{{ copy.intro }}</p>
    <p v-if="source" class="source"><strong>{{ copy.source }}</strong>: {{ source.source_name }}<br><span class="mono">{{ source.source_revision }}</span></p><p v-else>{{ copy.selectSource }}</p>
    <div :class="{ 'draft-layout': journey }">
    <form ref="reviewForm" @submit.prevent="review" @invalid.capture="advancedSettings?.contains($event.target) && (advancedSettings.open = true)">
      <label v-if="journey" for="draft-name">{{ ui.name }}<input id="draft-name" type="text" autocomplete="off" maxlength="120" v-model="draftName"></label>
      <fieldset :disabled="locked || !source"><legend>{{ copy.review }}</legend>
        <fieldset class="type-choices"><legend>{{ copy.types }}</legend><label v-for="name in labels" :key="name"><input v-model="selected" type="checkbox" :value="name">{{ name }}</label></fieldset>
        <label class="checkpoint-choice" for="preparation-reddit-checkpoint"><input id="preparation-reddit-checkpoint" v-model="redditCheckpoint" type="checkbox"> {{ copy.redditCheckpoint.label }}</label>
        <p v-if="redditCheckpoint" id="preparation-reddit-help" class="limitations">{{ copy.redditCheckpoint.help }}</p>
        <div class="options">
          <label for="preparation-maximum">{{ copy.maximum }} ({{ redditCheckpoint ? '2–8' : '1–100' }})
            <input id="preparation-maximum" v-model="maximum" inputmode="numeric" type="text" :required="!redditCheckpoint" maxlength="3" :aria-invalid="checkpointError('maximum') || undefined" :aria-describedby="checkpointError('maximum') ? 'preparation-reddit-maximum-error' : undefined">
            <span v-if="checkpointError('maximum')" id="preparation-reddit-maximum-error" class="feedback">{{ copy.redditCheckpoint.maximumError }}</span>
          </label>
          <label for="preparation-seed">{{ copy.seed }} (0–4294967295)<input id="preparation-seed" v-model="seed" inputmode="numeric" type="text" required maxlength="10"></label>
          <label v-if="!redditCheckpoint" for="preparation-rounds">{{ copy.rounds }} (1–24)<input id="preparation-rounds" v-model="rounds" inputmode="numeric" type="text" required maxlength="2"></label>
        </div>
        <fieldset v-if="!redditCheckpoint" class="platforms"><legend>{{ copy.platforms }}</legend><label><input v-model="twitter" type="checkbox">Twitter</label><label><input v-model="reddit" type="checkbox">Reddit</label></fieldset>
        <fieldset v-else class="reddit-checkpoint" aria-describedby="preparation-reddit-help">
          <legend>{{ copy.redditCheckpoint.label }}</legend>
          <label for="preparation-reddit-poster">{{ copy.redditCheckpoint.poster }}
            <input id="preparation-reddit-poster" v-model="poster" type="text" inputmode="numeric" maxlength="1" :aria-invalid="checkpointError('poster') || undefined" :aria-describedby="checkpointError('poster') ? 'preparation-reddit-poster-error' : undefined">
            <span v-if="checkpointError('poster')" id="preparation-reddit-poster-error" class="feedback">{{ copy.redditCheckpoint.posterError }}</span>
          </label>
          <label for="preparation-reddit-post">{{ copy.redditCheckpoint.post }}
            <input id="preparation-reddit-post" v-model="seedPost" type="text" maxlength="512" :aria-invalid="checkpointError('post') || undefined" :aria-describedby="checkpointError('post') ? 'preparation-reddit-post-error' : undefined">
            <span v-if="checkpointError('post')" id="preparation-reddit-post-error" class="feedback">{{ copy.redditCheckpoint.textError }}</span>
          </label>
          <label for="preparation-reddit-comment">{{ copy.redditCheckpoint.comment }}
            <input id="preparation-reddit-comment" v-model="comment" type="text" maxlength="512" :aria-invalid="checkpointError('comment') || undefined" :aria-describedby="checkpointError('comment') ? 'preparation-reddit-comment-error' : undefined">
            <span v-if="checkpointError('comment')" id="preparation-reddit-comment-error" class="feedback">{{ copy.redditCheckpoint.textError }}</span>
          </label>
        </fieldset>
        <label for="preparation-requirement">{{ copy.requirement }}<textarea id="preparation-requirement" v-model="requirement" rows="3" required maxlength="16384" aria-describedby="preparation-assumptions"></textarea></label>
        <fieldset class="preparation-sources" aria-describedby="preparation-sources-help"><legend>{{ copy.additionalSources }}</legend><p id="preparation-sources-help" class="limitations">{{ copy.sourcesHint }}</p><p v-if="!additionalSources.length" class="limitations">{{ copy.noAdditionalSources }}</p><label v-for="item in additionalSources" :key="item.source_revision" class="source-choice"><input v-model="selectedExtras" class="preparation-source-checkbox" type="checkbox" :value="item.source_revision" :disabled="selectedExtras.length >= 99 && !selectedExtras.includes(item.source_revision)"><span>{{ item.source_name }}<br><span class="mono">{{ item.source_revision }}</span></span></label></fieldset>
        <details ref="passageDisclosure" class="preparation-passage-context">
          <summary>{{ copy.passageContext.title }} · {{ copy.passageContext[sourceMode] }}</summary>
          <fieldset class="preparation-passage-modes">
            <legend>{{ copy.passageContext.title }}</legend>
            <label class="source-choice" for="preparation-source-mode-whole"><input id="preparation-source-mode-whole" v-model="sourceMode" type="radio" name="preparation-source-mode" value="whole">{{ copy.passageContext.whole }}</label>
            <label class="source-choice" for="preparation-source-mode-selected"><input id="preparation-source-mode-selected" v-model="sourceMode" type="radio" name="preparation-source-mode" value="selected">{{ copy.passageContext.selected }}</label>
          </fieldset>
          <template v-if="sourceMode === 'selected'">
            <p class="limitations" role="status">{{ copy.passageContext.count(passageTotal, MAX_SELECTED_PREPARATION_EVIDENCE) }}</p>
            <section v-for="(group, index) in passageGroups" :key="group.key" class="preparation-passage-group" tabindex="-1"
              :aria-labelledby="'preparation-passage-title-' + index"
              :aria-invalid="passageReviewed && !group.evidenceIds.length || undefined"
              :aria-describedby="passageReviewed && !group.evidenceIds.length ? 'preparation-passage-error-' + index : undefined">
              <h4 :id="'preparation-passage-title-' + index">{{ group.source.source_name }}</h4>
              <p v-if="passageReviewed && !group.evidenceIds.length" :id="'preparation-passage-error-' + index" class="feedback">
                {{ copy.passageContext.required }}
              </p>
              <p v-if="group.phase === 'loading'" role="status">{{ copy.passageContext.loading }}</p>
              <template v-else-if="group.rows === null">
                <p>{{ index === 0 ? copy.passageContext.inspectAnchor : group.phase === 'failed' ? copy.passageContext.failed : copy.passageContext.unloaded }}</p>
                <button v-if="index > 0" class="preparation-load-passages" type="button" @click="loadPassages(group)">
                  {{ group.phase === 'failed' ? copy.passageContext.retry : copy.passageContext.load }}
                </button>
              </template>
              <p v-else-if="!group.rows.length">{{ copy.passageContext.empty }}</p>
              <template v-else>
                <p class="limitations">{{ copy.passageContext.loaded }}</p>
                <div v-for="row in group.rows" :key="row.evidence_id">
                  <label class="source-choice">
                    <input type="checkbox" class="preparation-passage-checkbox" :value="row.evidence_id"
                      :checked="group.evidenceIds.includes(row.evidence_id)"
                      :disabled="passageTotal >= MAX_SELECTED_PREPARATION_EVIDENCE && !group.evidenceIds.includes(row.evidence_id)"
                      @change="selectPassage(group, row.evidence_id, $event.target.checked)">
                    <span>{{ copy.passageContext.position(row.ordinal, row.count) }}<template v-if="row.page != null"> · {{ copy.passageContext.page }} {{ row.page }}</template></span>
                  </label>
                  <details class="preparation-passage-preview">
                    <summary>{{ copy.passageContext.preview }} · {{ copy.passageContext.position(row.ordinal, row.count) }}</summary>
                    <p>{{ row.excerpt }}</p>
                  </details>
                </div>
              </template>
            </section>
          </template>
        </details>
        <details class="advance-preparation" ref="advancedSettings" open>
          <summary>{{ ui.advanced }}</summary>
        <div v-if="canTransferSeed">
          <label v-if="pairedLimit || pairedCut" for="preparation-paired-checkpoint-round">
            {{ copy.pairedCheckpoint.label }} {{ pairedLimit ? copy.pairedCheckpoint.range(pairedLimit) : '' }}
            <select id="preparation-paired-checkpoint-round" v-model="pairedCut"
              :aria-invalid="invalidCut || undefined" :aria-describedby="invalidCut ? 'paired-cut-help paired-cut-error' : 'paired-cut-help'">
              <option value="">{{ copy.pairedCheckpoint.default }}</option>
              <option v-if="invalidCut" :value="pairedCut" disabled>{{ pairedCut }}</option>
              <option v-for="n in pairedLimit" :key="n" :value="String(n)">{{ n }}</option>
            </select>
          </label>
          <p v-if="invalidCut" id="paired-cut-error" class="feedback" role="alert">{{ copy.pairedCheckpoint.error }}</p>
          <p id="paired-cut-help" class="limitations">{{ copy.pairedCheckpoint.help }}</p>
        </div>
        <p v-else-if="twitter && !redditCheckpoint" class="limitations">{{ copy.pairedCheckpoint.twitter }}</p>
        <label v-if="canTransferSeed && !seedTransfer" class="checkpoint-choice" for="preparation-live">
          <input id="preparation-live" type="checkbox" v-model="liveMode" :aria-controls="liveMode ? 'live-settings' : undefined">
          {{ copy.live.label }}
        </label>
        <fieldset v-if="liveMode" id="live-settings" aria-describedby="live-help">
          <legend>{{ copy.live.title }}</legend>
          <p id="live-help" class="limitations">{{ copy.live.help }}</p>
          <label class="checkpoint-choice" for="live-enabled">
            <input id="live-enabled" type="checkbox" v-model="live.enabled">{{ copy.live.enabled }}
          </label>
          <p v-if="!live.enabled" class="limitations" role="status">{{ copy.live.off }}</p>
          <div class="options">
            <label v-for="key in ['direction', 'transform']" :key="key" :for="'live-' + key">{{ copy.live[key] }}
              <select :id="'live-' + key" v-model="live[key]">
                <option v-for="(label, value) in copy.live.choices[key]" :key="value" :value="value">{{ label }}</option>
              </select>
            </label>
          </div>
          <fieldset class="live-events">
            <legend>{{ copy.live.events }}</legend>
            <label v-for="event in LIVE_EVENTS" :key="event" class="checkpoint-choice" :for="'live-' + event">
              <input :id="'live-' + event" v-model="live.events" type="checkbox" :value="event"
                :aria-invalid="liveError('events') || undefined" :aria-describedby="liveError('events') ? 'live-events-error' : undefined">
              {{ copy.live.kinds[event] }}
            </label>
          </fieldset>
          <p v-if="liveError('events')" id="live-events-error" class="feedback">{{ copy.live.errors.events }}</p>
          <label for="live-actors">{{ copy.live.actors }}
            <input id="live-actors" v-model="live.actors" type="text" maxlength="400" :aria-invalid="liveError('actors') || undefined"
              :aria-describedby="liveError('actors') ? 'live-actor-help live-actors-error' : 'live-actor-help'">
          </label>
          <p id="live-actor-help" class="limitations">{{ copy.live.actorHelp }}</p>
          <p v-if="liveError('actors')" id="live-actors-error" class="feedback">{{ copy.live.errors.actors }}</p>
          <div class="options">
            <label v-for="key in ['delay_rounds', 'max_per_round', 'max_hops']" :key="key" :for="'live-' + key">{{ copy.live[key] }}
              <input :id="'live-' + key" v-model="live[key]" type="text" inputmode="numeric" maxlength="2"
                :aria-invalid="liveError(key) || undefined" :aria-describedby="liveError(key) ? 'live-' + key + '-error' : undefined">
              <span v-if="liveError(key)" :id="'live-' + key + '-error'" class="feedback">{{ copy.live.errors[key] }}</span>
            </label>
          </div>
          <p class="limitations">{{ copy.live.limits }}</p>
        </fieldset>
        <div v-if="canTransferSeed && !liveMode">
          <label v-if="!controlled" class="checkpoint-choice" for="preparation-seed-transfer">
            <input id="preparation-seed-transfer" v-model="seedTransfer" type="checkbox" :disabled="!!pairedCut" aria-describedby="preparation-seed-transfer-help paired-cut-help">
            {{ copy.seedTransfer.label }}
          </label>
          <p v-if="!controlled" id="preparation-seed-transfer-help" class="limitations">{{ copy.seedTransfer.help }}</p>
          <label v-if="!seedTransfer || controlled" class="checkpoint-choice" for="preparation-bridge">
            <input id="preparation-bridge" v-model="seedTransfer" true-value="controlled" type="checkbox" :disabled="!!pairedCut" aria-describedby="paired-cut-help">
            {{ copy.bridge.label }}
          </label>
          <fieldset v-if="controlled">
            <legend>{{ copy.bridge.help }}</legend>
            <div class="options">
              <label v-for="key in ['source','distribution']" :key="key" :for="'bridge-' + key">{{ copy.bridge[key] }}
                <select :id="'bridge-' + key" v-model="bridge[key]">
                  <option v-for="(label, value) in copy.bridge.choices[key]" :key="value" :value="value">{{ label }}</option>
                </select>
              </label>
            </div>
          </fieldset>
          <label v-if="seedTransfer" for="preparation-seed-ordinal">{{ transferCopy.ordinal }}
            <input id="preparation-seed-ordinal" v-model="seedOrdinal" type="text" inputmode="numeric" maxlength="16"
              :aria-invalid="seedOrdinalError || undefined" :aria-describedby="seedOrdinalError ? 'preparation-seed-ordinal-error' : undefined">
            <span v-if="seedOrdinalError" id="preparation-seed-ordinal-error" class="feedback">{{ copy.seedTransfer.error }}</span>
          </label>
          <label v-if="controlled" class="checkpoint-choice" for="bridge-enabled">
            <input type="checkbox" id="bridge-enabled" v-model="bridge.enabled">{{ copy.bridge.enabled }}
          </label>
          <label v-if="controlled" for="bridge-transform">{{ copy.bridge.transform }}
            <select id="bridge-transform" v-model="bridge.transform">
              <option v-for="(label, value) in copy.bridge.choices.transform" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
          <label v-if="seedTransfer && (!controlled || bridge.enabled)" for="preparation-seed-delay">{{ transferCopy.delay }}
            <input id="preparation-seed-delay" v-model="seedDelay" type="text" inputmode="numeric" maxlength="2"
              :aria-invalid="seedDelayError || undefined" :aria-describedby="seedDelayError ? 'seed-delay-help seed-delay-error' : 'seed-delay-help'">
            <span id="seed-delay-help" class="limitations">{{ transferCopy.delayHelp }}</span>
            <span v-if="seedDelayError" id="seed-delay-error" class="feedback">{{ copy.seedTransfer.delayError }}</span>
          </label>
        </div>
        <fieldset v-if="!redditCheckpoint && !pairedCut" class="run-controls">
          <legend>{{ controlLabels[0] }}</legend>
          <label class="check"><input type="checkbox" v-model="controls.enabled">{{ controlLabels[1] }}</label>
          <template v-if="controls.enabled">
            <div class="fields">
              <label v-if="twitter">Twitter<select v-model="controls.twitter">
                <option value="">{{ controlLabels[2] }}</option><option value="balanced_random">{{ controlLabels[3] }}</option><option value="following_only">{{ controlLabels[4] }}</option>
              </select></label>
              <label v-if="reddit">Reddit<select v-model="controls.reddit">
                <option value="">{{ controlLabels[2] }}</option><option value="compact_popularity">{{ controlLabels[5] }}</option><option value="broad_popularity">{{ controlLabels[6] }}</option>
              </select></label>
            </div>
            <label class="check"><input type="checkbox" v-model="controls.ranked">{{ controlLabels[7] }}</label>
            <p v-if="controls.ranked">{{ controlLabels[17] }}</p>
            <label class="checkpoint-choice" for="preparation-positive-quota-floor">
              <input id="preparation-positive-quota-floor" type="checkbox" v-model="controls.positiveQuotaFloor" aria-describedby="preparation-quota-help">
              {{ quotaCopy.label }}
            </label>
            <p id="preparation-quota-help" class="limitations">{{ quotaCopy.help }}</p>
            <fieldset v-for="(edge, i) in controls.follows" :key="'follow-'+i"><legend>{{ controlLabels[8] }} {{ i + 1 }}</legend>
              <label>{{ copy.platforms }}<select v-model="edge.platform" required><option v-if="twitter" value="twitter">Twitter</option><option v-if="reddit" value="reddit">Reddit</option></select></label>
              <label>{{ controlLabels[10] }}<input type="number" min="0" :max="Number(maximum)-1" required v-model.number="edge.from"></label>
              <label>{{ controlLabels[11] }}<input type="number" min="0" :max="Number(maximum)-1" required v-model.number="edge.to"></label>
              <button type="button" @click="controls.follows.splice(i, 1)">{{ controlLabels[15] }}</button>
            </fieldset>
            <button type="button" :disabled="Number(maximum)<2 || controls.follows.length>=1000" @click="controls.follows.push({platform:twitter?'twitter':'reddit',from:0,to:1})">{{ controlLabels[16] }} · {{ controlLabels[8] }}</button>
            <fieldset v-for="(a, i) in controls.actors" :key="'schedule-'+i"><legend>{{ controlLabels[9] }} {{ i + 1 }}</legend>
              <label>{{ controlLabels[10] }}<input type="number" min="0" :max="Number(maximum)-1" required v-model.number="a.id"></label>
              <label>{{ controlLabels[12] }}<input type="text" maxlength="96" v-model="a.hours"></label>
              <label>{{ controlLabels[13] }}<input type="number" min="-720" max="840" required v-model.number="a.offset"></label>
              <label>{{ controlLabels[14] }}<input type="number" min="0" max="100" required v-model.number="a.probability"></label>
              <button type="button" @click="controls.actors.splice(i, 1)">{{ controlLabels[15] }}</button>
            </fieldset>
            <button type="button" :disabled="controls.actors.length>=Number(maximum)" @click="controls.actors.push({id:controls.actors.length,hours:'8,9,10,11,12,13,14,15,16,17,18,19,20,21,22',offset:0,probability:50})">{{ controlLabels[16] }} · {{ controlLabels[9] }}</button>
          </template>
        </fieldset>
        </details>
        <div class="actions"><button class="primary review" type="submit">{{ journey ? ui.readiness : copy.review }}</button><button v-if="!redditCheckpoint" class="suggest" type="button" :disabled="!requirement.trim()" @click="suggest">{{ copy.suggest }}</button></div>
      </fieldset>
    </form>
    <aside v-if="journey" class="draft-summary" :aria-label="ui.preview">
      <h3>{{ draftName.trim() || ui.preview }}</h3>
      <p v-if="!source">{{ copy.selectSource }}</p>
      <p v-else>{{ source.source_name }} · {{ includedSources.length }} {{ copy.frozenSources }}</p>
      <dl>
        <dt>{{ copy.platforms }}</dt><dd>{{ summary.platforms.join(', ') || ui.blocked }}</dd>
        <dt>{{ copy.rounds }}</dt><dd>{{ summary.max_rounds || '—' }}</dd>
        <dt>{{ copy.maximum }}</dt><dd>{{ summary.max_agents || '—' }}</dd>
        <dt v-if="sourceMode === 'selected'">{{ copy.passageContext.title }}</dt><dd v-if="sourceMode === 'selected'">{{ passageTotal }}</dd>
      </dl>
      <template v-if="plan">
        <strong>{{ copy.states[plan.state] }}</strong>
        <p>{{ copy.actors }} · {{ plan.actors.length }}</p>
        <p>{{ plan.actors.slice(0, 5).map(actor => actor.name).join(', ') }}{{ plan.actors.length > 5 ? '…' : '' }}</p>
        <p>{{ copy.ceiling }} · {{ plan.authorization.ceiling_microusd ?? '—' }}</p>
      </template>
      <p v-else>{{ ui.estimate }}</p>
    </aside>
    </div>
    <p id="preparation-assumptions" class="limitations">{{ copy.assumptions }}</p><p class="limitations">{{ copy.snapshot }}</p><p class="limitations">{{ copy.reservation }}</p><p class="limitations">{{ copy.disconnected }}</p>
    <p ref="feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1"><span v-if="pending">{{ copy.pending }}</span><span v-else-if="error">{{ preparationError(copy, error) }}</span><span v-if="suggestion && !pending && !error"> {{ copy[suggestion] }}</span><span v-if="notice"> {{ copy[notice] }}</span><span v-if="!pending && !error && plan"> {{ copy.states[plan.state] }}</span></p>
    <article v-for="record in records" :key="record.key" class="plan" :aria-label="record.key === 'durable' ? copy.recovered : copy.review">
      <h3>{{ record.key === 'durable' ? copy.recovered : copy.states[record.value.state] }}</h3>
      <details v-if="record.value.options.source_context" class="frozen-passages">
        <summary>{{ copy.passageContext.title }} · {{ copy.passageContext.selected }}</summary>
        <ul><li v-for="(entry, index) in record.value.options.source_context.sources" :key="entry.source_revision">
          <strong>{{ record.value.sources[index].source_name }}</strong>
          <ul><li v-for="id in entry.evidence_ids" :key="id" class="mono">{{ id }}</li></ul>
        </li></ul>
      </details>
      <p v-else>{{ copy.passageContext.title }} · {{ copy.passageContext.whole }}</p>
      <details v-if="record.value.sources" class="frozen-sources"><summary>{{ copy.frozenSources }} ({{ record.value.sources.length }})</summary><ol><li v-for="item in record.value.sources" :key="item.source_revision"><strong>{{ item.source_name }}</strong><p class="mono">{{ item.source_revision }}<br>{{ item.source_sha256 }}</p></li></ol></details>
      <dl><dt>{{ copy.project }}</dt><dd class="mono">{{ record.value.scope.project_id }}</dd><dt>{{ copy.revision }}</dt><dd>{{ record.value.project_revision }}</dd><dt>{{ copy.source }}</dt><dd>{{ record.value.source.source_name }}<br><span class="mono">{{ record.value.source.source_revision }}<br>{{ record.value.source.source_sha256 }}</span></dd><dt>{{ copy.operation }}</dt><dd class="mono">{{ record.value.operation_id }}</dd><dt>{{ copy.projection }}</dt><dd class="mono">{{ record.value.projection_sha256 }}</dd><dt>{{ copy.digest }}</dt><dd class="mono">{{ record.value.plan_sha256 }}</dd><dt>{{ copy.ceiling }}</dt><dd>{{ record.value.authorization.ceiling_microusd || '—' }}</dd></dl>
      <AllowanceReview v-if="record.key !== 'durable' && record.value.state === 'planned'" kind="preparation" :ceiling="record.value.authorization.ceiling_microusd" />
      <AllowanceReview v-else :operation-id="record.value.operation_id" />
      <p>{{ copy.progress }}: {{ copy.stages[record.value.progress.stage] }} · {{ record.value.progress.completed }} / {{ record.value.progress.total }}</p>
      <dl><dt>{{ copy.maximum }}</dt><dd>{{ record.value.options.max_agents }}</dd><dt>{{ copy.seed }}</dt><dd>{{ record.value.options.seed }}</dd><dt>{{ copy.platforms }}</dt><dd>{{ record.value.options.platforms.join(', ') }}</dd><dt>{{ copy.rounds }}</dt><dd>{{ record.value.options.max_rounds }}</dd><dt>{{ copy.requirement }}</dt><dd>{{ record.value.options.simulation_requirement }}</dd></dl>
      <dl v-if="!record.value.options.reddit_checkpoint && !record.value.options.paired_checkpoint_round" class="frozen-quota">
        <dt>{{ quotaCopy.label }}</dt><dd>{{ record.value.options.execution_controls?.positive_quota_floor === true ? quotaCopy.on : quotaCopy.off }}</dd>
      </dl>
      <p v-if="record.value.options.platforms.length === 2" class="frozen-paired-checkpoint">
        {{ frozenCut(record.value) }}
      </p>
      <dl v-if="record.value.options.twitter_to_reddit_seed_index !== undefined" class="frozen-seed-transfer">
        <dt>{{ copy.seedTransfer.ordinal }}</dt><dd>{{ record.value.options.twitter_to_reddit_seed_index + 1 }}</dd>
        <dt>{{ copy.seedTransfer.delay }}</dt><dd class="seed-delay">{{ record.value.options.twitter_to_reddit_seed_delay_rounds ?? 0 }}</dd>
      </dl>
      <section v-if="record.value.options.information_bridge" class="frozen-bridge">
        <h4>{{ copy.bridge.label }}</h4>
        <p v-for="line in copy.bridge.preview(record.value.options.information_bridge)" :key="line">{{ line }}</p>
      </section>
      <section v-if="record.value.options.dynamic_bridge" class="frozen-live" :aria-labelledby="'live-preview-' + record.key">
        <h4 :id="'live-preview-' + record.key">{{ copy.live.title }}</h4>
        <dl>
          <template v-for="[label, value] in copy.live.preview(record.value.options.dynamic_bridge, record.value.actors)" :key="label">
            <dt>{{ label }}</dt><dd>{{ value }}</dd>
          </template>
        </dl>
      </section>
       <dl v-if="record.value.options.reddit_checkpoint" class="reddit-checkpoint-inputs">
         <dt>{{ copy.redditCheckpoint.poster }}</dt><dd>{{ record.value.options.reddit_checkpoint.seed_post.poster_agent_id }}</dd>
         <dt>{{ copy.redditCheckpoint.post }}</dt><dd>{{ record.value.options.reddit_checkpoint.seed_post.content }}</dd>
         <dt>{{ copy.redditCheckpoint.comment }}</dt><dd>{{ record.value.options.reddit_checkpoint.comment }}</dd>
       </dl>
      <p v-if="record.value.error_code">{{ preparationError(copy, record.value.error_code) }}</p>
      <details><summary>{{ copy.actors }} ({{ record.value.actors.length }})</summary><ol><li v-for="actor in record.value.actors" :key="actor.source_entity_uuid"><strong>{{ actor.name }}</strong><p>{{ actor.labels.join(', ') }}</p><p class="mono">{{ actor.source_entity_uuid }}</p></li></ol></details>
      <template v-if="record.value.receipt"><p class="ready">{{ copy.ready }}</p><dl><dt>{{ copy.simulation }}</dt><dd class="mono">{{ record.value.receipt.simulation_id }}</dd><dt>{{ copy.artifact }}</dt><dd class="mono">{{ record.value.receipt.artifact_sha256 }}</dd></dl><h4>{{ copy.files }}</h4><ul class="manifest"><li v-for="file in record.value.receipt.files" :key="file.name"><strong>{{ file.name }}</strong> · {{ file.size }} {{ copy.bytes }}<p class="mono">{{ file.sha256 }}</p></li></ul></template>
      <section v-if="record.value === configurationReady" class="prepared-configuration" aria-labelledby="prepared-configuration-title">
        <h4 id="prepared-configuration-title">{{ copy.configuration.title }}</h4>
        <div class="actions"><button class="inspect-configuration" type="button" :disabled="locked || configurationPending || profilePending" @click="inspectConfiguration">{{ copy.configuration.read }}</button></div>
        <p class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1" :aria-describedby="zeroQuota ? 'preparation-quota-warning' : undefined">{{ configurationPending ? copy.pending : configurationError ? preparationError(copy, configurationError) : configurationResult ? copy.configuration.loaded : '' }}</p>
        <div v-if="configurationResult" class="prepared-configuration-result">
          <p v-if="zeroQuota" id="preparation-quota-warning" role="alert">{{ quotaCopy.warning }}</p>
          <dl><dt>{{ copy.requirement }}</dt><dd class="configuration-goal">{{ configurationResult.goal }}</dd></dl>
          <figure v-if="configurationResult.bridge_preview" class="bridge-preview">
            <figcaption>{{ copy.bridge.label }} · {{ configurationResult.bridge_preview.index + 1 }} / {{ configurationResult.bridge_preview.total }} · {{ record.value.actors[configurationResult.bridge_preview.actor_id].name }}</figcaption>
            <blockquote class="configuration-goal">{{ configurationResult.bridge_preview.content }}</blockquote>
          </figure>
          <h5>{{ copy.configuration.effective }}</h5>
          <dl class="effective-controls">
            <dt>{{ copy.platforms }}</dt><dd>{{ configurationResult.effective_controls.platforms.map(platformName).join(', ') }}</dd>
            <dt>{{ copy.seed }}</dt><dd>{{ configurationResult.effective_controls.seed }}</dd>
            <dt>{{ copy.rounds }}</dt><dd>{{ configurationResult.effective_controls.max_rounds }}</dd>
            <template v-if="record.value.options.execution_controls">
              <dt>{{ controlLabels[0] }}</dt><dd>{{ Object.values(record.value.options.execution_controls.recommendation_presets).join(' · ') || controlLabels[2] }}</dd>
              <dt>{{ controlLabels[9] }}</dt><dd>{{ record.value.options.execution_controls.agent_activity.length }}</dd>
              <dt>{{ controlLabels[8] }}</dt><dd>{{ Object.values(record.value.options.execution_controls.initial_follows).flat().length }}</dd>
              <dt v-if="record.value.options.execution_controls.ranked">{{ controlLabels[7] }}</dt><dd v-if="record.value.options.execution_controls.ranked">{{ controlLabels[17] }}</dd>
            </template>
          </dl>
          <h5>{{ copy.configuration.proposals }}</h5>
          <h6>{{ copy.configuration.time }}</h6>
          <dl v-if="configurationResult.time_activity" class="proposed-time-activity">
            <template v-for="key in timeFields" :key="key">
              <dt>{{ copy.configuration[key] }}</dt><dd>{{ configurationResult.time_activity[key] }}</dd>
            </template>
            <template v-for="period in activityPeriods" :key="period">
              <dt>{{ copy.configuration[period] }} · {{ copy.configuration.hours }}</dt>
              <dd>{{ configurationResult.time_activity[period + '_hours'].join(', ') || copy.configuration.none }}</dd>
              <dt>{{ copy.configuration[period] }} · {{ copy.configuration.multiplier }}</dt>
              <dd>{{ configurationResult.time_activity[period + '_activity_multiplier'] }}</dd>
            </template>
          </dl>
          <p v-else>{{ copy.configuration.unavailable }}</p>
          <h6>{{ copy.configuration.topics }}</h6>
          <p v-if="configurationResult.hot_topics_omitted === null">{{ copy.configuration.unavailable }}</p>
          <template v-else>
            <ul v-if="configurationResult.hot_topics.length" class="proposed-hot-topics">
              <li v-for="(topic, index) in configurationResult.hot_topics" :key="index">{{ topic }}</li>
            </ul>
            <p v-else-if="configurationResult.hot_topics_omitted === 0">{{ copy.configuration.none }}</p>
            <p v-if="configurationResult.hot_topics_omitted > 0">{{ copy.configuration.omitted.replace('{count}', configurationResult.hot_topics_omitted) }}</p>
          </template>
          <h6>{{ copy.configuration.platformControls }}</h6>
          <p v-if="configurationResult.platform_controls === null">{{ copy.configuration.unavailable }}</p>
          <article v-for="control in configurationResult.platform_controls || []" :key="control.platform" class="proposed-platform-controls" :aria-label="platformName(control.platform)" :data-platform="control.platform">
            <h6>{{ platformName(control.platform) }}</h6>
            <dl>
              <template v-for="key in platformFields" :key="key">
                <dt>{{ copy.configuration[key] }}</dt><dd>{{ control[key] }}</dd>
              </template>
            </dl>
          </article>
        </div>
      </section>
      <section v-if="record.value === profileReady" class="prepared-profiles" aria-labelledby="prepared-profiles-title">
        <h4 id="prepared-profiles-title">{{ copy.profiles.title }}</h4>
        <label for="prepared-profile-actor">{{ copy.profiles.actor }}
          <select id="prepared-profile-actor" v-model="profileActor" :disabled="!connected || pending || (busy && !profilePending)">
            <option value="" disabled>{{ copy.profiles.choose }}</option>
            <option v-for="actor in profileReady.actors" :key="actor.source_entity_uuid" :value="actor.source_entity_uuid">{{ actor.name }} · {{ actor.labels.join(', ') }} · {{ actor.source_entity_uuid }}</option>
          </select>
        </label>
        <div class="actions"><button class="inspect-profile" type="button" :disabled="locked || profilePending || configurationPending || !profileActor" @click="inspectProfile">{{ copy.profiles.read }}</button></div>
        <p class="feedback" role="status" aria-live="polite" aria-atomic="true" tabindex="-1">{{ profilePending ? copy.pending : profileError ? preparationError(copy, profileError) : profileResult ? copy.profiles.loaded : '' }}</p>
        <div v-if="profileResult" class="prepared-profile-result">
          <h5 class="profile-name">{{ profileResult.actor.name }}</h5>
          <p class="profile-actor-labels">{{ profileResult.actor.labels.join(', ') }}</p>
          <p class="mono profile-actor-uuid">{{ profileResult.source_entity_uuid }}</p>
          <article v-for="profile in profileResult.generated_profiles" :key="profile.platform" class="saved-platform-profile" :data-platform="profile.platform">
            <h5>{{ profile.platform === 'twitter' ? 'Twitter' : 'Reddit' }}</h5>
            <dl><dt>{{ copy.profiles.handle }}</dt><dd class="profile-handle">{{ profile.handle }}</dd><dt>{{ copy.profiles.description }}</dt><dd class="profile-description">{{ profile.description }}</dd><dt>{{ copy.profiles.persona }}</dt><dd class="profile-persona">{{ profile.persona }}</dd></dl>
          </article>
          <h5>{{ copy.profiles.support }}</h5>
          <p v-if="profileResult.frozen_support.summary" class="profile-summary">{{ profileResult.frozen_support.summary }}</p>
          <ul class="profile-evidence"><li v-for="(id, index) in profileResult.frozen_support.evidence_ids" :key="index" class="mono">{{ id }}</li></ul>
          <ul><li v-for="(fact, index) in profileResult.frozen_support.facts" :key="index" class="profile-fact"><p>{{ fact.fact }}</p><ul><li v-for="(id, index) in fact.evidence_ids" :key="index" class="mono">{{ id }}</li></ul></li></ul>
        </div>
      </section>
    </article>
    <p v-if="plan?.state === 'planned' && (!plan.authorization.model_calls_enabled || !plan.authorization.ceiling_microusd)" class="limitations">{{ copy.disabled }}</p>
    <div class="actions"><button v-if="plan?.state === 'planned'" class="primary start" type="button" :disabled="!canStart" @click="durableRequest(true)">{{ copy.start }}</button><button v-if="durable" class="refresh" type="button" :disabled="locked" @click="durableRequest(false)">{{ copy.refresh }}</button><button class="clear" type="button" @click="clear">{{ copy.reset }}</button></div>
    <section v-if="methods.reopenRestored" class="restore-preparation" aria-labelledby="preparation-restore-title">
      <h3 id="preparation-restore-title">{{ copy.restore.title }}</h3>
      <form @submit.prevent="reopenRestored">
        <label for="preparation-restore-output">{{ copy.restore.label }}</label>
        <p id="preparation-restore-hint" class="limitations">{{ restoreSource ? copy.restore.hint : copy.restore.inspect }}</p>
        <textarea id="preparation-restore-output" ref="restoreInput" rows="3" class="mono" :maxlength="restoreInputLimit"
          :disabled="!connected || !restoreSource" autocomplete="off" spellcheck="false" autocapitalize="off"
          :aria-invalid="restoreError === 'invalid' ? 'true' : undefined"
          :aria-describedby="restoreError ? 'preparation-restore-hint preparation-restore-feedback' : 'preparation-restore-hint'"
          @paste="limitRestorePaste" @input="clearRestore(false)"></textarea>
        <p id="preparation-restore-feedback" class="feedback" role="status" aria-live="polite" aria-atomic="true"><span v-if="restoreError">{{ copy.restore[restoreError] }}</span><span v-else-if="restorePending">{{ copy.restore.pending }}</span><span v-else-if="restoredReceipt">{{ copy.restore.opened }}</span></p>
        <div class="actions"><button type="submit" :disabled="locked || restorePending || !restoreSource">{{ copy.restore.title }}</button></div>
      </form>
      <div v-if="restoredReceipt" class="restored-receipt">
        <dl>
          <dt>{{ copy.source }}</dt><dd>{{ restoredReceipt.source }}<br><span class="mono">{{ restoredReceipt.revision }}</span></dd>
          <dt>{{ copy.operation }}</dt><dd class="mono">{{ restoredReceipt.operation }}</dd>
          <dt>{{ copy.artifact }}</dt><dd class="mono">{{ restoredReceipt.artifact }}</dd>
          <dt>{{ copy.restore.provenance }}</dt><dd class="mono">{{ restoredReceipt.provenance }}</dd>
        </dl>
        <h4>{{ copy.files }}</h4>
        <ul><li v-for="file in restoredReceipt.files" :key="file.name">{{ file.name }} · {{ file.size }} {{ copy.bytes }}</li></ul>
      </div>
    </section>
  </section>
</template>
<style scoped>
.draft-layout { display:grid; gap:16px 24px; align-items:start; container-type:inline-size }
.draft-layout form { min-width: 0 }
.draft-summary { background: var(--canvas); padding: 16px; border-radius: 8px; border-top: 3px solid var(--primary); font-variant-numeric: tabular-nums }
.draft-summary dl { display: block }
.draft-summary dd { font-weight: 600 }
.draft-summary dt { color: var(--muted); font-size: .94rem }
.draft-layout .advance-preparation { margin-block: 16px; border-block: 1px solid var(--border) }
.draft-layout .advance-preparation summary { color: var(--primary); font-weight: 600 }
.draft-layout .options { grid-template-columns:repeat(auto-fit,minmax(min(100%,11rem),1fr)) }
.preparation-workbench { container: draft / inline-size }
@container draft (min-width: 56rem) {
  .draft-layout { grid-template-columns: minmax(0,1fr) minmax(16rem,29%) }
  .draft-summary { position: sticky; top: 12px; max-height: calc(100dvh - 24px); overflow: auto }
}
.restore-preparation{border-top:1px solid var(--border,#b9c4d2);margin-top:20px;padding-top:8px}
.preparation-passage-modes input{width:20px;min-height:20px}
.preparation-passage-group{border-top:1px solid var(--border,#b9c4d2);padding-block:8px}
.preparation-passage-group:focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}
.preparation-passage-preview p{white-space:pre-wrap}
.preparation-workbench{background:var(--surface,#fff);color:var(--ink,#172638);border:1px solid var(--border,#b9c4d2);border-radius:8px;padding:24px;margin-bottom:24px;min-width:0;overflow-wrap:anywhere;font:16px/1.5 system-ui,sans-serif}.preparation-workbench *{box-sizing:border-box}h2{font-size:1.25rem;margin:0 0 16px}h3{font-size:1.1rem}p{margin:8px 0}fieldset{border:0;padding:0;margin:16px 0;min-width:0}legend{color:var(--muted,#526174)}label{display:flex;flex-direction:column;gap:6px;font-weight:550;min-width:0}.options{display:grid;gap:12px}.type-choices,.platforms{display:flex;flex-wrap:wrap;gap:8px 16px}.type-choices label,.platforms label{flex-direction:row;align-items:center;min-height:44px}input,textarea{min-width:0;width:100%;border:1px solid var(--control-border,#7b8797);border-radius:5px;min-height:44px;padding:10px 12px;font:inherit;background:var(--surface,#fff);color:inherit}input[type=checkbox]{width:20px;min-height:20px}textarea{resize:vertical}button{min-height:44px;padding:10px 16px;border:1px solid var(--border,#b9c4d2);border-radius:5px;font:inherit;color:var(--primary,#174d96);background:var(--surface,#fff);cursor:pointer;max-width:100%;overflow-wrap:anywhere}.primary{color:white;background:var(--primary,#174d96);border-color:var(--primary,#174d96)}button:disabled{opacity:.65;cursor:default}button:hover:not(:disabled){filter:brightness(.92)}:is(button,input,textarea,summary,.feedback):focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}.actions{display:flex;flex-wrap:wrap;gap:12px;margin-top:16px}.limitations{color:var(--muted,#526174);font-size:.875rem}.source,.plan{border-top:1px solid var(--border,#b9c4d2);padding-top:16px;margin-top:16px}.feedback{border-left:3px solid var(--primary,#174d96);padding:8px 12px}.feedback:empty{display:none}.mono{font:.875rem/1.6 ui-monospace,Consolas,monospace}dl{display:grid;gap:4px 16px}dt{font-weight:550}dd{margin:0 0 8px;min-width:0}summary{min-height:44px;padding:10px 0;cursor:pointer}li{margin:12px 0}.ready{border-left:3px solid var(--primary,#174d96);padding:8px 12px}@media(min-width:768px){.options{grid-template-columns:repeat(3,minmax(0,1fr))}dl{grid-template-columns:minmax(140px,1fr) minmax(0,3fr)}}@media(max-width:480px){.preparation-workbench{padding:16px}}
.source-choice{flex-direction:row;align-items:center;gap:12px;min-height:44px;margin:8px 0}.source-choice input{flex-shrink:0}.source-choice span{min-width:0}
.checkpoint-choice{flex-direction:row;align-items:center;min-height:44px}.checkpoint-choice input{flex-shrink:0}
.live-events{display:flex;flex-wrap:wrap;gap:4px 16px}
.reddit-checkpoint label + label{margin-top:12px}.reddit-checkpoint-inputs dd{white-space:pre-wrap}
.prepared-configuration,.prepared-profiles{border-top:1px solid var(--border,#b9c4d2);margin-top:16px;padding-top:16px}.preparation-workbench select{min-width:0;max-width:100%;width:100%;border:1px solid var(--control-border,#7b8797);border-radius:5px;min-height:44px;padding:8px 12px;font:inherit;background:var(--surface,#fff);color:inherit}.preparation-workbench select:focus-visible{outline:3px solid var(--primary,#174d96);outline-offset:3px}.profile-description,.profile-persona,.profile-summary{white-space:pre-wrap}
.configuration-goal,.proposed-hot-topics li{white-space:pre-wrap}
#preparation-quota-warning{border-inline-start:4px solid #b87511;padding:8px 12px;font-weight:550}
.prepared-configuration h5{font-size:1rem;margin:16px 0 8px}
.prepared-configuration h6{font-size:.9375rem;margin:12px 0 4px}
</style>
