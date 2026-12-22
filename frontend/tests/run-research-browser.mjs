// Main-owned opt-in real /research journey. No HTTP mutation outside UI controls.
import { chromium } from 'playwright-core'
import { createHash } from 'node:crypto'
import { lstat, realpath, readdir, mkdtemp, mkdir, rm, open } from 'node:fs/promises'
import path from 'node:path'
import { installBodyObserver, ontologyStages } from './research-browser-ontology.mjs'
import { inspectPreparedProfiles } from './research-browser-prepared-profiles.mjs'
import { browserMode, fillSeedBridge, inspectReadyConfiguration, nativeStages, readSeedBridge, suggestPlatforms, validateBridgeOptions } from './research-browser-ready-configuration.mjs'
import { inspectDossierSupport } from './research-browser-support-review.mjs'
import { checkConnectSources, retainBrowserFiles } from './research-browser-intake.mjs'
import { inspectPdfPages, readOriginalPdf, runResearchBrowserRestart } from './research-browser-restart.mjs'

const WIRE = 7200
const FRONTEND = 'http://127.0.0.1:4317'
const { stages: STAGES, singlePlatform, fork, paired, redditCheckpoint } = browserMode(process.argv.slice(2))
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const HASH = /^[0-9a-f]{64}$/
const decoder = new TextDecoder('utf-8', { fatal: true })
const sha = bytes => createHash('sha256').update(bytes).digest('hex')
const fail = () => { throw new Error('research_browser_failed') }
const requireTrue = value => { if (!value) fail() }
const same = (a, b) => {
  const sorted = v => Array.isArray(v) ? v.map(sorted) : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map(k => [k, sorted(v[k])])) : v
  return JSON.stringify(sorted(a)) === JSON.stringify(sorted(b))
}
function keys(value, required, optional = []) {
  requireTrue(value && Object.getPrototypeOf(value) === Object.prototype)
  requireTrue(required.every(k => Object.hasOwn(value, k)) && Object.keys(value).every(k => required.includes(k) || optional.includes(k)))
}
function text(value, cap, min = 1) { requireTrue(typeof value === 'string' && value.length >= min && Buffer.byteLength(value) <= cap && !value.includes('\0')) }
function integer(value, max, min = 0) { requireTrue(Number.isSafeInteger(value) && value >= min && value <= max) }
function uuid(value) { requireTrue(typeof value === 'string' && UUID.test(value)) }
function digest(value) { requireTrue(typeof value === 'string' && HASH.test(value)) }
function inside(parent, child) { const relative = path.relative(parent, child); requireTrue(relative !== '' && !relative.startsWith('..') && !path.isAbsolute(relative)) }
async function within(promise, milliseconds = 15000) {
  let timer
  try {
    return await Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('research_browser_deadline')), milliseconds) })])
  } finally { clearTimeout(timer) }
}
async function physical(absolute, directory = false) {
  requireTrue(typeof absolute === 'string' && path.isAbsolute(absolute) && path.resolve(absolute) === absolute)
  const value = await lstat(absolute)
  requireTrue(!value.isSymbolicLink() && (directory ? value.isDirectory() : value.isFile()))
  requireTrue(await realpath(absolute) === absolute)
  return value
}

