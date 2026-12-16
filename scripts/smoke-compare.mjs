import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { callAgent, createTaskFromUI } from './smoke-agent.mjs'
import { waitForMotion } from './smoke-motion.mjs'

const model = 'isolated-comparison-planner'
const read = ['desktop.inspect', 'desktop.control.capabilities']
const steps = ['desktop.windows.list', ...read, ...read, 'desktop.control.compare-values']

// The planner can only select refs from what the Runtime actually observed.
function choose(context, turn, { prefix, windows }) {
  const decision = { tool: steps[turn], title: null, window: null, control: null, value: null,
    verify_control: null, verify_property: null, expected: null, start: null, quote: null, answer: null, field_plan: null }
  if (turn === 0) return { ...decision, title: prefix }
  assert.equal(context.windows.length, 2)
  const targets = windows.map(w => context.windows.find(row => row.title === w.title))
  assert.ok(targets.every(t => t?.ref))
  if (turn === 5) {
    assert.deepEqual(context.sources.map(s => [s.ref, s.title]), [['s1', windows[0].title], ['s2', windows[1].title]])
    return { ...decision, control: context.sources[0].ref, verify_control: context.sources[1].ref }
  }
  const target = targets[turn < 3 ? 0 : 1]
  if (turn === 1 || turn === 3) return { ...decision, window: target.ref }
  assert.ok(turn === 2 || turn === 4)
  assert.equal(context.window, target.ref)
  const editor = context.controls.find(c => c.control_type === 'DocumentControl' && c.automation_id === '102')
  assert.ok(editor?.ref)
  return { ...decision, control: editor.ref }
}

