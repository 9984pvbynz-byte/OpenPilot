import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { agentAction, createTaskFromUI, finishPreparedInUI } from './smoke-agent.mjs'

const patternNames = ['InvokePattern', 'ValuePattern', 'TextPattern', 'SelectionPattern', 'TogglePattern', 'ExpandCollapsePattern']
const value = 'OpenPilot 验证成功'

function pidExists(pid) {
  try { process.kill(pid, 0); return true } catch (error) {
    if (error.code === 'ESRCH') return false
    throw error
  }
}

function flatten(node) {
  return [node, ...node.children.flatMap(flatten)]
}

function ref(node) {
  assert.ok(Array.isArray(node.runtime_id) && node.runtime_id.length > 0, 'A real UIA Runtime ID is required')
  return { runtime_id: node.runtime_id }
}

async function bridge(evaluate, method, options) {
  if (method === 'setDesktopControlValue' || method === 'invokeDesktopControl') {
    return agentAction(evaluate, method === 'setDesktopControlValue' ? 'desktop.control.set-value' : 'desktop.control.invoke', options)
  }
  const result = await evaluate(`window.openPilot.${method}(${JSON.stringify(options)})`)
  assert.match(result.request_id, /^[a-f0-9-]{36}$/)
  return result
}

async function capabilities(evaluate, target, node) {
  const result = await bridge(evaluate, 'getDesktopControlCapabilities', { target, control: ref(node) })
  assert.equal(result.status, 'ok', JSON.stringify(result.error))
  for (const name of patternNames) {
    assert.ok([true, false, null].includes(result.data.patterns[name]), `Actual detection result for ${name}`)
  }
  assert.equal(result.data.exists, true)
  assert.deepEqual(result.data.control.runtime_id, node.runtime_id)
  return result
}

function verified(result, property, expected) {
  assert.equal(result.status, 'ok', JSON.stringify(result.error))
  assert.equal(result.data.verification_status, 'VERIFIED', JSON.stringify(result.data))
  assert.equal(result.data.action_performed, true)
  assert.equal(result.data.work_may_continue, false)
  assert.deepEqual(result.data.observed, { property, value: expected })
}

async function selectInUI(evaluate, eventually, title, node) {
  await evaluate(`document.querySelector('[data-testid="nav-desktop"]')?.click()`)
  await eventually('the actual desktop control form is visible', () => evaluate(
    `Boolean(document.querySelector('[data-testid="desktop-title-filter"]')?.getClientRects().length)`), 15_000)
  await evaluate(`(() => {
    const input = document.querySelector('[data-testid="desktop-title-filter"]');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${JSON.stringify(title)});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  await evaluate(`document.querySelector('[data-testid="desktop-list-submit"]').click()`)
  await eventually('the UI lists the native fixture window', () => evaluate(
    `document.querySelectorAll('[data-testid="desktop-window-option"]').length === 1`), 15_000)
  await evaluate(`document.querySelector('[data-testid="desktop-window-option"]').click()`)
  const selector = `[data-testid="control-select"][data-runtime-id='${JSON.stringify(node.runtime_id)}']`
  await eventually('the discovered control is selectable', () => evaluate(
    `Boolean(document.querySelector(${JSON.stringify(selector)}))`), 15_000)
  await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`)
  await evaluate(`document.querySelector('[data-testid="control-capabilities"]').click()`)
  await eventually('the selected control capability check completes', () => evaluate(
    `Boolean(document.querySelector('[data-testid="control-patterns"]'))`), 15_000)
}

