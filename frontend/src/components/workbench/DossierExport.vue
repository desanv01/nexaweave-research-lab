<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyFor } from '../../i18n/workbench.js'
import { prepareDossierExport } from '../../api/dossierExport.js'
import { readerCopy } from '../../i18n/evidenceReader.js'
import { byteDigest, FileReceipt, useDelivery } from './fileDelivery.js'
import { mayDeliver } from '../../api/access14.js'
const props = defineProps({ result: Object, locale: { type: String, default: 'en' } })
const copy = computed(() => copyFor(props.locale).exports)
const feedback = ref('')
const labels = computed(() => readerCopy(props.locale))
const jobs = { markdown: useDelivery(), json: useDelivery() }
const busy = ref(false), queued = ref(''), recent = ref('')
let ownedUrl = null, cleanupTimer = null, epoch = 0
function release() {
  clearTimeout(cleanupTimer)
  if (ownedUrl !== null) {
    const url = ownedUrl; ownedUrl = null
    try { URL.revokeObjectURL(url) } catch { /* Best effort browser resource cleanup. */ }
  }
  recent.value = ''
}
function cleanup() {
  epoch++
  release()
  busy.value = false
  queued.value = feedback.value = ''
  for (const job of Object.values(jobs)) job.reset()
}
watch(() => props.result, cleanup, { flush: 'sync' })
onBeforeUnmount(cleanup)
async function download(format) {
  // A second fast format click creates a distinct intent. Never ask the
  // browser to send both from one gesture or revoke the first URL early.
  if (recent.value || busy.value) {
    if (format !== recent.value) queued.value = format
    return
  }
  if (queued.value === format) queued.value = ''
  const life = epoch
  feedback.value = ''
  const job = jobs[format].begin('preparing', copy.value[format])
  const prepared = prepareDossierExport(props.result, format)
  if (!prepared.ok) { feedback.value = prepared.code; job.finish('interrupted'); return }
  let anchor = null
  busy.value = true
  recent.value = format
  try {
    job.step('checking')
    const sha256 = await byteDigest(prepared.bytes)
    if (life !== epoch) return
    job.step('authorizing')
    const allowed = await mayDeliver()
    if (life !== epoch) return
    if (!allowed) {
      cleanup()
      jobs[format].begin('authorizing').finish('denied')
      return
    }
    ownedUrl = URL.createObjectURL(new Blob([prepared.bytes], { type: prepared.mime }))
    anchor = document.createElement('a')
    anchor.href = ownedUrl; anchor.download = prepared.filename
    anchor.hidden = true; document.body.append(anchor)
    anchor.click()
    job.finish('requested', { name: prepared.filename, size: prepared.bytes.byteLength, sha256 })
    feedback.value = 'requested'
    cleanupTimer = setTimeout(release, 1000)
  } catch (error) {
    if (life !== epoch) return
    release()
    job.fail(error)
    feedback.value = 'failed'
  } finally {
    anchor?.remove()
    if (life === epoch) busy.value = false
  }
}
</script>
<template>
  <section v-if="result?.mode === 'model_free_evidence_dossier'" class="dossier-export" :aria-label="copy.title">
    <h3>{{ copy.title }}</h3>
    <p>{{ copy.help }}</p>
    <div class="export-actions">
      <button v-for="format in ['markdown', 'json']" :key="format" type="button"
        :aria-disabled="recent === format" @click="download(format)">{{ copy[format] }}</button>
    </div>
    <p role="status" aria-live="polite">{{ feedback ? copy[feedback] : '' }}</p>
    <div v-if="queued" class="export-actions">
      <p role="status">{{ copy[queued] }} · {{ labels.queued }}</p>
      <button class="queue-send" type="button" :disabled="!!recent || busy" @click="download(queued)">{{ labels.send }}</button>
      <button type="button" @click="queued = ''">{{ labels.remove }}</button>
    </div>
    <FileReceipt v-for="(job, key) in jobs" :key="key" :row="job.receipt.value" :locale="locale" />
  </section>
</template>
<style scoped>
.dossier-export{min-width:0;margin:16px 0 24px;padding:16px;border:1px solid var(--border);border-radius:8px;background:var(--surface)}h3{font-size:1rem;margin:0 0 8px}p{margin:8px 0;overflow-wrap:anywhere;line-height:1.5;color:var(--muted)}.export-actions{display:flex;flex-wrap:wrap;gap:8px}button{box-sizing:border-box;min-height:44px;max-width:100%;padding:10px 12px;border:1px solid var(--border);border-radius:5px;background:var(--surface);color:var(--primary);font:inherit;cursor:pointer;overflow-wrap:anywhere}button:hover{background:var(--canvas)}button:focus-visible{outline:3px solid var(--primary);outline-offset:3px}
</style>
