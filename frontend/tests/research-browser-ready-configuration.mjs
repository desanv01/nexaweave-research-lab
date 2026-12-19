// The guarded driver owns the browser, authenticated exchanges and time budget.
import { createHash } from 'node:crypto'
const scopeKeys = ['schema_version', 'workspace_id', 'project_id', 'graph_id', 'run_id', 'branch_id', 'layer']
const timeFields = ['total_simulation_hours', 'minutes_per_round', 'agents_per_hour_min', 'agents_per_hour_max']
const periods = ['peak', 'off_peak', 'morning', 'work']
const platformFields = ['viral_threshold', 'recency_weight', 'popularity_weight', 'relevance_weight', 'echo_chamber_strength']
const platformNames = { twitter: 'Twitter', reddit: 'Reddit' }

export function browserMode(args) {
  if (args.length > 1 || (args.length && !['--twitter-only', '--reddit-only', '--twitter-fork', '--twitter-checkpoint', '--paired-checkpoint', '--reddit-checkpoint'].includes(args[0]))) {
    throw new Error('research_browser_mode_refused')
  }
  if (args[0] === '--reddit-checkpoint') return { redditCheckpoint: true, singlePlatform: 'reddit',
    stages: ['connect', 'ontology-review', 'ontology-plan', 'ontology-execute', 'ontology-recover',
      'preparation-plan', 'preparation-start', 'preparation-ready',
      'reddit-capture-review', 'reddit-capture-start', 'reddit-capture-ready',
      'reddit-continue-review', 'reddit-continue-start', 'reddit-continue-ready', 'reddit-inspect', 'reddit-inspect-next', 'close'] }
  if (args[0] === '--paired-checkpoint') return { paired: true, singlePlatform: null,
    stages: ['connect', 'ontology-review', 'ontology-plan', 'ontology-execute', 'ontology-recover',
      'preparation-plan', 'preparation-start', 'preparation-ready',
      'paired-capture-review', 'paired-capture-start', 'paired-capture-ready',
      'paired-continue-review', 'paired-continue-start', 'paired-continue-ready',
      'paired-inspect-twitter', 'paired-inspect-reddit', 'close'] }
  const fork = args[0] === '--twitter-checkpoint' ? 'continue' : args[0] === '--twitter-fork'
  const singlePlatform = fork ? 'twitter' : args.length ? args[0].slice(2, -5) : null
  const stages = ['connect', 'ontology-review', 'ontology-plan', 'ontology-execute', 'ontology-recover',
    'preparation-plan', 'preparation-start', 'preparation-ready', 'native-start', 'native-ready']
  if (!singlePlatform) stages.push('report-start', 'report-read', 'pdf-read-after-restart')
  if (fork) stages.push('native-fork-review', 'native-fork-start', 'native-fork-ready')
  stages.push('close')
  return fork ? { stages, singlePlatform, fork } : { stages, singlePlatform }
}

export async function suggestPlatforms({ scope, options, singlePlatform, requireTrue, same }) {
  const platforms = singlePlatform ? [singlePlatform] : ['twitter', 'reddit']
  requireTrue(same(options.platforms, platforms))
  const twitter = scope.getByLabel('Twitter', { exact: true })
  const reddit = scope.getByLabel('Reddit', { exact: true })
  const startOnTwitter = singlePlatform !== 'twitter'
  await twitter.setChecked(startOnTwitter)
  await reddit.setChecked(!startOnTwitter)
  requireTrue(await twitter.isChecked() === startOnTwitter && await reddit.isChecked() === !startOnTwitter)
  await scope.locator('#preparation-requirement').fill(options.simulation_requirement)
  await scope.locator('.suggest').click()
  requireTrue(await twitter.isChecked() === platforms.includes('twitter') &&
    await reddit.isChecked() === platforms.includes('reddit'))
  requireTrue(await scope.locator('.plan').count() === 0)
}

