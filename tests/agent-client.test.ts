import { once } from 'node:events'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { WebSocketServer } from 'ws'
import { afterEach, expect, test, vi } from 'vitest'
import { AgentClient, sendAgentRequest, TaskEventClient } from '../src/main/agent-client'
import { parseAgentRequest, parseAgentResponse, parseTaskSubscription, validAgentEvent, validTaskDetail } from '../src/main/agent-validation'
import { AGENT_ROUTES, type AgentEvent, type AgentMethod, type AgentRequestMap, type AgentResponseMap, type TaskDetail } from '../src/shared/agent-contract'
import { mergeAgentEvents } from '../src/renderer/agent-session'
import { taskCoreState } from '../src/renderer/product-state'
import type { RuntimeSnapshot } from '../src/shared/runtime-contract'

const id = (number: number) => `${number.toString().padStart(8, '0')}-1111-4111-8111-111111111111`
const taskId = id(1), commandId = id(2), requestId = id(3), stepId = id(4), authorizationId = id(5)
const now = '2026-12-11T12:00:00Z'
const detail: TaskDetail = { task: { task_id: taskId, goal: 'Original fixture task', normalized_goal: null, status: 'CREATED',
  current_step_id: null, created_at: now, updated_at: now, started_at: null, completed_at: null, error: null, result: null,
  metadata: {}, version: 1, last_sequence: 1, recovery_required: false, active_execution_id: null, active_verification_id: null, pause_requested: false, cancel_requested: false },
steps: [], executions: [], authorizations: [] }
const event = (sequence: number): AgentEvent => ({ event_id: id(10 + sequence), task_id: taskId, sequence, type: 'task.created', timestamp: now, source: 'controller', data: {}, correlation_id: commandId })
const snapshot: RuntimeSnapshot = { revision: 1, status: 'connected', health: 'ok', message: null, error: null }
const command = { task_id: taskId, command_id: commandId }
const inputs: AgentRequestMap = {
  createAgentTask: { command_id: commandId, goal: 'Original fixture task' }, getAgentTask: { task_id: taskId }, listAgentTasks: {},
  getAgentTaskEvents: { task_id: taskId, after_sequence: 0 }, pauseAgentTask: command, resumeAgentTask: command,
  cancelAgentTask: command, verifyAgentTask: command, recoverAgentTask: command,
  prepareAgentStep: { ...command, tool_id: 'desktop.control.set-value', input: { target: { hwnd: 1234, pid: 5678 }, control: { runtime_id: [42, 1] }, value: 'Original fixture' } },
  executeAgentStep: { ...command, step_id: stepId }, listAgentAuthorizations: { task_id: taskId },
  decideAgentAuthorization: { ...command, authorization_id: authorizationId, decision: 'grant' }, listAgentTools: {}
}
const outputs: AgentResponseMap = {
  createAgentTask: detail, getAgentTask: detail, listAgentTasks: { tasks: [detail.task] }, getAgentTaskEvents: { events: [event(1)] },
  pauseAgentTask: detail, resumeAgentTask: detail, cancelAgentTask: detail, verifyAgentTask: detail, recoverAgentTask: detail,
  prepareAgentStep: detail, executeAgentStep: detail, listAgentAuthorizations: { authorizations: [] }, decideAgentAuthorization: detail, listAgentTools: { tools: [] }
}
const cleanups: Array<() => Promise<void>> = []
async function fakeRuntime(handler: (req: IncomingMessage, res: ServerResponse) => void) {
  const server = createServer(handler)
  const websocket = new WebSocketServer({ server, path: '/ws' })
  const lifetime = new AbortController()
  server.listen(0, '127.0.0.1'); await once(server, 'listening')
  cleanups.push(async () => {
    lifetime.abort()
    for (const socket of websocket.clients) socket.terminate()
    websocket.close()
    const closed = once(server, 'close'); server.close(); server.closeAllConnections(); await closed
  })
  return { connection: { port: (server.address() as AddressInfo).port, token: 'original-agent-session', signal: lifetime.signal }, websocket }
}
afterEach(async () => { await Promise.all(cleanups.splice(0).map((cleanup) => cleanup())); vi.restoreAllMocks() })

test('all fourteen task commands use fixed POST paths, private bearer and independent command/request IDs', async () => {
  const requests: unknown[] = []
  const { connection } = await fakeRuntime((req, res) => {
    let body = ''
    req.setEncoding('utf8').on('data', (chunk) => { body += chunk }).on('end', () => {
      const payload = JSON.parse(body)
      const method = (Object.keys(AGENT_ROUTES) as AgentMethod[]).find((method) => AGENT_ROUTES[method] === req.url)!
      requests.push({ path: req.url, method: req.method, bearer: req.headers.authorization, payload })
      res.end(JSON.stringify({ request_id: payload.request_id, status: 'ok', data: outputs[method], error: null }))
    })
  })
  for (const method of Object.keys(inputs) as AgentMethod[]) {
    expect(parseAgentRequest(method, inputs[method])).toEqual(inputs[method])
    await expect(sendAgentRequest(connection, requestId, method, inputs[method])).resolves.toMatchObject({ status: 'ok', data: outputs[method] })
  }
  expect(requests).toEqual((Object.keys(inputs) as AgentMethod[]).map((method) => ({ path: AGENT_ROUTES[method], method: 'POST', bearer: 'Bearer original-agent-session', payload: { ...inputs[method], request_id: requestId } })))
})

test('Main rejects state/event injection, authorization widening, arbitrary tools and malformed input', () => {
  for (const value of [{ ...inputs.createAgentTask, status: 'COMPLETED' }, { ...inputs.createAgentTask, request_id: requestId },
    { command_id: commandId, goal: '' }, { ...inputs.createAgentTask, metadata: { bad: Infinity } }]) expect(parseAgentRequest('createAgentTask', value)).toBeNull()
  for (const value of [{ ...inputs.prepareAgentStep, tool_id: 'powershell.run' }, { ...inputs.prepareAgentStep, input: { ...inputs.prepareAgentStep.input, request_id: requestId } },
    { ...inputs.prepareAgentStep, verification: { property: 'value', expected: 'x' } }, { ...inputs.prepareAgentStep, input: { target: { hwnd: 1, pid: 1 }, control: { runtime_id: [1] }, value: 'x', timeout_ms: 10001 } }]) expect(parseAgentRequest('prepareAgentStep', value)).toBeNull()
  expect(parseAgentRequest('decideAgentAuthorization', { ...inputs.decideAgentAuthorization, granted_scope: { all: true } })).toBeNull()
  expect(parseAgentRequest('getAgentTaskEvents', { task_id: taskId, after_sequence: -1 })).toBeNull()
  expect(parseAgentRequest('getAgentTaskEvents', { task_id: taskId, limit: 101 })).toBeNull()
})

test('long histories validate every step without relaxing the event page size', () => {
  const steps = Array.from({ length: 1001 }, (_, i) => ({
    step_id: id(100 + i), task_id: taskId, tool_id: 'desktop.windows.list', input: { title: String(i) },
    verification: null, status: 'SUCCEEDED', created_at: now, execution_id: id(2000 + i), authorization_id: id(4000 + i)
  }))
  expect(validTaskDetail({ ...detail, steps })).toBe(true)
  steps[1000].tool_id = 'unknown'
  expect(validTaskDetail({ ...detail, steps })).toBe(false)

  const events = Array.from({ length: 101 }, (_, i) => event(i + 1))
  const page = { request_id: requestId, status: 'ok', data: { events }, error: null }
  expect(parseAgentResponse('getAgentTaskEvents', page, requestId, 200, inputs.getAgentTaskEvents)).toBeNull()
})

