// Drive the standalone V4 controls through the owned authenticated browser.
const pageRoute = graph => '/api/native-observations/page/' + graph
const inspectStages = ['reddit-inspect', 'reddit-inspect-next']
const traceLabels = {
  sign_up: 'Participant registered',
  create_post: 'Seed post created',
  create_comment: 'Continuation comment added',
}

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
    (!inspectStages.includes(stage) || request.method() !== 'POST' || url.pathname !== pageRoute(graph))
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

  async function inspect(command, offset) {
    commandRequest(command)
    const { page, graph, origin } = state()
    const route = pageRoute(graph)
    const panel = page.locator('.native-observations')
    const firstPage = offset === 0
    const next = panel.locator('button.next')
    const button = firstPage ? panel.locator('.load') : next
    const count = firstPage ? 3 : 1
    const nextOffset = firstPage ? 3 : null
    let requests = 0
    const observe = request => {
      if (request.method() === 'POST' && request.url() === origin + route) requests++
    }
    page.on('request', observe)
    try {
      if (firstPage) {
        const inspectButton = article(page, launch).locator('.inspect')
        await enabled(inspectButton)
        await inspectButton.click()
      }
      await enabled(button)
      const rows = panel.locator('.records > li')
      requireTrue(requests === 0 && await rows.count() === (firstPage ? 0 : 3))
      const selector = { ...ref(launch), platform: 'reddit', offset, limit: 3 }
      const observed = await exchange(page, route, 'POST', () => button.click(), 262144)
      const value = observed.value
      boundLaunch(value.launch, launch)
      requireTrue(same(observed.request, selector) && value.schema_version === 4 &&
        value.platform === 'reddit' && value.offset === offset && value.limit === 3 &&
        same(value.launch.request, launch.request) && same(value.launch.workflow, launch.workflow) &&
        same(value.launch.receipt, launch.receipt) && value.evidence.kind === 'reddit_sqlite_trace_v1' &&
        value.evidence.file.sha256 === launch.receipt.evidence_sha256 &&
        value.total_records === 4 && value.next_offset === nextOffset && value.records.length === count)
      await panel.locator('.feedback').filter({ hasText: /^Reddit trace page validated\.$/ }).waitFor({ state: 'visible', timeout: 15000 })
      await panel.locator('.records > li[data-index="' + offset + '"]').waitFor({ state: 'visible', timeout: 15000 })
      const rendered = await rows.count()
      requireTrue(requests === 1 && rendered === count &&
        await next.isDisabled() === !firstPage &&
        await panel.locator('button.previous').isDisabled() === firstPage &&
        await panel.locator('.event-status-read, .event-timing-read').count() === 0)
      for (const [index, record] of value.records.entries()) {
        const row = rows.nth(index)
        const content = row.locator('pre')
        requireTrue(await row.getAttribute('data-index') === String(offset + index) &&
          await row.locator('.event-label').textContent() === traceLabels[record.action])
        if (record.action === 'sign_up') requireTrue(await content.count() === 0)
        else requireTrue(await content.textContent() === record.data.content)
      }
      requireTrue(requests === 1)
      return { reference: evidence(launch), proof: { selector, rendered } }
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
    [inspectStages[0]]: command => inspect(command, 0),
    [inspectStages[1]]: command => inspect(command, 3),
  }
}
