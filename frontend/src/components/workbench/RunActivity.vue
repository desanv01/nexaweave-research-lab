<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { createActivityLedger } from '../../api/runActivity.js'
import { workspaceCopyFor } from '../../i18n/workspace.js'
import { activityCopyFor } from '../../i18n/runActivity.js'
import { activityOrigin } from '../../utils/nativeOrigin.js'
import { nativeOriginCopy } from '../../i18n/nativeOrigin.js'
import { nativeLaunchCopyFor } from '../../i18n/nativeLaunch.js'

const props = defineProps({
  launch: { type: Object, required: true }, read: { type: Function, required: true },
  locale: { type: String, default: 'en' }, reportable: Boolean, busy: Boolean,
})
const emit = defineEmits(['report', 'invalidated'])
const copy = computed(() => activityCopyFor(props.locale))
const ui = computed(() => workspaceCopyFor(props.locale))
const round = ref(null)
const roundChoices = computed(() => [...new Set((page.value?.events || []).map(row => row.round).filter(Number.isSafeInteger))].sort((a, b) => a - b))
const run = computed(() => nativeLaunchCopyFor(props.locale))
const platforms = computed(() => props.launch.request.platforms)
const page = shallowRef(null), summary = shallowRef(null), checked = ref(null), phase = ref('loading')
const follow = ref(true), filter = ref('all'), tab = ref(platforms.value[0]), selected = ref(null)
const drawer = ref(null), panel = ref(null), cursors = [0]
const detail = computed(() => page.value?.events.find(event => event.event_id === selected.value))
const origin = computed(() => detail.value && nativeOriginCopy(props.locale)[activityOrigin(detail.value)])
const canReport = computed(() => props.reportable && props.launch.state === 'completed' &&
  props.launch.receipt?.outcome === 'completed' && page.value?.state === 'completed' &&
  detail.value?.graph_state === 'verified' && detail.value.platform_index < 10000 && phase.value === 'current')
const attention = ['rejected', 'failed', 'uncertain']
const metrics = ['accounts', 'scheduled', 'selected', 'unselected', 'ineligible', 'decisions', 'mutations', 'reads', 'abstained', 'empty', ...attention]
const evidenceFields = [
  'origin', 'reason', 'query', 'content', 'post_id', 'comment_id', 'original_post_id', 'followee_id', 'mutee_id',
  'requested_post_id', 'requested_comment_id', 'new_post_id', 'quoted_id', 'reposted_id', 'like_id', 'dislike_id',
  'comment_like_id', 'comment_dislike_id', 'follow_id', 'mute_id', 'post_ids', 'user_ids', 'comment_ids',
  'recommendation_ids', 'followed_ids', 'muted_ids', 'local_hour', 'active_hours', 'timezone_offset_minutes',
  'activity_probability', 'probability_draw', 'target_count', 'candidate_count', 'period', 'multiplier', 'native_clock',
  'counter_before', 'counter_after', 'source_platform', 'source_trace_id', 'source_post_id', 'call_index',
  'followers_before', 'followers_after', 'following_limit', 'following_post_ids', 'post_author_id', 'user_id',
  'author_ids', 'scores', 'shares', 'feed_sha256', 'search_policy',
  'source_object_id', 'source_action', 'source_round', 'source_ordinal', 'transform', 'hop', 'transfer_id',
  'global_hour', 'action_count', 'inherited', 'origin_run_id', 'selected_count', 'base_draw',
]
const fields = computed(() => evidenceFields.filter(key => detail.value?.data[key] != null))
function text(value, key) {
  if (typeof value === 'boolean') return copy.value[value ? 'yes' : 'no']
  if (key === 'reason' && typeof value === 'string' && Object.hasOwn(copy.value, value)) return copy.value[value]
  if (typeof value === 'string' || Number.isSafeInteger(value)) return value
  return Array.isArray(value) && value.every(item => item === null || Number.isSafeInteger(item)) ? JSON.stringify(value) : copy.value.unknown
}
const timestamp = value => new Date(value).toLocaleString(props.locale)
const name = p => p === 'twitter' ? 'Twitter' : 'Reddit'
const graph = computed(() => page.value?.coverage)
// A responsive read is a connection signal, not evidence that the worker advanced.
const now = ref(Date.now()), changedAt = ref(null), readingSince = ref(null)
let ticker, missed = 0
const seconds = from => Math.max(0, Math.floor((now.value - from) / 1000))
const pendingWork = computed(() => ['queued', 'starting', 'running'].includes(page.value?.state) ||
  !!graph.value?.pending || !!graph.value?.blocked)