function sequenceFixture(lastValue = '') {
  function write(n: number, continuing: boolean) {
    const target = { hwnd: 9, pid: 4 }, control = { runtime_id: [42, n] }
    const input = { target, control, value: continuing ? '📌'.repeat(1024) : lastValue, timeout_ms: 4000 }
    const verification = { target, control, property: 'value', expected: input.value }
    const evidence = { ...verification, fresh: true, observed: input.value }
    const ref = { task_id: taskId, step_id: id(n), tool_id: 'desktop.control.set-value' }
    const scope = { ...ref, input, verification, ...(continuing ? { continue_after_verify: true } : {}) }
    const step = { ...ref, input, verification, status: 'SUCCEEDED', created_at: now, execution_id: id(100 + n),
      authorization_id: id(200 + n), continue_after_verify: continuing, verified_evidence: continuing ? evidence : null }
    const grant = { ...ref, authorization_id: step.authorization_id, risk_level: 'HIGH', action: ref.tool_id, status: 'CONSUMED',
      requested_scope: scope, granted_scope: scope, created_at: now, expires_at: now, decided_at: now }
    const execution = { ...ref, execution_id: step.execution_id, request_id: id(300 + n), status: 'SUCCEEDED', executed: true,
      verification_status: 'VERIFIED', evidence: null, output: null, error: null, started_at: now, completed_at: now, work_may_continue: false }
    return { step, grant, execution, check: { step_id: step.step_id, evidence } }
  }
  const a = write(1, true), b = write(2, false)
  const result = { mode: 'auto_value_sequence', verification_status: 'VERIFIED', acceptance_condition: b.step.verification,
    evidence: b.check.evidence, checks: [a.check, b.check] }
  const task = { ...detail.task, status: 'COMPLETED', metadata: { agent_mode: 'auto' }, current_step_id: b.step.step_id, result }
  const data = { task, steps: [a.step, b.step], authorizations: [a.grant, b.grant], executions: [a.execution, b.execution] }
  return { a, b, task, result, data }
}

test('only the runtime can plan continuation; each write needs its own exact grant, readback and ordered final check', () => {
  const { a, b, task, result, data } = sequenceFixture()
  expect(validTaskDetail(data)).toBe(true)
  expect(validTaskDetail({ ...data, task: { ...task, status: 'AWAITING_CONFIRMATION', result: null },
    steps: [a.step, { ...b.step, status: 'PREPARED', execution_id: null }], executions: [a.execution],
    authorizations: [a.grant, { ...b.grant, status: 'PENDING', granted_scope: null, decided_at: null }] })).toBe(true)
  const partial = { mode: result.mode, verification_status: 'VERIFIED', evidence: b.check.evidence, acceptance_condition: b.step.verification }
  expect(validTaskDetail({ ...data, task: { ...task, status: 'PAUSED', result: { ...partial, mode: 'auto_step_condition' } } })).toBe(true)
  expect(validTaskDetail({ ...data, task: { ...task, status: 'PAUSED', result: partial } })).toBe(false)
  expect(validTaskDetail({ ...data, executions: [{ ...a.execution, work_may_continue: true }, b.execution] })).toBe(false)
  expect(validTaskDetail({ ...data, task: { ...task, result: partial } })).toBe(false)
  expect(validTaskDetail({ ...data, steps: [{ ...a.step, status: 'UNKNOWN' }, b.step],
    executions: [{ ...a.execution, status: 'UNKNOWN', verification_status: 'UNKNOWN', executed: null }, b.execution] })).toBe(true)
  for (const extra of [{ continue_after_verify: true }, { verified_evidence: a.check.evidence }]) {
    expect(parseAgentRequest('prepareAgentStep', { ...inputs.prepareAgentStep, ...extra })).toBeNull()
  }
  for (const change of [{ verified_evidence: null }, { verified_evidence: { ...a.check.evidence, fresh: false } },
    { continue_after_verify: 1 }, { input: { ...a.step.input, value: 'other' } }, { tool_id: 'desktop.control.invoke' }]) {
    expect(validTaskDetail({ ...data, steps: [{ ...a.step, ...change }, b.step] })).toBe(false)
  }
  const wrongScope = { ...a.grant.requested_scope, continue_after_verify: false }
  for (const change of [{ requested_scope: wrongScope }, { granted_scope: wrongScope }, { status: 'PENDING' }]) {
    expect(validTaskDetail({ ...data, authorizations: [{ ...a.grant, ...change }, b.grant] })).toBe(false)
  }
  expect(validTaskDetail({ ...data, task: { ...task, metadata: {} } })).toBe(false)
  for (const change of [{ checks: [b.check] }, { checks: [b.check, a.check] }, { checks: [a.check, a.check] },
    { checks: [{ ...a.check, evidence: { ...a.check.evidence, observed: 'changed' } }, b.check] },
    { mode: 'auto_step_condition' }, { evidence: a.check.evidence }, { acceptance_condition: a.step.verification }]) {
    expect(validTaskDetail({ ...data, task: { ...task, result: { ...result, ...change } } })).toBe(false)
  }
  const failed = { ...task, status: 'FAILED', result: { mode: result.mode, verification_status: 'FAILED', evidence: null } }
  expect(validTaskDetail({ ...data, task: failed })).toBe(true)
  expect(validTaskDetail({ ...data, task: { ...failed, result: { ...failed.result, checks: result.checks } } })).toBe(false)
})

test('a task checklist can only originate on the first automatic list and must preserve literal goal fields and values', () => {
  const field_plan = [{ field: '城市', value: '成都' }, { field: '备注', value: ' ' }]
  const task = { ...detail.task, metadata: { agent_mode: 'auto' }, goal: '城市=成都 备注=「 」', current_step_id: stepId }
  const step = { step_id: stepId, task_id: taskId, tool_id: 'desktop.windows.list', input: {}, verification: null,
    status: 'PREPARED', created_at: now, execution_id: null, authorization_id: null, field_plan }
  const data = { ...detail, task, steps: [step] }
  for (const status of ['PLANNING', 'PAUSED', 'FAILED', 'CANCELLED', 'UNKNOWN']) {
    expect(validTaskDetail({ ...data, task: { ...task, status } })).toBe(true)
  }
  expect(validTaskDetail({ ...data, task: { ...task, status: 'COMPLETED' } })).toBe(false)
  expect(validTaskDetail({ ...data, task: { ...task, metadata: {} } })).toBe(false)
  expect(validTaskDetail({ ...data, steps: [{ ...step, tool_id: 'desktop.inspect' }] })).toBe(false)
  expect(validTaskDetail({ ...data, steps: [{ ...step, view_expired: true }] })).toBe(false)
  expect(validTaskDetail({ ...data, steps: [{ ...step, view_expired: 'false' }] })).toBe(false)
  const later = { ...step, step_id: id(90) }
  expect(validTaskDetail({ ...data, steps: [{ ...step, field_plan: null }, later] })).toBe(false)
  expect(validTaskDetail({ ...data, steps: [step, { ...later, field_plan: null, tool_id: 'desktop.control.invoke' }] })).toBe(false)
  for (const bad of [false, {}, [], [field_plan[0]], [field_plan[0], field_plan[0]],
    ...[{ field: ' ' }, { field: '日期' }, { value: '' }, { value: '都成' }, { value: 42 }, { verified: true }].map(
      change => [{ ...field_plan[0], ...change }, field_plan[1]])]) {
    expect(validTaskDetail({ ...data, steps: [{ ...step, field_plan: bad }] })).toBe(false)
  }
  for (const value of ['🚛'.repeat(1025), '\uD800', '\0']) {
    expect(validTaskDetail({ ...data, task: { ...task, goal: task.goal + value },
      steps: [{ ...step, field_plan: [field_plan[0], { ...field_plan[1], value }] }] })).toBe(false)
  }
  expect(parseAgentRequest('prepareAgentStep', { ...inputs.prepareAgentStep, field_plan })).toBeNull()
  expect(parseAgentRequest('createAgentTask', { ...inputs.createAgentTask, field_plan })).toBeNull()
})