let browser, context, page, privateRoot, sessionRoot, downloadRoot, connection, sources, orderedSources, pdf
let preparation, launch, report, fault = false, timedOut = false, index = 0, stage = 'protocol', phase = 'protocol'
let launchStep = null, launchAttempted = false, launchReturned = false, temporaryEnvironment = null
let mutations = new Map()
let closing = null
const deadline = Date.now() + 540000
const clock = () => { requireTrue(!timedOut && Date.now() < deadline && !fault) }
// Failure-only public-source positions; no exception message or private path is emitted.
const FAILURE_MODULES = Object.freeze([
  'src/App.vue',
  'src/api/connectedFollowups.js',
  'src/api/connectedReports.js',
  'src/api/dossierExport.js',
  'src/api/experimentComparison.js',
  'src/api/graph.js',
  'src/api/index.js',
  'src/api/nativeLaunch.js',
  'src/api/nativeObservations.js',
  'src/api/populationWorkbench.js',
  'src/api/report.js',
  'src/api/simulation.js',
  'src/api/simulationPreparation.js',
  'src/api/sourceIngestion.js',
  'src/api/sourceLibrary.js',
  'src/api/workbench.js',
  'src/components/GraphPanel.vue',
  'src/components/HistoryDatabase.vue',
  'src/components/LanguageSwitcher.vue',
  'src/components/Step1GraphBuild.vue',
  'src/components/Step2EnvSetup.vue',
  'src/components/Step3Simulation.vue',
  'src/components/Step4Report.vue',
  'src/components/Step5Interaction.vue',
  'src/components/workbench/ConnectedFollowup.vue',
  'src/components/workbench/ConnectedReports.vue',
  'src/components/workbench/DossierExport.vue',
  'src/components/workbench/EvidenceResults.vue',
  'src/components/workbench/ExperimentComparison.vue',
  'src/components/workbench/NativeLaunch.vue',
  'src/components/workbench/NativeObservations.vue',
  'src/components/workbench/PopulationWorkbench.vue',
  'src/components/workbench/SimulationPreparation.vue',
  'src/components/workbench/SourceIngestion.vue',
  'src/components/workbench/SourceLibrary.vue',
  'src/i18n/connectedFollowups.js',
  'src/i18n/connectedReports.js',
  'src/i18n/index.js',
  'src/i18n/nativeLaunch.js',
  'src/i18n/nativeObservations.js',
  'src/i18n/populationWorkbench.js',
  'src/i18n/simulationPreparation.js',
  'src/i18n/workbench.js',
  'src/main.js',
  'src/router/index.js',
  'src/store/pendingUpload.js',
  'src/utils/safeMarkdown.js',
  'src/views/Home.vue',
  'src/views/InteractionView.vue',
  'src/views/MainView.vue',
  'src/views/Process.vue',
  'src/views/ReportView.vue',
  'src/views/ResearchWorkbench.vue',
  'src/views/SimulationRunView.vue',
  'src/views/SimulationView.vue',
])
let pageFailure = null
function failureStack(error) {
  const supplied = error?.stack
  const raw = typeof supplied === 'string' ? supplied : ''
  let value = '', bytes = 0
  // FIRST page-error plus terminal driver-error windows total at most WIRE.
  for (let at = 0; at < raw.length && bytes <= WIRE / 2 - 4;) {
    const point = raw.codePointAt(at), part = String.fromCodePoint(point)
    const width = point < 128 ? 1 : point < 2048 ? 2 : point < 65536 ? 3 : 4
    value += part; bytes += width; at += part.length
  }
  return value
}
function sourcePosition(error, driver = false) {
  for (const frame of failureStack(error).split('\n').slice(1)) {
    if (driver) {
      if (/\bat (?:fail|requireTrue)\s*\(/.test(frame)) continue
      const match = /run-research-browser\.mjs:(\d+):\d+/.exec(frame)
      if (match && Number(match[1]) >= 1 && Number(match[1]) <= 2048) return { line: Number(match[1]) }
    } else {
      const match = /http:\/\/127\.0\.0\.1:4317\/(src\/[A-Za-z0-9_./-]+\.(?:js|vue))(?:\?[^:\s)]*)?:(\d+):\d+/.exec(frame)
      const module = match ? FAILURE_MODULES.indexOf(match[1]) + 1 : 0
      if (module && Number(match[2]) >= 1 && Number(match[2]) <= 2048) return { module, line: Number(match[2]) }
    }
  }
  return driver ? { line: 0 } : { module: 0, line: 0 }
}
function failureLocation(error) {
  return { driver_line: sourcePosition(error, true).line,
    kind: error?.message === 'research_browser_failed' ? 'assertion' : error?.name === 'TimeoutError' ? 'timeout' : 'dependency',
    fault, page_error: pageFailure !== null, page_module: pageFailure?.module || 0, page_line: pageFailure?.line || 0 }
}
function launchError(error) {
  if (launchStep === 'context') return 'context-create-failed'
  if (launchStep === 'page') return 'page-create-failed'
  if (error?.name === 'TimeoutError') return 'launch-timeout'
  // One private UTF8-bounded window; never copy/encode the whole exception.
  // Reserve four bytes before inspecting a codepoint, including at the edge.
  const raw = typeof error?.message === 'string' ? error.message : ''
  let message = '', bytes = 0
  for (let at = 0; at < raw.length && bytes <= WIRE - 4;) {
    const point = raw.codePointAt(at)
    const part = String.fromCodePoint(point)
    const width = point < 128 ? 1 : point < 2048 ? 2 : point < 65536 ? 3 : 4
    message += part; bytes += width; at += part.length
  }
  const targetClosed = message.includes('Target page, context or browser has been closed')
  const marker = message.indexOf('[err]')
  if (marker >= 0) message = message.slice(marker)
  if (error?.code === 'ENOENT' || message.includes("Executable doesn't exist")) return 'executable-missing'
  if (message.includes('Failed to move to new namespace') && message.includes('Operation not permitted')) return 'namespace-refused'
  if (['No usable sandbox', 'Running as root without --no-sandbox', 'Chromium sandboxing failed!'].some(literal => message.includes(literal))) return 'sandbox-refused'
  if (message.includes('error while loading shared libraries')) return 'runtime-library-missing'
  if (message.includes('chrome_crashpad_handler') && message.includes('--database is required')) return 'crashpad-database-missing'
  if (message.includes('Failed to create a ProcessSingleton')) return 'profile-lock-refused'
  if ((message.includes('pthread_create') && message.includes('Resource temporarily unavailable')) || message.includes('Cannot allocate memory')) return 'runtime-resource-refused'
  if (['EACCES', 'EPERM'].includes(error?.code) || message.includes('Permission denied')) return 'permission-refused'
  if (message.includes('Protocol error')) return 'cdp-protocol-refused'
  if (message.includes('process did exit')) {
    if (message.includes('signal=SIGTRAP')) return 'browser-process-sigtrap'
    if (message.includes('signal=SIGABRT')) return 'browser-process-sigabrt'
    if (/exitCode=1(?=[,\s]|$)/.test(message)) return 'browser-process-exit1'
  }
  if (targetClosed || message.includes('Target page, context or browser has been closed')) return 'browser-closed'
  return 'launch-unknown'
}
const hardTimer = setTimeout(() => { timedOut = true; process.stdin.destroy() }, 540000)
hardTimer.unref()

