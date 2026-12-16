import assert from 'node:assert/strict'
import { once } from 'node:events'
import { mkdir, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { callAgent, createTaskFromUI, withNotepadRestore } from './smoke-agent.mjs'
import { editorLike, findEditorPath } from './smoke-uia.mjs'
import { waitForMotion } from './smoke-motion.mjs'

const model = 'isolated-notepad-planner'
const alternate = 'isolated-notepad-fast'
const expected = '你好，我是 OpenPilot'
const steps = ['desktop.windows.list', 'desktop.inspect', 'desktop.control.capabilities', 'desktop.control.set-value']

// This fixture only sees the same compact observations as a real planning channel.
// It must use refs from the last observation, never inject a HWND or Runtime ID.
function choose(context, turn, notepad, { goal, value }) {
  assert.ok(context.goal === goal)
  const decision = { tool: steps[turn], title: null, window: null, control: null, value: null,
    verify_control: null, verify_property: null, expected: null, start: null, quote: null, answer: null, field_plan: null }
  if (turn === 0) return { ...decision, title: notepad.name }
  assert.equal(context.windows.length, 1)
  const [window] = context.windows
  assert.ok(window.title.includes(notepad.name) && window.ref)
  if (turn === 1) return { ...decision, window: window.ref }
  assert.equal(context.window, window.ref)
  const editor = context.controls.find(c => c.ref && editorLike(c.control_type, c.automation_id, c.class_name))
  assert.ok(editor)
  if (turn === 2) return { ...decision, control: editor.ref }
  assert.equal(turn, 3)
  const state = context.capabilities.find(c => c.control === editor.ref)
  assert.ok(state?.allowed_operations.includes('set-value'))
  assert.ok(state.current_value === notepad.initialValue)
  return { ...decision, control: editor.ref, value }
}

async function startPlanner(notepad, scenario) {
  const server = createServer(async (request, response) => {
    response.setHeader('Content-Type', 'application/json')
    const { calls, model: selected, beforeWrite } = scenario
    try {
      assert.ok(!request.headers.authorization)
      if (request.method === 'GET' && request.url === '/v1/models') {
        response.end(JSON.stringify({ object: 'list', data: [{ id: model }, { id: alternate }] }))
        return
      }
      assert.ok(request.method === 'POST' && request.url === '/v1/chat/completions')
      let body = ''
      request.setEncoding('utf8')
      for await (const chunk of request) {
        body += chunk
        assert.ok(body.length < 512 * 1024)
      }
      const payload = JSON.parse(body)
      assert.ok(payload.model === selected && payload.response_format?.type === 'json_schema')
      const content = payload.messages.at(-1).content
      assert.ok(!/"(?:hwnd|pid|runtime_id)"\s*:/.test(content))
      const context = JSON.parse(content)
      const decision = choose(context, calls.length, notepad, scenario)
      calls.push(decision.tool)
      if (decision.tool === 'desktop.control.set-value' && beforeWrite) await beforeWrite()
      const message = { role: 'assistant', content: JSON.stringify(decision) }
      response.end(JSON.stringify({ model: selected, choices: [{ message, finish_reason: 'stop' }] }))
    } catch {
      // Do not log request bodies, control text, or headers, even on test failures.
      console.error(`Planner fixture rejected request at turn ${calls.length + 1}`)
      calls.push('rejected')
      response.writeHead(400).end('{}')
    }
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  return { server, switchTo: next => { scenario = next }, url: `http://127.0.0.1:${server.address().port}/v1` }
}

function verifyObservations(detail, target, notepad) {
  assert.deepEqual(detail.executions.map(e => e.tool_id), steps.slice(0, 3))
  assert.ok(detail.executions.every(e => e.status === 'SUCCEEDED'))
  const [list, inspection, state] = detail.executions.map(e => e.output)
  assert.equal(list.windows.length, 1)
  for (const window of [list.windows[0], inspection.window, state.window]) {
    assert.equal(window.hwnd, target.hwnd)
    assert.equal(window.pid, target.pid)
    assert.ok(window.title.includes(notepad.name))
  }
  const editor = findEditorPath(inspection.root)?.at(-1)
  assert.ok(editor?.runtime_id?.length)
  const control = { runtime_id: editor.runtime_id }
  assert.deepEqual(state.control.runtime_id, control.runtime_id)
  assert.ok(state.allowed_operations.includes('set-value') && !state.value_truncated && state.current_value === notepad.initialValue)
  return control
}

function verifyPending(detail, target, notepad) {
  assert.equal(detail.task.status, 'AWAITING_CONFIRMATION')
  assert.deepEqual(detail.steps.map(s => s.tool_id), steps)
  const control = verifyObservations(detail, target, notepad)
  const pending = detail.authorizations.filter(item => item.status === 'PENDING')
  assert.equal(pending.length, 1)
  assert.equal(pending[0].risk_level, 'HIGH')
  const scope = pending[0].requested_scope
  assert.equal(scope.task_id, detail.task.task_id)
  assert.equal(scope.step_id, detail.task.current_step_id)
  assert.equal(scope.tool_id, 'desktop.control.set-value')
  assert.deepEqual(scope.input.target, target)
  assert.deepEqual(scope.input.control, control)
  assert.equal(scope.input.value, expected)
  assert.deepEqual(scope.verification, { target, control, property: 'value', expected })
  return { control, scope }
}

async function checkNarrowAuthorization(page, evaluate, eventually, capture) {
  await page.send('Page.bringToFront')
  await page.send('Emulation.setDeviceMetricsOverride', { width: 470, height: 900, deviceScaleFactor: 1, mobile: false })
  const panel = 'document.querySelector(".task-thread .thread-authorization")'
  const button = panel + '.querySelector("[data-testid=authorization-grant]")'
  try {
    await eventually('narrow task thread', () => evaluate(`innerWidth === 470 && document.querySelector('.sidebar').hidden &&
      ${panel}?.clientWidth < 470`), 5_000)
    await evaluate(`(() => {
      const summary = ${panel}.querySelector('summary')
      summary.focus()
      summary.click()
      ${panel}.scrollIntoView({block: 'center'})
    })()`)
    // A scrollable <pre> may itself be a keyboard stop between summary and grant.
    for (let i = 0; i < 2; i++) {
      for (const type of ['rawKeyDown', 'keyUp']) {
        await page.send('Input.dispatchKeyEvent', { type, key: 'Tab', code: 'Tab', windowsVirtualKeyCode: 9 })
      }
      if (!await evaluate(`document.activeElement === ${panel}.querySelector('pre')`)) break
    }
    assert.equal(await evaluate(`${panel}.querySelector('details').open`), true)
    assert.equal(await evaluate(`${button}.matches(':focus-visible')`), true, 'Tab reaches the grant button')
    assert.equal(await evaluate(`[document.documentElement, document.querySelector('#main-content'), ${panel}, ${panel}.querySelector('pre')]
      .every(e => e.scrollWidth <= e.clientWidth + 1)`), true, 'No horizontal overflow in the expanded scope')
    await waitForMotion(evaluate)
    await eventually('hover grant at 470px', async () => {
      const point = await evaluate(`(() => {
        const box = ${button}.getBoundingClientRect()
        const x = box.left + box.width / 2, y = box.top + box.height / 2
        return ${button}.contains(document.elementFromPoint(x, y)) && { x, y }
      })()`)
      if (!point) return false
      await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...point })
      return evaluate(`${button}.matches(':hover')`)
    }, 5_000)
    await capture('authorization-470.png')
  } finally {
    await page.send('Emulation.clearDeviceMetricsOverride')
    await evaluate(`${panel}.querySelector('details').open = false`)
  }
}

async function selectFullAccess(page, evaluate, eventually, capture) {
  const wait = (label, expression) => eventually(label, () => evaluate(expression), 8_000)
  const node = (id, suffix = '') => `document.querySelector('[data-testid="task-${id}"]${suffix}')`
  const key = async (key, windowsVirtualKeyCode) => {
    const event = { key, code: key, windowsVirtualKeyCode }
    await page.send('Input.dispatchKeyEvent', { ...event, type: key === 'Enter' ? 'keyDown' : 'rawKeyDown', text: key === 'Enter' ? '\r' : '' })
    await page.send('Input.dispatchKeyEvent', { ...event, type: 'keyUp' })
  }
  const pointAt = async (element, click = false) => {
    await waitForMotion(evaluate)
    const center = await evaluate(`(() => {
      const e = ${element}
      const box = e.getBoundingClientRect()
      const x = box.left + box.width / 2, y = box.top + box.height / 2
      return e.contains(document.elementFromPoint(x, y)) && { x, y }
    })()`)
    assert.ok(center, 'The target is visible and unobstructed')
    await page.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...center })
    await wait('option hover', `${element}.matches(':hover')`)
    if (click) for (const type of ['mousePressed', 'mouseReleased']) {
      await page.send('Input.dispatchMouseEvent', { type, ...center, button: 'left', clickCount: 1 })
    }
  }
  const checkLayout = async id => {
    await waitForMotion(evaluate)
    assert.equal(await evaluate(`(() => {
      const menu = ${node(id + '-menu')}
      const box = menu.getBoundingClientRect()
      const trigger = ${node(id)}.getBoundingClientRect()
      return box.left >= 0 && box.top >= 0 && box.right <= innerWidth && box.bottom <= innerHeight &&
        box.right >= trigger.left && box.left <= trigger.right &&
        [menu, document.documentElement, document.querySelector('#main-content'), document.querySelector('.composer')]
          .every(el => el.scrollWidth <= el.clientWidth + 1)
    })()`), true, `${id} menu in view with no horizontal overflow`)
  }
  const access = node('access'), full = node('access-option', '[data-access=full]')
  const picker = node('model'), option = node('model-option', `[data-model-id="${alternate}"]`)
  // The restore step can put Notepad in front and throttle the resize event.
  await page.send('Page.bringToFront')
  await page.send('Emulation.setDeviceMetricsOverride', { width: 470, height: 900, deviceScaleFactor: 1, mobile: false })
  try {
    await wait('470px, sidebar collapsed', "innerWidth === 470 && document.querySelector('.sidebar').hidden")
    assert.equal(await evaluate(`${access}?.dataset.access`), 'confirm')
    assert.equal(await evaluate(`${picker}?.dataset.modelId`), model)
    for (const [id, trigger, next] of [['access', access, full], ['model', picker, option]]) {
      await pointAt(trigger, true)
      await wait(id + ' current selection focused', `${next}?.ariaChecked === 'false' &&
        ${node(id + '-option', '[aria-checked=true]')}?.matches(':focus')`)
      await key('ArrowDown', 40)
      await wait(id + ' keyboard focus', `${next}.matches(':focus-visible')`)
      await pointAt(next)
      await checkLayout(id)
      await capture(`composer-${id}-470.png`)
      await key('Enter', 13)
      await wait(id + ' selected', `${trigger}.ariaExpanded === 'false' && ${trigger}.matches(':focus')`)
      await pointAt(trigger, true)
      await wait(id + ' selected on reopen', `${next}?.ariaChecked === 'true'`)
      if (id === 'model') await capture('composer-full-access-470.png')
      await key('Escape', 27)
      await wait(id + ' Escape returns focus', `${trigger}.ariaExpanded === 'false' && ${trigger}.matches(':focus')`)
    }
  } finally {
    await page.send('Emulation.clearDeviceMetricsOverride')
  }
  await wait('full access and alternate model survive resize', `innerWidth > 470 && !document.querySelector('.sidebar').hidden &&
    ${access}.dataset.access === 'full'
    && ${picker}.dataset.modelId === '${alternate}' && !${node('create')}.disabled`)
  await pointAt(picker, true)
  await wait('selected model is checked', `${option}?.ariaChecked === 'true'`)
  await checkLayout('model')
  await capture('composer-full-access.png')
  await pointAt("document.querySelector('#goal-input')", true)
  await wait('outside click dismisses the menu', `${picker}.ariaExpanded === 'false'`)
  const draft = await evaluate("document.querySelector('#goal-input').value")
  const byId = id => `document.querySelector('[data-testid="${id}"]')`
  for (const id of ['nav-settings', 'settings-models', 'model-name', 'settings-tasks',
    'pref-defaultMode', 'pref-defaultMode-manual', 'settings-general', 'settings-reset', 'settings-back']) {
    await wait(id, `${byId(id)}?.matches(':enabled') && ${byId(id)}.getClientRects().length`)
    if (id !== 'model-name') await evaluate(`${byId(id)}.click()`)
  }
  await wait('browsing settings and changing defaults preserves current choices', `
    ${access}.dataset.access === 'full' && ${picker}.dataset.modelId === '${alternate}' && !${node('create')}.disabled`)
  assert.equal(await evaluate("document.querySelector('#goal-input').value"), draft)
}

