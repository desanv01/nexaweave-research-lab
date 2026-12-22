<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { createWorkbenchClient } from '../../api/workbench.js'
import { createAccessGuard } from '../../api/access14.js'
import { createActorChannel } from '../../api/actorInteractions.js'
import { copyFor } from '../../i18n/workbench.js'
import { actorCopyFor } from '../../i18n/actorInteractions.js'
import { provideAllowance } from './AllowanceReview.js'
import ActorInteractions from './ActorInteractions.vue'

const props = defineProps({ graph: String, locale: String })
const copy = computed(() => copyFor(props.locale))
const origin = ref('http://127.0.0.1:5001'), graph = ref(''), token = ref('')
const connected = ref(false), busy = ref(false), error = ref(false)
const denied = () => { disconnect(); error.value = true }
const guard = createAccessGuard({ denied })
const hidden = guard.hidden
const auth = createWorkbenchClient({ fetchImpl: guard.fetch })
const actors = createActorChannel({ denied, fetchImpl: guard.fetch })
const spending = provideAllowance(computed(() => props.locale), denied, guard.fetch)
let generation = 0
function disconnect() {
  generation++
  guard.clear()
  actors.clear()
  spending.clear()
  auth.disconnect()
  connected.value = busy.value = error.value = false
  token.value = ''
}
async function connect() {
  if (busy.value || connected.value) return
  const credentials = { origin: origin.value, graph: graph.value, token: token.value }
  const id = ++generation
  token.value = ''
  busy.value = true
  error.value = false
  try {
    const data = await auth.connect(credentials)
    if (generation !== id) return
    guard.bind(credentials)
    actors.bind(credentials, data.graph_id)
    spending.bind(credentials, data.graph_id)
    connected.value = true
  } catch {
    if (generation === id) denied()
  } finally {
    if (generation === id) busy.value = false
  }
}
watch(() => props.graph, value => { disconnect(); graph.value = value }, { immediate: true })
onBeforeUnmount(disconnect)
</script>
<template>
  <form v-if="!connected" @submit.prevent="connect" :lang="locale">
    <h3>{{ copy.connection }}</h3>
    <p>{{ copy.privacy }}</p>
    <label>{{ copy.origin }}<input v-model="origin" required :disabled="busy" autocomplete="off" spellcheck="false"></label>
    <label>{{ copy.graph }}<input v-model="graph" required :disabled="busy" autocomplete="off" spellcheck="false"></label>
    <label>{{ copy.token }}<input v-model="token" type="password" required maxlength="505" :disabled="busy" autocomplete="off"></label>
    <button type="submit" :disabled="busy">{{ copy.connect }}</button>
    <p role="alert" v-if="error">{{ actorCopyFor(locale).auth }}</p>
  </form>
  <div v-else :lang="locale">
    <p><span v-if="!hidden">{{ graph }} · </span><button type="button" @click="disconnect">{{ copy.disconnect }}</button></p>
    <p v-if="hidden" role="status">{{ actorCopyFor(locale).request }}</p>
    <ActorInteractions v-show="!hidden" :channel="actors" :locale="locale" />
  </div>
</template>
<style scoped>
label,input{display:block}
button,input{padding:.65rem;min-height:44px;max-width:100%;box-sizing:border-box;font:inherit}
label{margin-bottom:1rem}input{width:100%}
button{cursor:pointer;background:#134c82;color:white;border:none;border-radius:5px}
:focus-visible{outline:3px solid #227ace;outline-offset:3px}
</style>
