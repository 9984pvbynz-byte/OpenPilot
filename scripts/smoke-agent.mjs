import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

export async function callAgent(evaluate, method, options) {
  const response = await evaluate(`window.openPilot.${method}(${JSON.stringify(options)})`)
  assert.equal(response.status, 'ok', JSON.stringify(response.error))
  return response.data
}

export async function createTaskFromUI(evaluate, eventually, goal) {
  await evaluate(`document.querySelector('[data-testid="nav-home"]').click()`)
  await evaluate(`(() => {
    const input = document.querySelector('#goal-input');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, ${JSON.stringify(goal)});
    input.dispatchEvent(new Event('input', {bubbles:true}));
  })()`)
  await evaluate(`document.querySelector('[data-testid="task-create"]').click()`)
  await eventually('the home composer creates a persistent backend Task', () => evaluate(
    `Boolean(document.querySelector('[data-testid="task-identity"]')?.dataset.taskId)`), 15_000)
  const taskId = await evaluate(`document.querySelector('[data-testid="task-identity"]').dataset.taskId`)
  const detail = await callAgent(evaluate, 'getAgentTask', { task_id: taskId })
  assert.equal(detail.task.goal, goal)
  assert.equal(detail.task.status, 'CREATED')
  return taskId
}

/** This test explicitly grants each exact operation on its own controlled fixture. */
export async function agentAction(evaluate, tool_id, input) {
  const create = await callAgent(evaluate, 'createAgentTask', { command_id: randomUUID(), goal: `Fixture acceptance: ${tool_id}` })
  const task_id = create.task.task_id
  const prepared = await callAgent(evaluate, 'prepareAgentStep', { command_id: randomUUID(), task_id, tool_id, input })
  const step = prepared.steps.at(-1)
  const auth = prepared.authorizations.at(-1)
  assert.equal(auth.status, 'PENDING')
  await callAgent(evaluate, 'decideAgentAuthorization', { command_id: randomUUID(), task_id, authorization_id: auth.authorization_id, decision: 'grant' })
  const executed = await callAgent(evaluate, 'executeAgentStep', { command_id: randomUUID(), task_id, step_id: step.step_id })
  const execution = executed.executions.at(-1)
  const final = execution.status === 'SUCCEEDED' && step.verification
    ? await callAgent(evaluate, 'verifyAgentTask', { command_id: randomUUID(), task_id }) : executed
  const base = { request_id: execution.request_id, task_id, task_status: final.task.status, execution }
  return execution.output ? { ...base, status: 'ok', data: execution.output, error: null }
    : { ...base, status: 'error', data: null, error: { ...execution.error, verification_status: execution.verification_status, work_may_continue: execution.work_may_continue } }
}

export async function finishPreparedInUI(evaluate, eventually) {
  await evaluate(`document.querySelector('[data-testid="nav-task"]').click()`)
  // The desktop tools stay mounted in the background so their selection survives navigation.
  const thread = (selector, property) => evaluate(
    `document.querySelector(${JSON.stringify('.task-thread ' + selector)})?.${property}`)
  await eventually('the UI shows the exact pending authorization', () => evaluate(
    `document.querySelector('.task-thread [data-testid="authorization-grant"]')?.disabled === false`), 15_000)
  const scope = JSON.parse(await thread('[data-testid="authorization-scope"]', 'textContent'))
  assert.equal(scope.tool_id, 'desktop.control.set-value')
  assert.equal(await thread('.thread-authorization blockquote', 'textContent'), scope.input.value)
  await thread('[data-testid="authorization-grant"]', 'click()')
  await eventually('the granted step can execute', async () =>
    await thread('[data-testid="task-execute"]', 'disabled') === false, 15_000)
  await thread('[data-testid="task-execute"]', 'click()')
  await eventually('the backend waits for final verification and the readback button is ready', async () =>
    await thread('[data-testid="task-status"]', 'dataset.status') === 'VERIFYING' &&
    await thread('[data-testid="task-verify"]', 'disabled') === false, 15_000)
  await thread('[data-testid="task-verify"]', 'click()')
  await eventually('the independent readback completes the declared task condition', () => evaluate(
    `document.querySelector('[data-testid="task-identity"]')?.dataset.status === 'COMPLETED'`), 15_000)
  await eventually('the frontend receives the persisted completion event', () => evaluate(
    `Boolean(document.querySelector('[data-testid="task-event"][data-event-type="task.completed"]'))`), 15_000)
  const readback = '.thread-readback[data-verification-status="VERIFIED"] blockquote'
  assert.ok(await thread(readback, 'getClientRects().length'), 'The verified value is visible outside the collapsed details')
  assert.equal(await thread(readback, 'textContent'), scope.input.value)
  assert.equal(await thread('[data-testid="task-details"]', 'open'), false)
  const sequences = await evaluate(`Array.from(document.querySelectorAll('[data-testid="task-event"]'), row => Number(row.dataset.sequence))`)
  assert.ok(sequences.length > 0)
  assert.deepEqual(sequences, [...new Set(sequences)].sort((a, b) => a-b))
}

