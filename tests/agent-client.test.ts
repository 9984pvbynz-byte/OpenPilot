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