function plannedFixture() {
  const { a, b, data } = sequenceFixture('成都')
  const plan = [{ field: '备注', value: a.step.input.value }, { field: 'city', value: b.step.input.value }]
  const task = { ...data.task, goal: '备注=' + plan[0].value + '，city=成都，区域' }
  const bounds = { left: 0, top: 0, right: 30, bottom: 20, width: 30, height: 20 }
  const { target } = a.step.input
  const window = { ...target, title: 'Fixture', bounds }
  const note = { ...a.step.input.control, name: '备注', automation_id: 'note', control_type: 'EditControl', class_name: 'Edit', bounds, children: [] }
  const city = { ...note, ...b.step.input.control, name: '城市', automation_id: 'city' }
  const root = { ...note, runtime_id: [42], control_type: 'WindowControl', name: 'Fixture', automation_id: '', children: [note, city] }
  function read<T>(n: number, tool_id: string, input: object, output: T) {
    const step = { ...a.step, step_id: id(n), tool_id, input, execution_id: id(100 + n), field_plan: n === 10 ? plan : null,
      verification: null, continue_after_verify: false, verified_evidence: null, authorization_id: null }
    return { step, execution: { ...a.execution, step_id: step.step_id, tool_id, execution_id: step.execution_id, request_id: id(300 + n), output } }
  }
  function cycle(n: number, control: typeof note) {
    const list = read(n, 'desktop.windows.list', { title: null }, { windows: [window], truncated: false })
    const tree = read(n + 1, 'desktop.inspect', { target }, { window, root, node_count: 3, warnings: [], truncated: false })
    const caps = read(n + 2, 'desktop.control.capabilities', { target, control: { runtime_id: control.runtime_id } }, {
      window, control, exists: true, patterns: { InvokePattern: false, ValuePattern: true, TextPattern: false, SelectionPattern: null,
        TogglePattern: false, ExpandCollapsePattern: false }, allowed_operations: ['set-value'], is_enabled: true,
      is_read_only: false, is_password: false, current_value: 'old', value_truncated: false, pattern_errors: [] })
    return { list, tree, caps, steps: [list.step, tree.step, caps.step], executions: [list.execution, tree.execution, caps.execution] }
  }
  const one = cycle(10, note), two = cycle(20, city)
  const sequence = { ...data, task, steps: [...one.steps, a.step, ...two.steps, b.step],
    executions: [...one.executions, a.execution, ...two.executions, b.execution] }
  return { a, b, task, plan, one, two, cycle, sequence, window, city, note, root }
}

test('checklists allow unfinished observations and require a complete chain before requesting authorization', () => {
  const { a, task, plan, one, sequence } = plannedFixture()
  expect(validTaskDetail(sequence)).toBe(true)
  const partial = { task: { ...task, status: 'PLANNING', result: null, current_step_id: one.tree.step.step_id },
    steps: [one.list.step, { ...one.tree.step, status: 'PREPARED', execution_id: null }], executions: [one.list.execution], authorizations: [] }
  expect(validTaskDetail(partial)).toBe(true)
  expect(validTaskDetail({ ...partial, steps: [one.list.step, { ...one.tree.step, status: 'EXECUTING' }],
    executions: [one.list.execution, { ...one.tree.execution, output: null, status: 'RUNNING', executed: null, work_may_continue: true }] })).toBe(true)
  const awaiting = { task: { ...task, status: 'AWAITING_CONFIRMATION', result: null, current_step_id: a.step.step_id },
    steps: [...one.steps, { ...a.step, status: 'PREPARED', execution_id: null, verified_evidence: null }],
    executions: one.executions, authorizations: [{ ...a.grant, status: 'PENDING', granted_scope: null }] }
  expect(validTaskDetail(awaiting)).toBe(true)
  expect(validTaskDetail({ ...awaiting, steps: [one.list.step, one.caps.step, awaiting.steps.at(-1)] })).toBe(false)
  for (const field_plan of [[...plan].reverse(), [...plan, { field: '区域', value: '成都' }],
    [{ ...plan[0], value: '成都' }, plan[1]], [plan[0], { field: '区域', value: '成都' }]]) {
    expect(validTaskDetail({ ...sequence, steps: [{ ...one.list.step, field_plan }, ...sequence.steps.slice(1)] })).toBe(false)
  }
})

test('writes and expired views invalidate every earlier observation, even if final checks are valid', () => {
  const { a, b, one, two, city, sequence, cycle } = plannedFixture()
  const fresh = cycle(30, city)
  const expired = { ...two.caps.step, view_expired: true }
  const resumed = [...one.steps, a.step, two.list.step, two.tree.step, expired]
  const replay = (steps: unknown[]) => validTaskDetail({ ...sequence, steps, executions: [...sequence.executions, ...fresh.executions] })
  expect(replay([...resumed, ...fresh.steps, b.step])).toBe(true)
  expect(replay([...resumed, fresh.caps.step, b.step])).toBe(false)
  expect(replay([...resumed, fresh.tree.step, fresh.caps.step, b.step])).toBe(false)
  expect(replay([...one.steps, a.step, ...two.steps, fresh.tree.step, b.step])).toBe(false)
  expect(replay([...one.steps, a.step, ...two.steps, fresh.list.step, b.step])).toBe(false)
  expect(validTaskDetail({ ...sequence, steps: [...one.steps, { ...a.step, view_expired: true }, ...two.steps, b.step] })).toBe(false)
  for (const read of two.steps) {
    const steps = sequence.steps.map(item => item === read ? { ...item, view_expired: true } : item)
    expect(validTaskDetail({ ...sequence, steps })).toBe(false)
    expect(validTaskDetail({ ...sequence, steps: sequence.steps.filter(item => item !== read) })).toBe(false)
  }
})

test('a checklist write needs a unique field, complete tree, matching window and successful reads', () => {
  const { two, sequence, window, root, city, note } = plannedFixture()
  function altered(read: typeof two.executions[number], change: object) {
    return validTaskDetail({ ...sequence, executions: sequence.executions.map(row => row === read ? { ...row, ...change } : row) })
  }
  for (const read of two.executions) {
    for (const change of [{ work_may_continue: true }, { status: 'UNKNOWN' }, { executed: false }, { step_id: id(503) }]) {
      expect(altered(read, change)).toBe(false)
    }
  }
  const other = { ...window, pid: 5 }
  expect(altered(two.list.execution, { output: { windows: [other], truncated: false } })).toBe(false)
  for (const change of [{ window: other }, { truncated: true }, { warnings: [{ code: 'CONTROL_UNAVAILABLE', count: 1 }] },
    { root: { ...root, children: [note, { ...city, runtime_id: [42, 99] }] } },
    { root: { ...root, children: [{ ...note, name: 'city' }, city] } },
    { root: { ...root, children: [{ ...note, runtime_id: city.runtime_id }, city] } },
    { root: { ...root, children: [{ ...note, automation_id: 'city' }, { ...city, automation_id: 'other' }] } }]) {
    expect(altered(two.tree.execution, { output: { ...two.tree.execution.output, ...change } })).toBe(false)
  }
  for (const change of [{ window: other }, { control: { ...city, runtime_id: [42, 3] } }, { control: { ...city, automation_id: 'other' } }]) {
    expect(altered(two.caps.execution, { output: { ...two.caps.execution.output, ...change } })).toBe(false)
  }
  for (const read of [two.tree.step, two.caps.step]) {
    const steps = sequence.steps.map(item => item === read ? { ...item, input: { ...item.input, target: { hwnd: 9, pid: 5 } } } : item)
    expect(validTaskDetail({ ...sequence, steps })).toBe(false)
  }
})

