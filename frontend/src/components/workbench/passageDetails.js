import { h } from 'vue'
import { readerCopy } from '../../i18n/evidenceReader.js'
import { validateSourceOriginalResult, validateSourceResult } from '../../api/sourceLibrary.js'

export async function locatePassage(item, methods, current) {
  const payload = { source_revision: item.source_revision }
  const request = item.project_id ? { ...payload, project_id: item.project_id } : payload
  const data = await (methods.lookup || methods.get)(request)
  await validateSourceResult('sourceGet', data, request)
  if (!current()) return null
  const { source, passages, text } = data
  const passage = passages.find(p => p.evidence_id === item.evidence_id)
  if (!passage || passage.start !== item.start || passage.end !== item.end ||
      passage.page !== (item.declared_page ?? item.page ?? null) || passage.excerpt_sha256 !== item.excerpt_sha256 ||
      (item.source_sha256 && item.source_sha256 !== source.text_sha256) ||
      (item.source_name && item.source_name !== source.source_name) ||
      Array.from(text).slice(passage.start, passage.end).join('') !== item.text) throw { code: 'invalid_reply' }
  if (!methods.originalMetadata) return []
  let metadata
  try {
    metadata = await methods.originalMetadata(payload)
  } catch (error) {
    if (['not_found', 'source_unavailable', 'unsupported'].includes(error?.code)) return []
    throw error
  }
  if (!current()) return null
  await validateSourceOriginalResult('sourceOriginalMetadata', metadata, { ...payload, project_id: source.project_id })
  if (metadata.source.text_sha256 !== source.text_sha256) throw { code: 'invalid_reply' }
  return passagePositions(source, passage, item.text, metadata)
}

// DOCX offsets belong to the document. PDF region offsets belong to the
// declared page. Never assign a page-level passage to an inferred cell.
export function passagePositions(source, passage, text, metadata) {
  const edition = metadata?.source
  if (!edition || !source || !passage || edition.source_revision !== source.source_revision ||
      edition.project_id !== source.project_id || edition.text_sha256 !== source.text_sha256) return []
  const points = Array.from(text)
  if (points.length !== passage.end - passage.start) return []
  const positions = []
  for (const b of metadata.blocks || metadata.extraction?.blocks || []) {
    if (b.kind !== 'table_cell' || b.empty || b.start < passage.start || b.end > passage.end) continue
    positions.push({ label: 'cell', coordinates: [b.table+1, b.row+1, b.cell+1].join(' / '),
      text: points.slice(b.start - passage.start, b.end - passage.start).join('') })
  }
  const page = (metadata.analysis || metadata.extraction)?.page_analysis?.find(p => p.page === passage.page)
  for (const region of page?.regions || []) {
    if (region.start < 0 || region.end > points.length) continue
    positions.push({ label: 'region', coordinates: region.box.join(', '), text: points.slice(region.start, region.end).join('') })
  }
  return positions
}

export const PassagePositions = ({ positions, locale }) => {
  const t = readerCopy(locale)
  if (!positions.length) return h('p', { class: 'help' }, t.noPosition)
  return h('ul', { class: 'located-passages' }, positions.map(p => h('li', [
    h('small', t[p.label] + ' · ' + p.coordinates + ' '),
    h('mark', { dir: 'auto', style: { whiteSpace: 'pre-wrap', background: '#fce7a5', color: '#302307' } }, p.text),
  ])))
}

export function highlightedParts(text, search) {
  const query = search.trim()
  if (!query || !text.includes(query)) return [text]
  const parts = []
  let start = 0
  // Bound markup even for a one-character query on a very large page.
  while (parts.length < 200) {
    const index = text.indexOf(query, start)
    if (index < 0) break
    parts.push(text.slice(start, index), query)
    start = index + query.length
  }
  parts.push(text.slice(start))
  return parts
}
