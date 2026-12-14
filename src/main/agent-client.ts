import { randomUUID } from 'node:crypto'
import { Agent, request } from 'node:http'
import WebSocket from 'ws'
import {
  AGENT_LIMITS, AGENT_ROUTES, type AgentEvent, type AgentMethod, type AgentRequestMap, type AgentResponseMap,
  type AgentResult, type TaskIdentity, type TaskSubscription
} from '../shared/agent-contract'
import { PROTOCOL_VERSION } from '../shared/runtime-contract'
import { agentFailure, agentObject, agentUuid, parseAgentRequest, parseAgentResponse, parseTaskSubscription, validAgentEvent } from './agent-validation'

export interface AgentConnection { port: number; token: string; signal: AbortSignal }
const direct = new Agent({ keepAlive: false })

export class AgentClient {
  private readonly events: TaskEventClient
  constructor(private readonly connection: () => AgentConnection | null, publish: (event: AgentEvent) => void) {
    this.events = new TaskEventClient(connection, publish)
  }
  async call<K extends AgentMethod>(method: K, value: unknown): Promise<AgentResult<AgentResponseMap[K]>> {
    const requestId = randomUUID()
    const options = parseAgentRequest(method, value)
    if (!options) return agentFailure(requestId, 'INVALID_REQUEST', '任务请求参数不合法。')
    const connection = this.connection()
    if (!connection || connection.signal.aborted) return agentFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
    return sendAgentRequest(connection, requestId, method, options)
  }
  subscribe(value: unknown): AgentResult<TaskSubscription> {
    const requestId = randomUUID()
    const options = parseTaskSubscription(value)
    if (!options) return agentFailure(requestId, 'INVALID_REQUEST')
    if (!this.connection()) return agentFailure(requestId, 'RUNTIME_UNAVAILABLE')
    if (!this.events.subscribe(options)) return agentFailure(requestId, 'SUBSCRIPTION_LIMIT_REACHED')
    return { request_id: requestId, status: 'ok', data: options, error: null }
  }
  unsubscribe(value: unknown): AgentResult<TaskIdentity> {
    const requestId = randomUUID()
    if (!agentObject(value) || Object.keys(value).length !== 1 || !agentUuid(value.task_id)) return agentFailure(requestId, 'INVALID_REQUEST')
    this.events.unsubscribe(value.task_id)
    return { request_id: requestId, status: 'ok', data: { task_id: value.task_id }, error: null }
  }
  close(): void { this.events.close() }
}

export async function sendAgentRequest<K extends AgentMethod>(connection: AgentConnection, requestId: string, method: K,
  options: AgentRequestMap[K]): Promise<AgentResult<AgentResponseMap[K]>> {
  const body = JSON.stringify({ ...options, request_id: requestId })
  if (Buffer.byteLength(body) > AGENT_LIMITS.requestBytes) return agentFailure(requestId, 'INVALID_REQUEST')
  const deadline = AbortSignal.timeout(AGENT_LIMITS.timeoutMs)
  const signal = AbortSignal.any([connection.signal, deadline])
  try {
    return await new Promise((resolve, reject) => {
      const outgoing = request({ hostname: '127.0.0.1', port: connection.port, path: AGENT_ROUTES[method], method: 'POST', agent: direct, signal,
        headers: { Authorization: `Bearer ${connection.token}`, 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) }
      }, (response) => {
        response.on('error', reject)
        const status = response.statusCode ?? 0
        if (status < 200 || status >= 600 || status >= 300 && status < 400) {
          resolve(agentFailure(requestId, 'INVALID_RUNTIME_RESPONSE')); response.destroy(); return
        }
        let bytes = 0
        const chunks: Buffer[] = []
        response.on('data', (chunk: Buffer) => {
          bytes += chunk.length
          if (bytes > AGENT_LIMITS.responseBytes) { resolve(agentFailure(requestId, 'INVALID_RUNTIME_RESPONSE')); response.destroy(); return }
          chunks.push(chunk)
        })
        response.on('end', () => {
          try { resolve(parseAgentResponse(method, JSON.parse(Buffer.concat(chunks, bytes).toString('utf8')), requestId, status, options) ?? agentFailure(requestId, 'INVALID_RUNTIME_RESPONSE')) }
          catch { resolve(agentFailure(requestId, 'INVALID_RUNTIME_RESPONSE')) }
        })
      })
      outgoing.on('error', reject)
      outgoing.end(body)
    })
  } catch {
    return agentFailure(requestId, connection.signal.aborted ? 'RUNTIME_UNAVAILABLE' : deadline.aborted ? 'TRANSPORT_TIMEOUT' : 'TRANSPORT_ERROR')
  }
}