test('only the first automatic list may bind an observation plan to literal goal titles', () => {
  const task = { ...detail.task, metadata: { agent_mode: 'auto' }, goal: '比较 Doc甲 和 Doc乙 的正文' }
  const observation_plan = { kind: 'compare', titles: ['Doc甲', 'Doc乙'], control: '正文', start: null }
  const first = { step_id: id(42), task_id: taskId, tool_id: 'desktop.windows.list', input: { title: 'doc' },
    verification: null, created_at: now, status: 'PREPARED', execution_id: null, authorization_id: null, observation_plan }
  const planned = { ...detail, task, steps: [first] }
  expect(validTaskDetail(planned)).toBe(true)
  expect(validTaskDetail({ ...planned, task: { ...task, metadata: {} } })).toBe(false)
  expect(validTaskDetail({ ...planned, steps: [{ ...first, input: { title: '甲' } }] })).toBe(false)
  expect(validTaskDetail({ ...planned, steps: [{ ...first, view_expired: true }] })).toBe(false)
  expect(validTaskDetail({ ...planned, steps: [{ ...first, field_plan: [] }] })).toBe(false)
  expect(validTaskDetail({ ...planned, steps: [{ ...first, step_id: stepId, observation_plan: null }, first] })).toBe(false)
  for (const change of [{ kind: 'other' }, { kind: 'read' }, { start: 1 }, { control: '别的字段' },
    { titles: ['Doc甲'] }, { titles: ['Doc甲', 'Doc甲'] }, { titles: ['Doc甲 ', 'Doc乙'] },
    { kind: 'read', start: 65537 }, { kind: 'locate', titles: ['Doc甲'], control: null }, { grant: true }]) {
    expect(validTaskDetail({ ...planned, steps: [{ ...first, observation_plan: { ...observation_plan, ...change } }] })).toBe(false)
  }
  const left = { target: { hwnd: 1, pid: 2 }, control: { runtime_id: [42] }, title: 'Doc甲' }
  const right = { ...left, target: { hwnd: 3, pid: 2 }, title: 'Doc乙' }
  const compare = { ...first, observation_plan: null, step_id: stepId, tool_id: 'desktop.control.compare-values',
    input: { left, right, timeout_ms: 4000 }, verification: { property: 'compare_values', left, right } }
  expect(validTaskDetail({ ...planned, steps: [first, compare] })).toBe(true)
  const reversed = { ...observation_plan, titles: ['Doc乙', 'Doc甲'] }
  expect(validTaskDetail({ ...planned, steps: [{ ...first, observation_plan: reversed }, compare] })).toBe(false)
  expect(parseAgentRequest('prepareAgentStep', { ...inputs.prepareAgentStep, observation_plan })).toBeNull()
  expect(parseAgentRequest('createAgentTask', { ...inputs.createAgentTask, observation_plan })).toBeNull()
})

function locateFixture() {
  const { b, two } = plannedFixture()
  const task = { ...detail.task, metadata: { agent_mode: 'auto' }, goal: 'Fixture 城市改为成都，备注不改' }
  const observation_plan = { kind: 'locate', titles: ['Fixture'], control: '城市', start: null }
  const first = { ...two.list.step, observation_plan }
  return { b, two, task, first, observation_plan }
}

test('a locate plan binds exactly one write to the freshly observed window, field and literal goal value', () => {
  const { b, two, task, first, observation_plan } = locateFixture()
  const run = (step: object, write: object = b.step) => validTaskDetail({ task, steps: [step, two.tree.step, two.caps.step, write],
    executions: [...two.executions, b.execution], authorizations: [b.grant] })
  expect(run(first)).toBe(true)
  expect(run({ ...first, observation_plan: { ...observation_plan, control: '备注' } })).toBe(false)
  expect(run({ ...first, observation_plan: { ...observation_plan, titles: ['Fix'] } })).toBe(false)
  expect(run({ ...first, observation_plan: { ...observation_plan, kind: 'read', start: 0 } })).toBe(false)
  const duplicate = { ...two.list.execution, output: { ...two.list.execution.output, windows: [
    ...two.list.execution.output.windows, { ...two.list.execution.output.windows[0], hwnd: 333 }] } }
  expect(validTaskDetail({ task, steps: [first, two.tree.step, two.caps.step, b.step],
    executions: [duplicate, two.tree.execution, two.caps.execution, b.execution], authorizations: [b.grant] })).toBe(false)
  expect(run(first, { ...b.step, tool_id: 'desktop.control.invoke' })).toBe(false)
  expect(run(first, { ...b.step, input: { ...b.step.input, value: '上海' },
    verification: { ...b.step.verification, expected: '上海' } })).toBe(false)
})

test('a completed locate needs the same control type, an exact consumed grant, a settled write and fresh proof', () => {
  const { b, two, task, first } = locateFixture()
  const result = { mode: 'auto_step_condition', verification_status: 'VERIFIED', acceptance_condition: b.step.verification,
    evidence: b.check.evidence }
  const completed = { ...task, current_step_id: b.step.step_id, status: 'COMPLETED', result }
  const reads = [first, two.tree.step, two.caps.step]
  const data = { task: completed, steps: [...reads, b.step], authorizations: [b.grant], executions: [...two.executions, b.execution] }
  expect(validTaskDetail(data)).toBe(true)
  const caps = two.caps.execution
  const changed = { ...caps, output: { ...caps.output, control: { ...caps.output.control, control_type: 'DocumentControl' } } }
  expect(validTaskDetail({ ...data, executions: [two.list.execution, two.tree.execution, changed, b.execution] })).toBe(false)
  expect(validTaskDetail({ ...data, authorizations: [] })).toBe(false)
  expect(validTaskDetail({ ...data, executions: two.executions })).toBe(false)
  expect(validTaskDetail({ ...data, task: { ...completed, result: null } })).toBe(false)
  for (const change of [{ status: 'GRANTED' }, { granted_scope: {} }, { risk_level: 'LOW' }, { step_id: id(1001) }]) {
    expect(validTaskDetail({ ...data, authorizations: [{ ...b.grant, ...change }] })).toBe(false)
  }
  for (const change of [{ status: 'FAILED' }, { work_may_continue: true }, { executed: false }, { step_id: id(1001) }]) {
    expect(validTaskDetail({ ...data, executions: [...two.executions, { ...b.execution, ...change }] })).toBe(false)
  }
  for (const change of [{ mode: 'auto_value_sequence' }, { checks: [b.check] }, { acceptance_condition: {} },
    { verification_status: 'UNKNOWN' }, { evidence: { ...result.evidence, fresh: false } }]) {
    expect(validTaskDetail({ ...data, task: { ...completed, result: { ...result, ...change } } })).toBe(false)
  }
  // Recovery confirms the value without changing the original UNKNOWN execution into a success.
  const uncertain = { ...data, steps: [...reads, { ...b.step, status: 'UNKNOWN' }],
    executions: [...two.executions, { ...b.execution, status: 'UNKNOWN', executed: null, verification_status: 'UNKNOWN' }] }
  const pending = { ...completed, status: 'UNKNOWN', result: null, recovery_required: true }
  expect(validTaskDetail({ ...uncertain, task: pending })).toBe(true)
  expect(validTaskDetail({ ...uncertain, task: { ...pending, status: 'VERIFYING', active_verification_id: id(996) } })).toBe(true)
  expect(validTaskDetail(uncertain)).toBe(true)
  expect(validTaskDetail({ ...uncertain, task: { ...completed, recovery_required: true } })).toBe(false)
})

