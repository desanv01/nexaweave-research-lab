import assert from 'node:assert/strict'

// Isolated panels have no Workbench to own a session. Substitute only the
// current-reader decision. Delivery, validation and URL cleanup stay real.
const access = new URL('../src/api/access14.js', import.meta.url).href
const authorized = 'data:text/javascript,' + encodeURIComponent(
  `export const mayDeliver = async () => true; export { saveBytes } from ${JSON.stringify(access)}`
)
export function authorizedComponentImport(relative, file) {
  const url = new URL(relative, file).href
  return url === access ? authorized : url
}

// Full Workbench mounts use the real access guard against a revision-bound server.
export const revision = 'a'.repeat(64)
export function bindingReply(url, options, token, projectId) {
  assert.equal(url, 'http://127.0.0.1:5001/api/projects/binding')
  assert.equal(options.method, 'GET')
  assert.equal(options.body, undefined)
  assert.equal(new Headers(options.headers).get('Authorization'), 'Bearer ' + token)
  assert.equal(options.credentials, 'omit')
  assert.equal(options.cache, 'no-store')
  assert.equal(options.redirect, 'error')
  assert.equal(options.referrerPolicy, 'no-referrer')
  const data = { graph_id: 'graph_1', mode: 'research_local', project_id: projectId, revision, can_initialize: false }
  return new Response(JSON.stringify({ success: true, data }), {
    headers: { 'Content-Type': 'application/json', 'X-Project-Revision': revision }
  })
}

export function observeDownloads() {
  const originalCreate = URL.createObjectURL, originalRevoke = URL.revokeObjectURL
  const anchor = window.HTMLAnchorElement.prototype, originalClick = anchor.click
  const created = [], revoked = [], clicked = []
  URL.createObjectURL = blob => { created.push(blob); return `blob:owned-${created.length}` }
  URL.revokeObjectURL = url => revoked.push(url)
  anchor.click = function () {
    if (this.isConnected) {
      // Dispatch the user activation, but do not navigate jsdom to the placeholder.
      const event = new window.MouseEvent('click', { bubbles: true, cancelable: true })
      this.dispatchEvent(event)
      assert.ok(event.defaultPrevented)
    } else clicked.push({ href: this.href, name: this.download })
  }
  return { created, revoked, clicked, restore() {
    URL.createObjectURL = originalCreate
    URL.revokeObjectURL = originalRevoke
    anchor.click = originalClick
  } }
}
