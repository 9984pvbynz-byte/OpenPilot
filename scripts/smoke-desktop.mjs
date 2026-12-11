import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { createConnection } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { launchNotepadFixture, verifyNotepadDiscovery } from './smoke-uia.mjs'

const root = fileURLToPath(new URL('..', import.meta.url))
const electron = createRequire(import.meta.url)('electron')
const startupMs = 30_000
const shutdownMs = 10_000
const loopback = '127.0.0.1'

async function eventually(description, read, timeoutMs) {
  const until = Date.now() + timeoutMs
  let lastError
  do {
    try {
      const result = await read()
      if (result) return result
    } catch (error) {
      lastError = error
    }
    await delay(100)
  } while (Date.now() < until)
  throw new Error(`Timed out: ${description}`, { cause: lastError })
}

async function connectDebug(url, commandTimeoutMs = 3_000) {
  const ws = new WebSocket(url)
  try {
    await once(ws, 'open', { signal: AbortSignal.timeout(3_000) })
  } catch (error) {
    ws.close()
    throw error
  }
  let nextId = 0
  const pending = new Map()
  ws.addEventListener('message', (event) => {
    const response = JSON.parse(event.data)
    const command = pending.get(response.id)
    if (!command) return
    clearTimeout(command.timer)
    pending.delete(response.id)
    if (response.error) command.reject(new Error(response.error.message))
    else command.resolve(response.result)
  })
  ws.addEventListener('close', () => {
    for (const { timer, reject } of pending.values()) {
      clearTimeout(timer)
      reject(new Error('DevTools connection closed'))
    }
    pending.clear()
  })
  return {
    close: () => ws.close(),
    send(method, params) {
      return new Promise((resolve, reject) => {
        if (ws.readyState !== WebSocket.OPEN) {
          reject(new Error('DevTools is disconnected'))
          return
        }
        const id = ++nextId
        const timer = setTimeout(() => {
          pending.delete(id)
          reject(new Error(`DevTools command timed out: ${method}`))
        }, commandTimeoutMs)
        pending.set(id, { resolve, reject, timer })
        ws.send(JSON.stringify({ id, method, params }))
      })
    },
  }
}

async function evaluate(page, expression) {
  const { result, exceptionDetails } = await page.send('Runtime.evaluate', {
    expression,
    returnByValue: true,
    awaitPromise: true,
  })
  if (exceptionDetails) throw new Error(exceptionDetails.text)
  return result.value
}

const readDisplayedStatus = `
  (() => ({
    state: document.querySelector('[data-testid="runtime-status"]')?.dataset.status,
    health: document.querySelector('[data-testid="runtime-health"]')?.dataset.health,
    message: document.querySelector('[data-testid="runtime-message"]')?.textContent?.trim(),
    error: document.querySelector('[data-testid="runtime-error"]')?.textContent?.trim(),
  }))()
`

const verifyRendererBoundary = `
  (async () => {
    const bridge = window.openPilot
    const snapshot = await bridge.getRuntimeSnapshot()
    return {
      processType: typeof window.process,
      requireType: typeof window.require,
      bridgeKeys: Object.keys(bridge).sort(),
      snapshotKeys: Object.keys(snapshot).sort(),
      health: snapshot.health,
      messageType: snapshot.message?.type,
      messageKeys: Object.keys(snapshot.message ?? {}).sort(),
    }
  })()
`

function pidExists(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    if (error.code === 'ESRCH') return false
    throw error
  }
}

function portIsOpen(port) {
  return new Promise((resolve, reject) => {
    const socket = createConnection({ host: loopback, port })
    socket.setTimeout(500)
    socket.once('connect', () => {
      socket.destroy()
      resolve(true)
    })
    socket.once('error', (error) => {
      if (error.code === 'ECONNREFUSED') resolve(false)
      else reject(error)
    })
    socket.once('timeout', () => socket.destroy(new Error('Runtime TCP probe timed out')))
  })
}

async function confirmRuntimeGone({ pid, port }) {
  await eventually('Runtime process exited and its loopback port closed', async () => {
    return !pidExists(pid) && !(await portIsOpen(port))
  }, shutdownMs)
}

