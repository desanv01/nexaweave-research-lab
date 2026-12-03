// Drive the standalone V4 controls through the owned authenticated browser.
const pageRoute = graph => '/api/native-observations/page/' + graph

export async function prepareForm({ scope, options, singlePlatform, requireTrue, same }) {
  const checkpoint = options.reddit_checkpoint
  requireTrue(checkpoint && singlePlatform === 'reddit' && same(options.platforms, ['reddit']) && options.max_rounds === 1)
  const toggle = scope.locator('#preparation-reddit-checkpoint')
  await toggle.check()
  await scope.locator('#preparation-reddit-poster').fill(String(checkpoint.seed_post.poster_agent_id))
  await scope.locator('#preparation-reddit-post').fill(checkpoint.seed_post.content)
  await scope.locator('#preparation-reddit-comment').fill(checkpoint.comment)
  await scope.locator('#preparation-requirement').fill(options.simulation_requirement)
  requireTrue(await toggle.isChecked() && await scope.locator('.plan').count() === 0)
}

export function verifyOptions(value, expected, same, requireTrue) {
  requireTrue(same(value.options, expected))
}

export function unexpectedObservation(request, url, stage, graph) {
  return url.pathname.startsWith('/api/native-observations/') && request.method() !== 'OPTIONS' &&
    (stage !== 'reddit-inspect' || request.method() !== 'POST' || url.pathname !== pageRoute(graph))
}