async function* commands() {
  let line = Buffer.alloc(0), count = 0
  for await (const chunk of process.stdin) {
    // Parent sends one bounded command and waits for its reply before the next.
    requireTrue(chunk.length <= WIRE)
    let start = 0
    for (let i = 0; i < chunk.length; i++) {
      if (chunk[i] !== 10) continue
      requireTrue(line.length + i - start + 1 <= WIRE && ++count <= STAGES.length)
      const bytes = Buffer.concat([line, chunk.subarray(start, i)])
      requireTrue(bytes.length > 0 && bytes[bytes.length - 1] !== 13)
      line = Buffer.alloc(0); start = i + 1
      phase = 'protocol'
      yield JSON.parse(decoder.decode(bytes))
    }
    requireTrue(line.length + chunk.length - start + 1 <= WIRE)
    line = Buffer.concat([line, chunk.subarray(start)])
  }
  requireTrue(line.length === 0 && !timedOut)
}
async function reply(value) {
  const line = JSON.stringify(value) + '\n'
  requireTrue(Buffer.byteLength(line) <= WIRE)
  await new Promise((resolve, reject) => process.stdout.write(line, error => error ? reject(error) : resolve()))
}
function observe(target) {
  target.on('pageerror', error => {
    fault = true
    if (pageFailure === null) {
      try { pageFailure = sourcePosition(error) } catch { pageFailure = { module: 0, line: 0 } }
    }
  })
  target.on('request', request => {
    if (!connection || !request.url().startsWith(connection.api_origin + '/api/')) return
    const url = new URL(request.url())
    if (checkpointDriver?.unexpectedObservation(request, url, stage, connection.graph_id)) fault = true
    if (request.method() !== 'POST' || !/\/(plan|start)(?:\/|$)/.test(url.pathname)) return
    const native = (fork || checkpointDriver) && url.pathname.startsWith('/api/native-launch/')
    const key = (native ? stage + ' ' : '') + request.method() + ' ' + url.pathname
    mutations.set(key, (mutations.get(key) || 0) + 1)
    // A duplicate plan/start is an acceptance failure, never a retry strategy.
    if (mutations.get(key) !== 1) fault = true
  })
}
async function enabled(locator) {
  await locator.waitFor({ state: 'visible', timeout: 15000 })
  // Trial performs actionability checks without dispatching a click.
  await locator.click({ trial: true, timeout: 15000 })
  requireTrue(await locator.isEnabled())
}
async function settled(target = page) {
  await target.waitForFunction(() => {
    const button = document.querySelector('.graph-refresh')
    return button && !button.disabled
  }, null, { timeout: 15000 })
  clock()
}
let exchangeId = 0, cleanupError = null, projectRevision
// The bounded body observer follows the artifact. Observe the separate
// delivery authorization by headers so it cannot displace that observer.
async function checkedDelivery(action) {
  const url = connection.api_origin + '/api/projects/binding'
  const [response] = await Promise.all([
    page.waitForResponse(reply => reply.url() === url && reply.request().method() === 'GET', { timeout: 15000 }),
    action()
  ])
  const request = response.request(), headers = response.headers()
  requireTrue(request.postData() === null && request.headers().authorization === 'Bearer ' + connection.token)
  requireTrue(response.status() === 200 && headers['x-project-revision'] === projectRevision)
  requireTrue(/^application\/json(?:\s*;|$)/i.test(headers['content-type'] || '') &&
    /^\d+$/.test(headers['content-length'] || '') && !headers['content-encoding'])
  integer(Number(headers['content-length']), 2048, 1)
}
async function exchange(target, route, method, action, cap, status = 200) {
  clock()
  const end = Math.min(Date.now() + 15000, deadline), id = ++exchangeId
  const remaining = () => {
    const value = end - Date.now()
    if (value <= 0) throw new Error('research_browser_deadline')
    return value
  }
  const bounded = task => { const time = remaining(); return within(task(), time) }
  let primary
  const cleanup = async task => {
    try { await bounded(task) } catch (error) {
      cleanupError = error
      if (!primary) throw error
    }
  }
  const url = connection.api_origin + route
  if (status === 200) await bounded(() => target.evaluate(value => globalThis.__researchBody.arm(value), { id, url, method, cap, end }))
  let stop, cancel
  const pending = new Promise((resolve, reject) => {
    cancel = reject
    const response = value => { if (value.url() === url && value.request().method() === method) { stop(); resolve(value) } }
    const timer = setTimeout(() => { stop(); reject(new Error('research_browser_deadline')) }, remaining())
    stop = () => { clearTimeout(timer); target.off('response', response) }
    target.on('response', response)
  })
  const waiting = pending.then(async response => {
    requireTrue(response.status() === status)
    if (status !== 200) return { status }
    const headers = response.headers()
    if (route === graphRoute()) {
      projectRevision = headers['x-project-revision']
      digest(projectRevision)
    } else if (route === reportRoute('download') || route.startsWith('/api/source/original/')) {
      requireTrue(headers['x-project-revision'] === projectRevision &&
        response.request().headers()['x-project-revision'] === projectRevision)
    }
    requireTrue(/^\d+$/.test(headers['content-length'] || '') && !headers['content-encoding'])
    const length = Number(headers['content-length']); integer(length, cap, 1)
    requireTrue(/^application\/json(?:\s*;|$)/i.test(headers['content-type'] || ''))
    const ready = await bounded(() => target.waitForFunction(id => {
      const state = globalThis.__researchBody.state(id)
      return state.failed || state.done ? state : false
    }, id, { timeout: remaining() }))
    let state
    try { state = await bounded(() => ready.jsonValue()) }
    catch (error) { primary = error; throw error }
    finally { await cleanup(() => ready.dispose()) }
    requireTrue(state.done && !state.failed && state.length === length)
    const body = Buffer.alloc(length)
    for (let offset = 0; offset < length;) {
      const part = await bounded(() => target.evaluate(value => globalThis.__researchBody.slice(value), { id, offset }))
      requireTrue(Buffer.byteLength(JSON.stringify(part)) <= WIRE && part.id === id && part.offset === offset
        && Array.isArray(part.bytes) && part.bytes.length === Math.min(1024, length - offset)
        && part.bytes.every(value => Number.isInteger(value) && value >= 0 && value <= 255))
      body.set(part.bytes, offset); offset += part.bytes.length
    }
    const envelope = JSON.parse(decoder.decode(body))
    requireTrue(envelope && envelope.success === true && envelope.data && typeof envelope.data === 'object')
    const raw = response.request().postData()
    if (raw !== null) requireTrue(Buffer.byteLength(raw) <= WIRE)
    const request = raw === null ? null : JSON.parse(raw)
    return { value: envelope.data, request, request_sha256: raw === null ? null : sha(raw) }
  })
  waiting.catch(() => {})
  try {
    await bounded(action)
    const result = await bounded(() => waiting)
    clock(); return result
  } catch (error) { primary = error; throw error }
  finally {
    try { stop?.(); cancel(primary) }
    catch (error) { cleanupError = error; primary ||= error; throw primary }
    finally { if (status === 200) await cleanup(() => target.evaluate(() => globalThis.__researchBody.clear())) }
  }
}
const graphRoute = () => `/api/graph/data/${connection.graph_id}`
const sourceRoute = (name, revision) => `/api/source/${name}/${connection.graph_id}${revision ? '/' + revision : ''}`
const prepRoute = method => `/api/preparation/${connection.graph_id}/${method}`
const nativeRoute = method => `/api/native-launch/${method}/${connection.graph_id}`
const reportRoute = method => `/api/connected-report/${method}/${connection.graph_id}`
function prepReference(value) { uuid(value.operation_id); digest(value.plan_sha256); return { operation_id: value.operation_id, plan_sha256: value.plan_sha256 } }
function launchReference(value) { uuid(value.request.run_id); digest(value.launch_sha256); return { launch_id: value.request.run_id, launch_sha256: value.launch_sha256 } }
function reportReference(value) { uuid(value.report_id); digest(value.plan_sha256); return { report_id: value.report_id, plan_sha256: value.plan_sha256 } }
function sourceProof() { return { source_revisions: orderedSources.map(s => s.source_revision), source_sha256: orderedSources.map(s => s.text_sha256) } }
function boundPreparation(value) {
  requireTrue(value.schema_version === 2 && value.source.source_revision === pdf.source_revision)
  requireTrue(value.sources?.length === 4 && same(value.sources.map(s => s.source_revision), sourceProof().source_revisions))
  requireTrue(same(value.sources.map(s => s.source_sha256), sourceProof().source_sha256))
  requireTrue(value.sources.every((s, i) => s.source_name === orderedSources[i].source_name))
  requireTrue(value.source.source_sha256 === orderedSources[0].text_sha256)
  if (preparation) {
    requireTrue(same(prepReference(value), prepReference(preparation)))
    if (preparation.options.twitter_to_reddit_seed_delay_rounds || preparation.options.information_bridge) requireTrue(same(value.options, preparation.options))
  }
}
function boundLaunch(value, known = launch) {
  requireTrue(same({ operation_id: value.preparation.operation_id, plan_sha256: value.preparation.plan_sha256 }, prepReference(preparation)))
  requireTrue(value.preparation.simulation_id === preparation.receipt.simulation_id && value.preparation.artifact_sha256 === preparation.receipt.artifact_sha256)
  if (known) requireTrue(same(launchReference(value), launchReference(known)))
}
function boundReport(value) {
  // V2 is the selection request; the current public report DTO remains V1.
  requireTrue(value.schema_version === 1 && same(value.binding.source_set.source_revisions, sourceProof().source_revisions))
  requireTrue(value.binding.source.source_revision === pdf.source_revision && value.binding.source.source_sha256 === orderedSources[0].text_sha256)
  requireTrue(value.binding.native.run_id === launch.request.run_id && value.binding.native.evidence_sha256 === launch.receipt.evidence_sha256)
  requireTrue(value.binding.preparation.operation_id === preparation.operation_id && value.binding.preparation.plan_sha256 === preparation.plan_sha256)
  if (report) requireTrue(same(reportReference(value), reportReference(report)))
}
async function prepareBrowser(command) {
  keys(command, ['stage', 'connection', 'profile_root'], ['sources', 'pdf', 'intake', 'layout_pdf'])
  requireTrue(!Object.hasOwn(command, 'layout_pdf') || (command.layout_pdf === true && command.intake))
  keys(command.connection, ['api_origin', 'graph_id', 'token'])
  requireTrue(/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(command.connection.api_origin))
  requireTrue(new URL(command.connection.api_origin).port && Number(new URL(command.connection.api_origin).port) <= 65535)
  requireTrue(/^[A-Za-z0-9_-]{1,128}$/.test(command.connection.graph_id))
  text(command.connection.token, 505)
  requireTrue(command.connection.token.trim() === command.connection.token && /^[\x21-\x7e]+$/.test(command.connection.token))
  checkConnectSources(command, Boolean(singlePlatform), { keys, integer, digest, uuid, text, requireTrue })
  requireTrue(process.platform === 'linux' && process.versions.node === '24.14.1' && !process.env.DEBUG && !process.env.PWDEBUG && !process.env.NODE_OPTIONS)
  for (const selector of ['NEXAWEAVE_RESEARCH_BROWSER_NODE', 'NEXAWEAVE_RESEARCH_BROWSER_CHROME']) {
    requireTrue(typeof process.env[selector] === 'string' && path.isAbsolute(process.env[selector]))
    const resolved = await realpath(process.env[selector]); await physical(resolved)
    if (selector.endsWith('_NODE')) requireTrue(resolved === await realpath(process.execPath))
  }
  await physical(command.profile_root, true)
  requireTrue((await readdir(command.profile_root)).length === 0)
  privateRoot = command.profile_root
  sessionRoot = await mkdtemp(path.join(privateRoot, 'research-')); inside(privateRoot, sessionRoot)
  const directories = ['downloads', 'home', 'cache', 'config', 'temp']
  for (const name of directories) await mkdir(path.join(sessionRoot, name), { mode: 0o700 })
  downloadRoot = path.join(sessionRoot, 'downloads')
  const environment = {}
  for (const key of ['PATH', 'LANG', 'LC_ALL', 'TZ', 'SYSTEMROOT']) if (process.env[key]) environment[key] = process.env[key]
  Object.assign(environment, { HOME: path.join(sessionRoot, 'home'), USERPROFILE: path.join(sessionRoot, 'home'), XDG_CACHE_HOME: path.join(sessionRoot, 'cache'), XDG_CONFIG_HOME: path.join(sessionRoot, 'config'), TMPDIR: path.join(sessionRoot, 'temp'), TMP: path.join(sessionRoot, 'temp'), TEMP: path.join(sessionRoot, 'temp'), BROWSER: 'none', CI: 'true' })
  connection = command.connection; sources = command.sources; pdf = command.pdf
  phase = 'browser-launch'
  const temporaryDirectory = path.join(sessionRoot, 'temp')
  await physical(temporaryDirectory, true)
  // Playwright's own automatic profile/artifacts use Node's os.tmpdir(), not
  // the env passed only to Chrome. Bind this private driver process until close.
  temporaryEnvironment = ['TMPDIR', 'TMP', 'TEMP'].map(key => ({ key, present: Object.hasOwn(process.env, key), value: process.env[key] }))
  for (const saved of temporaryEnvironment) process.env[saved.key] = temporaryDirectory
  const startupDeadline = Date.now() + 30000
  const startupRemaining = () => { const remaining = startupDeadline - Date.now(); requireTrue(remaining > 0); return remaining }
  launchStep = 'launch'; launchAttempted = true
  browser = await chromium.launch({
    executablePath: process.env.NEXAWEAVE_RESEARCH_BROWSER_CHROME,
    headless: true, chromiumSandbox: true,
    downloadsPath: downloadRoot, env: environment, timeout: 30000,
    args: ['--no-first-run', '--no-default-browser-check', '--disable-sync', '--no-startup-window'],
  })
  launchReturned = true; launchStep = 'context'
  const contextBudget = startupRemaining()
  context = await within(browser.newContext({ acceptDownloads: true }), contextBudget)
  await within(context.addInitScript(installBodyObserver), startupRemaining())
  context.setDefaultTimeout(15000); context.setDefaultNavigationTimeout(30000)
  launchStep = 'page'
  const pageBudget = Math.min(15000, startupRemaining())
  page = await within(context.newPage(), pageBudget); observe(page)
  phase = 'page-load'
  await page.goto(FRONTEND + '/research', { waitUntil: 'domcontentloaded' })
  await page.locator('#workbench-language').selectOption('en')
}
async function connectForm(target, token = connection.token, expectedStatus = 200) {
  phase = 'graph-connect'
  await target.locator('#api-origin').fill(connection.api_origin)
  await target.locator('#graph-id').fill(connection.graph_id)
  await target.locator('#bearer-token').fill(token)
  let received
  if (expectedStatus === 403) {
    const end = Date.now() + 15000
    requireTrue(stage === 'pdf-read-after-restart' && new URL(target.url()).origin === 'http://localhost:4317')
    const waiting = target.waitForEvent('requestfailed', {
      predicate: request => request.url() === connection.api_origin + graphRoute() && request.method() === 'GET',
      timeout: 15000,
    }).then(request => ({ request }), error => ({ error }))
    await within(target.locator('.connection-form button[type=submit]').click(), end - Date.now())
    const failed = await within(waiting, end - Date.now())
    if (failed.error) throw failed.error
    requireTrue(Boolean(failed.request.failure()?.errorText)); received = { request_failed: true }
  } else {
    received = await exchange(target, graphRoute(), 'GET', () => target.locator('.connection-form button[type=submit]').click(), 2098176, expectedStatus)
  }
  await target.waitForFunction(() => document.querySelector('#bearer-token')?.value === '', null, { timeout: 15000 })
  requireTrue(await target.locator('#bearer-token').inputValue() === '')
  if (expectedStatus === 200) {
    await settled(target)
    requireTrue(received.value.graph_id === connection.graph_id)
  } else {
    await target.locator('.connection-form button[type=submit]').waitFor({ state: 'visible' })
    requireTrue(await target.locator('.graph-refresh').count() === 0)
    if (expectedStatus === 403) await enabled(target.locator('.connection-form button[type=submit]'))
  }
  return received
}
async function hashDownload(download, name, cap) {
  requireTrue(await download.failure() === null)
  const saved = path.join(downloadRoot, name); inside(downloadRoot, saved)
  await download.saveAs(saved)
  await physical(saved)
  const file = await open(saved, 'r')
  try {
    const before = await file.stat(); requireTrue(before.isFile()); integer(before.size, cap, 1)
    const hashing = createHash('sha256'), buffer = Buffer.alloc(32768); let total = 0
    while (true) {
      const { bytesRead } = await file.read(buffer, 0, Math.min(buffer.length, cap + 1 - total), null)
      if (bytesRead === 0) break
      total += bytesRead; requireTrue(total <= cap); hashing.update(buffer.subarray(0, bytesRead))
    }
    const after = await file.stat(); requireTrue(total === before.size && after.size === before.size && after.mtimeMs === before.mtimeMs && after.ino === before.ino)
    return { size: total, sha256: hashing.digest('hex') }
  } finally { await file.close(); await download.delete() }
}
const readPdf = () => readOriginalPdf({ page, pdf, stage, setPhase: value => { phase = value },
  exchange, sourceRoute, enabled, hashDownload, requireTrue, checkedDelivery })