const note = computed(() => {
  if (readingSince.value && seconds(readingSince.value) >= 5) return 'slowRead'
  if (phase.value !== 'current' || !pendingWork.value || !changedAt.value) return ''
  if (seconds(changedAt.value) >= 90) return 'stalled'
  return seconds(changedAt.value) >= 30 ? 'slowWork' : ''
})
function progressKey(row) {
  if (!row) return null
  const c = row.coverage
  return [row.state, row.latest, c.through, c.verified, c.blocked, c.pending].join('/')
}
const graphLatency = computed(() => {
  const row = detail.value
  if (!row || row.graph_state !== 'verified') return copy.value[row?.graph_state] ?? copy.value.unknown
  if (!row.graph_completed_at) return copy.value.lagMissing
  const ms = Date.parse(row.graph_completed_at) - Date.parse(row.recorded_at)
  if (!Number.isFinite(ms)) return copy.value.lagMissing
  return ms < 0 ? copy.value.clockMismatch : (ms / 1000).toFixed(3) + ' ' + copy.value.seconds
})
const pendingAge = computed(() => {
  const age = now.value - Date.parse(graph.value.oldest_pending_at)
  return age >= 0 ? Math.floor(age / 1000) + ' ' + copy.value.seconds : copy.value.lagMissing
})
function actor(row) {
  if (row.actor_id === null) return ''
  const label = typeof row.data.actor_name === 'string' && row.data.actor_name.trim()
  return (label || copy.value.actor) + ' #' + row.actor_id
}
function targets(row) {
  return ['post_id', 'comment_id', 'original_post_id', 'followee_id', 'mutee_id']
    .filter(key => Number.isSafeInteger(row.data[key])).map(key => copy.value[key] + ' #' + row.data[key]).join(' · ')
}
const related = computed(() => page.value.events.filter(row =>
  row.platform === detail.value.platform && row.actor_id === detail.value.actor_id))
function matches(row) {
  if (round.value !== null && row.round !== round.value) return false
  if (filter.value === 'feeds') return row.kind === 'exposure'
  if (filter.value === 'logs') return row.kind === 'diagnostic' || attention.includes(row.outcome) ||
    ['round_start', 'round_end', 'selection'].includes(row.kind)
  if (filter.value === 'public') return row.outcome === 'committed' && (['seed', 'transfer'].includes(row.kind) ||
    (row.kind === 'action' && ['CREATE_POST', 'REPOST', 'QUOTE_POST', 'CREATE_COMMENT'].includes(row.action)))
  return true
}
const feeds = computed(() => Object.fromEntries(platforms.value.map(p =>
  [p, page.value.events.filter(row => row.platform === p && matches(row))])))