export async function verifyAgentNotepad({ evaluate, eventually, discovered, notepad, root, page }) {
  const { identity, editor } = discovered
  const control = { runtime_id: editor.runtime_id }
  const before = await evaluate(`window.openPilot.getDesktopControlCapabilities(${JSON.stringify({ target: identity, control })})`)
  assert.equal(before.status, 'ok', JSON.stringify(before.error))
  assert.equal(before.data.patterns.ValuePattern, true, 'Real Notepad must expose a writable ValuePattern for this acceptance')
  assert.equal(before.data.value_truncated, false)
  assert.equal(before.data.current_value, notepad.initialValue, 'Only the unique file whose entire original value is known may be edited')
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
    if (tool_id === 'desktop.control.capabilities') assert.equal(read.executions.at(-1).output.current_value, notepad.initialValue)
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
  let restored
  let detail
  try {
    await finishPreparedInUI(evaluate, eventually)
    detail = await callAgent(evaluate, 'getAgentTask', { task_id })
    const events = await callAgent(evaluate, 'getAgentTaskEvents', { task_id, after_sequence: 0 })
    assert.equal(detail.task.status, 'COMPLETED')
    assert.equal(detail.task.result.verification_status, 'VERIFIED')
    assert.equal(detail.task.result.evidence.observed, expected)
    assert.equal(detail.executions.at(-1).executed, true)
    assert.deepEqual(events.events.map(e => e.sequence), Array.from({ length: detail.task.last_sequence }, (_, i) => i+1))
    const output = join(root, 'out', 'agent-acceptance')
    await mkdir(output, { recursive: true })
    await writeFile(join(output, 'notepad.json'), JSON.stringify({ captured_at: new Date().toISOString(),
      application: 'Windows Notepad', target: identity, control, detail, events: events.events }, null, 2))
    const screenshot = await page.send('Page.captureScreenshot', { format: 'png' })
    await writeFile(join(output, 'notepad.png'), Buffer.from(screenshot.data, 'base64'))
    console.info('PASS Real Notepad Task created from UI, exact authorization, SetValue, independent verification and ordered frontend events')
    console.info('AGENT_ACCEPTANCE ' + JSON.stringify({ application: 'Windows Notepad', task_id, target: identity, control,
      expected, execution: detail.executions.at(-1), result: detail.task.result,
      event_sequences: events.events.map(e => ({ sequence: e.sequence, type: e.type })) }))
  } finally {
    // A separate explicitly authorized restoration, never a retry of the acceptance operation.
    const current = await evaluate(`window.openPilot.getDesktopControlCapabilities(${JSON.stringify({ target: identity, control })})`)
    if (current.status === 'ok' && current.data.current_value !== notepad.initialValue &&
        current.data.value_truncated === false && current.data.current_value === expected) {
      restored = await agentAction(evaluate, 'desktop.control.set-value', { target: identity, control, value: notepad.initialValue })
      assert.equal(restored.task_status, 'COMPLETED')
      assert.equal(restored.data.verification_status, 'VERIFIED')
      console.info('PASS The owned Notepad document was independently restored to its exact known original value')
    }
  }
  return detail
}
