import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { chromium } from 'playwright-core'

const input = []
for await (const chunk of process.stdin) input.push(chunk)
const { site, origin, graph, token, phase, file, digest } = JSON.parse(Buffer.concat(input))
for (const url of [site, origin]) assert.match(url, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}$/)
const hash = data => createHash('sha256').update(data).digest('hex')
const browser = await chromium.launch({
  executablePath: process.env.NEXAWEAVE_EXPERIMENT_CHROMIUM || undefined, headless: true,
  args: ['--disable-background-networking', '--disable-component-update']
})
const context = await browser.newContext({
  viewport: { width: phase === 'reopen' ? 360 : 1280, height: 920 },
  reducedMotion: 'reduce', acceptDownloads: true, serviceWorkers: 'block'
})
const page = await context.newPage()
page.setDefaultTimeout(18000)
const errors = [], actions = []
let step = 'connect'
page.on('pageerror', () => errors.push('pageerror'))
await context.route('**/*', route => {
  const r = route.request(), url = new URL(r.url())
  if (url.origin === site && r.method() === 'GET') return route.continue()
  if (url.origin === origin && (url.pathname.startsWith('/api/transfer/') ||
      (r.method() === 'GET' && url.pathname.startsWith('/api/graph/')))) return route.continue()
  return route.abort()
})
page.on('response', res => {
  const path = new URL(res.url()).pathname
  if (path.startsWith('/api/transfer/')) actions.push([path.split('/')[3], res.status()])
})
async function act(action, selector) {
  step = action
  const reply = page.waitForResponse(r => new URL(r.url()).pathname.startsWith('/api/transfer/' + action + '/') &&
    r.request().method() === 'POST')
  await page.locator(selector).first().click()
  const result = await reply
  assert.equal(result.status(), 200)
  return result
}
async function download(selector, pin) {
  const item = page.waitForEvent('download')
  await page.locator(selector).first().click()
  const result = await item
  assert.equal(hash(await readFile(await result.path())), pin)
  await result.delete()
}
try {
  await page.goto(site + '/research')
  await page.locator('#workbench-language').selectOption('en')
  await page.locator('#api-origin').fill(origin)
  await page.locator('#graph-id').fill(graph)
  await page.locator('#bearer-token').fill(token)
  await page.locator('.inspect-package').click()
  if (phase === 'import') {
    const bytes = await readFile(file)
    assert.equal(hash(bytes), digest)
    await page.locator('#transfer-package').setInputFiles({ name: 'research.zip', mimeType: 'application/zip', buffer: bytes })
    await act('inspect', '.inspect-zip')
    await page.locator('#transfer-sha256').fill('0'.repeat(64))
    assert(await page.locator('.restore-package').isDisabled())
    await page.locator('#transfer-sha256').fill(digest)
    await page.locator('#transfer-consent').check()
    await act('restore', '.restore-package')
    await act('resume', '.resume-restore')
  } else {
    assert.equal(phase,'reopen')
    await act('catalog', '.refresh-saved')
    await act('resume', '.resume-restore')
    const opened = (await (await act('open', '.open-recovered')).json()).data
    await page.locator('#recovered-search').waitFor()
    assert.equal(opened.summary.sha256,digest)
    const seals = opened.history['mf_activity.recordings'] || []
    if (seals.length) {
      step = 'playback'
      await page.locator('.playback summary').press('Enter')
      const selected = await page.locator('.playback select').inputValue()
      const replay = (await (await act('replay', '.replay-recording')).json()).data
      assert.equal(replay.revision, seals.find(s => s.run_id === selected).revision)
      assert(replay.events.length > 0)
      await page.locator('.playback [role=status]').waitFor()
      await page.locator('.playback summary').press('Enter')
    }
    const original = opened.documents.find(d => d.original)
    if (original) {
      step = 'original'
      await page.locator('details > summary > bdi').filter({ hasText:original.name }).first().click()
      const item = page.waitForEvent('download')
      await page.locator('.download-original').first().click()
      const result = await item
      const pin = hash(await readFile(await result.path()))
      assert(opened.documents.some(d => d.original?.sha256 === pin))
      await result.delete()
      if (opened.documents.some(d => d.name === 'capacity.pdf')) {
        step = 'search'
        await page.locator('#recovered-search').fill('40')
        const matches = (await (await act('search', '.search-destination')).json()).data
        assert(matches.some(item => item.excerpt.includes('40')))
        await page.locator('.follow-citation').first().press('Enter')
        await page.locator('section.passage').waitFor()
        await page.locator('section.passage button').first().press('Escape')
        await page.locator('section.passage').waitFor({state:'hidden'})
      }
    }
    await act('reexport', '.reexport-zip')
    await download('.save-zip',digest)
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1))
  }
  assert.deepEqual(errors, [])
  process.stdout.write(JSON.stringify({phase,digest,actions}))
} catch (e) {
  process.stderr.write(JSON.stringify({step,actions,errors,name:e.name,alerts:await page.locator('[role=alert]').count()}))
  process.exitCode=1
} finally {
  await context.close()
  await browser.close()
}
