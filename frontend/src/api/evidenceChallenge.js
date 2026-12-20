import { WorkbenchError } from './workbench.js'

const prefix = '[Evidence] '
const invalid = () => { throw new WorkbenchError('invalid_request') }

// Only call after the protected full-report manifest and markers were verified.
// Include late references, regardless of the shorter prompt projection.
export function reportCitations({ report, content }) {
  const known = new Set(report.binding.reference_keys), found = new Map()
  for (const match of content.matchAll(/(?<!\[)\[\[([^\[\]]+)\]\](?!\])/g)) {
    const key = match[1]
    if (!known.has(key)) invalid()
    if (found.has(key)) continue
    const at = match.index
    const start = Math.max(at - 200, 0)
    const end = at + match[0].length
    found.set(key, {
      key, native: key.startsWith('native:'),
      before: content.slice(start, at), after: content.slice(end, end + 80),
    })
  }
  return [...found.values()]
}

export function challengeQuestion(question, selected, citations) {
  if (typeof question !== 'string' || !question.trim() || question.trimStart().startsWith('[Evidence]') ||
      question.includes('[[') || question.includes(']]') || !Array.isArray(selected) ||
      !selected.length || selected.length > 6 || new Set(selected).size !== selected.length ||
      selected.some(key => !citations.some(c => c.key === key))) invalid()
  const result = prefix + selected.map(key => '[[' + key + ']]').join(' ') + ' ' + question
  if ([...result].length > 4000) invalid()
  return result
}

export function matchesParent(turn, report) {
  const original = turn.binding.report
  return report.state === 'completed' && report.report_id === original.report_id &&
    report.plan_sha256 === original.plan_sha256 && report.receipt_sha256 === original.receipt_sha256 &&
    report.receipt.manifest_sha256 === original.manifest_sha256 &&
    report.manifest.files.find(f => f.name === 'full_report.md')?.sha256 === original.full_report_sha256
}