let timer, ticket, trigger, append = createActivityLedger()
function retire() {
  clearTimeout(timer)
  ticket?.abort()
  ticket = null
  readingSince.value = null
}
function discard() {
  retire()
  if (drawer.value?.open) drawer.value.close()
  trigger = null
  round.value = null
  page.value = summary.value = checked.value = selected.value = null
  changedAt.value = null
  missed = 0
  cursors.length = 1
  append = createActivityLedger()
}
function visibility() {
  retire()
  if (document.hidden) phase.value = 'hidden'
  else { changedAt.value = null; refresh() }
}
async function read(after) {
  retire()
  if (document.hidden) { phase.value = 'hidden'; return }
  const controller = new AbortController()
  ticket = controller
  readingSince.value = Date.now()
  const current = () => ticket === controller && !controller.signal.aborted
  if (!page.value) phase.value = 'loading'
  try {
    const next = await props.read(props.launch, after, { signal: controller.signal })
    if (!current()) return
    if (selected.value && page.value?.after !== after) { refresh(); return }
    summary.value = append(next)
    missed = 0
    if (!changedAt.value || progressKey(next) !== progressKey(page.value)) changedAt.value = Date.now()
    if (after > cursors.at(-1)) cursors.push(after)
    else while (cursors.at(-1) > after) cursors.pop()
    if (page.value && next.after !== page.value.after) round.value = null
    page.value = next
    checked.value = Date.now()
    phase.value = 'current'
    const more = next.next < next.latest && follow.value && !selected.value && !panel.value?.querySelector('tbody :focus')
    // Once a terminal run and graph have caught up there is nothing left to poll.
    // Manual refresh and visibility renewal are still available.
    if (next.next === next.latest && !pendingWork.value && ['completed', 'cancelled', 'failed'].includes(next.state)) return
    timer = setTimeout(() => {
      const advance = more && follow.value && !selected.value && !panel.value?.querySelector('tbody :focus')
      read(advance ? next.next : next.after)
    }, more ? 150 : 2000)
  } catch (error) {
    if (!current()) return
    if (['deadline', 'transport_failure', 'busy', 'timeout'].includes(error?.code)) {
      if (++missed >= 3) { phase.value = 'stoppedRetry'; return }
      phase.value = page.value ? 'stale' : 'staleEmpty'
      timer = setTimeout(() => read(after), 2000 * missed)
    } else {
      discard()
      phase.value = ['conflict', 'invalid_reply'].includes(error?.code) ? 'conflict' : 'unavailable'
      emit('invalidated')
    }
  } finally {
    if (current()) readingSince.value = null
  }
}
function refresh() { missed = 0; read(page.value?.after ?? 0) }
function changePage(after) { follow.value = false; read(after) }
async function inspect(row, event) {
  selected.value = row.event_id
  trigger = event.currentTarget
  await nextTick()
  if (detail.value) drawer.value?.showModal()
}
function back() {
  selected.value = null
  if (trigger?.isConnected) trigger.focus({ preventScroll: true })
  trigger = null
}
function selectReport() {
  if (!canReport.value || props.busy) return
  const { seq, event_id, sha256, platform, platform_index, round } = detail.value
  trigger = null
  drawer.value.close()
  emit('report', { seq, event_id, sha256, platform, platform_index, round })
}
watch(() => [props.launch.request.run_id, props.launch.launch_sha256, props.launch.display_graph_id].join('/'), () => {
  discard()
  follow.value = true
  tab.value = platforms.value[0]
  filter.value = 'all'
  refresh()
}, { flush: 'sync' })
onMounted(() => {
  ticker = setInterval(() => { if (!document.hidden) now.value = Date.now() }, 1000)
  document.addEventListener('visibilitychange', visibility)
  window.addEventListener('online', refresh)
  refresh()
})
onBeforeUnmount(() => {
  clearInterval(ticker)
  window.removeEventListener('online', refresh)
  document.removeEventListener('visibilitychange', visibility)
  discard()
})
</script>

