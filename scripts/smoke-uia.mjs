import assert from 'node:assert/strict'
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { appendFile, mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const execute = promisify(execFile)
const fixtureMs = 15_000
const powershellPrefix = `
  $ErrorActionPreference = 'Stop'
  $sessionId = (Get-Process -Id $PID).SessionId
  $notepads = @(Get-Process -Name notepad -ErrorAction SilentlyContinue |
    Where-Object { $_.SessionId -eq $sessionId -and $_.MainWindowHandle -ne 0 })
`

async function runWindows(script, env = {}) {
  const powershell = join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
  const { stdout } = await execute(powershell, ['-NoProfile', '-NonInteractive', '-Command', powershellPrefix + script], {
    env: { ...process.env, ...env }, windowsHide: true, timeout: 5_000,
  })
  return stdout.trim()
}

async function readOwnedWindow(name) {
  return JSON.parse(await runWindows(`
    $matched = @($notepads | Where-Object { $_.MainWindowTitle.Contains($env:OPENPILOT_SMOKE_FIXTURE) })
    if ($matched.Count -ne 1) { 'null'; exit 0 }
    $window = $matched[0]
    [pscustomobject]@{
      pid = $window.Id
      hwnd = $window.MainWindowHandle.ToInt64()
      start = [string]$window.StartTime.ToFileTimeUtc()
    } | ConvertTo-Json -Compress
  `, { OPENPILOT_SMOKE_FIXTURE: name }))
}

export async function launchNotepadFixture(directory, eventually, initialValue = '') {
  const existing = Number(await runWindows('$notepads.Count'))
  assert.equal(existing, 0, 'Close existing Notepad windows before running the smoke test; they will not be modified')
  const run = randomUUID()
  const name = `OpenPilot-UIA-${run.slice(0, 8)}.txt`
  const traces = fileURLToPath(new URL('../out/notepad-readback/', import.meta.url))
  let trace
  const file = join(directory, name)
  await writeFile(file, initialValue, { flag: 'wx' })
  const notepad = join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'notepad.exe')
  const child = spawn(notepad, [file], { stdio: 'ignore' })
  await once(child, 'spawn')
  child.unref()

  let window
  const checkFile = async () => assert.ok((await readFile(file)).equals(Buffer.from(initialValue)),
    'The Notepad fixture changed on disk; preserve the test directory')
  return {
    name,
    initialValue,
    preserve: false,
    async wait() {
      window = await eventually('unique Notepad fixture window is visible', () => readOwnedWindow(name), fixtureMs)
      return window
    },
    async assertOwned() {
      assert.ok(window, 'No owned Notepad window')
      assert.deepEqual(await readOwnedWindow(name), window, 'Notepad instance or active document changed')
      await checkFile()
    },
    async record(row) {
      if (!trace) {
        await mkdir(traces, { recursive: true })
        trace = join(traces, run + '.jsonl')
        await writeFile(trace, '', { flag: 'wx' })
        console.info('Notepad readback trace: ' + trace)
      }
      await appendFile(trace, JSON.stringify({ recorded_at: new Date().toISOString(), ...row }) + '\n')
    },
    async close() {
      assert.ok(!this.preserve, 'The editor contents could not be confirmed; leaving the test window and directory for inspection')
      await checkFile()
      // The app activation shim and the process hosting the window can differ.
      // Verify the unique fixture title, HWND, PID and start time before asking it to close.
      window ??= await readOwnedWindow(name)
      assert.ok(window, 'Could not identify the test window; preserve the test directory')
      const result = await runWindows(`
        $matched = @($notepads | Where-Object {
          $_.Id -eq [int]$env:OPENPILOT_SMOKE_PID -and
          $_.MainWindowHandle.ToInt64() -eq [long]$env:OPENPILOT_SMOKE_HWND -and
          [string]$_.StartTime.ToFileTimeUtc() -eq $env:OPENPILOT_SMOKE_START
        })
        if ($matched.Count -eq 0) { 'gone'; exit 0 }
        if ($matched.Count -ne 1 -or -not $matched[0].MainWindowTitle.Contains($env:OPENPILOT_SMOKE_FIXTURE)) {
          'changed'; exit 0
        }
        if ($matched[0].CloseMainWindow()) { 'closing' } else { 'changed' }
      `, {
        OPENPILOT_SMOKE_FIXTURE: name,
        OPENPILOT_SMOKE_PID: String(window.pid),
        OPENPILOT_SMOKE_HWND: String(window.hwnd),
        OPENPILOT_SMOKE_START: window.start,
      })
      assert.notEqual(result, 'changed', 'The Notepad fixture changed and was left open')
      assert.ok(result === 'closing' || result === 'gone', 'The owned Notepad received one close request or had already exited')
      await eventually('the owned Notepad process and window exited without force', async () => {
        return await runWindows(`
          $instance = Get-Process -Id ([int]$env:OPENPILOT_SMOKE_PID) -ErrorAction SilentlyContinue
          $sameInstance = $instance -and [string]$instance.StartTime.ToFileTimeUtc() -eq $env:OPENPILOT_SMOKE_START
          $sameWindow = @($notepads | Where-Object {
            $_.MainWindowHandle.ToInt64() -eq [long]$env:OPENPILOT_SMOKE_HWND
          }).Count -ne 0
          if (-not $sameInstance -and -not $sameWindow) { 'gone' } else { 'present' }
        `, {
          OPENPILOT_SMOKE_PID: String(window.pid),
          OPENPILOT_SMOKE_HWND: String(window.hwnd),
          OPENPILOT_SMOKE_START: window.start,
        }) === 'gone'
      }, fixtureMs)
      await checkFile()
      console.info(`PASS Owned Notepad PID ${window.pid} and HWND ${window.hwnd} exited without force; session recovery records were not modified`)
    },
  }
}

