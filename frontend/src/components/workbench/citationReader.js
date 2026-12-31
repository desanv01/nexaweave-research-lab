import { computed, h, nextTick, ref, shallowRef } from 'vue'
import { readerCopy } from '../../i18n/evidenceReader.js'
import { uniqueJson } from '../../api/workbench.js'

export function compactReference(item, t) {
  const native = item.id?.match(/^\[\[native:(twitter|reddit):(\d+):[a-f0-9]{64}\]\]$/)
  if (native) return native[1] + ' · #' + native[2]
  const page = item.declared_page ?? item.page
  return [
    item.source_name || (item.label !== item.id && item.label) || t.source,
    item.source_revision && t.edition + ' ' + item.source_revision.slice(0, 8),
    page != null ? t.page + ' ' + page : Number.isInteger(item.start) ? item.start + '–' + item.end : null,
  ].filter(Boolean).join(' · ')
}

// Offset is a Unicode code point index into the exact manifest-checked
// Markdown. A marker on its own line must never select an unrelated claim.
export function citedClaim(data, hint) {
  if (!hint || data.digest !== hint.digest || !Number.isSafeInteger(hint.offset) ||
      hint.offset < 0 || typeof hint.marker !== 'string') return null
  const body = Array.from(data.markdown)
  const at = hint.offset
  if (body.slice(at, at + hint.marker.length).join('') !== hint.marker) return null
  const candidate = data.claims.findLast(row => Number.isInteger(row.end) && row.end <= at)
  if (!candidate || !candidate.refs.includes(hint.marker) || !Number.isInteger(candidate.start) ||
      candidate.start < 0 || candidate.start >= candidate.end ||
      body.slice(candidate.start, candidate.end).join('') !== candidate.text ||
      /[\r\n]/.test(body.slice(candidate.end, at).join(''))) return null
  return candidate
}

export function recordedTools(literal) {
  const allow = ['recorded_native_events', 'quick_search', 'panorama_search', 'insight_forge', 'source_passages']
  try {
    const value = uniqueJson(literal)
    if (value.schema_version !== 1 || Object.keys(value).length !== 2 || !Array.isArray(value.executed) ||
        !value.executed.every(row => row && Object.keys(row).length === 3 && allow.includes(row.tool) &&
          row.parameters && typeof row.parameters === 'object' && !Array.isArray(row.parameters) &&
          typeof row.observation === 'string')) return null
    return value.executed
  } catch { return null }
}

export function readerLines(text, keys) {
  const admitted = new Set(keys)
  const numbers = new Map()
  let offset = 0
  const rows = []
  for (const line of text.split('\n')) {
    const heading = line.match(/^(#{1,6})[ \t]+/)
    const parts = []
    let cursor = heading?.[0].length || 0
    let point = offset + cursor
    for (const m of line.matchAll(/(?<!\[)\[\[([^\[\]]+)\]\](?!\])/g)) {
      if (!admitted.has(m[1])) continue
      if (!numbers.has(m[1])) numbers.set(m[1], numbers.size + 1)
      const before = line.slice(cursor, m.index)
      if (before) parts.push(before)
      point += Array.from(before).length
      parts.push({ offset: point, marker: m[0], key: m[1], number: numbers.get(m[1]) })
      point += m[0].length
      cursor = m.index + m[0].length
    }
    if (cursor < line.length) parts.push(line.slice(cursor))
    if (parts.length) rows.push({ parts, offset, heading: heading?.[1].length })
    offset += Array.from(line).length + 1
  }
  return rows
}

// Only text, headings and validated markers are interpreted. Generated
// content cannot supply a tag, event, HTML attribute, URL or action.
export const CitationReader = {
  props: { body: String, locale: String, language: String, references: Array, digest: String, review: Boolean },
  emits: ['inspect'],
  setup(props, { emit, slots }) {
    const classic = ref(false)
    const chosen = shallowRef(null)
    const inspector = ref(null)
    const headings = new Map()
    let trigger
    const rows = computed(() => readerLines(props.body, props.references))
    const outline = computed(() => rows.value.filter(row => row.heading))
    async function toggle(part, event) {
      if (part && chosen.value !== part) {
        trigger = event.currentTarget
        chosen.value = part
        await nextTick()
        inspector.value?.focus()
      } else {
        chosen.value = null
        await nextTick()
        trigger?.focus()
      }
    }
    return () => {
      const t = readerCopy(props.locale)
      const label = part => typeof part === 'string' ? part :
        part.key.startsWith('native:') ? compactReference({ id: part.marker }, t) : t.source + ' ' + part.number
      const active = chosen.value
      return h('div', { class: 'citation-reader' }, [
        h('button', { type: 'button', onClick: () => { chosen.value = null; classic.value = !classic.value } },
          classic.value ? t.compact : t.classic),
        classic.value ? slots.default?.() : [
          outline.value.length > 1 && h('details', [
            h('summary', t.outline),
            ...outline.value.map(row => h('button', { type: 'button', lang: props.language,
              onClick: () => headings.get(row.offset)?.focus() }, row.parts.map(label).join(''))),
          ]),
          h('div', { class: 'reader-grid' }, [
            h('article', { class: 'reader-prose markdown', lang: props.language, dir: 'auto' },
              rows.value.map(row => h(row.heading ? (row.heading === 1 ? 'h4' : 'h5') : 'p',
                row.heading ? { tabindex: -1, ref: el => el ? headings.set(row.offset, el) : headings.delete(row.offset) } : {},
                row.parts.map(part => typeof part === 'string' ? part : h('button', {
                  type: 'button', class: 'citation-chip', lang: props.locale, 'aria-expanded': active?.offset === part.offset,
                  onClick: e => toggle(part, e),
                }, label(part)))))),
            active && h('aside', { class: 'reader-evidence', ref: inspector, tabindex: -1, 'aria-label': t.exact,
              onKeydown: e => { if (e.key === 'Escape') { e.stopPropagation(); toggle() } } }, [
              h('strong', label(active)),
              h('details', [h('summary', t.exact), h('code', active.marker)]),
              props.review && h('button', { type: 'button', class: 'inspect-citation',
                onClick: () => emit('inspect', { marker: active.marker, offset: active.offset, digest: props.digest }) }, t.inspect),
              h('button', { type: 'button', onClick: () => toggle() }, t.back),
            ]),
          ]),
        ],
      ])
    }
  },
}