<template>
  <section ref="panel" class="run-activity" :lang="locale" :aria-label="copy.title">
    <header>
      <div>
        <h3>{{ copy.title }}</h3>
        <details class="activity-id">
          <summary>{{ run.run }} · {{ launch.request.run_id.slice(0, 8) }} · {{ run.revision }} {{ launch.request.project_revision }}</summary>
          <code>{{ launch.request.run_id }}</code>
          <p>V{{ launch.schema_version }} · {{ run.simulation }} {{ launch.request.simulation_id }}</p>
          <p v-if="launch.checkpoint?.source_run_id">{{ run.captureRun }} · <code>{{ launch.checkpoint.source_run_id }}</code></p>
        </details>
      </div>
      <div class="tools">
        <button type="button" class="activity-refresh" @click="refresh">{{ phase === 'current' ? copy.refresh : copy.retry }}</button>
        <button type="button" :aria-pressed="follow" @click="follow = !follow">{{ follow ? copy.hold : copy.follow }}</button>
      </div>
    </header>
    <div role="status" class="connection">
      <dl class="run-strip">
        <div><dt>{{ ui.readState }}</dt><dd :class="{ warn: !['loading', 'current'].includes(phase) }">{{ copy[phase] }}</dd></div>
        <template v-if="page">
          <div><dt>{{ ui.runState }}</dt><dd>{{ run.states[page.state] }}</dd></div>
          <div><dt>{{ ui.recordsRead }}</dt><dd>{{ summary.through }} / {{ page.latest }}</dd></div>
          <div><dt>{{ ui.through }}</dt><dd :class="{ warn: graph.through < page.latest }">{{ graph.through }} / {{ page.latest }}</dd></div>
        </template>
      </dl>
      <p v-if="launch.cancel_requested && !launch.receipt">{{ copy.draining }}</p>
      <p v-if="launch.receipt?.outcome === 'cancelled'">{{ copy.settled }}</p>
    </div>
    <p v-if="note" class="warn" role="status">{{ copy[note] }}</p>
    <p v-if="checked">{{ copy.confirmed }} <time :datetime="new Date(checked).toISOString()">{{ timestamp(checked) }}</time></p>
    <p v-if="checked && pendingWork" class="pulse" aria-live="off">
      {{ copy.lastRead }} · {{ seconds(checked) }} {{ copy.seconds }}
      <template v-if="changedAt"> · {{ copy.unchanged }} · {{ seconds(changedAt) }} {{ copy.seconds }}</template>
    </p>
    <template v-if="page">
      <p v-if="!page.latest">{{ copy.noData }}</p>
      <p v-else>{{ nativeOriginCopy(locale).guide }}</p>
      <p v-if="summary.through < page.latest" class="warn">{{ copy.partial }} #{{ summary.through }} / {{ page.latest }}</p>
      <div class="progress">
        <section v-for="p in platforms" :key="p" :data-status-platform="p">
          <h4>{{ name(p) }} · {{ summary[p].round === null ? copy.waiting : copy.round + ' ' + summary[p].round }}</h4>
          <p>{{ copy.finished }} {{ summary[p].finished ?? '—' }} / {{ launch.request.max_rounds }}</p>
          <progress :value="summary[p].finished ?? 0" :max="launch.request.max_rounds" :aria-label="name(p) + ' · ' + copy.finished" />
          <p>{{ copy.verifiedRound }} · {{ summary[p].verifiedRound ?? '—' }}</p>
          <p v-for="key in attention.filter(key => page.counts[p][key])" :key="key" class="warn">{{ copy[key] }} · {{ page.counts[p][key] }}</p>
        </section>
      </div>
      <section class="coverage">
        <h4>{{ copy.graph }}</h4>
        <p class="graph-cursor">{{ copy.lastEvent }} · {{ page.latest }}
          <span v-if="graph.through < page.latest" class="warn"> · {{ copy.gap }} #{{ graph.through + 1 }}. {{ copy.limited }}</span>
          <span v-else-if="page.latest && graph.verified === page.latest"> · {{ copy.caughtUp }}</span>
        </p>
        <dl class="metrics">
          <div v-for="key in ['eligible', 'verified', 'pending', 'blocked', 'excluded', 'through']" :key="key" :class="{ warn: key === 'blocked' && graph[key] }">
            <dt>{{ copy[key] }}</dt><dd>{{ graph[key] }}</dd>
          </div>
        </dl>
        <p v-if="graph.pending">{{ copy.oldest }} · {{ pendingAge }} <time v-if="graph.oldest_pending_at" :datetime="graph.oldest_pending_at">{{ timestamp(graph.oldest_pending_at) }}</time></p>
      </section>
      <details>
        <summary>{{ copy.summary }}</summary>
        <div class="progress">
          <section v-for="p in platforms" :key="p">
            <h4>{{ name(p) }}</h4>
            <dl class="metrics">
              <div v-for="key in metrics" :key="key">
                <dt>{{ copy[key] }}</dt><dd>{{ summary[p][key] ?? page.counts[p][key] }}</dd>
              </div>
            </dl>
          </section>
        </div>
      </details>
      <div class="tools filter">
        <button v-for="key in ['all', 'public', 'feeds', 'logs']" :key="key" type="button"
          :aria-pressed="filter === key" @click="filter = key">{{ copy[key] }}</button>
        <label v-if="roundChoices.length" class="round-picker">{{ ui.pageRounds }}
          <select v-model="round" @change="follow = false">
            <option :value="null">{{ copy.all }}</option>
            <option v-for="n in roundChoices" :key="n" :value="n">{{ copy.round }} {{ n }}</option>
          </select>
        </label>
      </div>
      <div v-if="platforms.length > 1" class="tools tabs">
        <button v-for="p in platforms" :key="p" type="button" :aria-pressed="tab === p" @click="tab = p">{{ name(p) }}</button>
      </div>
      <div class="tools paging">
        <button type="button" :disabled="!page.after" @click="changePage(cursors.at(-2) ?? 0)">{{ copy.previous }}</button>
        <span>{{ copy.records }} {{ page.latest ? page.after + 1 : 0 }}–{{ page.next }} / {{ page.latest }}</span>
        <button type="button" :disabled="page.next >= page.latest" @click="changePage(page.next)">{{ copy.next }}</button>
      </div>
      <div class="feeds">
        <section v-for="p in platforms" :key="p" :data-activity-platform="p" :class="{ inactive: tab !== p }">
          <table>
            <caption>{{ name(p) }} · {{ copy[filter] }} · {{ feeds[p].length }}<template v-if="round !== null"> · {{ copy.round }} {{ round }}</template></caption>
            <tbody>
              <tr v-if="!feeds[p].length"><td>{{ copy.emptyPage }}</td></tr>
              <tr v-for="row in feeds[p]" :key="row.event_id">
                <td>
                  <button type="button" :data-activity-seq="row.seq" @click="inspect(row, $event)">
                    <span class="meta">#{{ row.seq }} · {{ copy.round }} {{ row.round }} · {{ copy[row.kind] }}</span>
                    <strong><bdi>{{ actor(row) }}</bdi> {{ copy[row.action] ?? '' }}</strong>
                    <span v-if="targets(row)">{{ targets(row) }}</span>
                    <bdi v-if="typeof row.data.content === 'string'" class="excerpt">{{ row.data.content }}</bdi>
                    <span class="outcome" :class="{ warn: attention.includes(row.outcome) }">{{ copy[row.outcome] }} · {{ copy.graph }} {{ copy[row.graph_state] }}</span>
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </section>
      </div>
    </template>
    <dialog ref="drawer" :aria-label="copy.event" @close="back">
      <template v-if="detail">
        <header>
          <h3>{{ copy.event }} #{{ detail.seq }}</h3>
          <button type="button" autofocus @click="drawer.close()">{{ copy.back }}</button>
        </header>
        <h4>{{ name(detail.platform) }} · {{ copy.round }} {{ detail.round }} · {{ copy[detail.kind] }} {{ copy[detail.action] }}</h4>
        <p v-if="origin" class="native-origin"><strong>{{ origin }}</strong></p>
        <p><bdi>{{ actor(detail) }}</bdi> · {{ copy[detail.outcome] }} · {{ copy.graph }} {{ copy[detail.graph_state] }}</p>
        <p v-if="phase !== 'current'" class="warn">{{ copy[phase] }}</p>
        <dl class="evidence">
          <dt>{{ copy.recorded }}</dt><dd>{{ timestamp(detail.recorded_at) }}</dd>
          <dt>{{ copy.latency }}</dt><dd>{{ graphLatency }}</dd>
          <dt>{{ copy.clock }}</dt><dd>{{ detail.simulated_minutes ?? copy.unknown }}</dd>
          <dt>{{ copy.native }}</dt><dd>{{ detail.native_id ?? copy.unknown }}</dd>
          <template v-for="key in fields" :key="key">
            <dt>{{ copy[key] ?? key }}</dt><dd><bdi>{{ text(detail.data[key], key) }}</bdi></dd>
          </template>
        </dl>
        <details>
          <summary>{{ copy.reference }} · SHA-256</summary>
          <code>{{ detail.event_id }}</code><br><code>{{ detail.sha256 }}</code>
        </details>
        <template v-if="reportable">
          <p v-if="graph.through < page.latest" class="warn">{{ copy.limited }}</p>
          <button type="button" class="activity-report" :disabled="!canReport || busy" @click="selectReport">{{ copy.report }}</button>
          <p v-if="!canReport">{{ detail.platform_index >= 10000 ? copy.limit : detail.graph_state !== 'verified' ? copy.needsGraph : copy.needsReceipt }}</p>
        </template>
        <template v-if="detail.actor_id !== null">
          <h4>{{ copy.profile }}</h4>
          <p>{{ copy.later }}</p>
          <div class="tools">
            <button v-for="row in related" :key="row.event_id" type="button" :aria-pressed="row === detail"
              @click="selected = row.event_id; drawer.scrollTop = 0">
              #{{ row.seq }} · {{ copy[row.action || row.kind] }} · {{ copy[row.outcome] }}
            </button>
          </div>
        </template>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.run-activity {
  --line: var(--border,#b9c4d2);
  --blue: var(--primary,#174d96);
  --paper: var(--surface,#fff);
  --quiet: var(--muted,#526174);
  --wash: var(--canvas,#f4f6f9);
  --text: var(--ink,#172638);
  container-type:inline-size;
  margin-block:1rem;
  border-top:3px solid var(--blue);
  color:var(--text);
  background:var(--paper);
  font:1rem/1.5 system-ui,sans-serif;
  overflow-wrap:anywhere;
  font-variant-numeric:tabular-nums;
}
.run-activity * { box-sizing:border-box; min-width:0 }
header,.tools { display:flex; flex-wrap:wrap; align-items:center; gap:.5rem }
header,.paging { justify-content:space-between; padding-block:.75rem }
h3,h4,p,dl,dd { margin:0 }
h3 { font-size:1.15rem }
h4 { font-size:1rem }
p,.meta,dt { color:var(--quiet); font-size:.9rem }
p { margin-block:.35rem }
button,summary { cursor:pointer; touch-action:manipulation; min-height:44px; padding:.6rem .8rem; font:inherit }
button { max-width:100%; white-space:normal; overflow-wrap:anywhere; border-radius:5px; border:1px solid var(--line); color:var(--blue); background:var(--paper) }
button:disabled { cursor:default; opacity:.6 }
:is(button,summary):focus-visible { outline:3px solid var(--blue); outline-offset:2px }
button:enabled:hover,summary:hover { background:var(--wash) }
.filter button[aria-pressed=true],.tabs button[aria-pressed=true],dialog button[aria-pressed=true],.activity-report:enabled { background:var(--blue); color:#fff; border-color:var(--blue) }
details,.connection { margin-block:.75rem; border-block:1px solid var(--line) }
.connection { padding:.75rem 0; color:var(--blue) }
.activity-id { margin:0; border:0; font-size:.95rem; color:var(--quiet) }
.activity-id summary { padding-inline:0 }
.run-strip { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,10rem),1fr)); gap:12px 16px }
.run-strip dt { font-size:.94rem }
.run-strip dd { margin-top:4px; line-height:1.3 }
.round-picker { margin-inline-start:auto; display:flex; flex-wrap:wrap; align-items:center; gap:8px }
.round-picker select { font:inherit; color:var(--text); background:var(--paper); padding:8px 12px; min-height:44px; border:1px solid var(--control-border,#7b8797); border-radius:6px }
.warn { color:var(--accent,#933416); font-weight:600 }
.progress,.feeds,.metrics { display:grid; gap:.8rem; grid-template-columns:repeat(auto-fit,minmax(min(100%,17rem),1fr)) }
.progress section,.coverage { background:var(--wash); padding:.8rem; border-radius:.35rem }
progress { width:100%; height:.6rem; accent-color:var(--blue) }
.coverage { margin-top:.7rem }
.pulse,.graph-cursor { font-variant-numeric:tabular-nums; overflow-wrap:anywhere; margin-block:.5rem }
.metrics { grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr)); gap:.5rem; margin-top:.4rem }
dd { font-weight:600; white-space:pre-wrap }
.feeds { grid-template-columns:repeat(auto-fit,minmax(min(100%,21rem),1fr)); align-items:start }
.feeds section { max-height:32rem; overflow:auto; scrollbar-gutter:stable; padding:0 .32rem .32rem }
table { width:100%; table-layout:fixed; border-spacing:0 }
caption { position:sticky; top:0; z-index:1; text-align:start; font-weight:650; background:var(--wash); padding:.6rem }
td { border-bottom:1px solid var(--line); padding:0 }
td button { display:grid; gap:.12rem; padding:.7rem; width:100%; text-align:start; border:0; color:var(--text) }
.excerpt { display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
.outcome { font-size:.9rem; color:var(--blue) }
.outcome.warn { color:var(--accent,#933416) }
.filter button[aria-pressed=true],.tabs button[aria-pressed=true],dialog button[aria-pressed=true],.activity-report:enabled { color:var(--paper) }
.feeds section { border:1px solid var(--line); border-radius:8px; scroll-padding-top:5rem }
.feeds td button { gap:.35rem; padding:.9rem .75rem }
.feeds td button:focus-visible { outline-offset:-3px; background:var(--wash) }
.feeds .excerpt { font-size:1.0625rem; line-height:1.6 }
.feeds caption { color:var(--blue); border-bottom:1px solid var(--line); font-size:1.05rem }
[data-status-platform] { border-top:3px solid var(--blue) }
[data-status-platform=reddit] { border-color:var(--quiet) }
@container (max-width:43rem) {
  .run-strip { grid-template-columns:repeat(2,minmax(0,1fr)) }
  .round-picker { flex-basis:100%; justify-content:space-between }
}
.tabs { display:none }
dialog { position:fixed; inset:0 0 0 auto; width:min(100%,36rem); max-width:100%; height:100dvh; max-height:100%; padding:0 clamp(1rem,4vw,2rem) 2rem; margin:0; border:0; background:var(--paper); color:var(--text); overflow-wrap:anywhere; overscroll-behavior:contain }
dialog::backdrop { background:rgb(18 32 53 / .48) }
dialog header { position:sticky; top:0; background:var(--paper); border-bottom:1px solid var(--line); z-index:1 }
dialog h4 { margin-top:1rem }
.evidence { display:grid; grid-template-columns:minmax(0,2fr) minmax(0,3fr); gap:.6rem; margin-block:1rem }
@container (max-width:43rem) { .tabs { display:flex; margin-top:.5rem } .feeds .inactive { display:none } }
@media (max-width:32rem) { .evidence { grid-template-columns:1fr; gap:.15rem } .evidence dd { margin-bottom:.6rem } }
@media (prefers-reduced-motion:reduce) { * { scroll-behavior:auto!important; transition:none!important } }
</style>