export async function verifyAgentLoop({ evaluate, eventually, notepad, root, page }) {
  const { hwnd, pid } = await notepad.wait()
  await page.send('Emulation.setFocusEmulationEnabled', { enabled: true })
  const target = { hwnd, pid }
  const goal = `请将记事本“${notepad.name}”的全部内容替换为“${expected}”，并读回确认。`
  const output = join(root, 'out', 'loop-acceptance')
  await mkdir(output, { recursive: true })
  const artifacts = new Map()
  let report
  const capture = async (name) => {
    // Notepad may obscure Electron and suspend animation frames.
    await page.send('Page.bringToFront')
    await waitForMotion(evaluate)
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    artifacts.set(name, Buffer.from(data, 'base64'))
  }
  const call = (method, options) => callAgent(evaluate, method, options)
  const thread = (selector, property) => evaluate(
    `document.querySelector(${JSON.stringify('.task-thread ' + selector)})?.${property}`)
  assert.equal((await call('listModelChannels', {})).channels.length, 0, 'Fresh model profile required')
  assert.equal((await call('listAgentTasks', {})).tasks.length, 0, 'Fresh task profile required')
  const standard = { goal, model, value: expected, calls: [] }
  const { server, switchTo, url } = await startPlanner(notepad, standard)
  try {
    const channel = await call('createModelChannel', {
      provider_id: 'openai-compatible', model_id: model, display_name: '本地规划测试', base_url: url,
      model_capabilities: { text_generation: true, structured_output: true },
    })
    assert.equal(channel.api_key_reference, null)
    const routing = await call('setDefaultModel', { channel_id: channel.id })
    assert.equal(routing.default_channel_id, channel.id)
    await checkTaskDefaults(evaluate, eventually)
    const task_id = await createTaskFromUI(evaluate, eventually, goal, 'auto')
    const grant = '[data-testid="authorization-grant"]'
    await eventually('automatic discovery reaches the one visible authorization', async () =>
      await thread(grant, 'disabled') === false && await thread(grant, 'getClientRects().length'), 30_000)
    assert.deepEqual(standard.calls, steps)
    const { control, scope } = verifyPending(await call('getAgentTask', { task_id }), target, notepad)
    const renderedScope = await thread('[data-testid="authorization-scope"]', 'textContent')
    assert.deepEqual(JSON.parse(renderedScope), scope)
    assert.equal(await thread('.thread-authorization blockquote', 'textContent'), expected)
    assert.ok((await thread('[data-testid="authorization-target"]', 'textContent'))?.includes(notepad.name))
    await capture('authorization.png')
    await checkNarrowAuthorization(page, evaluate, eventually, capture)
    await withNotepadRestore(evaluate, target, control, notepad, expected, async guard => {
      // Compare and click in one renderer turn: never grant if navigation or a refresh replaced the request.
      assert.equal(await evaluate(`(() => {
        const thread = document.querySelector('[data-testid="task-identity"][data-mode="auto"]')
        const button = thread?.querySelector('[data-testid="authorization-grant"]:enabled')
        if (!button || thread.dataset.taskId !== ${JSON.stringify(task_id)} ||
            button.closest('.thread-authorization')?.querySelector('[data-testid="authorization-scope"]')?.textContent !== ${JSON.stringify(renderedScope)}) return false
        button.click()
        return true
      })()`), true)
      report = await verifyCompletion(task_id, standard, guard)
    }, 'confirm')

    async function verifyCompletion(task_id, { model, goal, calls, value }, guard) {
      await eventually('automatic task reaches a result', () => evaluate(
        `['COMPLETED','FAILED','UNKNOWN','CANCELLED','PAUSED'].includes(document.querySelector(
          '[data-task-id="${task_id}"][data-mode="auto"]')?.dataset.status)`), 20_000)
      const detail = await call('getAgentTask', { task_id })
      const { events } = await call('getAgentTaskEvents', { task_id, after_sequence: 0 })
      await guard.checkTask(detail, events)
      await eventually('the frontend receives the persisted completion event', () => evaluate(
        `Boolean(document.querySelector('[data-task-id="${task_id}"][data-mode="auto"] [data-event-type="task.completed"]'))`), 5_000)
      const full = model === alternate
      assert.equal(detail.task.metadata.agent_access ?? 'confirm', full ? 'full' : 'confirm')
      assert.deepEqual(detail.task.metadata.planner_model, { channel_id: channel.id, model_id: model, channel_updated_at: channel.updated_at })
      assert.deepEqual(detail.executions.map(e => e.tool_id), steps)
      assert.ok(detail.executions.every(e => e.status === 'SUCCEEDED' && e.executed === true))
      assert.equal(detail.task.result.verification_status, 'VERIFIED')
      assert.deepEqual(calls, steps, 'No extra model decision after grant')
      const readback = '.thread-readback[data-verification-status="VERIFIED"] blockquote'
      assert.ok(await thread(readback, 'getClientRects().length'))
      assert.ok(await thread(readback, 'textContent') === value, 'Unexpected displayed readback')
      assert.equal(events.some(e => e.type === 'task.status.changed' && e.data.status === 'AWAITING_CONFIRMATION'), !full)
      const writeGrants = detail.authorizations.filter(a => a.risk_level === 'HIGH')
      assert.equal(writeGrants.length, 1)
      const [writeGrant] = writeGrants
      assert.equal(writeGrant.status, 'CONSUMED')
      assert.deepEqual(writeGrant.granted_scope, writeGrant.requested_scope)
      assert.deepEqual(writeGrant.granted_scope.input, { ...scope.input, value })
      const grants = events.filter(e => e.type === 'authorization.granted' && e.data.authorization_id === writeGrant.authorization_id)
      assert.equal(grants.length, 1)
      if (full) assert.equal(grants[0].data.policy, 'task_full_access')
      else assert.equal(grants[0].data.decision, 'grant')
      const sequence = events.map(({ sequence, type }) => ({ sequence, type }))
      assert.deepEqual(events.map(e => e.sequence), Array.from({ length: detail.task.last_sequence }, (_, i) => i + 1))
      assert.deepEqual(events.filter(e => e.type === 'tool.execution.started').map(e => e.data.tool_id), steps)
      assert.deepEqual(events.filter(e => ['verification.started', 'verification.completed', 'task.completed'].includes(e.type))
        .map(e => e.type), ['verification.started', 'verification.completed', 'task.completed'])
      assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('.task-thread [data-testid="task-event"]'),
        row => ({ sequence: Number(row.dataset.sequence), type: row.dataset.eventType }))`), sequence)
      await capture(full ? 'full-completed.png' : 'completed.png')
      return { captured_at: new Date().toISOString(), model, goal, task_id, target, control,
        decisions: calls, result: detail.task.result, events: sequence }
    }

    const value = 'OpenPilot 模型切换验证'
    const full = {
      model: alternate, goal: goal.replace(expected, value), value, calls: [],
      // Full access has no approval pause. Refuse to return even a mock write
      // decision until the actual three reads identify the original fixture.
      async beforeWrite() {
        const matching = (await call('listAgentTasks', {})).tasks.filter(t => t.goal === full.goal)
        assert.equal(matching.length, 1)
        const detail = await call('getAgentTask', { task_id: matching[0].task_id })
        assert.equal(detail.task.metadata.agent_access, 'full')
        assert.equal(detail.task.metadata.planner_model.model_id, alternate)
        assert.deepEqual(verifyObservations(detail, target, notepad), control)
        await notepad.assertOwned()
      },
    }
    switchTo(full)
    await withNotepadRestore(evaluate, target, control, notepad, value, async guard => {
      const id = await createTaskFromUI(evaluate, eventually, full.goal, 'auto',
        () => selectFullAccess(page, evaluate, eventually, capture))
      assert.notEqual(id, task_id)
      report.full_access = await verifyCompletion(id, full, guard)
      assert.deepEqual(await call('getModelRouting', {}), routing)
      assert.deepEqual((await call('listModelChannels', {})).channels, [channel])
      await evaluate(`document.querySelector('[data-testid="nav-home"]').click()`)
      await eventually('new tasks start with confirmation and the configured model', () => evaluate(
        `document.querySelector('[data-testid="task-access"]')?.dataset.access === 'confirm' &&
        document.querySelector('[data-testid="task-model"]')?.dataset.modelId === '${model}'`), 8_000)
    }, 'full')
    for (const [name, data] of artifacts) await writeFile(join(output, name), data)
    await writeFile(join(output, 'notepad.json'), JSON.stringify(report, null, 2))
    console.info(`PASS Loopback mock planner, real Notepad PID ${pid}, mode switch, 470px grant focus/hover, 3 automatic reads, 1 UI grant, 1 write, verified “${expected}”, ${report.events.length} ordered events`)
    console.info(`PASS 470px composer, keyboard/hover/Escape, full access, 4 calls to ${alternate}, no confirmation pause, 1 write, independent verification, ${report.full_access.events.length} ordered events, unchanged defaults`)
  } finally {
    const closed = once(server, 'close')
    server.close()
    server.closeAllConnections()
    await closed
  }
}

// Use a configured, isolated channel, without submitting anything under the changed defaults.
async function checkTaskDefaults(evaluate, eventually) {
  const node = id => `document.querySelector('[data-testid="${id}"]')`
  const click = async id => {
    await eventually(id + ' available', () => evaluate(
      `${node(id)}?.matches(':enabled') && ${node(id)}.getClientRects().length`), 5_000)
    await evaluate(`${node(id)}.click()`)
  }
  const check = async (mode, access) => {
    await click('settings-back')
    assert.equal(await evaluate(`${node('task-access')}.dataset.access`), 'confirm', 'Applying defaults must not upgrade the current draft')
    await click('nav-home')
    await eventually(`new ${mode} task starts with ${access}`, () => evaluate(
      `${node('task-model')}?.dataset.modelId === '${model}' && ${node('task-mode')}.dataset.mode === '${mode}' &&
       ${node('task-access')}.dataset.access === '${access}' && ${node('task-access')}.disabled === ${mode === 'manual'}`), 8_000)
  }
  await click('nav-settings')
  await click('settings-tasks')
  await click('pref-defaultAccess')
  await click('pref-defaultAccess-full')
  await check('auto', 'full')
  await click('task-mode')
  assert.equal(await evaluate(`${node('task-mode')}.dataset.mode`), 'manual')
  await click('task-mode')
  assert.equal(await evaluate(`${node('task-mode')}.dataset.mode`), 'auto')
  assert.equal(await evaluate(`${node('task-access')}.dataset.access`), 'confirm', 'Manual mode drops full access')
  await click('nav-settings')
  await click('settings-back')
  assert.equal(await evaluate(`${node('task-access')}.dataset.access`), 'confirm', 'Returning does not restore full access')
  await click('nav-settings')
  await click('settings-tasks')
  await click('pref-defaultMode')
  await click('pref-defaultMode-manual')
  await check('manual', 'confirm')
  await click('nav-settings')
  await click('settings-reset')
  await check('auto', 'confirm')
  console.info('PASS Task defaults: explicit full access, manual mode, reset to confirmation, configured model retained')
}