test('a comparison is an automatic response with two fixed sources, never a renderer command or an action condition', () => {
  const left = { target: { hwnd: 1, pid: 2 }, control: { runtime_id: [42, 1] }, title: '' }
  const right = { ...left, target: { hwnd: 3, pid: 2 }, title: '📄'.repeat(512) }
  const tool_id = 'desktop.control.compare-values'
  const input = { left, right, timeout_ms: 4000 }
  const verification = { property: 'compare_values', left, right }
  const step = { tool_id, input, verification, step_id: stepId, task_id: taskId, status: 'PREPARED', created_at: now,
    execution_id: null, authorization_id: null }
  const automatic = { ...detail, task: { ...detail.task, metadata: { agent_mode: 'auto' } }, steps: [step] }
  expect(validTaskDetail(automatic)).toBe(true)
  expect(validTaskDetail({ ...detail, steps: [step] })).toBe(false)
  for (const change of [
    { tool_id: 'desktop.control.invoke' }, { verification: null }, { verification: { ...verification, left: right } },
    { input: { ...input, timeout_ms: 0 } }, { input: { ...input, command: 'other' } },
    ...[left, { ...right, title: right.title + 'x' }, { ...right, control: { runtime_id: [] } }].map(source =>
      ({ input: { ...input, right: source }, verification: { ...verification, right: source } })),
  ]) expect(validTaskDetail({ ...automatic, steps: [{ ...step, ...change }] })).toBe(false)
  expect(parseAgentRequest('prepareAgentStep', { ...command, tool_id, input })).toBeNull()
  expect(parseAgentRequest('prepareAgentStep', { ...inputs.prepareAgentStep, verification })).toBeNull()
})

test('document reads stay automatic, enforce the requested code point range and reject truncated chunks', () => {
  const source = { target: { hwnd: 17, pid: 8 }, control: { runtime_id: [11] }, title: '文稿' }
  const input = { source, start: 0, digest: null, timeout_ms: 4000 }
  const ref = { tool_id: 'desktop.control.read-text', step_id: stepId, task_id: taskId, execution_id: id(8), status: 'SUCCEEDED' }
  const step = { ...ref, input, verification: null, created_at: now, authorization_id: null }
  const output = { digest: 'a'.repeat(64), start: 8977, length: 10000, text: '📄'.repeat(1024) }
  const execution = { ...ref, output, request_id: requestId, executed: true, verification_status: 'VERIFIED',
    evidence: { fresh: true }, error: null, started_at: now, completed_at: now, work_may_continue: false }
  const automatic = { ...detail, task: { ...detail.task, metadata: { agent_mode: 'auto' } }, steps: [step], executions: [execution] }
  expect(validTaskDetail(automatic)).toBe(true)
  expect(parseAgentRequest('prepareAgentStep', { ...command, tool_id: step.tool_id, input })).toBeNull()
  expect(validTaskDetail({ ...automatic, task: detail.task })).toBe(false)
  for (const change of [{ start: -1 }, { start: 65537 }, { digest: 'a' }, { digest: 'b'.repeat(64) }, { text: 'fake' }]) {
    expect(validTaskDetail({ ...automatic, steps: [{ ...step, input: { ...input, ...change } }] })).toBe(false)
  }
  for (const change of [{ start: 8976 }, { text: 'x'.repeat(1023) }, { digest: 'A'.repeat(64) }]) {
    expect(validTaskDetail({ ...automatic, executions: [{ ...execution, output: { ...output, ...change } }] })).toBe(false)
  }
})

test('a completed answer must bind the same sources, selected quote, model answer and fresh readback', () => {
  const source = { target: { hwnd: 17, pid: 8 }, control: { runtime_id: [11] }, title: '文稿' }
  const first = { source, digest: 'a'.repeat(64) }
  const second = { source: { ...source, title: '乙', target: { hwnd: 24, pid: 8 } }, digest: 'b'.repeat(64) }
  const citation = { sources: [first, second], source_index: 1, quote_start: 65535, quote: '📌甲' }
  const verification = { property: 'quote_text', ...citation }
  const input = { ...citation, answer: '甲', timeout_ms: 4000 }
  const ref = { tool_id: 'desktop.control.quote-text', step_id: stepId, task_id: taskId, execution_id: id(8), status: 'SUCCEEDED' }
  const step = { ...ref, input, verification, created_at: now, authorization_id: null }
  const output = { title: '乙', length: 65536, quote: citation.quote, quote_start: citation.quote_start }
  const execution = { ...ref, output, request_id: requestId, executed: true, verification_status: 'VERIFIED',
    evidence: { fresh: true }, error: null, started_at: now, completed_at: now, work_may_continue: false }
  const evidence = { fresh: true, property: 'quote_text', observed: output }
  const result = { mode: 'auto_text_answer', verification_status: 'VERIFIED', answer: input.answer, acceptance_condition: verification, evidence }
  const task = { ...detail.task, current_step_id: stepId, metadata: { agent_mode: 'auto' }, status: 'COMPLETED', result }
  const reads = citation.sources.map(({ source, digest }, i) => {
    const read = { tool_id: 'desktop.control.read-text', step_id: id(20 + i), execution_id: id(30 + i) }
    const text = '📄'.repeat(1022) + (i === 1 ? citation.quote : '📌乙')
    return {
      step: { ...step, ...read, verification: null, input: { source, digest: null, start: 0, timeout_ms: 4000 } },
      execution: { ...execution, ...read, request_id: id(40 + i), output: { length: 65536, start: 64513, digest, text } }
    }
  })
  const [a, b] = reads
  const automatic = { ...detail, task, steps: [a.step, b.step, step], executions: [a.execution, b.execution, execution] }
  expect(validTaskDetail(automatic)).toBe(true)
  const observation_plan = { kind: 'read', titles: ['文稿', '乙'], control: null, start: 0 }
  const list = { ...a.step, step_id: id(51), execution_id: id(52), tool_id: 'desktop.windows.list', input: { title: null }, observation_plan }
  const listed = { ...a.execution, step_id: id(51), execution_id: id(52), tool_id: list.tool_id, output: { windows: [], truncated: false } }
  const expired = { ...a.step, step_id: id(53), execution_id: id(54), view_expired: true }
  const old = { ...a.execution, step_id: id(53), execution_id: id(54) }
  const resume = { ...list, step_id: id(55), execution_id: id(56), observation_plan: null }
  const again = { ...listed, step_id: id(55), execution_id: id(56) }
  const resumed = { ...automatic, task: { ...task, goal: '阅读文稿和乙' }, steps: [list, expired, resume, ...automatic.steps],
    executions: [listed, old, again, ...automatic.executions] }
  expect(validTaskDetail(resumed)).toBe(true)
  const changedOld = { ...old, output: { ...old.output, digest: 'c'.repeat(64) } }
  expect(validTaskDetail({ ...resumed, executions: [listed, changedOld, again, ...automatic.executions] })).toBe(false)
  const oldB = { ...b.step, step_id: id(57), execution_id: id(58), view_expired: true }
  const oldReceipt = { ...b.execution, step_id: id(57), execution_id: id(58) }
  const noQuote = { ...b.execution, output: { ...b.execution.output, text: a.execution.output.text } }
  expect(validTaskDetail({ ...resumed, steps: [list, { ...expired, view_expired: false }, oldB, resume, ...automatic.steps],
    executions: [listed, old, oldReceipt, again, a.execution, noQuote, execution] })).toBe(false)
  expect(validTaskDetail({ ...resumed, steps: [list, expired, ...automatic.steps] })).toBe(false)
  expect(validTaskDetail({ ...resumed, steps: [list, expired, resume, b.step, step],
    executions: [listed, old, again, b.execution, execution] })).toBe(false)
  expect(validTaskDetail({ ...resumed, steps: [list, { ...a.step, view_expired: true }, b.step, step],
    executions: [listed, ...automatic.executions] })).toBe(false)
  expect(validTaskDetail({ ...resumed, executions: [listed, { ...old, work_may_continue: true }, again, ...automatic.executions] })).toBe(false)
  expect(validTaskDetail({ ...automatic, steps: [step], executions: [execution] })).toBe(false)
  expect(validTaskDetail({ ...automatic, steps: [b.step, step], executions: [b.execution, execution] })).toBe(false)
  expect(validTaskDetail({ ...automatic, steps: [a.step, step, b.step] })).toBe(false)
  expect(validTaskDetail({ ...automatic, steps: [a.step, b.step, { ...step, status: 'UNKNOWN' }] })).toBe(false)
  const changedFirst = { ...a.execution, output: { ...a.execution.output, digest: second.digest } }
  expect(validTaskDetail({ ...automatic, executions: [changedFirst, b.execution, execution] })).toBe(false)
  for (const change of [{ executed: false }, { verification_status: 'UNKNOWN' }, { evidence: null }, { work_may_continue: true }]) {
    expect(validTaskDetail({ ...automatic, executions: [a.execution, b.execution, { ...execution, ...change }] })).toBe(false)
    expect(validTaskDetail({ ...automatic, executions: [{ ...a.execution, ...change }, b.execution, execution] })).toBe(false)
  }
  for (const change of [{ digest: first.digest }, { text: a.execution.output.text },
    { text: citation.quote + '📄'.repeat(1022) }, { text: citation.quote + '📄'.repeat(1020) + citation.quote }]) {
    const altered = { ...b.execution, output: { ...b.execution.output, ...change } }
    expect(validTaskDetail({ ...automatic, executions: [a.execution, altered, execution] })).toBe(false)
  }
  // A late result never settles an UNKNOWN task. A separate, successful recovery can still complete it.
  const late_verification = { request_id: id(70), verification_status: 'VERIFIED', evidence, error: null }
  const pending = { ...task, status: 'UNKNOWN', recovery_required: true,
    result: { mode: result.mode, acceptance_condition: verification, verification_status: 'UNKNOWN', evidence: null, late_verification } }
  expect(validTaskDetail({ ...automatic, task: pending })).toBe(true)
  expect(validTaskDetail({ ...automatic, task: { ...task, result: { ...result, late_verification } } })).toBe(true)
  expect(parseAgentRequest('prepareAgentStep', { ...command, tool_id: step.tool_id, input })).toBeNull()
  expect(parseAgentRequest('prepareAgentStep', { ...inputs.prepareAgentStep, verification })).toBeNull()
  for (const change of [{ answer: '乙' }, { acceptance_condition: null }, { evidence: { ...evidence, fresh: false } },
    { evidence: { ...evidence, observed: { ...output, quote_start: 1 } } }]) {
    expect(validTaskDetail({ ...automatic, task: { ...task, result: { ...result, ...change } } })).toBe(false)
  }
  const prepared = { ...detail, task: { ...detail.task, metadata: task.metadata } }
  const prepare = (change: object) => ({ ...prepared, steps: [{ ...step, execution_id: null, status: 'PREPARED',
    input: { ...input, ...change }, verification: { ...verification, ...change } }] })
  expect(validTaskDetail(prepare({}))).toBe(true)
  for (const change of [{ source_index: 2 }, { sources: [first, first] }, { sources: [first, { ...second, digest: null }] },
    { quote_start: 65536 }, { quote: ' ' }, { quote_start: 1, quote: '📌'.repeat(257) }]) {
    expect(validTaskDetail(prepare(change))).toBe(false)
  }
})

