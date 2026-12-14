import {
  AGENT_LIMITS, TASK_STATUSES, type AgentEvent, type AgentMethod, type AgentRequestMap,
  type AgentResponseMap, type AgentResult, type TaskDetail, type TaskSubscription
} from '../shared/agent-contract'
import { parseDesktopControlOptions, parseDesktopInvokeOptions, parseDesktopSetValueOptions, parseInspectDesktopOptions, parseListDesktopOptions } from './desktop-validation'

type ObjectValue = Record<string, unknown>
const TOOL_IDS = ['desktop.windows.list', 'desktop.inspect', 'desktop.control.capabilities', 'desktop.control.invoke', 'desktop.control.set-value']
export function agentObject(value: unknown): value is ObjectValue {
  if (typeof value !== 'object' || value === null) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}
function keys(value: ObjectValue, allowed: readonly string[], required: readonly string[] = allowed): boolean {
  return Object.keys(value).every((key) => allowed.includes(key)) && required.every((key) => Object.hasOwn(value, key))
}
export function agentUuid(value: unknown): value is string { return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value) }
function integer(value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): value is number { return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max }
function text(value: unknown, max = 65536): value is string { return typeof value === 'string' && value.length <= max && !/[\uD800-\uDFFF\u0000]/u.test(value) }
function timestamp(value: unknown): boolean { return text(value, 64) && /(?:Z|[+-]\d\d:\d\d)$/.test(value) && Number.isFinite(Date.parse(value)) }
function nullable(value: unknown, validate: (value: unknown) => boolean): boolean { return value === null || validate(value) }
function member(value: unknown, values: readonly string[]): value is string { return typeof value === 'string' && values.includes(value) }
function json(value: unknown, depth = 0, budget = { left: 100000 }): boolean {
  if (--budget.left < 0 || depth > 64) return false
  if (value === null || typeof value === 'boolean') return true
  if (typeof value === 'number') return Number.isFinite(value)
  if (typeof value === 'string') return text(value, AGENT_LIMITS.responseBytes)
  if (Array.isArray(value)) return value.every((item) => json(item, depth + 1, budget))
  return agentObject(value) && Object.entries(value).every(([key, item]) => text(key, 256) && key !== '__proto__' && json(item, depth + 1, budget))
}
function objectJson(value: unknown): value is ObjectValue { return agentObject(value) && json(value) }
function array(value: unknown, validate: (value: unknown) => boolean, max = 1000): value is unknown[] { return Array.isArray(value) && value.length <= max && value.every(validate) }
export function validAgentVerification(value: unknown): boolean {
  if (!agentObject(value) || !keys(value, ['target', 'control', 'property', 'expected'], ['control', 'property', 'expected'])) return false
  const target = value.target ?? { hwnd: 1, pid: 1 }
  return parseDesktopControlOptions({ target, control: value.control }) !== null &&
    (value.property === 'value' && text(value.expected, 1024) || value.property === 'is_enabled' && typeof value.expected === 'boolean')
}
function toolInput(tool: unknown, value: unknown): boolean {
  if (!agentObject(value)) return false
  switch (tool) {
    case 'desktop.windows.list': return parseListDesktopOptions(value) !== null
    case 'desktop.inspect': return parseInspectDesktopOptions(value) !== null
    case 'desktop.control.capabilities': return parseDesktopControlOptions(value) !== null
    case 'desktop.control.invoke': return parseDesktopInvokeOptions(value) !== null
    case 'desktop.control.set-value': return parseDesktopSetValueOptions(value) !== null
    default: return false
  }
}
export function parseTaskSubscription(value: unknown): TaskSubscription | null {
  return agentObject(value) && keys(value, ['task_id', 'after_sequence']) && agentUuid(value.task_id) && integer(value.after_sequence)
    ? { task_id: value.task_id, after_sequence: value.after_sequence } : null
}
export function parseAgentRequest<K extends AgentMethod>(method: K, value: unknown): AgentRequestMap[K] | null {
  if (!agentObject(value)) return null
  let valid = false
  switch (method) {
    case 'createAgentTask': valid = keys(value, ['command_id', 'goal', 'metadata'], ['command_id', 'goal']) &&
      agentUuid(value.command_id) && text(value.goal, AGENT_LIMITS.goalLength) && value.goal.trim().length > 0 &&
      (value.metadata === undefined || objectJson(value.metadata)); break
    case 'listAgentTasks': valid = keys(value, ['limit'], []) && (value.limit === undefined || integer(value.limit, 1, 100)); break
    case 'listAgentTools': valid = keys(value, []); break
    case 'getAgentTask': case 'listAgentAuthorizations': valid = keys(value, ['task_id']) && agentUuid(value.task_id); break
    case 'getAgentTaskEvents': valid = keys(value, ['task_id', 'after_sequence', 'limit'], ['task_id']) && agentUuid(value.task_id) &&
      (value.after_sequence === undefined || integer(value.after_sequence)) && (value.limit === undefined || integer(value.limit, 1, 100)); break
    case 'pauseAgentTask': case 'resumeAgentTask': case 'cancelAgentTask': case 'verifyAgentTask': case 'recoverAgentTask':
      valid = keys(value, ['task_id', 'command_id']) && agentUuid(value.task_id) && agentUuid(value.command_id); break
    case 'executeAgentStep': valid = keys(value, ['task_id', 'command_id', 'step_id']) && agentUuid(value.task_id) && agentUuid(value.command_id) && agentUuid(value.step_id); break
    case 'decideAgentAuthorization': valid = keys(value, ['task_id', 'command_id', 'authorization_id', 'decision']) && agentUuid(value.task_id) &&
      agentUuid(value.command_id) && agentUuid(value.authorization_id) && member(value.decision, ['grant', 'deny']); break
    case 'prepareAgentStep': valid = keys(value, ['task_id', 'command_id', 'tool_id', 'input', 'verification'], ['task_id', 'command_id', 'tool_id', 'input']) &&
      agentUuid(value.task_id) && agentUuid(value.command_id) && toolInput(value.tool_id, value.input) &&
      (value.verification === undefined || value.verification === null || validAgentVerification(value.verification)); break
  }
  if (!valid || !json(value)) return null
  const encoded = JSON.stringify(value)
  return Buffer.byteLength(encoded) <= AGENT_LIMITS.requestBytes - 64 ? JSON.parse(encoded) as AgentRequestMap[K] : null
}
export function validAgentEvent(value: unknown): value is AgentEvent {
  return agentObject(value) && keys(value, ['event_id', 'task_id', 'sequence', 'type', 'timestamp', 'source', 'data', 'correlation_id']) &&
    agentUuid(value.event_id) && agentUuid(value.task_id) && integer(value.sequence, 1) && text(value.type, 128) &&
    /^(task|agent|authorization|tool|verification)\.[a-z][a-z0-9_.]{0,100}$/.test(value.type) &&
    timestamp(value.timestamp) && text(value.source, 100) && objectJson(value.data) && nullable(value.correlation_id, agentUuid)
}
function task(value: unknown): boolean {
  return agentObject(value) && keys(value, ['task_id', 'goal', 'normalized_goal', 'status', 'current_step_id', 'created_at', 'updated_at', 'started_at', 'completed_at', 'error', 'result', 'metadata', 'version', 'last_sequence', 'recovery_required', 'active_execution_id', 'active_verification_id', 'pause_requested', 'cancel_requested']) &&
    agentUuid(value.task_id) && text(value.goal, AGENT_LIMITS.goalLength) && nullable(value.normalized_goal, text) && member(value.status, TASK_STATUSES) &&
    nullable(value.current_step_id, agentUuid) && timestamp(value.created_at) && timestamp(value.updated_at) && nullable(value.started_at, timestamp) &&
    nullable(value.completed_at, timestamp) && nullable(value.error, objectJson) && nullable(value.result, objectJson) && objectJson(value.metadata) &&
    integer(value.version, 1) && integer(value.last_sequence) && typeof value.recovery_required === 'boolean' && nullable(value.active_execution_id, agentUuid) &&
    nullable(value.active_verification_id, agentUuid) && typeof value.pause_requested === 'boolean' && typeof value.cancel_requested === 'boolean'
}
function step(value: unknown): boolean {
  return agentObject(value) && keys(value, ['step_id', 'task_id', 'tool_id', 'input', 'verification', 'status', 'created_at', 'execution_id', 'authorization_id']) &&
    agentUuid(value.step_id) && agentUuid(value.task_id) && member(value.tool_id, TOOL_IDS) && objectJson(value.input) &&
    nullable(value.verification, validAgentVerification) && member(value.status, ['PREPARED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'UNKNOWN', 'CANCELLED']) &&
    timestamp(value.created_at) && nullable(value.execution_id, agentUuid) && nullable(value.authorization_id, agentUuid)
}
function execution(value: unknown): boolean {
  return agentObject(value) && keys(value, ['execution_id', 'task_id', 'step_id', 'tool_id', 'request_id', 'status', 'executed', 'output', 'verification_status', 'evidence', 'error', 'started_at', 'completed_at', 'work_may_continue']) &&
    [value.execution_id, value.task_id, value.step_id, value.request_id].every(agentUuid) && member(value.tool_id, TOOL_IDS) &&
    member(value.status, ['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN']) && (value.executed === null || typeof value.executed === 'boolean') &&
    nullable(value.output, objectJson) && member(value.verification_status, ['VERIFIED', 'FAILED', 'UNKNOWN']) && nullable(value.evidence, objectJson) &&
    nullable(value.error, objectJson) && timestamp(value.started_at) && nullable(value.completed_at, timestamp) && typeof value.work_may_continue === 'boolean'
}
function authorization(value: unknown): boolean {
  return agentObject(value) && keys(value, ['authorization_id', 'task_id', 'step_id', 'tool_id', 'action', 'risk_level', 'requested_scope', 'granted_scope', 'status', 'created_at', 'expires_at', 'decided_at']) &&
    [value.authorization_id, value.task_id, value.step_id].every(agentUuid) && member(value.tool_id, TOOL_IDS) && text(value.action, 200) &&
    member(value.risk_level, ['LOW', 'MEDIUM', 'HIGH', 'BLOCKED']) && objectJson(value.requested_scope) && nullable(value.granted_scope, objectJson) &&
    member(value.status, ['PENDING', 'GRANTED', 'DENIED', 'EXPIRED', 'CONSUMED', 'REVOKED']) && timestamp(value.created_at) && timestamp(value.expires_at) && nullable(value.decided_at, timestamp)
}
function tool(value: unknown): boolean {
  return agentObject(value) && keys(value, ['tool_id', 'name', 'description', 'input_schema', 'output_schema', 'risk_level', 'required_permissions', 'timeout', 'capabilities', 'verification_strategy']) &&
    member(value.tool_id, TOOL_IDS) && text(value.name, 200) && text(value.description, 4000) && objectJson(value.input_schema) && objectJson(value.output_schema) &&
    member(value.risk_level, ['LOW', 'MEDIUM', 'HIGH', 'BLOCKED']) && array(value.required_permissions, (item) => text(item, 200), 50) && integer(value.timeout, 1, 120000) &&
    array(value.capabilities, (item) => text(item, 200), 50) && text(value.verification_strategy, 2000)
}
export function validTaskDetail(value: unknown): value is TaskDetail {
  if (!agentObject(value) || !keys(value, ['task', 'steps', 'executions', 'authorizations']) || !task(value.task) ||
      !array(value.steps, step) || !array(value.executions, execution) || !array(value.authorizations, authorization)) return false
  const detail = value as unknown as TaskDetail
  return [...detail.steps, ...detail.executions, ...detail.authorizations].every((item) => item.task_id === detail.task.task_id) &&
    [detail.steps.map((item) => item.step_id), detail.executions.map((item) => item.execution_id), detail.authorizations.map((item) => item.authorization_id)]
      .every((ids) => new Set(ids).size === ids.length)
}
export function agentFailure(requestId: string, code: string, message = '任务请求未能完成，请读取当前任务状态后再处理。'): AgentResult<never> {
  return { request_id: requestId, status: 'error', data: null, error: { code, message } }
}
export function parseAgentResponse<K extends AgentMethod>(method: K, value: unknown, requestId: string, httpStatus: number, options: AgentRequestMap[K]): AgentResult<AgentResponseMap[K]> | null {
  if (!agentObject(value) || !keys(value, ['request_id', 'status', 'data', 'error']) || value.request_id !== requestId) return null
  if (httpStatus >= 400 && httpStatus < 600 && value.status === 'error' && value.data === null && agentObject(value.error) &&
      keys(value.error, ['code', 'message']) && typeof value.error.code === 'string' && /^[A-Z][A-Z0-9_]{0,63}$/.test(value.error.code) && typeof value.error.message === 'string') {
    return agentFailure(requestId, value.error.code)
  }
  if (httpStatus < 200 || httpStatus >= 300 || value.status !== 'ok' || value.error !== null || !agentObject(value.data)) return null
  const data = value.data
  let valid: boolean
  if (method === 'listAgentTasks') valid = keys(data, ['tasks']) && array(data.tasks, task, 100)
  else if (method === 'getAgentTaskEvents') {
    valid = keys(data, ['events']) && array(data.events, validAgentEvent, 100)
    if (valid && 'task_id' in options) {
      let sequence = 'after_sequence' in options && typeof options.after_sequence === 'number' ? options.after_sequence : 0
      valid = (data.events as AgentEvent[]).every((event) => event.task_id === options.task_id && event.sequence === ++sequence)
    }
  } else if (method === 'listAgentAuthorizations') valid = keys(data, ['authorizations']) && array(data.authorizations, authorization) &&
    'task_id' in options && (data.authorizations as ObjectValue[]).every((item) => item.task_id === options.task_id)
  else if (method === 'listAgentTools') valid = keys(data, ['tools']) && array(data.tools, tool, 20)
  else valid = validTaskDetail(data) && (!('task_id' in options) || data.task.task_id === options.task_id)
  return valid ? value as unknown as AgentResult<AgentResponseMap[K]> : null
}