async function inspectSelectedSource(layoutPdf) {
  const prior = orderedSources ? sourceProof() : null
  phase = 'source-catalog'
  const catalog = await exchange(page, sourceRoute('library'), 'GET', () => page.locator('.source-library > .source-actions button').first().click(), 4195328)
  requireTrue(Array.isArray(catalog.value.sources) && catalog.value.sources.length >= 4 && catalog.value.sources.length <= 20 && catalog.value.has_more === false)
  for (const item of catalog.value.sources) {
    const expected = sources.find(s => s.source_revision === item.source_revision)
    if (expected) requireTrue(item.source_name === expected.source_name)
    uuid(item.source_revision); digest(item.text_sha256); uuid(item.project_id)
  }
  requireTrue(new Set(catalog.value.sources.map(s => s.source_revision)).size === catalog.value.sources.length && new Set(catalog.value.sources.map(s => s.project_id)).size === 1)
  // The real library also contains the seed. Retain every catalog/UI row while
  // deriving only the explicitly supplied four-document preparation selection.
  const selectedSources = catalog.value.sources.filter(s => sources.some(expected => expected.source_revision === s.source_revision))
  requireTrue(selectedSources.length === 4 && sources.every(expected => selectedSources.some(s => s.source_revision === expected.source_revision)))
  orderedSources = [selectedSources.find(s => s.source_revision === pdf.source_revision), ...selectedSources.filter(s => s.source_revision !== pdf.source_revision)]
  if (prior) requireTrue(same(sourceProof(), prior))
  phase = 'source-inspect'
  const item = page.locator('.source-list > li').filter({ hasText: pdf.source_revision })
  await item.waitFor({ state: 'visible', timeout: 15000 })
  requireTrue(await item.count() === 1)
  await enabled(item.locator('button').first())
  const inspected = await exchange(page, sourceRoute('item', pdf.source_revision), 'GET', () => item.locator('button').first().click(), 4195328)
  requireTrue(inspected.value.source.source_revision === pdf.source_revision && inspected.value.source.text_sha256 === orderedSources[0].text_sha256)
  await enabled(page.locator('.preparation-workbench .review'))
  if (layoutPdf) return inspectPdfPages({ page, item: inspected.value, revision: pdf.source_revision, sha, requireTrue })
}
async function connect(command) {
  await prepareBrowser(command); await connectForm(page)
  let intakeProof = {}
  if (command.intake) {
    const intake = await retainBrowserFiles(command, { page, exchange, sourceRoute, enabled, physical, sha, uuid, digest, requireTrue })
    sources = intake.sources; pdf = intake.pdf; intakeProof = { intake_receipts: intake.receipts }
  }
  const layout = await inspectSelectedSource(command.layout_pdf)
  if (layout) intakeProof.layout_pdf = layout
  const original = await readPdf()
  return { reference: { display_graph_id: connection.graph_id, project_id: orderedSources[0].project_id, source_revisions: sourceProof().source_revisions }, proof: { ...sourceProof(), ...intakeProof, token_cleared: true, pdf: original } }
}
function commandRequest(command, required = false) {
  keys(command, ['stage'], ['request'])
  if (required) requireTrue(command.request && Object.getPrototypeOf(command.request) === Object.prototype)
  else requireTrue(command.request === undefined || command.request === null)
  return command.request
}
async function preparationPlan(command) {
  const request = commandRequest(command, true)
  keys(request, ['schema_version', 'operation_id', 'source_revision', 'source_revisions', 'options']); uuid(request.operation_id)
  const { options, source_revision, source_revisions } = request
  requireTrue(request.schema_version === 2 && source_revision === pdf.source_revision && same(source_revisions, sourceProof().source_revisions))
  const bridge = validateBridgeOptions(options, { ordinaryPaired: !singlePlatform && !fork && !paired && !redditCheckpoint,
    redditCheckpoint, keys, requireTrue, same })
  const { max_agents, seed, max_rounds, simulation_requirement, platforms, types } = options
  integer(max_agents, 100, 1); integer(seed, 4294967295); integer(max_rounds, 24, 1); text(simulation_requirement, 32768)
  requireTrue([['twitter'], ['reddit'], ['twitter', 'reddit']].some(p => same(p, platforms)))
  requireTrue(types === null || Array.isArray(types) && types.length > 0 && types.length <= 50 && new Set(types).size === types.length)
  const scope = page.locator('.preparation-workbench')
  const extras = source_revisions.slice(1)
  const choices = await scope.locator('.preparation-source-checkbox').evaluateAll(nodes => nodes.map(n => ({ revision: n.value, checked: n.checked })))
  requireTrue(extras.length === 3 && new Set(extras).size === 3 && choices.every(choice => !choice.checked))
  requireTrue(same(choices.filter(choice => extras.includes(choice.revision)).map(choice => choice.revision), extras))
  for (const revision of extras) await scope.locator(`.preparation-source-checkbox[value="${revision}"]`).check()
  requireTrue(same(await scope.locator('.preparation-source-checkbox:checked').evaluateAll(nodes => nodes.map(n => n.value)), extras))
  if (types !== null) for (const label of types) {
    requireTrue(/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(label))
    await scope.locator(`.type-choices input[value="${label}"]`).check()
  }
  for (const [field, value] of Object.entries({ maximum: max_agents, seed, rounds: max_rounds })) {
    await scope.locator('#preparation-' + field).fill(String(value))
  }
  await (checkpointDriver?.prepareForm ?? suggestPlatforms)({ scope, options, singlePlatform, requireTrue, same })
  if (bridge) await fillSeedBridge(scope, requireTrue, options.information_bridge)
  const { request: sent, value, request_sha256 } = await exchange(
    page, prepRoute('plan'), 'POST', () => scope.locator('.review').click(), 263168)
  requireTrue(sent.schema_version === 2 && sent.source_revision === source_revision &&
    same(sent.source_revisions, source_revisions) && same(sent.options, options))
  checkpointDriver?.verifyOptions?.(value, options, same, requireTrue)
  requireTrue(value.state === 'planned'); boundPreparation(value)
  if (bridge) requireTrue(same(value.options, options))
  await enabled(scope.locator('.start')); preparation = value
  if (bridge) await readSeedBridge(scope, value, requireTrue)
  return { reference: prepReference(preparation), proof: { ...sourceProof(), request_sha256, planned: true } }
}
async function preparationStart(command) {
  commandRequest(command)
  const observed = await exchange(page, prepRoute('start'), 'POST', () => page.locator('.preparation-workbench .start').click(), 263168)
  requireTrue(same(prepReference(observed.value), prepReference(preparation))); boundPreparation(observed.value)
  requireTrue(!['failed', 'cancelled', 'uncertain'].includes(observed.value.state)); preparation = observed.value
  await enabled(page.locator('.preparation-workbench .refresh'))
  return { reference: prepReference(preparation), proof: { dispatches: 1, state: preparation.state } }
}
async function preparationReady(command) {
  commandRequest(command)
  const observed = await exchange(page, prepRoute('status'), 'POST', () => page.locator('.preparation-workbench .refresh').click(), 263168)
  boundPreparation(observed.value); requireTrue(observed.value.state === 'ready' && observed.value.receipt)
  preparation = observed.value; digest(preparation.receipt.artifact_sha256)
  await readSeedBridge(page.locator('.preparation-workbench'), preparation, requireTrue)
  const route = prepRoute('profiles')
  if (!singlePlatform) await inspectPreparedProfiles({ page, preparation, route, url: connection.api_origin + route, exchange, enabled, requireTrue, same, sha })
  const configRoute = prepRoute('configuration')
  await inspectReadyConfiguration({ page, preparation, route: configRoute, url: connection.api_origin + configRoute,
    graph: connection.graph_id, project: orderedSources[0].project_id, singlePlatform, paired, exchange, enabled, requireTrue, keys, same, sha })
  await enabled(page.locator(fork || checkpointDriver ? '.native-launch .review-capture' : '.native-launch .review'))
  return { reference: { ...prepReference(preparation), simulation_id: preparation.receipt.simulation_id, artifact_sha256: preparation.receipt.artifact_sha256 }, proof: sourceProof() }
}
async function reportStart(command) {
  const request = commandRequest(command, true)
  keys(request, ['schema_version', 'report_id', 'launch_id', 'launch_sha256', 'requirement', 'output_language', 'native_windows', 'source_revisions']); uuid(request.report_id)
  requireTrue(request.schema_version === 2 && request.launch_id === launch.request.run_id && request.launch_sha256 === launch.launch_sha256 && same(request.source_revisions, sourceProof().source_revisions))
  text(request.requirement, 16000); requireTrue(['en', 'zh', 'ms'].includes(request.output_language))
  const scope = page.locator('.connected-reports')
  await scope.locator('#report-requirement').fill(request.requirement)
  await scope.locator('#report-output-language').selectOption(request.output_language)
  if (request.native_windows !== null) {
    requireTrue(Array.isArray(request.native_windows) && request.native_windows.length > 0 && request.native_windows.length <= 2)
    requireTrue(new Set(request.native_windows.map(w => w.platform)).size === request.native_windows.length)
    for (const window of request.native_windows) { keys(window, ['platform', 'offset', 'count']); requireTrue(launch.request.platforms.includes(window.platform)); integer(window.offset, 9999); integer(window.count, 1000, 1); requireTrue(window.offset + window.count <= 10000) }
    await scope.locator('#report-coverage').selectOption('selected')
    for (const platform of launch.request.platforms) {
      const row = scope.locator('.window').filter({ has: page.locator(`#report-offset-${platform}`) })
      const window = request.native_windows.find(w => w.platform === platform)
      await row.locator('input[type=checkbox]').setChecked(!!window)
      if (window) { await row.locator(`#report-offset-${platform}`).fill(String(window.offset)); await row.locator(`#report-count-${platform}`).fill(String(window.count)) }
    }
  } else await scope.locator('#report-coverage').selectOption('complete')
  const planned = await exchange(page, reportRoute('plan'), 'POST', () => scope.locator('.report-review').click(), 262272)
  boundReport(planned.value); requireTrue(planned.value.state === 'planned')
  for (const key of ['schema_version', 'launch_id', 'launch_sha256', 'requirement', 'output_language', 'native_windows', 'source_revisions']) requireTrue(same(planned.request[key], request[key]))
  report = planned.value; await enabled(scope.locator('.report-start'))
  const started = await exchange(page, reportRoute('start'), 'POST', () => scope.locator('.report-start').click(), 262272)
  boundReport(started.value); requireTrue(!['failed', 'cancelled', 'uncertain'].includes(started.value.state)); report = started.value
  await enabled(scope.locator('.report-refresh'))
  return { reference: reportReference(report), proof: { ...sourceProof(), native_evidence_sha256: launch.receipt.evidence_sha256, dispatches: 1 } }
}
async function reportDownload(kind, expected) {
  const scope = page.locator('.connected-reports')
  await scope.locator('.download-controls select').first().selectOption(kind)
  const observed = await exchange(page, reportRoute('download'), 'POST', () => scope.locator('.report-download').click(), 4194304)
  const artifact = observed.value.artifact
  requireTrue(observed.value.report_id === report.report_id && observed.value.plan_sha256 === report.plan_sha256 && artifact.name === expected.name && artifact.sha256 === expected.sha256)
  const save = scope.locator('.report-save')
  await enabled(save)
  requireTrue(await save.getAttribute('href') === '#' && await save.getAttribute('download') === expected.name)
  const waiting = page.waitForEvent('download', { timeout: 15000 }).then(download => ({ download }), () => ({ failed: true }))
  const fresh = await exchange(page, reportRoute('download'), 'POST', () => checkedDelivery(() => save.click()), 4194304)
  requireTrue(fresh.request_sha256 === observed.request_sha256 && same(fresh.value, observed.value))
  const received = await waiting; requireTrue(!received.failed)
  const downloaded = await hashDownload(received.download, kind + '-verified.bin', 2097152)
  requireTrue(downloaded.size === expected.size && downloaded.sha256 === expected.sha256)
  return downloaded
}
async function reportRead(command) {
  commandRequest(command)
  const scope = page.locator('.connected-reports')
  const refreshed = await exchange(page, reportRoute('status'), 'POST', () => scope.locator('.report-refresh').click(), 262272)
  boundReport(refreshed.value); requireTrue(refreshed.value.state === 'completed' && refreshed.value.receipt && refreshed.value.manifest)
  report = refreshed.value; digest(report.receipt_sha256)
  await enabled(scope.locator('.report-read'))
  const read = await exchange(page, reportRoute('read'), 'POST', () => scope.locator('.report-read').click(), 4194304)
  boundReport(read.value.report); requireTrue(read.value.report.receipt_sha256 === report.receipt_sha256)
  await scope.locator('.narrative').waitFor({ state: 'visible' })
  const reportFile = report.manifest.files.find(f => f.name === 'full_report.md')
  const nativeFile = report.manifest.files.find(f => f.name === 'native_evidence.json')
  requireTrue(reportFile && nativeFile)
  requireTrue(sha(Buffer.from(read.value.content, 'utf8')) === reportFile.sha256)
  const narrative = await reportDownload('report', reportFile)
  const native = await reportDownload('native_evidence', nativeFile)
  return { reference: { ...reportReference(report), receipt_sha256: report.receipt_sha256 }, proof: { ...sourceProof(), native_evidence_sha256: launch.receipt.evidence_sha256, report_download: narrative, native_evidence_download: native } }
}
async function checkTwoHop(graph, [start, , end]) {
  const overview = page.locator('.graph-overview details').first()
  if (await overview.getAttribute('open') === null) await overview.locator('summary').first().click()
  await overview.locator('input[value=nodes]').check()
  let at = 0
  async function pick(id, name) {
    const index = graph.nodes.findIndex(node => node.uuid === id)
    requireTrue(index >= 0)
    const target = Math.floor(index / 10)
    while (at !== target) {
      clock()
      const forward = at < target
      await overview.locator('nav button').nth(forward ? 1 : 0).click()
      at += forward ? 1 : -1
    }
    await overview.locator('li').filter({ has: page.getByText(id, { exact: true }) }).getByText(name, { exact: true }).click()
  }
  const panel = page.locator('.two-hop-research')
  async function read(from, to) {
    await pick(from, 'Use as start')
    await pick(to, 'Use as destination')
    const { value, request } = await exchange(page, '/api/graph/two-hop/' + graph.graph_id, 'POST',
      () => panel.locator('button[type=submit]').click(), 262144)
    requireTrue(request.source_node_id === from && request.target_node_id === to)
    return value
  }

  const found = await read(start, end)
  const hops = panel.locator('.hops > li')
  await hops.nth(1).waitFor()
  requireTrue(same(await hops.locator('p.retained-text').allTextContents(), found.path.hops.map(hop => hop.fact)))
  for (const [index, hop] of found.path.hops.entries()) {
    const row = hops.nth(index)
    await row.locator('summary').click()
    requireTrue(same(await row.locator('.citation-source dd:first-of-type').allTextContents(), hop.evidence_ids))
  }
  await panel.locator('button[type=button]').click()
  const reverse = await read(end, start)
  const scan = 'Edges scanned: ' + reverse.scope_coverage.scanned + '.'
  await panel.getByRole('status').filter({ hasText: 'bounded scan.' }).filter({ hasText: scan }).waitFor()
  requireTrue(reverse.path === null && await hops.count() === 0)
}