export async function verifyNotepadControl({ evaluate, eventually, discovered, runtimePort }) {
  for (const route of ['capabilities', 'invoke', 'set-value']) {
    for (const headers of [{}, { authorization: 'Bearer not-the-session-token' }]) {
      const denied = await fetch(`http://127.0.0.1:${runtimePort}/v1/desktop/control/${route}`, {
        method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: '{}',
        signal: AbortSignal.timeout(2_000),
      })
      assert.equal(denied.status, 401)
      assert.equal((await denied.json()).error.code, 'UNAUTHORIZED')
    }
  }
  const { identity, editor } = discovered
  const detected = await capabilities(evaluate, identity, editor)
  const evidence = { application: 'Windows Notepad', target: identity, control: detected.data.control,
    patterns: detected.data.patterns, pattern_errors: detected.data.pattern_errors, method: 'UIA ValuePattern.SetValue',
    expected: value, operation: null, readback: null, restoration: null }

  if (detected.data.patterns.ValuePattern !== true) {
    const rejected = await bridge(evaluate, 'setDesktopControlValue', { target: identity, control: ref(editor), value })
    assert.equal(rejected.status, 'error', 'An unsupported real Notepad editor must refuse SetValue')
    assert.equal(rejected.error.verification_status, 'FAILED')
    evidence.method = 'Not executed: actual ValuePattern is unsupported or unavailable'
    evidence.operation = rejected
    console.info('PASS Real Notepad Pattern detection; unsupported SetValue was explicitly refused without fallback')
  } else {
    assert.equal(detected.data.value_truncated, false, 'The independent test document has a bounded original value')
    assert.equal(detected.data.current_value, '', 'Only an initially empty independent Notepad is edited')
    // One action call only. A timeout or UNKNOWN is never retried by this test.
    const result = await bridge(evaluate, 'setDesktopControlValue', { target: identity, control: ref(editor), value })
    evidence.operation = result
    const after = await capabilities(evaluate, identity, editor)
    evidence.readback = { value: after.data.current_value, truncated: after.data.value_truncated }
    // Restore our empty fixture with a distinct, explicitly requested cleanup action.
    if (after.data.current_value !== '' && !after.data.value_truncated) {
      evidence.restoration = await bridge(evaluate, 'setDesktopControlValue', { target: identity, control: ref(editor), value: '' })
      verified(evidence.restoration, 'value', '')
    }
    verified(result, 'value', value)
    assert.equal(after.data.current_value, value)
    assert.equal(after.data.value_truncated, false)
    console.info('PASS Real Notepad SetValue was verified by fresh ValuePattern readback')
  }
  // Exercise the actual control selection UI using the Runtime ID already discovered.
  const selector = `[data-testid="control-select"][data-runtime-id='${JSON.stringify(editor.runtime_id)}']`
  const selectable = await evaluate(`Boolean(document.querySelector(${JSON.stringify(selector)}))`)
  assert.equal(selectable, true, 'The real editor can be selected from the existing control tree')
  await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`)
  await evaluate(`document.querySelector('[data-testid="control-capabilities"]').click()`)
  await eventually('the capability panel displays actual Pattern support', () => evaluate(
    `Boolean(document.querySelector('[data-testid="control-patterns"]'))`), 15_000)
  console.info('CONTROL_ACCEPTANCE ' + JSON.stringify(evidence))
}

export async function launchNativeControlFixture(root, eventually) {
  const python = process.env.OPENPILOT_PYTHON || join(root, 'runtime', '.venv', 'Scripts', 'python.exe')
  const child = spawn(python, ['-u', join(root, 'scripts', 'fixtures', 'native-controls.py')], {
    cwd: root, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
  })
  let identity
  let error
  let exit
  const diagnostics = []
  child.once('error', (reason) => { error = reason })
  child.once('close', (code) => { exit = code })
  const reader = createInterface({ input: child.stdout })
  reader.on('line', (line) => { try { identity = JSON.parse(line) } catch { diagnostics.push(line) } })
  child.stderr.on('data', (data) => diagnostics.push(data.toString()))
  const close = async () => {
    child.stdin.end()
    try {
      await eventually('the owned native control fixture exits after stdin EOF', () => exit !== undefined, 10_000)
      assert.equal(exit, 0, diagnostics.join('\n'))
      if (identity) await eventually('the actual native fixture interpreter also exits', () => !pidExists(identity.pid), 10_000)
      console.info(`PASS Native control fixture launcher PID ${child.pid} and actual PID ${identity?.pid} exited with code 0`)
    } finally {
      if (exit === undefined) {
        child.kill()
        await once(child, 'close')
      }
      reader.close()
    }
  }
  try {
    await eventually('the native control fixture announces its own window', () => error || exit !== undefined || identity, 10_000)
    if (error) throw error
    assert.equal(exit, undefined, diagnostics.join('\n'))
    // A Windows venv launcher and its actual interpreter have distinct PIDs.
    assert.ok(Number.isSafeInteger(identity.pid) && identity.pid > 0 && pidExists(identity.pid))
    return { ...identity, close }
  } catch (reason) {
    await close()
    throw reason
  }
}

export async function verifyNativeControls({ evaluate, eventually, fixture }) {
  const target = { hwnd: fixture.hwnd, pid: fixture.pid }
  const listed = await bridge(evaluate, 'listDesktopWindows', { title: fixture.title })
  assert.equal(listed.status, 'ok', JSON.stringify(listed.error))
  assert.ok(listed.data.windows.some((window) => window.hwnd === target.hwnd && window.pid === target.pid))
  const tree = await bridge(evaluate, 'inspectDesktopWindow', { target, max_depth: 12, max_nodes: 500 })
  assert.equal(tree.status, 'ok', JSON.stringify(tree.error))
  const nodes = flatten(tree.data.root)
  const writable = nodes.find((node) => node.automation_id === '101')
  const readonly = nodes.find((node) => node.automation_id === '102')
  const button = nodes.find((node) => node.automation_id === '103')
  const status = nodes.find((node) => node.automation_id === '104')
  assert.ok(writable && readonly && button && status, 'Windows exposes the actual Edit, read-only Edit, Button and Static controls')
  const editCaps = await capabilities(evaluate, target, writable)
  const buttonCaps = await capabilities(evaluate, target, button)
  assert.equal(editCaps.data.patterns.ValuePattern, true)
  assert.equal(buttonCaps.data.patterns.InvokePattern, true)
  await createTaskFromUI(evaluate, eventually, '原生控件验收：写入指定文本并独立读回。')
  await selectInUI(evaluate, eventually, fixture.title, writable)
  const uiValue = 'OpenPilot 界面验证成功'
  await evaluate(`(() => {
    const input = document.querySelector('[data-testid="control-value"]');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, ${JSON.stringify(uiValue)});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  assert.equal(await evaluate(`document.querySelector('[data-testid="control-set-value"]').disabled`), false)
  await evaluate(`document.querySelector('[data-testid="control-set-value"]').click()`)
  await finishPreparedInUI(evaluate, eventually)
  assert.equal((await capabilities(evaluate, target, writable)).data.current_value, uiValue)
  const set = await bridge(evaluate, 'setDesktopControlValue', { target, control: ref(writable), value })
  verified(set, 'value', value)
  assert.equal((await capabilities(evaluate, target, writable)).data.current_value, value)
  const readOnlyCaps = await capabilities(evaluate, target, readonly)
  assert.equal(readOnlyCaps.data.is_read_only, true)
  const refused = await bridge(evaluate, 'setDesktopControlValue', { target, control: ref(readonly), value: 'must not be written' })
  assert.equal(refused.status, 'error')
  assert.equal(refused.error.verification_status, 'FAILED')
  assert.equal((await capabilities(evaluate, target, readonly)).data.current_value, 'read-only fixture')
  const invoke = await bridge(evaluate, 'invokeDesktopControl', {
    target, control: ref(button), verification: { control: ref(status), property: 'name', expected: 'Invoked:1' },
  })
  verified(invoke, 'name', 'Invoked:1')
  // This second, distinct action intentionally has no verification condition.
  const unknown = await bridge(evaluate, 'invokeDesktopControl', { target, control: ref(button) })
  assert.equal(unknown.status, 'ok')
  assert.equal(unknown.data.verification_status, 'UNKNOWN')
  assert.equal(unknown.data.action_performed, true)
  const fresh = await capabilities(evaluate, target, status)
  assert.equal(fresh.data.control.name, 'Invoked:2', 'Exactly two explicitly requested Invoke calls occurred')
  console.info('PASS Real Windows Edit SetValue/readback VERIFIED; read-only refused; Button Invoke/postcondition VERIFIED; no-postcondition UNKNOWN')
  console.info('CONTROL_ACCEPTANCE ' + JSON.stringify({ application: 'test-owned native Win32 controls', target,
    edit_patterns: editCaps.data.patterns, button_patterns: buttonCaps.data.patterns, set, refused, invoke, unknown,
    final_invoke_count: fresh.data.control.name }))
}