test('resuming an automatic task without a checklist can invalidate a completed observation but not an action', () => {
  const { two, task, a } = plannedFixture()
  const resumed = { ...detail, task: { ...task, current_step_id: two.caps.step.step_id, status: 'PLANNING', result: null },
    steps: [{ ...two.caps.step, view_expired: true }], executions: [two.caps.execution] }
  expect(validTaskDetail(resumed)).toBe(true)
  expect(validTaskDetail({ ...resumed, task: { ...resumed.task, metadata: {} } })).toBe(false)
  for (const change of [{ output: null }, { step_id: id(80) }, { executed: false }, { work_may_continue: true }]) {
    expect(validTaskDetail({ ...resumed, executions: [{ ...two.caps.execution, ...change }] })).toBe(false)
  }
  expect(validTaskDetail({ ...resumed, steps: [{ ...a.step, view_expired: true }], executions: [a.execution] })).toBe(false)
})

test('opening an app is automatic only and cannot widen a single grant into a generic launcher', () => {
  const ref = { task_id: taskId, step_id: stepId, tool_id: 'desktop.app.open' }
  const task = { ...detail.task, goal: '打开钉钉', current_step_id: stepId, metadata: { agent_mode: 'auto' }, status: 'AWAITING_CONFIRMATION' }
  const input = { app_id: 'dingtalk', timeout_ms: 4000 }
  const verification = { property: 'app_window', app_id: input.app_id }
  const scope = { ...ref, input, verification }
  const step = { ...scope, status: 'PREPARED', created_at: now, execution_id: null, authorization_id: authorizationId }
  const grant = { ...ref, action: ref.tool_id, authorization_id: authorizationId, risk_level: 'HIGH', requested_scope: scope,
    granted_scope: null, status: 'PENDING', created_at: now, expires_at: now, decided_at: null }
  const pending = { ...detail, task, steps: [step], authorizations: [grant] }
  expect(parseAgentRequest('prepareAgentStep', { ...command, tool_id: ref.tool_id, input, verification })).toBeNull()
  expect(validTaskDetail(pending)).toBe(true)
  expect(validTaskDetail({ ...pending, task: { ...task, metadata: {} } })).toBe(false)
  for (const change of [{ app_id: 'other' }, { command: 'anything' }, { timeout_ms: 5000 }]) {
    const altered = { ...scope, input: { ...input, ...change }, verification: { ...verification, app_id: change.app_id ?? input.app_id } }
    expect(validTaskDetail({ ...pending, steps: [{ ...step, ...altered }], authorizations: [{ ...grant, requested_scope: altered }] })).toBe(false)
  }
  const granted = { ...grant, status: 'GRANTED', granted_scope: scope, decided_at: now }
  expect(validTaskDetail({ ...pending, task: { ...task, status: 'PAUSED' }, authorizations: [granted] })).toBe(true)
  for (const change of [{ granted_scope: null }, { action: 'other' }, { risk_level: 'LOW' },
    { granted_scope: { ...scope, command: 'other' } }, { requested_scope: { ...scope, step_id: id(9) } }]) {
    expect(validTaskDetail({ ...pending, authorizations: [{ ...granted, ...change }] })).toBe(false)
  }
  const tool = { tool_id: ref.tool_id, name: '打开应用', description: '启动应用', input_schema: {}, output_schema: {}, risk_level: 'HIGH',
    required_permissions: [ref.tool_id], timeout: 4000, capabilities: ['open-app'], verification_strategy: 'fresh_app_window' }
  const tools = (change: object) => parseAgentResponse('listAgentTools', { status: 'ok', request_id: requestId, error: null,
    data: { tools: [{ ...tool, ...change }] } }, requestId, 200, {})
  expect(tools({})).not.toBeNull()
  expect(tools({ required_permissions: [] })).toBeNull()
  expect(tools({ capabilities: ['run'] })).toBeNull()
})