/** Only subscriptions are replayed. Commands and tool operations are never retried. */
export class TaskEventClient {
  private readonly subscriptions = new Map<string, number>()
  private socket?: WebSocket
  private retry?: ReturnType<typeof setTimeout>
  private delay = 250
  private ready = false
  private closed = false
  constructor(private readonly connection: () => AgentConnection | null, private readonly publish: (event: AgentEvent) => void) {}
  subscribe(options: TaskSubscription): boolean {
    if (this.closed || !this.subscriptions.has(options.task_id) && this.subscriptions.size >= 8) return false
    const cursor = Math.min(this.subscriptions.get(options.task_id) ?? options.after_sequence, options.after_sequence)
    this.subscriptions.set(options.task_id, cursor)
    if (this.ready) this.send({ type: 'task.subscribe', task_id: options.task_id, after_sequence: cursor })
    else this.connect()
    return true
  }
  unsubscribe(taskId: string): void {
    this.subscriptions.delete(taskId)
    if (this.ready) this.send({ type: 'task.unsubscribe', task_id: taskId })
    if (!this.subscriptions.size) {
      clearTimeout(this.retry); this.retry = undefined
      this.socket?.close(1000)
    }
  }
  close(): void {
    this.closed = true; this.subscriptions.clear(); clearTimeout(this.retry)
    this.socket?.terminate()
  }
  private send(message: object): void { if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message)) }
  private connect(): void {
    if (this.closed || this.socket || !this.subscriptions.size || this.retry) return
    const connection = this.connection()
    if (!connection || connection.signal.aborted) return
    const socket = new WebSocket(`ws://127.0.0.1:${connection.port}/ws`, {
      headers: { Authorization: `Bearer ${connection.token}` }, agent: direct, followRedirects: false, maxPayload: AGENT_LIMITS.eventBytes
    })
    this.socket = socket
    this.ready = false
    const abort = () => socket.terminate()
    connection.signal.addEventListener('abort', abort, { once: true })
    const greetingDeadline = setTimeout(() => { if (!this.ready) socket.terminate() }, AGENT_LIMITS.timeoutMs)
    socket.on('message', (raw, binary) => {
      try {
        const bytes = Buffer.isBuffer(raw) || raw instanceof ArrayBuffer ? raw.byteLength : Buffer.concat(raw).byteLength
        if (binary || bytes > AGENT_LIMITS.eventBytes) throw new Error('Invalid task event')
        const message: unknown = JSON.parse(raw.toString())
        if (!agentObject(message)) throw new Error('Invalid task event')
        if (!this.ready) {
          if (Object.keys(message).sort().join(',') !== 'protocolVersion,timestamp,type' || message.type !== 'runtime.ready' ||
              message.protocolVersion !== PROTOCOL_VERSION || typeof message.timestamp !== 'string' || !Number.isFinite(Date.parse(message.timestamp))) throw new Error('Invalid greeting')
          clearTimeout(greetingDeadline); this.ready = true; this.delay = 250
          for (const [task_id, after_sequence] of this.subscriptions) this.send({ type: 'task.subscribe', task_id, after_sequence })
          return
        }
        if (Object.keys(message).sort().join(',') !== 'event,type' || message.type !== 'task.event' || !validAgentEvent(message.event)) throw new Error('Invalid task event')
        const event = message.event
        const cursor = this.subscriptions.get(event.task_id)
        if (cursor === undefined || event.sequence <= cursor) return
        if (event.sequence !== cursor + 1) { socket.close(1002); return }
        // Store the cursor only after delivery. A closed renderer cannot affect persistence.
        this.publish(event)
        this.subscriptions.set(event.task_id, event.sequence)
      } catch { socket.close(1002) }
    })
    socket.on('error', () => { /* Close schedules a bounded reconnect; no untrusted error is logged. */ })
    socket.once('close', () => {
      clearTimeout(greetingDeadline); connection.signal.removeEventListener('abort', abort)
      if (this.socket === socket) { this.socket = undefined; this.ready = false }
      if (!this.closed && !connection.signal.aborted && this.subscriptions.size) {
        this.retry = setTimeout(() => { this.retry = undefined; this.connect() }, this.delay)
        this.delay = Math.min(this.delay * 2, 8000)
      }
    })
  }
}