async function pdfAfterRestart(command) {
  const { nodes, edges, layout_pdf } = commandRequest(command, true)
  const invalid = connection.token === 'research-browser-invalid' ? 'research-browser-invalid-2' : 'research-browser-invalid'
  const restart = await runResearchBrowserRestart({
    page, context, pdfRevision: pdf.source_revision, layoutPdf: layout_pdf, notes: orderedSources.find(source => source.source_name === 'notes.md'),
    connect: (target, status) => connectForm(target, status === 401 ? invalid : undefined, status),
    readPdf, readItem: (revision, action) => exchange(page, sourceRoute('item', revision), 'GET', action, 4195328),
    observe, enabled, sha, requireTrue, setPhase: value => { phase = value },
    afterConnect: graph => inspectDossierSupport({ page, graph: { ...graph, edges: graph.edges.filter(edge => !edges.includes(edge.uuid)) },
      sourceRoute, exchange, enabled, requireTrue, sha }),
    afterRestart: graph => checkTwoHop(graph, nodes),
  })
  return { reference: restart.reference, proof: { ...restart.proof, dossier_support_review: true, two_hop: true } }
}
async function cleanup() {
  if (closing) return closing
  closing = (async () => {
    const errors = [], cleanupDeadline = Date.now() + 15000
    const remaining = () => Math.max(1, cleanupDeadline - Date.now())
    try {
      // Reserve browser-close time inside the SAME overall 15-second budget.
      // A context error must never skip the independent browser close attempt.
      if (context) {
        try { await within(context.close(), Math.min(5000, remaining())); context = null }
        catch (error) { errors.push(new Error('research_browser_context_close_failed', { cause: error })) }
      }
      if (browser) {
        try { await within(browser.close(), Math.max(1, Math.min(8000, remaining() - 2000))); browser = null }
        catch (error) { errors.push(new Error('research_browser_browser_close_failed', { cause: error })) }
      }
      // Launch rejection without a returned handle cannot prove Chrome closure.
      // Preserve its private files for the parent's existing owned-tree cleanup.
      if (launchAttempted && !launchReturned) errors.push(new Error('research_browser_launch_closure_unconfirmed'))
      if (!errors.length && !context && !browser && sessionRoot) {
        try {
          requireTrue(Date.now() < cleanupDeadline)
          await within((async () => {
            await physical(privateRoot, true); await physical(sessionRoot, true); inside(privateRoot, sessionRoot)
            await rm(sessionRoot, { recursive: true, force: false })
          })(), Math.max(1, remaining() - 1000))
          sessionRoot = null
        } catch (error) { errors.push(new Error('research_browser_private_cleanup_failed', { cause: error })) }
      }
    } finally {
      if (temporaryEnvironment) {
        for (const saved of temporaryEnvironment) {
          try { if (saved.present) process.env[saved.key] = saved.value; else delete process.env[saved.key] }
          catch (error) { errors.push(new Error('research_browser_temp_restore_failed', { cause: error })) }
        }
        temporaryEnvironment = null
      }
      connection = null
    }
    // Keep ordered primary/secondary errors internally; protocol emits only its
    // existing stable cleanup error and the separate primary stage failure.
    if (errors.length) throw new AggregateError(errors, 'research_browser_cleanup_failed')
    requireTrue(!context && !browser && !sessionRoot && Date.now() < cleanupDeadline)
    return { reference: {}, proof: { context_closed: true, browser_closed: true, private_tree_removed: true } }
  })()
  return closing
}
const ONTOLOGY_EVENT_LIMIT = 64
const ONTOLOGY_STAGE_BYTES = 2 * 1024 * 1024
const runOntologyStage = handler => async command => {
  const binding = { page, origin: connection.api_origin, graph: connection.graph_id, source: orderedSources[0] }
  const requests = new Map()
  let requestEvents = 0, responses = 0, bytes = 0, overLimit = false
  const onRequest = request => {
    if (!request.url().startsWith(binding.origin + '/api/')) return
    if (++requestEvents > ONTOLOGY_EVENT_LIMIT) {
      overLimit = true
      return
    }
    const key = request.method() + ' ' + new URL(request.url()).pathname
    requests.set(key, (requests.get(key) || 0) + 1)
  }
  const onResponse = response => {
    if (!response.url().startsWith(binding.origin + '/api/')) return
    responses++
    const size = response.headers()['content-length']
    if (/^\d+$/.test(size || '')) bytes += Number(size)
    if (responses > ONTOLOGY_EVENT_LIMIT || bytes > ONTOLOGY_STAGE_BYTES) overLimit = true
  }
  const count = (method, path) => requests.get(method + ' ' + path) || 0
  const timeout = () => {
    requireTrue(!overLimit)
    clock()
    return Math.max(1, Math.min(15000, deadline - Date.now()))
  }
  binding.page.on('request', onRequest)
  binding.page.on('response', onResponse)
  try {
    const request = commandRequest(command, true)
    requireTrue(request.source_revision === binding.source.source_revision)
    const result = await handler({ ...binding, request, count, timeout })
    timeout()
    return result
  } finally {
    binding.page.off('response', onResponse)
    binding.page.off('request', onRequest)
  }
}
const ontology = ontologyStages({
  run: runOntologyStage, exchange,
  reconnect: () => connectForm(page),
  restoreSource: inspectSelectedSource,
  requireTrue, same, keys, uuid, digest, integer,
})
const checkpointDriver = paired || redditCheckpoint
  ? await import(`./research-browser-${paired ? 'paired' : 'reddit'}-checkpoint.mjs`) : null