test('resuming a vetoed launch needs a new grant and proof no prior attempt could still open the app', () => {
  const scope = (step_id: string, app_id = 'notepad') => ({
    task_id: taskId, step_id, tool_id: 'desktop.app.open', input: { app_id, timeout_ms: 4000 },
    verification: { property: 'app_window', app_id }
  })
  const previous = scope(id(20)), current = scope(stepId)
  const grant = { task_id: taskId, step_id: stepId, tool_id: current.tool_id, action: current.tool_id,
    risk_level: 'HIGH', authorization_id: authorizationId, requested_scope: current, status: 'PENDING',
    granted_scope: null, created_at: now, expires_at: now, decided_at: null }
  const consumed = { ...grant, step_id: previous.step_id, authorization_id: id(21), requested_scope: previous,
    granted_scope: previous, status: 'CONSUMED', decided_at: now }
  const veto = { ...previous, created_at: now, status: 'FAILED', execution_id: id(22), authorization_id: id(21) }
  const next = { ...current, created_at: now, status: 'PREPARED', execution_id: null, authorization_id: authorizationId }
  const execution = { task_id: taskId, step_id: previous.step_id, tool_id: previous.tool_id, execution_id: id(22),
    request_id: requestId, executed: false, status: 'FAILED', verification_status: 'FAILED', output: null, evidence: null,
    error: { code: 'APP_OPEN_CANCELLED' }, started_at: now, completed_at: now, work_may_continue: false }
  const task = { ...detail.task, goal: '打开记事本', current_step_id: stepId, metadata: { agent_mode: 'auto' }, status: 'AWAITING_CONFIRMATION' }
  const resumed = { task, steps: [veto, next], authorizations: [consumed, grant], executions: [execution] }
  for (const code of ['APP_OPEN_CANCELLED', 'DESKTOP_INPUT_CHANGED', 'DESKTOP_INPUT_UNAVAILABLE']) {
    expect(validTaskDetail({ ...resumed, executions: [{ ...execution, error: { code } }] })).toBe(true)
  }
  for (const change of [{ executed: true }, { executed: null }, { work_may_continue: true }, { completed_at: null },
    { error: { code: 'APP_OPEN_UNKNOWN' } }, { status: 'UNKNOWN' }, { step_id: stepId }]) {
    expect(validTaskDetail({ ...resumed, executions: [{ ...execution, ...change }] })).toBe(false)
  }
  expect(validTaskDetail({ ...resumed, authorizations: [{ ...consumed, status: 'GRANTED' }, grant] })).toBe(false)
  const other = scope(stepId, 'calculator')
  expect(validTaskDetail({ ...resumed, steps: [veto, { ...next, ...other }],
    authorizations: [consumed, { ...grant, requested_scope: other }] })).toBe(false)
})

test('launch completion needs independent proof of the same app, PID and HWND; uncertain results remain readable', () => {
  const ref = { task_id: taskId, step_id: stepId, tool_id: 'desktop.app.open' }
  const input = { app_id: 'notepad', timeout_ms: 4000 }
  const verification = { property: 'app_window', app_id: input.app_id }
  const scope = { ...ref, input, verification }
  const step = { ...scope, status: 'SUCCEEDED', created_at: now, execution_id: id(8), authorization_id: authorizationId }
  const grant = { ...ref, action: ref.tool_id, authorization_id: authorizationId, risk_level: 'HIGH', requested_scope: scope,
    granted_scope: scope, status: 'CONSUMED', created_at: now, expires_at: now, decided_at: now }
  const output = { app_id: input.app_id, hwnd: 88, pid: 42 }
  const execution = { ...ref, output, execution_id: step.execution_id, request_id: requestId, executed: true, status: 'SUCCEEDED',
    verification_status: 'VERIFIED', evidence: { fresh: true }, error: null, started_at: now, completed_at: now, work_may_continue: false }
  const evidence = { fresh: true, property: verification.property, observed: output }
  const result = { mode: 'auto_step_condition', verification_status: 'VERIFIED', acceptance_condition: verification, evidence }
  const task = { ...detail.task, current_step_id: stepId, goal: '打开记事本', metadata: { agent_mode: 'auto' }, status: 'COMPLETED', result }
  const done = { task, steps: [step], executions: [execution], authorizations: [grant] }
  expect(validTaskDetail(done)).toBe(true)
  for (const change of [{ fresh: false }, { observed: { ...output, pid: 43 } }, { observed: { ...output, hwnd: 42 } }]) {
    expect(validTaskDetail({ ...done, task: { ...task, result: { ...result, evidence: { ...evidence, ...change } } } })).toBe(false)
  }
  for (const change of [{ executed: false }, { output: null }, { output: { ...output, app_id: 'calculator' } }, { evidence: null }, { work_may_continue: true }]) {
    expect(validTaskDetail({ ...done, executions: [{ ...execution, ...change }] })).toBe(false)
  }
  const unknown = { ...task, status: 'UNKNOWN', recovery_required: true, result: null }
  const uncertain = { ...execution, executed: null, output: null, evidence: null, status: 'UNKNOWN', verification_status: 'UNKNOWN',
    error: { code: 'APP_OPEN_UNKNOWN' } }
  expect(validTaskDetail({ ...done, task: unknown, steps: [{ ...step, status: 'UNKNOWN' }], executions: [uncertain] })).toBe(true)
  expect(validTaskDetail({ ...done, task: { ...unknown, status: 'EXECUTING', recovery_required: false, active_execution_id: step.execution_id },
    steps: [{ ...step, status: 'EXECUTING' }], executions: [{ ...uncertain, status: 'RUNNING', error: null, completed_at: null, work_may_continue: true }] })).toBe(true)
  expect(validTaskDetail({ ...done, task: { ...unknown, status: 'FAILED', recovery_required: false },
    steps: [{ ...step, status: 'FAILED' }], executions: [{ ...uncertain, status: 'FAILED', executed: false, error: { code: 'AUTHORIZATION_EXPIRED' } }],
    authorizations: [{ ...grant, status: 'EXPIRED' }] })).toBe(true)
  expect(validTaskDetail({ ...done, task: { ...task, result: null } })).toBe(false)
  expect(validTaskDetail({ ...done, task: { ...task, active_verification_id: id(50) } })).toBe(false)
})

test('full access and a pinned channel revision are explicit automatic-only task options', () => {
  const planner_model = { channel_id: id(6), model_id: 'local/test', channel_updated_at: '2026-12-15T08:00:00.123456Z' }
  const request = { ...inputs.createAgentTask, mode: 'auto', access: 'full', planner_model }
  expect(parseAgentRequest('createAgentTask', request)).toEqual(request)
  for (const extra of [
    { mode: 'manual' }, { mode: 'manual', access: 'confirm' }, { mode: undefined, planner_model: undefined },
    { access: 'always' }, { access: true }, { metadata: { agent_access: 'full' } }, { metadata: { planner_model } },
    ...[{ base_url: 'http://localhost' }, { channel_id: 'unknown' }, { channel_updated_at: 'today' },
      { model_id: ' ' }, { model_id: 'x\ny' }, { model_id: 'x'.repeat(201) }].map(change => ({ planner_model: { ...planner_model, ...change } })),
  ]) expect(parseAgentRequest('createAgentTask', { ...request, ...extra })).toBeNull()
})