const bridgeKeys = ['twitter_to_reddit_seed_index', 'twitter_to_reddit_seed_delay_rounds']
export function validateBridgeOptions(options, { ordinaryPaired, redditCheckpoint, keys, requireTrue, same }) {
  const bridge = bridgeKeys.some(key => Object.hasOwn(options, key))
  const controlled = options.information_bridge
  if (!redditCheckpoint) {
    keys(options, ['types', 'max_agents', 'seed', 'platforms', 'max_rounds', 'simulation_requirement',
      ...(bridge ? bridgeKeys : []), ...(controlled ? ['information_bridge'] : [])])
  }
  if (bridge) requireTrue(ordinaryPaired && same(options.platforms, ['twitter', 'reddit']) && options.max_rounds === 2 &&
    options[bridgeKeys[0]] === 2 && options[bridgeKeys[1]] === 1)
  if (controlled) requireTrue(!bridge && ordinaryPaired && options.max_rounds === 2 &&
    same(options.platforms, ['twitter', 'reddit']) && same(controlled, { source: 'twitter',
      distribution: 'shared', seed_index: 2, enabled: true, delay_rounds: 1, transform: 'verbatim' }))
  return bridge || Boolean(controlled)
}
export async function fillSeedBridge(scope, requireTrue, controlled) {
  const toggle = scope.locator(controlled ? '#preparation-bridge' : '#preparation-seed-transfer')
  requireTrue(await toggle.isVisible() && !(await toggle.isChecked()))
  await toggle.check()
  if (controlled) await scope.locator('#bridge-enabled').check()
  const ordinal = scope.locator('#preparation-seed-ordinal'), delay = scope.locator('#preparation-seed-delay')
  requireTrue(await ordinal.isVisible() && await delay.isVisible() && await delay.inputValue() === '0')
  await ordinal.fill('3')
  await delay.fill('1')
}
export async function readSeedBridge(scope, { options, state }, requireTrue) {
  if (!Object.hasOwn(options, bridgeKeys[1]) && !options.information_bridge) return
  const record = scope.locator('.plan')
  if (state === 'ready') await record.locator('.ready').waitFor({ state: 'visible', timeout: 15000 })
  if (options.information_bridge) {
    const policy = record.locator('.frozen-bridge')
    await policy.waitFor({ state: 'visible', timeout: 15000 })
    requireTrue((await policy.innerText()).includes('Twitter → Reddit'))
    return
  }
  const frozen = record.locator('.frozen-seed-transfer')
  await frozen.waitFor({ state: 'visible', timeout: 15000 })
  requireTrue((await frozen.locator('dd').first().innerText()) === String(options[bridgeKeys[0]] + 1) &&
    await frozen.locator('.seed-delay').innerText() === String(options[bridgeKeys[1]]))
}