export function redditStages({
  commandRequest, same, requireTrue, enabled, exchange, nativeRoute, prepReference,
  launchReference, boundLaunch, state,
}) {
  let launch, capture
  const ref = value => ({ schema_version: 4, ...launchReference(value) })
  const evidence = value => ({ ...launchReference(value), evidence_sha256: value.receipt.evidence_sha256 })
  const article = (page, value) => page.locator('.native-launch article.plan').filter({
    has: page.locator('#native-refresh-' + value.request.run_id),
  })

  async function review(command, continuing) {
    commandRequest(command)
    const { page, preparation } = state()
    const button = continuing ? article(page, capture).locator('.review-continuation')
      : page.locator('.native-launch .review-capture')
    const checkpoint = continuing ? {
      mode: 'continue', source_run_id: capture.request.run_id, checkpoint_sha256: capture.receipt.evidence_sha256,
    } : { mode: 'capture' }
    requireTrue(preparation.actors.length === 2 && preparation.options.seed === 7 &&
      preparation.options.max_rounds === 1 && same(preparation.options.platforms, ['reddit']))
    await enabled(button)
    const observed = await exchange(page, nativeRoute('plan'), 'POST', () => button.click(), 65664)
    const value = observed.value
    boundLaunch(value, null)
    requireTrue(same(observed.request, { schema_version: 4, launch_id: value.request.run_id,
      preparation: prepReference(preparation), checkpoint }))
    requireTrue(value.schema_version === 4 && value.request.schema_version === (continuing ? 4 : 1) &&
      value.state === 'planned' && value.receipt === null && value.workflow === null &&
      same(value.checkpoint, checkpoint) && same(value.request.platforms, ['reddit']) &&
      value.request.seed === 7 && value.request.max_rounds === 1)
    if (continuing) requireTrue(value.request.run_id !== capture.request.run_id &&
      value.request.source_run_id === checkpoint.source_run_id && value.request.checkpoint_sha256 === checkpoint.checkpoint_sha256)
    launch = value
    await enabled(article(page, launch).locator('.start'))
    return { reference: launchReference(launch), proof: {} }
  }

  async function start(command) {
    commandRequest(command)
    const button = article(state().page, launch).locator('.start')
    await enabled(button)
    const observed = await exchange(state().page, nativeRoute('start'), 'POST', () => button.click(), 65664)
    boundLaunch(observed.value, launch)
    requireTrue(same(observed.request, ref(launch)) && same(observed.value.request, launch.request) &&
      ['queued', 'starting', 'running', 'completed'].includes(observed.value.state) && observed.value.workflow)
    launch = observed.value
    return { reference: launchReference(launch), proof: { dispatches: 1 } }
  }

  async function ready(command, continuing) {
    commandRequest(command)
    const { page } = state()
    const refresh = page.locator('#native-refresh-' + launch.request.run_id)
    await enabled(refresh)
    const observed = await exchange(page, nativeRoute('status'), 'POST', () => refresh.click(), 65664)
    const value = observed.value
    boundLaunch(value, launch)
    requireTrue(same(observed.request, ref(launch)) && same(value.request, launch.request) &&
      same(value.workflow, launch.workflow) && value.state === 'completed' &&
      value.receipt?.outcome === 'completed' && value.receipt.run_id === value.request.run_id && !value.cancel_requested)
    const panel = article(page, value)
    await panel.locator('.receipt').filter({ hasText: value.receipt.evidence_sha256 }).waitFor({ state: 'visible', timeout: 15000 })
    launch = value
    if (continuing) {
      requireTrue(value.receipt.instance_id !== capture.receipt.instance_id &&
        value.receipt.evidence_sha256 !== capture.receipt.evidence_sha256)
      await enabled(panel.locator('.inspect'))
    } else {
      capture = value
      requireTrue(await panel.locator('.inspect').count() === 0)
      await enabled(panel.locator('.review-continuation'))
    }
    return { reference: evidence(launch), proof: {} }
  }

  async function inspect(command) {
    commandRequest(command)
    const { page, graph, origin } = state()
    const route = pageRoute(graph)
    const panel = page.locator('.native-observations')
    const load = panel.locator('.load')
    let requests = 0
    const observe = request => {
      if (request.method() === 'POST' && request.url() === origin + route) requests++
    }
    page.on('request', observe)
    try {
      const inspectButton = article(page, launch).locator('.inspect')
      await enabled(inspectButton)
      await inspectButton.click()
      await enabled(load)
      requireTrue(requests === 0 && await panel.locator('.records').count() === 0)
      const selector = { ...ref(launch), platform: 'reddit', offset: 0, limit: 20 }
      const observed = await exchange(page, route, 'POST', () => load.click(), 262144)
      const value = observed.value
      boundLaunch(value.launch, launch)
      requireTrue(same(observed.request, selector) && value.schema_version === 4 &&
        value.platform === 'reddit' && value.offset === 0 && value.limit === 20 &&
        same(value.launch.request, launch.request) && same(value.launch.workflow, launch.workflow) &&
        same(value.launch.receipt, launch.receipt) && value.evidence.kind === 'reddit_sqlite_trace_v1' &&
        value.evidence.file.sha256 === launch.receipt.evidence_sha256 &&
        value.total_records === 4 && value.next_offset === null && value.records.length === 4)
      await panel.locator('.feedback').filter({ hasText: /^Recorded page validated\.$/ }).waitFor({ state: 'visible', timeout: 15000 })
      const rows = await panel.locator('.records > li').allTextContents()
      const actionText = text => text.toLowerCase().replaceAll('_', ' ').replace(/\s+/g, ' ')
      requireTrue(requests === 1 && rows.length === value.records.length &&
        rows.every((row, index) => actionText(row).includes(actionText(value.records[index].action))) &&
        rows[2].includes(value.records[2].data.content) && rows[3].includes(value.records[3].data.content) &&
        await panel.locator('.event-status-read, .event-timing-read').count() === 0)
      return { reference: evidence(launch), proof: { selector, rendered: rows.length } }
    } finally {
      page.off('request', observe)
    }
  }

  return {
    'reddit-capture-review': command => review(command, false),
    'reddit-capture-start': start,
    'reddit-capture-ready': command => ready(command, false),
    'reddit-continue-review': command => review(command, true),
    'reddit-continue-start': start,
    'reddit-continue-ready': command => ready(command, true),
    'reddit-inspect': inspect,
  }
}