test('only the explicit mode can select an automatic task; manual requests stay compatible', async () => {
  const original = inputs.createAgentTask
  expect(parseAgentRequest('createAgentTask', original)).toEqual(original)
  expect(parseAgentRequest('createAgentTask', { ...original, mode: 'manual' })).toMatchObject({ mode: 'manual' })
  for (const extra of [{ mode: 'unknown' }, { mode: true }, { mode: null }, { metadata: { agent_mode: 'auto' } }]) {
    expect(parseAgentRequest('createAgentTask', { ...original, ...extra })).toBeNull()
  }
  const { connection } = await fakeRuntime((req, res) => {
    let body = ''
    req.setEncoding('utf8').on('data', chunk => { body += chunk }).on('end', () => {
      const payload = JSON.parse(body)
      const task = { ...detail.task, metadata: { agent_mode: payload.mode } }
      res.end(JSON.stringify({ request_id: payload.request_id, status: 'ok', data: { ...detail, task }, error: null }))
    })
  })
  const client = new AgentClient(() => connection, vi.fn())
  try {
    await expect(client.call('createAgentTask', { ...original, mode: 'auto' }))
      .resolves.toMatchObject({ status: 'ok', data: { task: { metadata: { agent_mode: 'auto' } } } })
  } finally { client.close() }
  expect(validAgentEvent({ ...event(2), type: 'agent.planning.failed', source: 'runtime', data: { code: 'PLANNER_STOPPED' } })).toBe(true)
})

test('task responses reject unknown fields, inconsistent ownership and mismatched request identities', () => {
  const envelope = { request_id: requestId, status: 'ok', data: detail, error: null }
  expect(validTaskDetail(detail)).toBe(true)
  expect(validTaskDetail({ ...detail, task: { ...detail.task, api_key: 'original-secret-fixture' } })).toBe(false)
  expect(validTaskDetail({ ...detail, task: { ...detail.task, status: 'SUCCESS' } })).toBe(false)
  expect(parseAgentResponse('getAgentTask', envelope, id(8), 200, inputs.getAgentTask)).toBeNull()
  expect(parseAgentResponse('getAgentTask', envelope, requestId, 200, { task_id: id(8) })).toBeNull()
})

test('legal depth twelve UIA trees fit the bounded JSON response validator', () => {
  let tree: Record<string, unknown> = { children: [] }
  for (let level = 0; level < 12; level++) tree = { children: [tree] }
  const value = { ...detail, executions: [{ execution_id: id(6), task_id: taskId, step_id: stepId,
    tool_id: 'desktop.inspect', request_id: requestId, status: 'SUCCEEDED', executed: true,
    output: { root: tree }, verification_status: 'VERIFIED', evidence: {}, error: null,
    started_at: now, completed_at: now, work_may_continue: false }] }
  expect(validTaskDetail(value)).toBe(true)
})

test('task error text cannot forward untrusted content and HTTP failures do not retry mutations', async () => {
  let calls = 0
  const { connection } = await fakeRuntime((req, res) => {
    calls++; let body = ''
    req.setEncoding('utf8').on('data', (chunk) => { body += chunk }).on('end', () => {
      res.writeHead(409).end(JSON.stringify({ request_id: JSON.parse(body).request_id, status: 'error', data: null, error: { code: 'TASK_BUSY', message: 'original-sensitive-fixture' } }))
    })
  })
  const result = await sendAgentRequest(connection, requestId, 'executeAgentStep', inputs.executeAgentStep)
  expect(result).toMatchObject({ error: { code: 'TASK_BUSY' } })
  expect(JSON.stringify(result)).not.toContain('original-sensitive-fixture')
  expect(calls).toBe(1)
})

test('Main never follows task HTTP redirects', async () => {
  const target = vi.fn((_req, res: ServerResponse) => res.end())
  const destination = await fakeRuntime(target)
  const initial = await fakeRuntime((_req, res) => res.writeHead(307, { Location: `http://127.0.0.1:${destination.connection.port}/` }).end())
  await expect(sendAgentRequest(initial.connection, requestId, 'createAgentTask', inputs.createAgentTask)).resolves.toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  expect(target).not.toHaveBeenCalled()
})

test('event replay rejects gaps, duplicates with conflicting IDs and cross-task data', () => {
  expect(validAgentEvent(event(1))).toBe(true)
  expect(mergeAgentEvents([event(1)], [event(1), event(2)]).map((item) => item.sequence)).toEqual([1, 2])
  expect(() => mergeAgentEvents([event(1)], [event(3)])).toThrow('缺失')
  expect(() => mergeAgentEvents([event(1)], [{ ...event(1), event_id: id(99) }])).toThrow('冲突')
  expect(() => mergeAgentEvents([event(1)], [{ ...event(2), task_id: id(99) }])).toThrow('缺失')
  const envelope = { request_id: requestId, status: 'ok', data: { events: [event(2)] }, error: null }
  expect(parseAgentResponse('getAgentTaskEvents', envelope, requestId, 200, inputs.getAgentTaskEvents)).toBeNull()
  expect(parseTaskSubscription({ task_id: taskId, after_sequence: 0, token: 'x' })).toBeNull()
})

test('task WebSocket deduplicates and fills gaps by reconnecting from the last delivered sequence', async () => {
  const { connection, websocket } = await fakeRuntime((_req, res) => res.end())
  const subscriptions: number[] = []
  const delivered: number[] = []
  let connections = 0
  websocket.on('connection', (socket, req) => {
    expect(req.headers.authorization).toBe(`Bearer ${connection.token}`)
    const number = ++connections
    socket.send(JSON.stringify({ type: 'runtime.ready', protocolVersion: 1, timestamp: now }))
    socket.on('message', (raw) => {
      const message = JSON.parse(raw.toString())
      if (message.type !== 'task.subscribe') return
      subscriptions.push(message.after_sequence)
      const push = (sequence: number) => socket.send(JSON.stringify({ type: 'task.event', event: event(sequence) }))
      if (number === 1) { push(1); push(1); push(3) }
      else { push(2); push(3) }
    })
  })
  const client = new TaskEventClient(() => connection, (event) => delivered.push(event.sequence))
  try {
    expect(client.subscribe({ task_id: taskId, after_sequence: 0 })).toBe(true)
    await vi.waitFor(() => expect(delivered).toEqual([1, 2, 3]), { timeout: 4000 })
    expect(subscriptions).toEqual([0, 1])
  } finally { client.close() }
})

test('disconnected Main refuses Agent mutations and subscription without network access', async () => {
  const client = new AgentClient(() => null, vi.fn())
  await expect(client.call('executeAgentStep', inputs.executeAgentStep)).resolves.toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE' } })
  expect(client.subscribe({ task_id: taskId, after_sequence: 0 })).toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE' } })
  await expect(client.call('executeAgentStep', { ...inputs.executeAgentStep, command: 'unsafe' })).resolves.toMatchObject({ error: { code: 'INVALID_REQUEST' } })
  client.close()
})

test.each([
  ['CREATED', 'IDLE'], ['UNDERSTANDING', 'THINKING'], ['ANALYZING', 'THINKING'], ['PLANNING', 'PLANNING'],
  ['AWAITING_CONFIRMATION', 'PAUSED'], ['EXECUTING', 'EXECUTING'], ['VERIFYING', 'VERIFYING'], ['COMPLETED', 'COMPLETED'],
  ['FAILED', 'FAILED'], ['UNKNOWN', 'PAUSED'], ['PAUSED', 'PAUSED'], ['CANCELLED', 'IDLE']
] as const)('real task status %s drives Core visual %s', (status, visual) => {
  expect(taskCoreState({ ...detail.task, status }, snapshot)).toBe(visual)
})
test('recovery never presents execution and Runtime ready alone never presents Agent progress', () => {
  expect(taskCoreState({ ...detail.task, status: 'EXECUTING', recovery_required: true }, snapshot)).toBe('PAUSED')
  expect(taskCoreState(null, snapshot)).toBe('IDLE')
})
