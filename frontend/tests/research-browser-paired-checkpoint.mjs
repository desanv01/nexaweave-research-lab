// Drive the paired controls through the owned driver's bounded authenticated exchanges.
const pageRoute = graph => '/api/native-observations/page/' + graph

export function unexpectedObservation(request, url, stage, graph) {
  const method = request.method()
  return url.pathname.startsWith('/api/native-observations/') && method !== 'OPTIONS' &&
    (!stage.startsWith('paired-inspect-') || method !== 'POST' || url.pathname !== pageRoute(graph))
}

export function pairedCheckpointStages({
  commandRequest, same, requireTrue, enabled, exchange, nativeRoute, prepReference,
  launchReference, boundLaunch, state, reconnect,
}) {
  let launch, capture
  const ref = value => ({ schema_version: 5, ...launchReference(value) })
  const evidence = value => ({ ...launchReference(value), evidence_sha256: value.receipt.evidence_sha256 })

  function controls(page, value) {
    const refresh = page.locator('#native-refresh-' + value.request.run_id)
    return { refresh, article: page.locator('.native-launch article.plan').filter({ has: refresh }) }
  }

  async function recoverRecent(page) {
    const { graph, origin, preparation } = state()
    const history = '/api/operations/' + graph + '/recent'
    const status = '/api/preparation/' + graph + '/status'
    const runId = capture.request.run_id, prepId = preparation.operation_id
    const toggle = page.locator('.recent-toggle'), panel = page.locator('#recent-panel .recent-operations')
    const viewport = page.viewportSize()
    // Open rechecks permission before reading the artifact. Count that request
    // too, and refuse any extra traffic to the API, including Plan or Start.
    const reads = [history, history, history, status]
    let count = 0, unexpected = false, permission
    const observe = request => {
      if (request.method() === 'OPTIONS' || !request.url().startsWith(origin + '/api/')) return
      if (request.method() !== 'POST' || request.url() !== origin + reads[count]) unexpected = true
      count++
      if (count === 3 && !unexpected) permission = request.postData()
    }
    const response = reply => {
      if (reply.url() === origin + history && reply.request().method() === 'POST' &&
          (reply.status() !== 200 || reply.headers()['cache-control'] !== 'no-store')) unexpected = true
    }
    async function select(id) {
      const row = panel.locator(`.operation-row[aria-label*="${id}"]`)
      await enabled(row)
      await row.press('Enter')
      await panel.locator('#operation-detail-title:focus').waitFor({ state: 'visible' })
      requireTrue(await panel.locator('.op-history').isHidden() &&
        await panel.locator('.op-body > .pin').textContent() === id)
    }
    async function back() {
      await panel.locator('#operation-detail-title').press('Escape')
      await panel.locator('.operation-row[aria-current=true]:focus').waitFor({ state: 'visible' })
    }
    page.on('request', observe)
    page.on('response', response)
    try {
      await page.setViewportSize({ width: 390, height: 844 })
      await enabled(toggle)
      const listed = await exchange(page, history, 'POST', () => toggle.press('Enter'), 131072)
      requireTrue(same(listed.request, { filter: 'all', limit: 20 }))
      const completed = (kind, id, fingerprint, version) => {
        const matches = listed.value.items.filter(item => item.kind === kind && item.operation_id === id)
        const row = matches[0]
        requireTrue(matches.length === 1 && row.fingerprint === fingerprint && row.schema_version === version &&
          row.work === 'completed' && row.delivery === 'verified' && row.charge === 'settled' &&
          row.actions.includes('check') && row.actions.includes('open'))
        return row
      }
      const run = completed('native', runId, capture.launch_sha256, 5)
      completed('preparation', prepId, preparation.plan_sha256, 2)
      await select(runId)
      const check = panel.locator('[data-action=check]')
      await enabled(check)
      const checked = await exchange(page, history, 'POST', () => check.press('Enter'), 131072)
      requireTrue(same(checked.request, { operation_id: runId }) &&
        same(checked.value, { items: [run], next_cursor: null }) && run.cleanup === 'closed')
      await panel.locator('#operation-feedback').filter({ hasText: 'Status checked.' }).waitFor({ state: 'visible' })
      for (const [field, label] of Object.entries({ work: 'Completed', delivery: 'Verified', charge: 'Settled', cleanup: 'Closed' })) {
        requireTrue(await panel.locator(`[data-field="${field}"] dd`).filter({ hasText: label }).isVisible())
      }
      await back()
      await select(prepId)
      const open = panel.locator('[data-action=open]')
      await enabled(open)
      const opened = await exchange(page, status, 'POST', () => open.press('Enter'), 263168)
      requireTrue(same(opened.request, { schema_version: 1, ...prepReference(preparation) }) &&
        same(opened.value, preparation) && typeof permission === 'string' && Buffer.byteLength(permission) <= 2048 &&
        same(JSON.parse(permission), { operation_id: prepId }))
      const proof = panel.locator('.proof')
      await proof.waitFor({ state: 'visible' })
      requireTrue(await panel.locator('.proof > .pin').textContent() === preparation.receipt.artifact_sha256 &&
        same(await proof.locator('li .pin').allTextContents(), preparation.receipt.files.map(file => file.sha256)))
      await back()
      await page.keyboard.press('Escape')
      await panel.waitFor({ state: 'detached' })
      requireTrue(await toggle.evaluate(node => document.activeElement === node) && !unexpected && count === reads.length)
    } finally {
      page.off('request', observe)
      page.off('response', response)
      await page.setViewportSize(viewport)
    }
  }

  async function rediscover(page) {
    await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 })
    await page.locator('#workbench-language').selectOption('en')
    requireTrue(await controls(page, capture).article.count() === 0)
    await reconnect()
    await recoverRecent(page)
    const history = page.locator('.checkpoint-history')
    const refresh = history.locator('.checkpoint-refresh')
    await enabled(refresh)
    const listing = await exchange(page, nativeRoute('history'), 'POST', () => refresh.click(), 262144)
    requireTrue(same(listing.request, { schema_version: 1, offset: 0 }) &&
      listing.value.items.some(item => item.schema_version === 5 && item.launch_id === capture.request.run_id &&
        item.launch_sha256 === capture.launch_sha256 && item.state === 'completed' && item.rounds === 3))
    const saved = history.locator(`[data-checkpoint-id="${capture.request.run_id}"]`)
    await enabled(saved)
    const opened = await exchange(page, nativeRoute('reopen'), 'POST', () => saved.click(), 262144)
    const { capture: parent, continuation, checkpoint_info: boundary } = opened.value
    boundLaunch(parent, capture)
    requireTrue(same(opened.request, ref(capture)) && continuation === null &&
      parent.state === 'completed' && same(parent.receipt, capture.receipt) &&
      same(parent.workflow, capture.workflow) && same(parent.request, capture.request) &&
      boundary.completed_round === 1 && boundary.source_run_id === capture.request.run_id &&
      boundary.checkpoint_sha256 === capture.receipt.evidence_sha256)
    const { article } = controls(page, capture)
    await article.locator('.receipt').filter({ hasText: capture.receipt.evidence_sha256 })
      .waitFor({ state: 'visible', timeout: 15000 })
    await enabled(article.locator('.review-continuation'))
    capture = parent
  }

  async function review(command, continuing) {
    commandRequest(command)
    const { page, preparation } = state()
    const rounds = preparation.options.max_rounds
    requireTrue(preparation.actors.length === 2 && [2, 3].includes(rounds) &&
      same(preparation.options.platforms, ['twitter', 'reddit']) && preparation.options.seed === 7)
    const reload = continuing && rounds === 3
    if (reload) await rediscover(page)
    const panel = page.locator('.native-launch')
    const reviewButton = continuing ? controls(page, capture).article.locator('.review-continuation') : panel.locator('.review-capture')
    const checkpoint = continuing ? {
      mode: 'continue', source_run_id: capture.request.run_id, checkpoint_sha256: capture.receipt.evidence_sha256,
    } : { mode: 'capture' }
    if (!continuing) await enabled(panel.locator('.review'))
    await enabled(reviewButton)
    const observed = await exchange(page, nativeRoute('plan'), 'POST', () => reviewButton.click(), 65664)
    const value = observed.value
    boundLaunch(value, null)
    requireTrue(same(observed.request, { schema_version: 5, launch_id: value.request.run_id,
      preparation: prepReference(preparation), checkpoint }))
    requireTrue(value.schema_version === 5 && value.request.schema_version === (continuing ? 5 : 1) &&
      value.state === 'planned' && value.receipt === null && value.workflow === null && same(value.checkpoint, checkpoint) &&
      same(value.request.platforms, ['twitter', 'reddit']) && value.request.seed === 7 && value.request.max_rounds === rounds)
    if (continuing) requireTrue(capture.request.max_rounds === rounds && value.request.run_id !== capture.request.run_id &&
      value.request.source_run_id === checkpoint.source_run_id && value.request.checkpoint_sha256 === checkpoint.checkpoint_sha256)
    launch = value
    await enabled(controls(page, value).article.locator('.start'))
    return { reference: launchReference(launch), proof: reload ? { rediscovered: evidence(capture) } : {} }
  }

  async function start(command) {
    commandRequest(command)
    const { page } = state()
    const button = controls(page, launch).article.locator('.start')
    await enabled(button)
    const observed = await exchange(page, nativeRoute('start'), 'POST', () => button.click(), 65664)
    boundLaunch(observed.value, launch)
    requireTrue(same(observed.request, ref(launch)) && same(observed.value.request, launch.request) &&
      ['queued', 'starting', 'running', 'completed'].includes(observed.value.state) && observed.value.workflow)
    launch = observed.value
    return { reference: launchReference(launch), proof: { dispatches: 1 } }
  }

  async function ready(command, continuing) {
    commandRequest(command)
    const { page } = state()
    const { refresh, article } = controls(page, launch)
    await enabled(refresh)
    const observed = await exchange(page, nativeRoute('status'), 'POST', () => refresh.click(), 65664)
    const value = observed.value
    boundLaunch(value, launch)
    requireTrue(same(observed.request, ref(launch)) && same(value.request, launch.request) &&
      same(value.workflow, launch.workflow) && value.state === 'completed' &&
      value.receipt?.outcome === 'completed' && value.receipt.run_id === value.request.run_id && !value.cancel_requested)
    await article.locator('.receipt').filter({ hasText: value.receipt.evidence_sha256 }).waitFor({ state: 'visible', timeout: 15000 })
    launch = value
    if (continuing) {
      requireTrue(launch.receipt.instance_id !== capture.receipt.instance_id &&
        launch.receipt.evidence_sha256 !== capture.receipt.evidence_sha256)
      await enabled(article.locator('.inspect'))
    } else {
      capture = launch
      requireTrue(await article.locator('.inspect').count() === 0)
      await enabled(article.locator('.review-continuation'))
    }
    return { reference: evidence(launch), proof: {} }
  }

  async function inspect(command, platform) {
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
      if (platform === 'twitter') {
        const inspectButton = controls(page, launch).article.locator('.inspect')
        await enabled(inspectButton)
        await inspectButton.click()
        await enabled(load)
        requireTrue(requests === 0 && await panel.locator('.records').count() === 0)
      }
      const select = panel.locator('#observations-platform')
      requireTrue(same(await select.locator('option').evaluateAll(items => items.map(item => item.value)), ['twitter', 'reddit']))
      await select.selectOption(platform, { timeout: 15000 })
      await enabled(load)
      requireTrue(requests === 0 && await panel.locator('.records').count() === 0)
      const selector = { ...ref(launch), platform, offset: 0, limit: 20 }
      const next = panel.locator('button.next')
      let offset = 0, first, pages = 0
      do {
        const button = offset === 0 ? load : next
        await enabled(button)
        const observed = await exchange(page, route, 'POST', () => button.click(), 262144)
        const value = observed.value
        boundLaunch(value.launch, launch)
        first ??= value
        requireTrue(same(observed.request, { ...selector, offset }) && value.schema_version === 5 &&
          value.platform === platform && value.offset === offset && value.limit === 20 &&
          same(value.launch.request, launch.request) && same(value.launch.workflow, launch.workflow) &&
          same(value.launch.receipt, launch.receipt) && value.counts.action_records >= 2 &&
          same(value.manifest, first.manifest) && same(value.counts, first.counts) &&
          value.total_records === first.total_records && value.total_records <= 64 &&
          value.records.length > 0 && value.records.length === Math.min(20, value.total_records - offset) &&
          value.records.every((record, index) => record.index === offset + index))
        await panel.locator('.feedback').filter({ hasText: /^Recorded page validated\.$/ }).waitFor({ state: 'visible', timeout: 15000 })
        await panel.locator(`.records[start="${offset + 1}"]`).waitFor({ state: 'visible', timeout: 15000 })
        const rows = await panel.locator('.records li details pre').allTextContents()
        pages++
        requireTrue(requests === pages && same(rows, value.records.map(record => record.raw_json)) &&
          await panel.locator('.event-status-read, .event-timing-read').count() === 0)
        offset += rows.length
        requireTrue(offset <= value.total_records && value.next_offset === (offset < value.total_records ? offset : null))
      } while (offset < first.total_records)
      requireTrue(await next.isDisabled())
      if (platform === 'reddit' && launch.request.max_rounds === 3) {
        const save = panel.locator('.export-checkpoint')
        await enabled(save)
        const [download] = await Promise.all([page.waitForEvent('download', { timeout: 15000 }), save.click()])
        try {
          const name = download.suggestedFilename()
          requireTrue(name === 'NexaWeave-checkpoint-evidence-' + launch.request.run_id + '.json')
          const chunks = []
          let bytes = 0
          for await (const chunk of await download.createReadStream()) {
            bytes += chunk.length
            requireTrue(bytes <= 8 * 1024 * 1024)
            chunks.push(chunk)
          }
          await panel.locator('.reopen-evidence input').setInputFiles({
            name, mimeType: 'application/json', buffer: Buffer.concat(chunks),
          })
          const archive = panel.locator('.checkpoint-evidence.archive')
          await archive.waitFor({ state: 'visible', timeout: 15000 })
          requireTrue(same(await archive.locator('.lineage code').allTextContents(),
            [capture.request.run_id, launch.request.run_id]))
          for (const lane of ['twitter', 'reddit']) requireTrue(await archive.locator('[data-lane="' + lane + '"]').count() === 1)
          await archive.locator('header button').click()
          await archive.waitFor({ state: 'detached', timeout: 5000 })
          requireTrue(requests === pages)
        } finally { await download.delete() }
      }
      return { reference: evidence(launch), proof: { selector, rendered: first.records.length } }
    } finally {
      page.off('request', observe)
    }
  }

  return {
    'paired-capture-review': command => review(command, false),
    'paired-capture-start': start,
    'paired-capture-ready': command => ready(command, false),
    'paired-continue-review': command => review(command, true),
    'paired-continue-start': start,
    'paired-continue-ready': command => ready(command, true),
    'paired-inspect-twitter': command => inspect(command, 'twitter'),
    'paired-inspect-reddit': command => inspect(command, 'reddit'),
  }
}