export function editorLike(type, automationId, className) {
  return /^document(?:control)?$/i.test(type) ||
    (/^edit(?:control)?$/i.test(type) && /rich\s*edit|text\s*editor/i.test(`${automationId} ${className}`))
}

export function findEditorPath(node, path = []) {
  if (!node) return undefined
  const ancestry = [...path, node]
  if (editorLike(node.control_type, node.automation_id, node.class_name) && node.bounds.width > 0 && node.bounds.height > 0) {
    return ancestry
  }
  for (const child of node.children) {
    const editor = findEditorPath(child, ancestry)
    if (editor) return editor
  }
}

export async function verifyNotepadDiscovery({ evaluate, eventually, notepad, runtimePort }) {
  const owned = await notepad.wait()
  const name = JSON.stringify(notepad.name)
  const identity = { hwnd: owned.hwnd, pid: owned.pid }
  // The product shell may place the existing control panel behind desktop navigation.
  await evaluate(`document.querySelector('[data-testid="nav-desktop"]')?.click()`)
  await eventually('the actual desktop discovery form is visible', () => evaluate(
    `Boolean(document.querySelector('[data-testid="desktop-title-filter"]')?.getClientRects().length)`), fixtureMs)
  for (const path of ['/v1/desktop/windows/list', '/v1/desktop/inspect']) {
    for (const badAuth of [{}, { authorization: 'Bearer not-the-session-token' }]) {
      const denied = await fetch(`http://127.0.0.1:${runtimePort}${path}`, {
        method: 'POST', headers: { 'content-type': 'application/json', ...badAuth },
        body: '{}', signal: AbortSignal.timeout(2_000),
      })
      assert.equal(denied.status, 401, `${path} rejects missing or incorrect credentials`)
      const result = await denied.json()
      assert.equal(result.status, 'error')
      assert.equal(result.data, null)
      assert.match(result.request_id, /^[\da-f-]{36}$/)
    }
  }

  // Call the same fixed preload bridge available to the renderer, without printing unrelated titles.
  const listed = await evaluate(`(async () => {
    const response = await window.openPilot.listDesktopWindows({max_windows: 200});
    if (response.status !== 'ok') return response;
    return { status: response.status, request_id: response.request_id,
      windows: response.data.windows.filter(window => window.title.includes(${name})) };
  })()`)
  assert.equal(listed.status, 'ok', JSON.stringify(listed.error))
  assert.equal(listed.windows.length, 1, 'The real Notepad fixture is in the visible windows list')
  const [fixture] = listed.windows
  assert.equal(fixture.hwnd, owned.hwnd)
  assert.equal(fixture.pid, owned.pid)
  assert.ok(fixture.bounds.width > 0 && fixture.bounds.height > 0)

  // DOM commands here only drive OpenPilot's own Electron form. No input is sent to Notepad.
  await evaluate(`(() => {
    const input = document.querySelector('[data-testid="desktop-title-filter"]');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${name});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await evaluate('document.querySelector(\'[data-testid="desktop-list-submit"]\').click()')
  const button = `[data-testid="desktop-window-option"][data-hwnd="${owned.hwnd}"][data-pid="${owned.pid}"]`
  await eventually('OpenPilot UI lists the Notepad fixture', () => evaluate(`Boolean(document.querySelector(${JSON.stringify(button)}))`), fixtureMs)
  assert.equal(await evaluate('document.querySelectorAll(\'[data-testid="desktop-window-option"]\').length'), 1)
  await evaluate(`document.querySelector(${JSON.stringify(button)}).click()`)
  const shown = await eventually('OpenPilot UI renders the Notepad editor node', async () => {
    const nodes = await evaluate(`Array.from(document.querySelectorAll('[data-testid="desktop-tree"] [data-testid="desktop-control-node"]'),
      node => ({ type: node.dataset.controlType, id: node.dataset.automationId, cls: node.dataset.className }))`)
    return nodes.find(({ type, id, cls }) => editorLike(type, id, cls))
  }, fixtureMs)

  const inspected = await evaluate(`window.openPilot.inspectDesktopWindow({target: {title: ${JSON.stringify(fixture.title)}}, max_depth: 12, max_nodes: 300})`)
  assert.equal(inspected.status, 'ok', JSON.stringify(inspected.error))
  assert.equal(inspected.data.window.hwnd, owned.hwnd)
  assert.equal(inspected.data.window.pid, owned.pid)
  const path = findEditorPath(inspected.data.root)
  assert.ok(path, 'The real control tree contains an editor with a nonempty rectangle')
  const editor = path.at(-1)
  assert.deepEqual(shown, { type: editor.control_type, id: editor.automation_id, cls: editor.class_name })

  const missingTitle = `OpenPilot-missing-${randomUUID()}`
  const missingList = await evaluate(`window.openPilot.listDesktopWindows({title: ${JSON.stringify(missingTitle)}})`)
  assert.equal(missingList.status, 'ok', 'A title filter with no matches is an empty successful list')
  assert.deepEqual(missingList.data, { windows: [], truncated: false })
  for (const [target, options, code] of [
    [{ title: missingTitle }, {}, 'WINDOW_NOT_FOUND'],
    [{ hwnd: owned.hwnd, pid: owned.pid === 1 ? 2 : 1 }, {}, 'WINDOW_NOT_FOUND'],
    [identity, { max_nodes: 0 }, 'INVALID_REQUEST'],
  ]) {
    const result = await evaluate(`window.openPilot.inspectDesktopWindow(${JSON.stringify({ target, ...options })})`)
    assert.equal(result.status, 'error')
    assert.equal(result.error.code, code)
    assert.equal(result.data, null)
  }
  for (const limits of [{ max_depth: 0 }, { max_nodes: 1 }]) {
    const limited = await evaluate(`window.openPilot.inspectDesktopWindow(${JSON.stringify({ target: identity, ...limits })})`)
    assert.equal(limited.status, 'ok', JSON.stringify(limited.error))
    assert.equal(limited.data.node_count, 1)
    assert.equal(limited.data.root.children.length, 0)
    assert.equal(limited.data.truncated, true, 'A native tree with further nodes reports truncation')
  }

  console.info('PASS Notepad was found by title and HWND/PID, and its editor was rendered in OpenPilot')
  console.info('PASS Missing and incorrect tokens, absent windows, invalid parameters, and depth/node truncation')
  console.info(JSON.stringify({
    request_id: inspected.request_id,
    window: identity,
    node_count: inspected.data.node_count,
    truncated: inspected.data.truncated,
    warning_count: inspected.data.warnings.length,
    editor_path: path.map(({ control_type, runtime_id }) => ({ control_type, runtime_id })),
  }, null, 2))
  await evaluate(`document.querySelector('[data-testid="nav-home"]').click()`)
  assert.equal(await evaluate(`document.body.innerText.includes(${JSON.stringify(fixture.title)})`), false)
  await evaluate(`document.querySelector('[data-testid="nav-desktop"]').click()`)
  await eventually('the inspection survives a round trip to the new task page', () => evaluate(
    `document.querySelector('[data-testid="desktop-tree"]')?.parentElement.querySelector('h3').innerText.includes(${JSON.stringify(fixture.title)})`), fixtureMs)
  console.info('PASS Real Notepad inspection stays in desktop tools across navigation')
  if (process.argv.includes('--uia') && !notepad.initialValue) {
    await verifyDepthPreference(evaluate, eventually, button)
  }
  return { identity, editor, window: fixture, fixtureName: notepad.name }
}

async function verifyDepthPreference(evaluate, eventually, fixtureButton) {
  // Count nested branches in the actual UI; the root window is at depth zero.
  const tree = () => evaluate(`(() => {
    const root = document.querySelector('[data-testid="desktop-tree"]')
    if (!root?.getClientRects().length) return null
    const depth = ul => Math.max(0, ...Array.from(ul.querySelectorAll(':scope > li > ul'), child => 1 + depth(child)))
    return {
      depth: depth(root), count: root.querySelectorAll('[data-testid="desktop-control-node"]').length,
      truncated: root.parentElement.querySelector('p')?.textContent.includes('已达到读取上限') ?? false,
    }
  })()`)
  const before = await tree()
  if (before.depth <= 3) {
    console.warn('SKIP Desktop setting: this Notepad tree is too shallow to demonstrate the 3-level limit')
    return
  }
  for (const id of ['nav-settings', 'settings-desktop', 'pref-maxDepth', 'pref-maxDepth-3', 'settings-back']) {
    const element = `document.querySelector('[data-testid="${id}"]')`
    await eventually(id + ' available', () => evaluate(
      `${element}?.matches(':enabled') && ${element}.getClientRects().length`), fixtureMs)
    await evaluate(`${element}.click()`)
  }
  await evaluate(`document.querySelector(${JSON.stringify(fixtureButton)}).click()`)
  const after = await eventually('Notepad is inspected again at the selected depth', tree, fixtureMs)
  assert.equal(after.depth, 3)
  assert.equal(after.truncated, true)
  assert.ok(after.count < before.count)
  console.info(`PASS Desktop depth preference: Notepad depth ${before.depth} -> 3, ${before.count} -> ${after.count} controls, truncation visible`)
}