function mockPlanner(fixture, calls) {
  return createServer(async (request, response) => {
    response.setHeader('Content-Type', 'application/json')
    try {
      assert.ok(!request.headers.authorization)
      if (request.method === 'GET' && request.url === '/v1/models') {
        response.end(JSON.stringify({ object: 'list', data: [{ id: model }] }))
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
      assert.ok(payload.model === model && payload.response_format?.type === 'json_schema')
      const content = payload.messages.at(-1).content
      assert.ok(!/"(?:hwnd|pid|runtime_id)"\s*:/.test(content))
      assert.ok(fixture.windows.every(w => !content.includes(w.suffix)), 'No answer in model context')
      const decision = choose(JSON.parse(content), calls.length, fixture)
      calls.push(decision.tool)
      const message = { role: 'assistant', content: JSON.stringify(decision) }
      response.end(JSON.stringify({ model, choices: [{ message, finish_reason: 'stop' }] }))
    } catch {
      console.error(`Comparison planner rejected turn ${calls.length + 1}`)
      calls.push('rejected')
      response.writeHead(400).end('{}')
    }
  })
}

function verifyEvidence({ task, executions, authorizations, steps: planned }, { pid, windows, first }) {
  assert.equal(task.status, 'COMPLETED', task.error?.code)
  assert.equal(task.metadata.agent_access ?? 'confirm', 'confirm')
  assert.ok(executions.every(e => steps.includes(e.tool_id)))
  assert.equal(executions.at(-1).tool_id, 'desktop.control.compare-values')
  assert.ok(executions.every(e => e.status === 'SUCCEEDED' && !e.work_may_continue && !e.output.action_performed))
  assert.equal(authorizations.length, executions.length)
  for (const grant of authorizations) {
    assert.ok(grant.risk_level === 'LOW' && grant.status === 'CONSUMED')
    const step = planned.find(row => row.step_id === grant.step_id)
    assert.ok(step && step.task_id === task.task_id && step.tool_id === grant.tool_id)
    const { task_id, step_id, tool_id, input, verification } = step
    assert.deepEqual(grant.requested_scope, { task_id, step_id, tool_id, input, verification })
    assert.deepEqual(grant.granted_scope, grant.requested_scope)
  }
  const { result } = task
  assert.equal(result.mode, 'auto_value_comparison')
  assert.equal(result.verification_status, 'VERIFIED')
  assert.equal(result.evidence.fresh, true)
  assert.equal(result.evidence.property, 'compare_values')
  const { left, right, equal, first_difference, single_change } = result.evidence.observed
  assert.ok(first > 4096 && !equal && single_change && first_difference === first)
  for (const [i, side] of [left, right].entries()) {
    const { hwnd, title, suffix } = windows[i]
    const source = planned.at(-1).input[i ? 'right' : 'left']
    assert.deepEqual(source.target, { hwnd, pid })
    const caps = executions.find(e => e.tool_id === 'desktop.control.capabilities' &&
      e.output.window.hwnd === hwnd && e.output.control.automation_id === '102')?.output
    assert.equal(caps?.control.control_type, 'DocumentControl')
    assert.deepEqual(caps.control.runtime_id, source.control.runtime_id)
    assert.ok(caps.window.hwnd === hwnd && caps.window.pid === pid && caps.is_read_only && caps.value_truncated)
    assert.equal(side.title, title)
    assert.equal(side.length, first - 1 + suffix.length)
    assert.ok(side.quote.endsWith('交付地点：杭州市' + suffix))
    assert.equal(side.quote_start + side.quote.length - 1, side.length)
  }
  return [left, right]
}

async function prepareLive(call, profile, fixture) {
  const { pid, windows } = fixture
  const scope = windows.map(({ hwnd, title }) => ({ hwnd, title }))
  await writeFile(join(profile, 'audit.txt'), '', { flag: 'wx' })
  await writeFile(join(profile, 'scope.json'), JSON.stringify({ pid, windows: scope }), { flag: 'wx' })
  // Before the first model call, prove an unfiltered list is confined to the test windows.
  const listed = await call('listDesktopWindows', { max_windows: 200 })
  assert.ok(!listed.truncated && listed.windows.length === 3 &&
    scope.every(w => listed.windows.some(row => row.hwnd === w.hwnd && row.pid === pid && row.title === w.title)),
    'Live comparison requires three isolated fixture windows')
  console.info('PASS Unfiltered discovery limited to three owned windows, including a distractor')
}

export async function verifyCompare({ evaluate, eventually, root, page, live, profile }) {
  const call = (method, options) => callAgent(evaluate, method, options)
  const { channels } = await call('listModelChannels', {})
  assert.equal(channels.length, live ? 1 : 0)
  assert.equal((await call('listAgentTasks', {})).tasks.length, 0)
  const python = process.env.OPENPILOT_PYTHON || join(root, 'runtime', '.venv', 'Scripts', 'python.exe')
  const args = ['-u', join(root, 'scripts', 'fixtures', 'compare-documents.py')]
  if (live) args.push('--distractor')
  const child = spawn(python, args, {
    cwd: root, stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true,
  })
  const calls = []
  let server, fixture, exit, launchError, line = ''
  child.once('error', error => { launchError = error })
  child.once('close', code => { exit = code })
  child.stdout.on('data', chunk => { line += chunk })
  try {
    await eventually('owned RichEdit windows', () => launchError || exit !== undefined || line.includes('\n'), 10_000)
    if (launchError) throw launchError
    assert.equal(exit, undefined)
    fixture = JSON.parse(line)
    if (live) {
      await prepareLive(call, profile, fixture)
    } else {
      server = mockPlanner(fixture, calls)
      server.listen(0, '127.0.0.1')
      await once(server, 'listening')
      const channel = await call('createModelChannel', {
        provider_id: 'openai-compatible', model_id: model, display_name: '本地比对测试',
        base_url: `http://127.0.0.1:${server.address().port}/v1`,
        model_capabilities: { text_generation: true, structured_output: true },
      })
      assert.equal(channel.api_key_reference, null)
      await call('setDefaultModel', { channel_id: channel.id })
    }
    await page.send('Page.bringToFront')
    const goal = `比对“${fixture.windows[0].title}”和“${fixture.windows[1].title}”的全文，指出差异并引用原文。`
    const task_id = await createTaskFromUI(evaluate, eventually, goal, 'auto')
    const task = `document.querySelector('[data-task-id="${task_id}"][data-mode="auto"]')`
    const output = join(root, 'out', live ? 'compare-live-acceptance' : 'compare-acceptance')
    await mkdir(output, { recursive: true })
    await eventually('automatic comparison terminates', () => evaluate(
      `['COMPLETED','FAILED','UNKNOWN','PAUSED','CANCELLED','AWAITING_CONFIRMATION'].includes(${task}?.dataset.status)`),
      live ? 300_000 : 30_000)
    const detail = await call('getAgentTask', { task_id })
    const tools = detail.executions.map(e => e.tool_id)
    if (live) {
      const { events } = await call('getAgentTaskEvents', { task_id, after_sequence: 0 })
      const audit = (await readFile(join(profile, 'audit.txt'), 'utf8')).match(/\S+/g) ?? []
      const report = { status: detail.task.status, error: detail.task.error?.code, tools, audit, events: events.length }
      console.info(report)
      await writeFile(join(output, `run-${task_id}.json`), JSON.stringify(report, null, 2))
      const channel = channels[0]
      assert.deepEqual(detail.task.metadata.planner_model, { channel_id: channel.id, model_id: channel.model_id, channel_updated_at: channel.updated_at })
      assert.equal(detail.task.status, 'COMPLETED', detail.task.error?.code)
      assert.deepEqual(audit, [...tools.flatMap(() => ['request', 'response']), 'comparison', 'comparison'])
      assert.deepEqual(events.map(e => e.sequence), Array.from({ length: detail.task.last_sequence }, (_, i) => i + 1))
      assert.deepEqual(events.filter(e => e.type === 'agent.planning.completed').map(e => e.data.tool_id), tools)
      const grants = events.filter(e => e.type === 'authorization.granted')
      assert.equal(grants.length, tools.length)
      assert.ok(grants.every(e => e.data.policy === 'read_only_single_use'))
      assert.ok(events.some(e => e.type === 'verification.completed' && e.data.verification_status === 'VERIFIED'))
      assert.ok(!events.some(e => e.data.status === 'AWAITING_CONFIRMATION'))
    } else {
      assert.deepEqual(calls, steps)
      assert.deepEqual(tools, steps)
    }
    const sides = verifyEvidence(detail, fixture)
    // A live planning round can leave the window occluded for tens of seconds.
    await page.send('Page.bringToFront')
    await waitForMotion(evaluate)
    const text = selector => evaluate(`Array.from(${task}.querySelectorAll('${selector}'))
      .filter(el => el.getClientRects().length).map(el => el.innerText)`)
    assert.deepEqual(await text('[data-testid="task-status"]'), [`唯一一处差异在第 ${fixture.first} 个字符。`])
    assert.deepEqual(await text('[data-testid="task-comparison"] bdi'), sides.map(s => s.title))
    assert.deepEqual(await text('[data-testid="task-comparison"] blockquote'), sides.map(s => s.quote))
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    await writeFile(join(output, 'completed.png'), Buffer.from(data, 'base64'))
  } finally {
    server?.close()
    server?.closeAllConnections()
    child.stdin.end()
    try {
      await eventually('RichEdit checks all originals and exits', () => exit !== undefined, 10_000)
      if (fixture) assert.equal(exit, 0)
    } finally {
      if (exit === undefined) child.kill()
    }
  }
  console.info(`PASS ${live ? 'Live' : 'Mock'} planner, ${fixture.windows.length} original documents intact, no writes; Electron shows difference at character ${fixture.first} and both quotes`)
}
