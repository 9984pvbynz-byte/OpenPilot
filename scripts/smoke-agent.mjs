import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { notepadReadback } from './notepad-readback.mjs'

export async function callAgent(evaluate, method, options) {
  const response = await evaluate(`window.openPilot.${method}(${JSON.stringify(options)})`)
  assert.equal(response.status, 'ok', JSON.stringify(response.error))
  return response.data
}

export async function createTaskFromUI(evaluate, eventually, goal, mode = 'manual', configure) {
  await evaluate(`document.querySelector('[data-testid="nav-home"]').click()`)
  if (mode === 'auto') {
    await eventually('configured planning channel enables automatic mode by default', () => evaluate(
      `Boolean(document.querySelector('[data-testid="task-mode"][data-mode="auto"]'))`), 10_000)
    const toggle = `document.querySelector('[data-testid="task-mode"]')`
    for (const next of ['manual', 'auto']) {
      await evaluate(`${toggle}.click()`)
      await eventually('composer switches to ' + next, () => evaluate(
        `${toggle}?.dataset.mode === '${next}' && ${toggle}.ariaPressed === '${next === 'auto'}'`), 5_000)
    }
  }
  await evaluate(`(() => {
    const input = document.querySelector('#goal-input');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, ${JSON.stringify(goal)});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  await eventually('home composer has loaded routing and is ready', () => evaluate(
    `document.querySelector('[data-testid="task-create"]')?.disabled === false`), 10_000)
  await configure?.()
  await evaluate(`document.querySelector('[data-testid="task-create"]').click()`)
  await eventually('the home composer creates a persistent backend Task', () => evaluate(
    `Boolean(document.querySelector('[data-testid="task-identity"]')?.dataset.taskId)`), 15_000)
  const taskId = await evaluate(`document.querySelector('[data-testid="task-identity"]').dataset.taskId`)
  const detail = await callAgent(evaluate, 'getAgentTask', { task_id: taskId })
  assert.equal(detail.task.goal, goal)
  if (mode === 'auto') assert.equal(detail.task.metadata.agent_mode, 'auto')
  else assert.equal(detail.task.status, 'CREATED')
  return taskId
}

function checkSetValueScope(scope, taskId, input) {
  assert.ok(scope.task_id === taskId && scope.tool_id === 'desktop.control.set-value' &&
    isDeepStrictEqual(scope.input, { timeout_ms: 4000, ...input }) &&
    isDeepStrictEqual(scope.verification, { target: input.target, control: input.control, property: 'value', expected: input.value }),
  'Refusing unexpected SetValue scope')
}

/** This test explicitly grants each exact operation on its own controlled fixture. */
export async function agentAction(evaluate, tool_id, input, { beforeExecute, afterTask } = {}) {
  const create = await callAgent(evaluate, 'createAgentTask', { command_id: randomUUID(), goal: `Fixture acceptance: ${tool_id}` })
  const task_id = create.task.task_id
  const prepared = await callAgent(evaluate, 'prepareAgentStep', { command_id: randomUUID(), task_id, tool_id, input })
  const step = prepared.steps.at(-1)
  const auth = prepared.authorizations.at(-1)
  assert.equal(auth.status, 'PENDING')
  assert.ok(step.task_id === task_id && step.tool_id === tool_id && auth.step_id === step.step_id)
  if (tool_id === 'desktop.control.set-value') {
    checkSetValueScope(step, task_id, input)
    checkSetValueScope(auth.requested_scope, task_id, input)
  }
  await callAgent(evaluate, 'decideAgentAuthorization', { command_id: randomUUID(), task_id, authorization_id: auth.authorization_id, decision: 'grant' })
  await beforeExecute?.(task_id)
  const executed = await callAgent(evaluate, 'executeAgentStep', { command_id: randomUUID(), task_id, step_id: step.step_id })
  const execution = executed.executions.at(-1)
  const final = execution.status === 'SUCCEEDED' && step.verification
    ? await callAgent(evaluate, 'verifyAgentTask', { command_id: randomUUID(), task_id }) : executed
  if (afterTask) await afterTask(final, (await callAgent(evaluate, 'getAgentTaskEvents', { task_id, after_sequence: 0 })).events)
  const base = { request_id: execution.request_id, task_id, task_status: final.task.status, execution }
  return execution.output ? { ...base, status: 'ok', data: execution.output, error: null }
    : { ...base, status: 'error', data: null, error: { ...execution.error, verification_status: execution.verification_status, work_may_continue: execution.work_may_continue } }
}

export async function finishPreparedInUI(evaluate, eventually, taskId, expectedInput, { beforeExecute, afterTask } = {}) {
  await evaluate(`document.querySelector('[data-testid="nav-task"]').click()`)
  // The desktop tools stay mounted in the background so their selection survives navigation.
  const root = `.task-thread[data-mode="manual"][data-task-id="${taskId}"]`
  const thread = (selector, property) => evaluate(
    `document.querySelector(${JSON.stringify(root + ' ' + selector)})?.${property}`)
  const click = async (id, scope = null) => assert.equal(await evaluate(`(() => {
    const button = document.querySelector(${JSON.stringify(root + ' [data-testid="' + id + '"]:enabled')})
    const expected = ${JSON.stringify(scope)}
    if (!button || (expected !== null && button.closest('.thread-authorization')
      ?.querySelector('[data-testid="authorization-scope"]')?.textContent !== expected)) return false
    button.click()
    return true
  })()`), true, 'Task or authorization changed before ' + id)
  await eventually('the UI shows the exact pending authorization', async () =>
    await thread('[data-testid="authorization-grant"]', 'disabled') === false, 15_000)
  const rendered = await thread('[data-testid="authorization-scope"]', 'textContent')
  checkSetValueScope(JSON.parse(rendered), taskId, expectedInput)
  assert.ok(await thread('.thread-authorization blockquote', 'textContent') === expectedInput.value)
  await click('authorization-grant', rendered)
  await eventually('the granted step can execute', async () =>
    await thread('[data-testid="task-execute"]', 'disabled') === false, 15_000)
  await beforeExecute?.(taskId)
  await click('task-execute')
  const waitForResult = (allowVerify) => eventually('the manual task reaches a result or requires verification', async () => {
    const status = await thread('[data-testid="task-status"]', 'dataset.status')
    if (['FAILED', 'UNKNOWN', 'CANCELLED', 'PAUSED', 'COMPLETED'].includes(status)) return status
    if (allowVerify && status === 'VERIFYING' && await thread('[data-testid="task-verify"]', 'disabled') === false) return status
  }, 15_000)
  const status = await waitForResult(true)
  let result = status
  if (status === 'VERIFYING') {
    await click('task-verify')
    result = await waitForResult(false)
  }
  await afterTask?.()
  assert.equal(status, 'VERIFYING', 'A successful manual action must require independent verification')
  assert.equal(result, 'COMPLETED', 'Independent verification did not confirm the task')
  await eventually('the frontend receives the persisted completion event', () =>
    thread('[data-testid="task-event"][data-event-type="task.completed"]', 'dataset.sequence'), 15_000)
  const readback = '.thread-readback[data-verification-status="VERIFIED"] blockquote'
  assert.ok(await thread(readback, 'getClientRects().length'), 'The verified value is visible outside the collapsed details')
  assert.ok(await thread(readback, 'textContent') === expectedInput.value, 'Unexpected displayed readback')
  assert.equal(await thread('[data-testid="task-details"]', 'open'), false)
  const sequences = await evaluate(`Array.from(document.querySelectorAll('${root} [data-testid="task-event"]'), row => Number(row.dataset.sequence))`)
  assert.ok(sequences.length > 0)
  assert.deepEqual(sequences, [...new Set(sequences)].sort((a, b) => a-b))
}

export async function verifyAgentNotepad({ evaluate, eventually, discovered, notepad, root, page }) {
  const { identity, editor } = discovered
  const control = { runtime_id: editor.runtime_id }
  const expected = 'OpenPilot Phase 2.0 任务验证成功'
  const task_id = await createTaskFromUI(evaluate, eventually, '手动验收：将独立记事本控件值设为指定文本，并精确读回。')
  for (const [tool_id, input] of [
    ['desktop.windows.list', { title: notepad.name }],
    ['desktop.inspect', { target: identity, max_depth: 12, max_nodes: 300 }],
    ['desktop.control.capabilities', { target: identity, control }],
  ]) {
    const planned = await callAgent(evaluate, 'prepareAgentStep', { command_id: randomUUID(), task_id, tool_id, input })
    assert.equal(planned.authorizations.at(-1).risk_level, 'LOW')
    assert.equal(planned.authorizations.at(-1).status, 'GRANTED')
    const read = await callAgent(evaluate, 'executeAgentStep', { command_id: randomUUID(), task_id, step_id: planned.steps.at(-1).step_id })
    assert.equal(read.executions.at(-1).status, 'SUCCEEDED')
    if (tool_id === 'desktop.windows.list') assert.ok(read.executions.at(-1).output.windows.some(window => window.hwnd === identity.hwnd && window.pid === identity.pid))
    if (tool_id === 'desktop.inspect') assert.equal(read.executions.at(-1).output.window.hwnd, identity.hwnd)
    if (tool_id === 'desktop.control.capabilities') {
      const state = read.executions.at(-1).output
      assert.ok(state.value_truncated === false && state.current_value === notepad.initialValue, 'Unexpected initial editor content')
    }
  }

  // Preserve the existing desktop selection UI; prepare never executes the action.
  await evaluate(`document.querySelector('[data-testid="nav-desktop"]').click()`)
  const selector = `[data-testid="control-select"][data-runtime-id='${JSON.stringify(editor.runtime_id)}']`
  await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`)
  await evaluate(`document.querySelector('[data-testid="control-capabilities"]').click()`)
  await eventually('the actual selected Notepad control capability snapshot is shown', () => evaluate(
    `Boolean(document.querySelector('[data-testid="control-patterns"]'))`), 15_000)
  await evaluate(`(() => {
    const input = document.querySelector('[data-testid="control-value"]');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, ${JSON.stringify(expected)});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  await evaluate(`document.querySelector('[data-testid="control-set-value"]').click()`)
  let detail, events, screenshot
  await withNotepadRestore(evaluate, identity, control, notepad, expected, async guard => {
    await finishPreparedInUI(evaluate, eventually, task_id, { target: identity, control, value: expected }, {
      beforeExecute: id => guard.sample('write-authorized', notepad.initialValue, true, id),
      async afterTask() {
        detail = await callAgent(evaluate, 'getAgentTask', { task_id })
        events = await callAgent(evaluate, 'getAgentTaskEvents', { task_id, after_sequence: 0 })
        await guard.checkTask(detail, events.events)
      },
    })
    assert.deepEqual(events.events.map(e => e.sequence), Array.from({ length: detail.task.last_sequence }, (_, i) => i+1))
    screenshot = await page.send('Page.captureScreenshot', { format: 'png' })
  })
  const output = join(root, 'out', 'agent-acceptance')
  await mkdir(output, { recursive: true })
  await writeFile(join(output, 'notepad.json'), JSON.stringify({ captured_at: new Date().toISOString(),
    application: 'Windows Notepad', target: identity, control, detail, events: events.events }, null, 2))
  await writeFile(join(output, 'notepad.png'), Buffer.from(screenshot.data, 'base64'))
  console.info('PASS Real Notepad Task created from UI, exact authorization, SetValue, independent verification and ordered frontend events')
  console.info('AGENT_ACCEPTANCE ' + JSON.stringify({ application: 'Windows Notepad', task_id, target: identity, control,
    expected, execution: detail.executions.at(-1), result: detail.task.result,
    event_sequences: events.events.map(e => ({ sequence: e.sequence, type: e.type })) }))
  return detail
}

// Fail closed: a later matching value cannot erase an earlier failure.
export async function withNotepadRestore(evaluate, target, control, notepad, expected, verify, mode = 'manual') {
  notepad.preserve = true
  const guard = notepadReadback(notepad, target, control, expected, mode,
    () => callAgent(evaluate, 'getDesktopControlCapabilities', { target, control }))
  try {
    await guard.sample('before-write', notepad.initialValue, true)
    await verify(guard)
    const readback = await guard.beforeRestore()
    const restoration = await agentAction(evaluate, 'desktop.control.set-value',
      { target, control, value: notepad.initialValue }, {
        beforeExecute: id => guard.sample('restore-authorized', expected, true, id),
        afterTask: guard.checkRestore,
      })
    notepad.preserve = false
    console.info('PASS The owned Notepad document was independently restored to its exact known original value')
    return { readback, restoration }
  } catch (error) {
    try { await guard.failed() } catch (loggingError) {
      throw new AggregateError([error, loggingError], 'Notepad verification and trace failed')
    }
    throw error
  }
}
