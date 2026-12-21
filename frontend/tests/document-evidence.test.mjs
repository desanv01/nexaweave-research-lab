import test from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import { batchOntology, ingestionPassages, ingestionPayload } from '../src/api/sourceIngestion.js'
import { prepareSource, originalRequest, sourceOriginalPayload, validateSourceOriginalResult, verifyOriginalPdfInput, sha256 } from '../src/api/sourceLibrary.js'

const revision = '12345678-9999-4999-8999-100000000000'
test('A short selection preserves physical pages, blank pages and Unicode without accepting missing text', async () => {
  const text = '\n\n猫\n\n\n\n☀\n\n'
  const body = { source: { source_revision: revision, text_sha256: 'a'.repeat(64), codepoint_length: [...text].length, byte_length: new TextEncoder().encode(text).length },
    text, passages: [{ evidence_id: webcrypto.randomUUID(), start: 2, end: 3, page: 2 }, { evidence_id: webcrypto.randomUUID(), start: 7, end: 8, page: 4 }] }
  assert.deepEqual(ingestionPassages(body).map(p => p.content), ['猫', '☀'])
  assert.deepEqual(ingestionPassages({ ...body, text: text.replace('\n', 'X') }), [])
  const ontology = { schema_version: 1, revision, entity_types: [{ name: 'Place', description: 'A named location', attributes: [] }], edge_types: [] }
  const a = await batchOntology(body, ontology)
  assert.deepEqual(a, await batchOntology(body, { ...ontology, revision: webcrypto.randomUUID() }))
  const command = { schema_version: 2, source_revision: revision, evidence_id: body.passages[0].evidence_id, ontology: a, window_ceiling_microusd: '700' }
  assert.deepEqual(JSON.parse(ingestionPayload(command, false, true)), command)
  assert.throws(() => ingestionPayload({ ...command, window_ceiling_microusd: null }, false, true))
})

test('file retention preserves BOM and CRLF independently of decoded text and checks downloads', async () => {
  const bytes = new TextEncoder().encode('\ufeff# text\r\n中文')
  const file = { name: 'report.md', size: bytes.length, arrayBuffer: async () => bytes.buffer }
  const p = originalRequest(await prepareSource({ name: 'Report', file }, webcrypto))
  assert.equal(p.media_type, 'text/markdown')
  assert.deepEqual(JSON.parse(sourceOriginalPayload('sourceRetainOriginal', p)), p)
  assert.deepEqual(Buffer.from(p.content,'base64'), Buffer.from(bytes))
  await verifyOriginalPdfInput(p, webcrypto)
  await assert.rejects(verifyOriginalPdfInput({ ...p, input_sha256: '0'.repeat(64) }, webcrypto))
  const data = { schema_version: 2, graph_ingestion_executed: false, binary_retained: true,
    source: { source_revision: p.source_revision, project_id: revision, source_name: p.source_name, text_sha256: await sha256(bytes.slice(3), webcrypto), byte_length: bytes.length - 3, codepoint_length: 10, recorded_at: '2026-10-05T00:00:00Z' },
    binary: { contract_version: 2, media_type: p.media_type, project_id: revision, source_revision: p.source_revision, byte_length: bytes.length, sha256: p.input_sha256 },
    content_base64: p.content }
  await validateSourceOriginalResult('sourceOriginalRead', data, p, webcrypto)
  await assert.rejects(validateSourceOriginalResult('sourceOriginalRead', { ...data, content_base64: p.content.slice(4) }, p, webcrypto))
})
