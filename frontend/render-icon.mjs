// Regenerate the Workbench icon from the editable project mark in a clean source tree.
// Usage: node frontend/render-icon.mjs <absolute-chromium-path> <new-output.png>
import { readFile, writeFile } from 'node:fs/promises'
import { isAbsolute } from 'node:path'
import { chromium } from 'playwright-core'

const [executablePath, destination, ...extra] = process.argv.slice(2)
if (!executablePath || !isAbsolute(executablePath) || !destination?.endsWith('.png') || extra.length) {
  throw new Error('Expected the Chromium executable and a new PNG destination')
}
const source = await readFile(new URL('../docs/assets/nexaweave/mark.svg', import.meta.url))
const browser = await chromium.launch({ executablePath, headless: true })
try {
  const page = await browser.newPage({
    viewport: { width: 192, height: 192 },
    deviceScaleFactor: 1,
    offline: true,
    javaScriptEnabled: false,
    serviceWorkers: 'block'
  })
  await page.setContent('<style>body{margin:0}img{display:block}</style>' +
    '<img width="192" height="192" alt="" src="data:image/svg+xml;base64,' +
    source.toString('base64') + '">')
  if (!await page.locator('img').evaluate(image => image.complete && image.naturalWidth > 0)) {
    throw new Error('The project mark could not be decoded')
  }
  const bytes = await page.screenshot({ type: 'png', omitBackground: true })
  await writeFile(destination, bytes, { flag: 'wx' })
} finally {
  await browser.close()
}