export async function inspectReadyConfiguration({
  page, preparation, route, url, graph, project, singlePlatform, paired, exchange, enabled, requireTrue, keys, same, sha
}) {
  const panel = page.locator('.preparation-workbench .prepared-configuration')
  const button = panel.locator('button.inspect-configuration')
  const result = panel.locator('.prepared-configuration-result')
  let requests = 0
  const observe = request => {
    if (request.url() === url && request.method() === 'POST') requests++
  }
  page.on('request', observe)
  try {
    await enabled(button)
    requireTrue(requests === 0 && await result.count() === 0)
    const observed = await exchange(page, route, 'POST', () => button.click(), 263168)
    const request = {
      schema_version: 1, operation_id: preparation.operation_id, plan_sha256: preparation.plan_sha256,
      source_revision: preparation.source.source_revision, artifact_sha256: preparation.receipt.artifact_sha256
    }
    const value = observed.value
    keys(observed.request, Object.keys(request))
    keys(value, [...Object.keys(request), 'display_graph_id', 'scope', 'project_revision', 'goal',
      'time_activity', 'hot_topics', 'hot_topics_omitted', 'platform_controls', 'effective_controls',
      ...(preparation.options.information_bridge ? ['bridge_preview'] : [])])
    keys(value.scope, scopeKeys)
    requireTrue(Object.keys(request).every(key => observed.request[key] === request[key] && value[key] === request[key]))
    requireTrue(request.source_revision === preparation.sources[0].source_revision &&
      value.display_graph_id === graph && value.display_graph_id === preparation.display_graph_id &&
      value.scope.project_id === project && scopeKeys.every(key => value.scope[key] === preparation.scope[key]) &&
      value.project_revision === preparation.project_revision && value.goal === preparation.options.simulation_requirement)

    const effective = value.effective_controls
    keys(effective, ['platforms', 'seed', 'max_rounds'])
    const platforms = singlePlatform ? [singlePlatform] : ['twitter', 'reddit']
    requireTrue(same(effective.platforms, platforms) && same(effective.platforms, preparation.options.platforms) &&
      effective.seed === preparation.options.seed &&
      (paired ? [2, 3].includes(effective.max_rounds)
        : effective.max_rounds === (Object.hasOwn(preparation.options, bridgeKeys[1]) || preparation.options.information_bridge ? 2 : 1)) &&
      effective.max_rounds === preparation.options.max_rounds)

    const activity = value.time_activity
    const controls = value.platform_controls
    const omitted = value.hot_topics_omitted
    const unavailable = 'No saved proposal is available.'
    const notes = []
    if (activity === null) notes.push(unavailable)
    if (omitted === null) notes.push(unavailable)
    else if (omitted > 0) notes.push(`Additional topics omitted (${omitted}).`)
    else if (!value.hot_topics.length) notes.push('None')
    if (controls === null) notes.push(unavailable)
    const expected = {
      goal: value.goal,
      effective: [platforms.map(platform => platformNames[platform]).join(', '), String(effective.seed), String(effective.max_rounds)],
      time: activity === null ? [] : [
        ...timeFields.map(key => String(activity[key])),
        ...periods.flatMap(period => [
          activity[period + '_hours'].join(', ') || 'None', String(activity[period + '_activity_multiplier'])
        ])
      ],
      topics: value.hot_topics,
      platforms: (controls ?? []).map(control => ({
        platform: control.platform, values: platformFields.map(key => String(control[key]))
      })),
      notes
    }
    await panel.locator('.feedback').filter({ hasText: /^Saved configuration loaded\.$/ }).waitFor({ state: 'visible', timeout: 15000 })
    await result.waitFor({ state: 'visible', timeout: 15000 })
    if (preparation.options.information_bridge) {
      const preview = value.bridge_preview
      requireTrue(preview.index === 2 && preview.total === 5 && preview.content === 'Repeated seed 猫 😀' &&
        await result.locator('.bridge-preview blockquote').textContent() === preview.content &&
        (await result.locator('.bridge-preview figcaption').textContent()).includes(preparation.actors[preview.actor_id].name))
    }
    // Return a digest instead of moving generated text over the browser wire.
    const rendered = await result.evaluate(async node => {
      const text = selector => node.querySelector(selector)?.textContent ?? null
      const list = (root, selector) => [...root.querySelectorAll(selector)].map(item => item.textContent)
      const snapshot = {
        goal: text('.configuration-goal'),
        effective: list(node, '.effective-controls dd'),
        time: list(node, '.proposed-time-activity dd'),
        topics: list(node, '.proposed-hot-topics > li'),
        platforms: [...node.querySelectorAll('.proposed-platform-controls')].map(item => ({
          platform: item.dataset.platform, values: list(item, 'dd')
        })),
        notes: list(node, ':scope > p')
      }
      const bytes = new TextEncoder().encode(JSON.stringify(snapshot))
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
      return Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('')
    })
    requireTrue(requests === 1 && rendered === sha(JSON.stringify(expected)))
  } finally {
    page.off('request', observe)
  }
}