async function holdRendererRequest() {
  let requested = false
  // Keep the top-level navigation pending until the test deliberately drops it.
  const server = createServer(() => { requested = true })
  const listening = once(server, 'listening')
  server.listen(0, loopback)
  await listening
  let closed
  return {
    url: `http://${loopback}:${server.address().port}/`,
    requested: () => requested,
    close() {
      closed ??= new Promise((resolve, reject) => {
        server.close((error) => error ? reject(error) : resolve())
        server.closeAllConnections()
      })
      return closed
    },
  }
}

async function smoke(scenario) {
  const profile = await mkdtemp(join(tmpdir(), 'openpilot-smoke-'))
  const renderer = scenario === 'renderer-failure' ? await holdRendererRequest() : null
  const crashRuntime = scenario === 'runtime-crash'
  const env = { ...process.env, ELECTRON_ENABLE_LOGGING: '1' }
  delete env.ELECTRON_RUN_AS_NODE
  delete env.ELECTRON_RENDERER_URL
  if (renderer) env.ELECTRON_RENDERER_URL = renderer.url
  if (scenario === 'invalid-renderer') env.ELECTRON_RENDERER_URL = `https://${loopback}:1/`
  const desktop = spawn(electron, [
    root,
    '--remote-debugging-address=127.0.0.1',
    '--remote-debugging-port=0',
    `--user-data-dir=${profile}`,
  ], { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true })

  const log = []
  let exit
  let launchError
  let debugUrl
  let runtime
  let runtimeVerified = false
  let runtimeAliveAtExit
  let exitProbeError
  let page
  let notepad
  desktop.once('error', (error) => { launchError = error })
  desktop.once('exit', () => {
    if (!runtime) return
    try { runtimeAliveAtExit = pidExists(runtime.pid) } catch (error) { exitProbeError = error }
  })
  desktop.once('close', (code, signal) => { exit = { code, signal } })
  const readers = [desktop.stdout, desktop.stderr].map((input) => createInterface({ input }))
  for (const reader of readers) {
    reader.on('line', (line) => {
      log.push(line.replace(/\b[0-9a-f]{64}\b/gi, '[redacted]'))
      if (log.length > 20) log.shift()
      const browserMatch = /DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/[a-z0-9-]+)/i.exec(line)
      if (browserMatch) debugUrl = browserMatch[1]
      const runtimeMatch = /\[runtime\] listening at 127\.0\.0\.1:(\d+) \(PID (\d+)\)/.exec(line)
      if (runtimeMatch) runtime = { port: Number(runtimeMatch[1]), pid: Number(runtimeMatch[2]) }
      if (line.includes('[runtime] health verified; WebSocket ready received')) runtimeVerified = true
    })
  }

  try {
    if (scenario === 'invalid-renderer' || renderer) {
      if (renderer) {
        await eventually('Runtime is connected and the renderer request is pending',
          () => launchError || exit || (runtime && runtimeVerified && renderer.requested()), startupMs)
        if (launchError) throw launchError
        assert.equal(exit, undefined, 'Electron is still running before the renderer request is dropped')
        assert.equal(pidExists(runtime.pid), true, 'Runtime is running before the renderer load fails')
        await renderer.close()
      }
      const result = await eventually('Electron exits after window initialization fails', () => exit, shutdownMs)
      assert.deepEqual(result, { code: 1, signal: null })
      assert.match(log.join('\n'), /\[desktop\] could not initialize window/)
      if (renderer) {
        if (exitProbeError) throw exitProbeError
        assert.equal(runtimeAliveAtExit, false, 'Python has exited before Electron reports its OS exit')
        await confirmRuntimeGone(runtime)
        console.info(`PASS Renderer load failure returns exit code ${result.code} after shutting down Runtime PID ${runtime.pid} and listener ${runtime.port}`)
      } else {
        assert.equal(runtime, undefined, 'Invalid renderer configuration is rejected before starting Runtime')
        console.info(`PASS Invalid renderer configuration returns exit code ${result.code} before starting Runtime`)
      }
      return
    }

    await eventually('Electron DevTools and Runtime listen on loopback',
      () => launchError || exit || (debugUrl && runtime), startupMs)
    if (launchError) throw launchError
    if (exit) throw new Error(`Electron exited during startup: ${JSON.stringify(exit)}`)
    const debugOrigin = new URL(debugUrl)
    debugOrigin.protocol = 'http:'
    const target = await eventually('OpenPilot BrowserWindow has loaded', async () => {
      const response = await fetch(new URL('/json/list', debugOrigin), {
        signal: AbortSignal.timeout(1_000),
      })
      const targets = await response.json()
      return targets.find(({ type, url }) => type === 'page' && url.startsWith('file:'))
    }, startupMs)
    const pageUrl = new URL(target.webSocketDebuggerUrl)
    assert.equal(pageUrl.host, debugOrigin.host, 'DevTools page is on the test loopback port')
    page = await connectDebug(pageUrl, scenario === 'notepad' ? 15_000 : undefined)

    await eventually('React displays the successful health and WebSocket event', async () => {
      const state = await evaluate(page, readDisplayedStatus)
      return state.state === 'connected' && state.health === 'ok' && state.message?.includes('runtime.ready')
    }, startupMs)
    const boundary = await evaluate(page, verifyRendererBoundary)
    assert.equal(boundary.processType, 'undefined')
    assert.equal(boundary.requireType, 'undefined')
    assert.deepEqual(boundary.bridgeKeys, [
      'getRuntimeSnapshot', 'inspectDesktopWindow', 'listDesktopWindows', 'onRuntimeSnapshot',
    ])
    assert.deepEqual(boundary.snapshotKeys, ['error', 'health', 'message', 'revision', 'status'])
    assert.equal(boundary.health, 'ok')
    assert.equal(boundary.messageType, 'runtime.ready')
    assert.deepEqual(boundary.messageKeys, ['protocolVersion', 'timestamp', 'type'])
    const anonymous = await fetch(`http://${loopback}:${runtime.port}/health`, {
      signal: AbortSignal.timeout(2_000),
    })
    assert.equal(anonymous.status, 401, 'An unauthenticated health request is rejected')
    await anonymous.body?.cancel()

    if (scenario === 'notepad') {
      notepad = await launchNotepadFixture(profile, eventually)
      await verifyNotepadDiscovery({
        evaluate: (expression) => evaluate(page, expression), eventually, notepad, runtimePort: runtime.port,
      })
    }

    if (scenario !== 'notepad' && !crashRuntime && process.env.OPENPILOT_SMOKE_SCREENSHOT) {
      const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
      await writeFile(process.env.OPENPILOT_SMOKE_SCREENSHOT, Buffer.from(data, 'base64'))
    }

    if (crashRuntime) {
      process.kill(runtime.pid, 'SIGTERM')
      await eventually('React reports a failure after Runtime is terminated', async () => {
        const state = await evaluate(page, readDisplayedStatus)
        return state.state === 'failed' && state.error
      }, shutdownMs)
      await confirmRuntimeGone(runtime)
    }

    // Electron's BrowserWindow can be closed from its own page. The app then
    // follows the same window-all-closed / quit path as the title-bar button.
    await evaluate(page, 'window.close()').catch(() => {})
    const result = await eventually('Electron exits after closing its window', () => exit, shutdownMs)
    assert.deepEqual(result, { code: 0, signal: null })
    if (exitProbeError) throw exitProbeError
    assert.equal(runtimeAliveAtExit, false, 'Python has exited before Electron reports its OS exit')
    await confirmRuntimeGone(runtime)
    console.info(crashRuntime
      ? `PASS Runtime termination appears as a failure in the Electron window; Electron exits with code ${result.code}`
      : `PASS Electron starts Runtime, shows health and WebSocket ready, and closes PID ${runtime.pid} and listener ${runtime.port} before exiting with code ${result.code}`)
  } catch (error) {
    if (log.length) console.error(log.join('\n'))
    throw error
  } finally {
    page?.close()
    try {
      await renderer?.close()
      if (!exit && desktop.pid) {
        desktop.kill()
        await eventually('test Electron process is cleaned up', () => exit, shutdownMs)
      }
      if (runtime) {
        try {
          await confirmRuntimeGone(runtime)
        } catch (error) {
          // Clean up only the Runtime started by this test, while it still owns its listener.
          if (pidExists(runtime.pid) && await portIsOpen(runtime.port)) {
            process.kill(runtime.pid, 'SIGKILL')
            await confirmRuntimeGone(runtime)
          }
          throw error
        }
      }
    } finally {
      for (const reader of readers) reader.close()
      try {
        await notepad?.close()
      } finally {
        await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 250 })
      }
    }
  }
}

if (process.argv.includes('--uia')) {
  assert.equal(process.platform, 'win32', 'The Notepad smoke requires an interactive Windows desktop')
  await smoke('notepad')
} else {
  await smoke('normal')
  await smoke('runtime-crash')
  await smoke('invalid-renderer')
  await smoke('renderer-failure')
}
