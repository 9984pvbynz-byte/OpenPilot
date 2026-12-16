// No BrowserWindow, production preload, IPC, CDP, HTTP server or external URLs.
const { app, protocol, session, WebContentsView, webContents } = require('electron')
const assert = require('node:assert/strict')
const { once } = require('node:events')
const { randomUUID } = require('node:crypto')
const { setTimeout: delay } = require('node:timers/promises')

function fail(error) {
  console.error(error)
  app.exit(1)
}
process.on('uncaughtException', fail)
process.on('unhandledRejection', fail)
const profile = app.commandLine.getSwitchValue('user-data-dir')
if (!profile || profile !== process.env.TEMP || profile !== process.env.APPDATA ||
    !app.commandLine.hasSwitch('disable-background-networking')) {
  throw new Error('Use run.mjs with a fresh temporary profile.')
}
app.setPath('userData', profile)
app.setPath('sessionData', profile)
app.disableHardwareAcceleration()
app.enableSandbox()
app.on('browser-window-created', () => fail(new Error('Unexpected native window')))
const scheme = 'pilot-fixture'
protocol.registerSchemesAsPrivileged([{ scheme, privileges: { standard: true, secure: true } }])
const page = `${scheme}://offline/orders`
const blocked = `${scheme}://offline/wait`
// Only Session.cookies is used for this reserved name, never a navigation or fetch.
const cookieUrl = 'https://fixture.invalid/'

function makeFixture(storage, marker) {
  const pending = Promise.withResolvers()
  const started = Promise.withResolvers()
  storage.setPermissionCheckHandler(() => false)
  storage.setPermissionRequestHandler((_wc, _permission, answer) => answer(false))
  storage.on('will-download', event => event.preventDefault())
  storage.webRequest.onBeforeRequest(({ url, method, resourceType }, answer) => {
    answer({ cancel: method !== 'GET' || resourceType !== 'mainFrame' || ![page, blocked].includes(url) })
  })
  storage.protocol.handle(scheme, async request => {
    if (request.url === blocked) {
      started.resolve()
      await pending.promise
    } else if (request.url !== page) return new Response(null, { status: 404 })
    return new Response(`<main data-task="${marker}"><h1>Orders</h1><output>42</output></main>`, {
      headers: { 'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': "default-src 'none'; base-uri 'none'; form-action 'none'" }
    })
  })
  const view = new WebContentsView({ webPreferences: {
    session: storage, sandbox: true, nodeIntegration: false, contextIsolation: true,
    webSecurity: true, devTools: false, disableDialogs: true
  } })
  const wc = view.webContents
  wc.setAudioMuted(true)
  wc.setWindowOpenHandler(() => ({ action: 'deny' }))
  wc.on('will-navigate', event => event.preventDefault())
  wc.on('will-redirect', event => event.preventDefault())
  wc.on('focus', () => fail(new Error('Unexpected focus')))
  assert.equal(wc.session, storage)

  return {
    // An unattached view has no native parent to keep it alive. Retain the
    // owner itself until close(), not just its WebContents.
    view,
    async seed() {
      await wc.loadURL(page)
      assert.equal(wc.isFocused(), false)
      assert.deepEqual(await storage.cookies.get({ url: cookieUrl }), [])
      await storage.cookies.set({ url: cookieUrl, name: 'demo', value: marker, secure: true })
      // Test setup only. The observation below never writes to the page.
      assert.equal(await wc.executeJavaScript(`(() => {
        const previous = localStorage.getItem('demo')
        localStorage.setItem('demo', document.querySelector('main').dataset.task)
        return previous
      })()`), null)
    },
    async verify() {
      const cookies = await storage.cookies.get({ url: cookieUrl })
      assert.deepEqual(cookies.map(c => c.value), [marker])
      const report = await wc.executeJavaScript(`({
        origin: location.origin,
        task: localStorage.getItem('demo'),
        orders: document.querySelector('main > output').textContent,
        privileged: ['openPilot', 'process', 'require'].some(key => key in window)
      })`)
      assert.deepEqual(report, { origin: `${scheme}://offline`, task: marker, orders: '42', privileged: false })
    },
    async checkTimeout() {
      // Wait for a real pending navigation, not Chromium startup time.
      const loading = wc.loadURL(blocked).then(() => 'loaded', () => 'failed')
      assert.equal(await Promise.race([started.promise, loading]), undefined)
      assert.equal(await Promise.race([loading, delay(100, 'timeout')]), 'timeout')
      assert.equal(wc.isDestroyed(), false)
    },
    async close() {
      assert.equal(wc.isDestroyed(), false, `Unexpected early destruction of ${marker}`)
      const destroyed = once(wc, 'destroyed')
      wc.close({ waitForBeforeUnload: false })
      pending.resolve()
      await destroyed
      assert.ok(wc.isDestroyed())
      storage.protocol.unhandle(scheme)
      await storage.clearData()
      await storage.closeAllConnections()
      assert.deepEqual(await storage.cookies.get({ url: cookieUrl }), [])
    }
  }
}

async function main() {
  assert.equal(webContents.getAllWebContents().length, 0)
  const fixtures = []
  try {
    for (const marker of ['control', 'a', 'b']) {
      const store = marker === 'control' ? session.defaultSession
        : session.fromPartition(`task-${randomUUID()}`, { cache: false })
      if (marker !== 'control') assert.equal(store.isPersistent(), false)
      const task = makeFixture(store, marker)
      fixtures.push(task)
      await task.seed()
    }
    for (const task of fixtures) await task.verify()
    console.log('PASS same origin: control/A/B cookies and localStorage; DOM orders=42; no Node or product bridge')
    await fixtures[2].checkTimeout()
    await fixtures.pop().close()
    await fixtures[1].verify()
    console.log('PASS timed-out B destroyed; A still readable')
  } finally {
    for (const task of fixtures.reverse()) await task.close()
  }
  assert.equal(webContents.getAllWebContents().length, 0)
  console.log('PASS offline isolation: no native window or WebContents focus event; 0 remaining WebContents')
}

const timer = setTimeout(() => fail(new Error('Probe deadline exceeded')), 15_000)
app.whenReady().then(main).then(() => {
  clearTimeout(timer)
  app.quit()
}).catch(fail)