export function nativeStages({
  fork, singlePlatform, wire, commandRequest, keys, uuid, digest, same, requireTrue, enabled,
  exchange, nativeRoute, prepReference, launchReference, sourceProof, boundLaunch, state, setLaunch,
}) {
  let child = null
  const continuing = fork === 'continue'

  function controls(page, value) {
    const refresh = page.locator('#native-refresh-' + value.request.run_id)
    const article = page.locator('.native-launch article.plan').filter({ has: refresh })
    return { refresh, article }
  }

  function requireComplete(value) {
    requireTrue(value.state === 'completed' && value.receipt?.outcome === 'completed')
    digest(value.receipt.evidence_sha256)
  }

  async function nativeStart(command) {
    const request = commandRequest(command, true)
    const { page, preparation } = state()
    keys(request, ['schema_version', 'launch_id', 'preparation']); uuid(request.launch_id)
    requireTrue(request.schema_version === 1 && same(request.preparation, prepReference(preparation)))
    const scope = page.locator('.native-launch')
    const review = scope.locator(fork ? '.review-capture' : '.review')
    const planned = await exchange(page, nativeRoute('plan'), 'POST', () => review.click(), 65664)
    boundLaunch(planned.value)
    requireTrue(planned.value.state === 'planned' && same(planned.request.preparation, request.preparation))
    if (Object.hasOwn(preparation.options, bridgeKeys[1]) || preparation.options.information_bridge) {
      requireTrue(planned.request.schema_version === 1 && planned.value.schema_version === 1 &&
        !Object.hasOwn(planned.value, 'checkpoint') && same(planned.value.request.platforms, ['twitter', 'reddit']) &&
        planned.value.request.max_rounds === 2)
    }
    if (fork) {
      requireTrue(planned.request.schema_version === 2 && same(planned.request.checkpoint, { mode: 'capture' }))
      requireTrue(same(planned.value.checkpoint, planned.request.checkpoint))
    }
    setLaunch(planned.value); await enabled(scope.locator('.start'))
    const started = await exchange(page, nativeRoute('start'), 'POST', () => scope.locator('.start').click(), 65664)
    boundLaunch(started.value); requireTrue(!['failed', 'cancelled', 'uncertain'].includes(started.value.state))
    setLaunch(started.value); await enabled(scope.locator('.refresh'))
    return { reference: launchReference(started.value), proof: { preparation: prepReference(preparation), state: started.value.state, dispatches: 1 } }
  }

  async function nativeReady(command) {
    commandRequest(command)
    const { page, preparation, launch } = state()
    const refresh = fork ? controls(page, launch).refresh : page.locator('.native-launch .refresh')
    const observed = await exchange(page, nativeRoute('status'), 'POST', () => refresh.click(), 65664)
    boundLaunch(observed.value); requireComplete(observed.value)
    const parent = observed.value
    setLaunch(parent)
    if (!singlePlatform) {
      const report = page.locator('.native-launch .use-report')
      await enabled(report); await report.click()
      await enabled(page.locator('.connected-reports .report-review'))
      requireTrue(await page.locator('.report-source-checkbox').count() === 0)
      requireTrue(await page.locator('.report-prepared-sources li').count() === 4)
    }
    return { reference: { ...launchReference(parent), evidence_sha256: parent.receipt.evidence_sha256 }, proof: { ...sourceProof(), preparation: prepReference(preparation) } }
  }

  async function forkReview(command) {
    commandRequest(command)
    const { page, launch, origin } = state()
    const { article } = controls(page, launch)
    if (continuing) {
      requireComplete(launch)
      requireTrue(launch.schema_version === 2 && same(launch.checkpoint, { mode: 'capture' }))
      requireTrue(await article.locator('.inspect').count() === 0)
      const review = article.locator('.review-continuation')
      await enabled(review)
      const plan = await exchange(page, nativeRoute('plan'), 'POST', () => review.click(), 65664)
      child = plan.value
      const source = { source_run_id: launch.request.run_id, checkpoint_sha256: launch.receipt.evidence_sha256 }
      requireTrue(same(plan.request, { schema_version: 2, launch_id: child.request.run_id,
        preparation: prepReference(state().preparation), checkpoint: { mode: 'continue', ...source } }))
      requireTrue(child.schema_version === 2 && child.state === 'planned' && !child.receipt
        && child.request.run_id !== source.source_run_id && child.launch_sha256 !== launch.launch_sha256
        && same(child.checkpoint, plan.request.checkpoint) && same(child.preparation, launch.preparation)
        && Object.entries(source).every(([key, value]) => child.request[key] === value))
      boundLaunch(child, null)
      await enabled(controls(page, child).article.locator('.start'))
      return { reference: launchReference(child), proof: {} }
    }
    const review = article.locator('.review-fork')
    const previewUrl = origin + nativeRoute('fork-preview')
    let selector = null, previewCount = 0
    const capture = request => {
      if (request.method() === 'POST' && request.url() === previewUrl) {
        previewCount++
        selector = request.postData()
      }
    }
    page.on('request', capture)
    try {
      await enabled(review)
      // Preview and Plan are consequences of one click. Arm the body observer
      // for Plan before clicking. The Python fixture independently sees both.
      const plan = await exchange(page, nativeRoute('plan'), 'POST', () => review.click(), 65664)
      requireTrue(previewCount === 1 && typeof selector === 'string' && Buffer.byteLength(selector) <= wire)
      const childId = plan.value.request.run_id
      const parentRef = { schema_version: 2, ...launchReference(launch) }
      requireTrue(same(JSON.parse(selector), { ...parentRef, fork_launch_id: childId }))
      requireTrue(childId !== parentRef.launch_id && plan.value.state === 'planned' && !plan.value.receipt)
      requireTrue(plan.request.schema_version === 3 && plan.request.launch_id === childId
        && same(plan.request.checkpoint, plan.value.checkpoint)
        && plan.value.checkpoint.source_run_id === parentRef.launch_id
        && plan.value.checkpoint.checkpoint_sha256 === launch.receipt.evidence_sha256)
      boundLaunch(plan.value, null)
      child = plan.value
      await enabled(controls(page, child).article.locator('.start'))
      return { reference: launchReference(child), proof: {} }
    } finally {
      page.off('request', capture)
    }
  }

  async function forkStart(command) {
    commandRequest(command)
    const { page } = state()
    const { article } = controls(page, child)
    const start = article.locator('.start')
    await enabled(start)
    const observed = await exchange(page, nativeRoute('start'), 'POST', () => start.click(), 65664)
    requireTrue(same(observed.request, { schema_version: continuing ? 2 : 3, ...launchReference(child) }))
    requireTrue(!['planned', 'failed', 'cancelled', 'uncertain'].includes(observed.value.state))
    boundLaunch(observed.value, child)
    child = observed.value
    return { reference: launchReference(child), proof: { dispatches: 1 } }
  }

  async function forkReady(command) {
    commandRequest(command)
    const { page, launch } = state()
    async function refresh(value) {
      const { refresh: button, article } = controls(page, value)
      await enabled(button)
      const observed = await exchange(page, nativeRoute('status'), 'POST', () => button.click(), 65664)
      requireTrue(same(observed.request, { schema_version: value.schema_version, ...launchReference(value) }))
      boundLaunch(observed.value, value)
      requireComplete(observed.value)
      await article.locator('.receipt').waitFor({ state: 'visible' })
      return observed.value
    }
    const finished = await refresh(child)
    const parent = await refresh(launch)
    requireTrue(same(parent.request, launch.request) && same(parent.receipt, launch.receipt))
    requireTrue(finished.receipt.instance_id !== parent.receipt.instance_id
      && finished.receipt.evidence_sha256 !== parent.receipt.evidence_sha256)
    const proof = continuing ? await inspectContinuation(page, finished) : {}
    return { reference: launchReference(finished), proof }
  }

  async function inspectContinuation(page, finished) {
    const { origin, graph } = state()
    const route = '/api/native-observations/page/' + graph
    let requests = 0
    const count = request => { if (request.url() === origin + route && request.method() === 'POST') requests++ }
    page.on('request', count)
    try {
      const inspect = controls(page, finished).article.locator('.inspect')
      await enabled(inspect)
      await inspect.click()
      const scope = page.locator('.native-observations')
      const load = scope.locator('.load')
      await enabled(load)
      requireTrue(requests === 0 && await scope.locator('.records li').count() === 0)
      const observed = await exchange(page, route, 'POST', () => load.click(), 262272)
      requireTrue(same(observed.request, { schema_version: 2, ...launchReference(finished),
        platform: 'twitter', offset: 0, limit: 20 }))
      const value = observed.value
      requireTrue(value.schema_version === 2 && value.platform === 'twitter' && value.offset === 0
        && value.limit === 20 && same(launchReference(value.launch), launchReference(finished))
        && same(value.launch.checkpoint, finished.checkpoint) && same(value.launch.receipt, finished.receipt))
      const record = value.records.find(item => item.index === value.total_records - 2)
      requireTrue(record && requests === 1
        && createHash('sha256').update(record.raw_json).digest('hex') === record.record_sha256)
      const action = JSON.parse(record.raw_json)
      requireTrue(action.action_type === 'CREATE_POST' && action.success === true)
      const row = scope.locator('.records li[data-index="' + record.index + '"]')
      const details = row.locator('details')
      await enabled(details.locator('summary'))
      await details.locator('summary').click()
      requireTrue(await details.locator('pre').isVisible() && await details.locator('pre').textContent() === record.raw_json
        && await details.locator('.mono').textContent() === record.record_sha256)
      return { observed_index: record.index, record_sha256: record.record_sha256,
        evidence_sha256: finished.receipt.evidence_sha256 }
    } finally {
      page.off('request', count)
    }
  }

  return {
    'native-start': nativeStart, 'native-ready': nativeReady,
    ...(fork ? { 'native-fork-review': forkReview, 'native-fork-start': forkStart, 'native-fork-ready': forkReady } : {}),
  }
}
