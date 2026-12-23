// Run only on a clean, verified build copy. The private receipt stays outside
// the served directory. No preview server, dotenv, maps or existing dist.
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build, version as vite } from 'vite'

const frontend = path.dirname(fileURLToPath(import.meta.url))
const root = path.dirname(frontend)
const dist = path.join(frontend, 'dist')
const hash = bytes => createHash('sha256').update(bytes).digest('hex')
const slash = s => s.split(path.sep).join('/')
const check = ok => { if (!ok) throw new Error('Unsupported or unsafe release build input') }
const clean = s => {
  check(s && !/[\\:*?"<>|\x00-\x1f]/.test(s) &&
    s.split('/').every(p => p && p !== '.' && p !== '..' && !/[. ]$/.test(p)))
  return s
}
const source = file => {
  const name = clean(slash(path.relative(root, file)))
  check(path.relative(fs.realpathSync.native(file), file) === '' && fs.lstatSync(file).isFile())
  return { source: name, sha256: hash(fs.readFileSync(file)) }
}

// Normalize drive prefixes and Vue resource queries without leaking a build path.
function moduleIdentity(raw) {
  const id = raw.replace(/^\0/, '')
  const [filename, query] = id.split('?', 2)
  const suffix = query == null ? '' : '?' + hash(query)
  // Vite gives public assets an absolute URL, independent of the host drive.
  if (filename === '/icon.png') {
    const info = source(path.join(frontend, 'public', 'icon.png'))
    return { id: info.source + suffix, ...info }
  }
  if (path.isAbsolute(filename)) {
    const info = source(path.normalize(filename))
    return { id: (raw.startsWith('\0') ? 'proxy:' : '') + info.source + suffix, ...info }
  }
  check(raw.startsWith('\0') && /^[a-z0-9_/:.~-]+$/i.test(filename))
  const provider = new Map([
    ['vite/modulepreload-polyfill.js', 'vite'],
    ['vite/preload-helper.js', 'vite'],
    ['plugin-vue:export-helper', '@vitejs/plugin-vue']
  ]).get(filename)
  check(provider && !suffix)
  return { id: 'virtual:' + clean(filename.replaceAll(':', '%3A')),
    ...source(path.join(frontend, 'node_modules', provider, 'package.json')) }
}

const [option, destination, ...extra] = process.argv.slice(2)
check(option === '--output' && destination && !extra.length)
const receipt = path.resolve(destination)
const parent = path.dirname(receipt)
check(path.relative(fs.realpathSync.native(parent), parent) === '' && !fs.existsSync(receipt))
const relativeReceipt = path.relative(root, receipt)
check(relativeReceipt.startsWith('..' + path.sep) || path.isAbsolute(relativeReceipt))
check(!fs.existsSync(dist) && !Object.keys(process.env).some(k => /^VITE_/i.test(k)))
process.env.NODE_ENV = 'production'
process.chdir(frontend)
const result = await build({
  root: frontend, configFile: path.join(frontend, 'vite.config.js'),
  envFile: false, envDir: false, mode: 'production',
  build: { write: false, sourcemap: false, emptyOutDir: false, copyPublicDir: false }
})
check(!Array.isArray(result) && Array.isArray(result.output))
const files = Object.create(null)
const modules = Object.create(null)
const names = new Set()
fs.mkdirSync(dist)
function emit(name, data, fields) {
  clean(name)
  check(!names.has(name.toLowerCase()) && !/\.map$/i.test(name))
  names.add(name.toLowerCase())
  const bytes = Buffer.from(data)
  const output = path.join(dist, name)
  fs.mkdirSync(path.dirname(output), { recursive: true })
  fs.writeFileSync(output, bytes, { flag: 'wx' })
  files[name] = { sha256: hash(bytes), size: bytes.length, ...fields }
}

for (const item of result.output) {
  if (item.type === 'asset') {
    const inputs = new Set()
    if (item.fileName === 'index.html') inputs.add('index.html')
    for (const original of item.originalFileNames || []) {
      // Vite names synthesized CSS after its owning chunk. The chunk's
      // importedCss links below carry the actual contributing modules.
      if (fs.existsSync(original) && fs.lstatSync(original).isFile()) inputs.add(original)
    }
    emit(item.fileName, item.source, {
      kind: 'asset', inputs: [...inputs].sort().map(p => source(path.resolve(frontend, p)))
    })
    continue
  }
  check(!item.map)
  const ids = []
  for (const [raw, rendered] of Object.entries(item.modules)) {
    const { id, ...input } = moduleIdentity(raw)
    modules[id] ??= { ...input, chunks: Object.create(null) }
    check(modules[id].chunks[item.fileName] === undefined && modules[id].sha256 === input.sha256)
    modules[id].chunks[item.fileName] = rendered.renderedLength
    ids.push(id)
  }
  emit(item.fileName, item.code, {
    kind: 'chunk', entry: item.isEntry, modules: ids.sort(),
    imports: [...item.imports].sort(), lazy: [...item.dynamicImports].sort(),
    css: [...(item.viteMetadata?.importedCss || [])].sort(),
    assets: [...(item.viteMetadata?.importedAssets || [])].sort()
  })
}

function copyPublic(directory, prefix = '') {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const file = path.join(directory, entry.name)
    const name = clean(prefix + entry.name)
    check(!entry.isSymbolicLink())
    if (entry.isDirectory()) copyPublic(file, name + '/')
    else {
      check(entry.isFile())
      emit(name, fs.readFileSync(file), { kind: 'public', inputs: [source(file)] })
    }
  }
}
copyPublic(path.join(frontend, 'public'))
// Preserve exact notice bytes for every rendered package, including generated
// helpers. The independent archive reader reconstructs and verifies this file.
const packages = new Set()
for (const { source: name, chunks } of Object.values(modules)) {
  if (!name.startsWith('frontend/node_modules/') || !Object.values(chunks).some(n => n > 0)) continue
  const offset = name.lastIndexOf('node_modules/') + 'node_modules/'.length
  const tail = name.slice(offset)
  packages.add(name.slice(0, offset) + tail.split('/').slice(0, tail.startsWith('@') ? 2 : 1).join('/'))
}
const parts = []
const notices = []
for (const loc of [...packages].sort()) {
  const dir = path.join(root, loc)
  const { name, version } = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
  const members = fs.readdirSync(dir).filter(n => /^(?:licen[sc]e|notice|copying|copyright)(?:[._ -].*)?$/i.test(n))
  if (name === 'dompurify') members.push('src/license_header')
  check(members.length)
  for (const entry of members.sort()) {
    const file = path.join(dir, entry)
    notices.push(source(file))
    parts.push(Buffer.from('=== ' + name + '@' + version + ' / ' + entry + ' ===\n'),
      fs.readFileSync(file), Buffer.from('\n\n'))
  }
}
check(notices.length)
emit('THIRD-PARTY-NOTICES.txt', Buffer.concat(parts), { kind: 'asset', inputs: notices })
const inputs = ['vite.config.js', 'release-build.mjs', 'package.json', 'package-lock.json']
  .map(name => source(path.join(frontend, name)))
const evidence = { schema: 1, node: process.versions.node, vite, inputs, files, modules }
const temp = path.join(parent, '.web-' + randomUUID())
fs.writeFileSync(temp, JSON.stringify(evidence) + '\n', { flag: 'wx', mode: 0o600 })
try {
  fs.linkSync(temp, receipt)
} finally {
  fs.unlinkSync(temp)
}