const native = (checkpointDriver?.pairedCheckpointStages ?? checkpointDriver?.redditStages ?? nativeStages)({
  reconnect: () => connectForm(page),
  fork, singlePlatform, wire: WIRE, commandRequest, keys, uuid, digest, same, requireTrue, enabled,
  exchange, nativeRoute, prepReference, launchReference, sourceProof, boundLaunch,
  state: () => ({ page, preparation, launch, origin: connection.api_origin, graph: connection.graph_id }),
  setLaunch: value => { launch = value },
})
const handlers = { connect, ...ontology, ...native, 'preparation-plan': preparationPlan, 'preparation-start': preparationStart, 'preparation-ready': preparationReady, 'report-start': reportStart, 'report-read': reportRead, 'pdf-read-after-restart': pdfAfterRestart, close: async command => { commandRequest(command); return cleanup() } }
try {
  for await (const command of commands()) {
    stage = STAGES[index] || 'protocol'; phase = stage === 'close' ? 'close' : 'protocol'
    requireTrue(command?.stage === stage); clock()
    const result = await handlers[stage](command)
    clock(); await reply({ stage, ok: true, ...result }); index++
    if (stage === 'close') break
  }
  requireTrue(index === STAGES.length)
} catch (error) {
  process.exitCode = 1
  const failure = { stage, ok: false, error: 'research_browser_failed', phase }
  if (phase === 'browser-launch') failure.launch_error = launchError(error)
  else { try { failure.location = failureLocation(error) } catch { /* keep the primary failure */ } }
  try { await reply(failure) } catch { /* stdout unavailable */ }
} finally {
  clearTimeout(hardTimer)
  try { await cleanup() } catch { process.exitCode = 1; try { await reply({ stage: 'close', ok: false, error: 'research_browser_cleanup_failed', phase: 'close' }) } catch { /* stdout unavailable */ } }
  process.stdin.destroy()
}
