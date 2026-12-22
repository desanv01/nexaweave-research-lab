<script setup>
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { createWorkbenchClient } from '../../api/workbench.js'
import { createAccessGuard } from '../../api/access14.js'
import { allowsVisit, createRecentOperationsChannel, validOperationId } from '../../api/recentOperations.js'
import { createRunActivityChannel } from '../../api/runActivity.js'
import { activityCopyFor } from '../../i18n/runActivity.js'
import { copyFor } from '../../i18n/workbench.js'
import { nativeLaunchCopyFor } from '../../i18n/nativeLaunch.js'
import RunActivity from './RunActivity.vue'

const props = defineProps({ locale: { type: String, default: 'en' } })
const emit = defineEmits(['close'])
const copy = computed(() => activityCopyFor(props.locale))
const login = computed(() => copyFor(props.locale))
const launchCopy = computed(() => nativeLaunchCopyFor(props.locale))
const dialog = ref(null), selection = shallowRef(null), busy = ref(false), error = ref(false)
const origin = ref('http://127.0.0.1:5001'), graph = ref(''), token = ref(''), runId = ref('')
const guard = createAccessGuard({ denied })
const hidden = guard.hidden
const client = createWorkbenchClient({ fetchImpl: guard.fetch })
const recent = createRecentOperationsChannel({ denied, fetchImpl: guard.fetch })
const activity = createRunActivityChannel({ denied, fetchImpl: guard.fetch })
let epoch = 0
function clear() {
  epoch++
  guard.clear()
  client.disconnect()
  recent.clear()
  activity.clear()
  selection.value = null
  busy.value = false
  token.value = ''
}
function denied() {
  clear()
  error.value = true
}
async function open() {
  if (busy.value) return
  const credentials = { origin: origin.value, graph: graph.value, token: token.value }
  const operation_id = runId.value
  clear()
  const current = epoch
  error.value = false
  busy.value = true
  try {
    if (!validOperationId(operation_id)) return denied()
    const data = await client.connect(credentials)
    if (epoch !== current) return
    guard.bind(credentials)
    recent.bind(credentials, data.graph_id)
    activity.bind(credentials, data.graph_id)
    const page = await recent.recent({ operation_id })
    if (epoch !== current) return
    const row = page.items.find(item => item.kind === 'native' && item.operation_id === operation_id)
    const action = ['open', 'reconcile'].find(action => allowsVisit(row, action))
    if (!action) return denied()
    const fresh = await recent.verify(row, action)
    if (epoch !== current) return
    const result = await recent.status(fresh, action)
    if (epoch === current) selection.value = result.launch
  } catch {
    if (epoch === current) denied()
  } finally {
    if (epoch === current) busy.value = false
  }
}
onMounted(() => dialog.value.showModal())
onBeforeUnmount(clear)
</script>

<template>
  <dialog ref="dialog" :aria-label="copy.guided" :lang="locale" @close="clear(); emit('close')">
    <header>
      <h2>{{ copy.guided }}</h2>
      <button type="button" @click="dialog.close()">{{ copy.close }}</button>
    </header>
    <p>{{ copy.separate }}</p>
    <form v-if="!selection" @submit.prevent="open">
      <label>{{ login.origin }}<input v-model="origin" :disabled="busy" required autocomplete="off" spellcheck="false"></label>
      <label>{{ login.graph }}<input v-model="graph" :disabled="busy" required maxlength="128" autocomplete="off" spellcheck="false"></label>
      <label>{{ login.token }}<input v-model="token" :disabled="busy" type="password" required maxlength="505" autocomplete="current-password"></label>
      <label>{{ launchCopy.run }}<input v-model.trim="runId" :disabled="busy" required maxlength="36" autocomplete="off" spellcheck="false"></label>
      <button type="submit" :disabled="busy">{{ busy ? copy.loading : copy.open }}</button>
    </form>
    <p v-if="error" role="alert">{{ copy.unavailable }}</p>
    <p v-if="hidden" role="status">{{ copy.loading }}</p>
    <RunActivity v-if="selection" v-show="!hidden" :read="activity.page" :launch="selection" :locale="locale" @invalidated="denied" />
  </dialog>
</template>

<style scoped>
dialog { width:min(100%,72rem); max-width:100%; max-height:100dvh; padding:clamp(1rem,4vw,2rem); margin:auto; border:none; border-radius:.5rem; color:#172638; background:#fff; font:1rem/1.5 system-ui,sans-serif; box-sizing:border-box; overflow-wrap:anywhere }
dialog::backdrop { background:rgb(18 32 53 / .55) }
header { display:flex; align-items:center; flex-wrap:wrap; gap:.75rem; justify-content:space-between }
h2 { margin:0; font-size:1.2rem }
form { display:grid; gap:1rem; max-width:34rem }
label { display:grid; gap:.3rem; min-width:0 }
input,button { min-width:0; min-height:44px; padding:.5rem; font:inherit; border-radius:5px; border:1px solid #7b8797; color:#172638; background:#fff }
button { cursor:pointer; color:#174d96 }
button[type=submit] { color:white; background:#174d96 }
:is(button,input):focus-visible { outline:3px solid #174d96; outline-offset:2px }
</style>
