import { isDeepStrictEqual } from 'node:util'
import { catalogId, extensionId, extensions, validExtensionInput } from '../shared/tool-catalog'
import {
  AGENT_LIMITS, AUTOMATIC_TOOLS, OPEN_APP_IDS, TASK_STATUSES, TEXT_LIMITS, type AgentEvent, type AgentMethod, type AgentRequestMap, type AgentStep,
  type AgentResponseMap, type AgentResult, type ComparisonSource, type QuoteVerification, type TaskDetail, type TaskSubscription
} from '../shared/agent-contract'
import { DESKTOP_LIMITS, type DesktopControl, type DesktopWindow } from '../shared/desktop-contract'
import { capabilitiesData, inspectData, listData, parseDesktopControlOptions, parseDesktopInvokeOptions, parseDesktopSetValueOptions, parseInspectDesktopOptions, parseListDesktopOptions } from './desktop-validation'

type ObjectValue = Record<string, unknown>
const TOOL_IDS = ['desktop.windows.list', 'desktop.inspect', 'desktop.control.capabilities', 'desktop.control.invoke', 'desktop.control.set-value', ...AUTOMATIC_TOOLS]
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
function array(value: unknown, validate: (value: unknown) => boolean, max?: number): value is unknown[] {
  return Array.isArray(value) && (max === undefined || value.length <= max) && value.every(validate)
}
export function validAgentVerification(value: unknown): boolean {
  if (!agentObject(value) || !keys(value, ['target', 'control', 'property', 'expected'], ['control', 'property', 'expected'])) return false
  const target = value.target ?? { hwnd: 1, pid: 1 }
  return parseDesktopControlOptions({ target, control: value.control }) !== null &&
    (value.property === 'value' && text(value.expected, DESKTOP_LIMITS.maxValueLength * 2) &&
      [...value.expected].length <= DESKTOP_LIMITS.maxValueLength || value.property === 'is_enabled' && typeof value.expected === 'boolean')
}
function toolInput(tool: unknown, value: unknown): boolean {
  if (!agentObject(value)) return false
  if (extensionId(tool)) return validExtensionInput(tool, value)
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
function plannerModel(value: unknown): boolean {
  return agentObject(value) && keys(value, ['channel_id', 'model_id', 'channel_updated_at']) &&
    agentUuid(value.channel_id) && timestamp(value.channel_updated_at) &&
    text(value.model_id, 200) && value.model_id.length > 0 && value.model_id.trim() === value.model_id &&
    !/[\x00-\x1f\x7f]/.test(value.model_id)
}
export function parseAgentRequest<K extends AgentMethod>(method: K, value: unknown): AgentRequestMap[K] | null {
  if (!agentObject(value)) return null
  let valid = false
  switch (method) {
    case 'createAgentTask': valid = keys(value, ['command_id', 'goal', 'metadata', 'mode', 'access', 'planner_model'], ['command_id', 'goal']) &&
      agentUuid(value.command_id) && text(value.goal, AGENT_LIMITS.goalLength) && value.goal.trim().length > 0 &&
      (value.mode === undefined || member(value.mode, ['auto', 'manual'])) &&
      (value.access === undefined || value.access === 'confirm' || value.mode === 'auto' && value.access === 'full') &&
      (value.planner_model === undefined || value.mode === 'auto' && plannerModel(value.planner_model)) &&
      (value.metadata === undefined || objectJson(value.metadata) &&
        !['agent_mode', 'agent_access', 'planner_model'].some(key => Object.hasOwn(value.metadata as ObjectValue, key))); break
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
      (value.verification == null || !extensionId(value.tool_id) && validAgentVerification(value.verification)); break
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
function textSource(value: unknown): value is ComparisonSource {
  return agentObject(value) && keys(value, ['target', 'control', 'title']) &&
    text(value.title, 1024) && [...value.title].length <= 512 &&
    parseDesktopControlOptions({ target: value.target, control: value.control }) !== null
}
function digest(value: unknown): boolean {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)
}
function sourceSnapshots(value: unknown): value is QuoteVerification['sources'] {
  if (!Array.isArray(value) || !integer(value.length, 1, TEXT_LIMITS.sources) ||
      !value.every(item => agentObject(item) && keys(item, ['source', 'digest']) && textSource(item.source) && digest(item.digest))) return false
  return value.every(({ source }, i) => value.findIndex(item => isDeepStrictEqual(source.target, item.source.target) &&
    isDeepStrictEqual(source.control, item.source.control)) === i)
}
function boundedText(value: unknown, max: number): value is string {
  return text(value, max * 2) && value.trim().length > 0 && [...value].length <= max
}
// These steps are bound inside the automatic loop, never accepted in prepareAgentStep.
function stepCondition(tool: string, input: ObjectValue, verification: unknown): boolean {
  if (extensionId(tool)) {
    const expected = extensions[tool].check === 'observe' ? null : { property: 'tool_output', tool_id: tool }
    return validExtensionInput(tool, input) && isDeepStrictEqual(verification, expected)
  }
  if (!member(tool, AUTOMATIC_TOOLS)) return nullable(verification, validAgentVerification)
  if (!integer(input.timeout_ms, DESKTOP_LIMITS.minTimeoutMs, DESKTOP_LIMITS.maxTimeoutMs)) return false
  switch (tool) {
    case 'desktop.app.open':
      return keys(input, ['app_id', 'timeout_ms']) && member(input.app_id, OPEN_APP_IDS) && input.timeout_ms === 4000 &&
        isDeepStrictEqual(verification, { property: 'app_window', app_id: input.app_id })
    case 'desktop.control.compare-values':
      return keys(input, ['left', 'right', 'timeout_ms']) && textSource(input.left) && textSource(input.right) &&
        input.left.target.hwnd !== input.right.target.hwnd &&
        isDeepStrictEqual(verification, { property: 'compare_values', left: input.left, right: input.right })
    case 'desktop.control.read-text':
      return keys(input, ['source', 'start', 'digest', 'timeout_ms']) && textSource(input.source) &&
        integer(input.start, 0, TEXT_LIMITS.document) && nullable(input.digest, digest) && verification === null
    case 'desktop.control.quote-text': {
      const { sources, source_index, quote_start, quote, answer } = input
      return keys(input, ['sources', 'source_index', 'quote_start', 'quote', 'answer', 'timeout_ms']) &&
        sourceSnapshots(sources) && integer(source_index, 0, sources.length - 1) &&
        boundedText(quote, TEXT_LIMITS.quote) && integer(quote_start, 1, TEXT_LIMITS.document + 1 - [...quote].length) &&
        boundedText(answer, TEXT_LIMITS.answer) &&
        isDeepStrictEqual(verification, { property: 'quote_text', sources, source_index, quote_start, quote })
    }
    default: return false
  }
}
const STEP_KEYS = ['step_id', 'task_id', 'tool_id', 'input', 'verification', 'status', 'created_at', 'execution_id', 'authorization_id']
function step(value: unknown): boolean {
  return agentObject(value) && keys(value, [...STEP_KEYS, 'field_plan', 'observation_plan', 'view_expired', 'continue_after_verify', 'verified_evidence'], STEP_KEYS) &&
    agentUuid(value.step_id) && agentUuid(value.task_id) && (member(value.tool_id, TOOL_IDS) || extensionId(value.tool_id)) && objectJson(value.input) &&
    (value.view_expired === undefined || typeof value.view_expired === 'boolean') &&
    (value.continue_after_verify === undefined || value.continue_after_verify === false ||
      value.continue_after_verify === true && value.tool_id === 'desktop.control.set-value') &&
    (value.verified_evidence == null || value.continue_after_verify === true && objectJson(value.verified_evidence)) &&
    stepCondition(value.tool_id, value.input, value.verification) &&
    member(value.status, ['PREPARED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'UNKNOWN', 'CANCELLED']) &&
    timestamp(value.created_at) && nullable(value.execution_id, agentUuid) && nullable(value.authorization_id, agentUuid)
}
function execution(value: unknown): boolean {
  return agentObject(value) && keys(value, ['execution_id', 'task_id', 'step_id', 'tool_id', 'request_id', 'status', 'executed', 'output', 'verification_status', 'evidence', 'error', 'started_at', 'completed_at', 'work_may_continue']) &&
    [value.execution_id, value.task_id, value.step_id, value.request_id].every(agentUuid) && (member(value.tool_id, TOOL_IDS) || extensionId(value.tool_id)) &&
    member(value.status, ['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'UNKNOWN']) && (value.executed === null || typeof value.executed === 'boolean') &&
    nullable(value.output, objectJson) && member(value.verification_status, ['VERIFIED', 'FAILED', 'UNKNOWN']) && nullable(value.evidence, objectJson) &&
    nullable(value.error, objectJson) && timestamp(value.started_at) && nullable(value.completed_at, timestamp) && typeof value.work_may_continue === 'boolean'
}
function authorization(value: unknown): boolean {
  return agentObject(value) && keys(value, ['authorization_id', 'task_id', 'step_id', 'tool_id', 'action', 'risk_level', 'requested_scope', 'granted_scope', 'status', 'created_at', 'expires_at', 'decided_at']) &&
    [value.authorization_id, value.task_id, value.step_id].every(agentUuid) && (member(value.tool_id, TOOL_IDS) || extensionId(value.tool_id)) && text(value.action, 200) &&
    member(value.risk_level, ['LOW', 'MEDIUM', 'HIGH', 'BLOCKED']) && objectJson(value.requested_scope) && nullable(value.granted_scope, objectJson) &&
    member(value.status, ['PENDING', 'GRANTED', 'DENIED', 'EXPIRED', 'CONSUMED', 'REVOKED']) && timestamp(value.created_at) && timestamp(value.expires_at) && nullable(value.decided_at, timestamp) &&
    (value.tool_id !== 'desktop.app.open' || appAuthorization(value))
}
function appAuthorization({ requested_scope: scope, granted_scope, status, action, risk_level, task_id, step_id, tool_id }: ObjectValue): boolean {
  return action === tool_id && risk_level === 'HIGH' && agentObject(scope) &&
    keys(scope, ['task_id', 'step_id', 'tool_id', 'input', 'verification']) &&
    scope.task_id === task_id && scope.step_id === step_id && scope.tool_id === tool_id &&
    agentObject(scope.input) && stepCondition('desktop.app.open', scope.input, scope.verification) &&
    (granted_scope === null ? status !== 'GRANTED' && status !== 'CONSUMED'
      : status !== 'PENDING' && status !== 'DENIED' && isDeepStrictEqual(granted_scope, scope))
}
function tool(value: unknown): boolean {
  if (!agentObject(value)) return false
  const properties = ['tool_id', 'name', 'description', 'input_schema', 'output_schema', 'risk_level', 'required_permissions', 'timeout', 'capabilities', 'verification_strategy']
  if (catalogId(value.tool_id)) {
    properties.push('category', 'entry', 'unavailable_reason')
    const spec = extensions[value.tool_id]
    if (value.name !== spec.name || value.entry !== spec.entry || value.category !== spec.category ||
        value.risk_level !== spec.risk || value.timeout !== (value.tool_id === 'office.export-pdf' ? 14000 : 10000) || value.verification_strategy !== spec.check ||
        !isDeepStrictEqual(value.required_permissions, [spec.permission]) || !isDeepStrictEqual(value.capabilities, [value.tool_id]) ||
        (value.unavailable_reason === null ? spec.entry === 'registered' : !boundedText(value.unavailable_reason, 256))) return false
    for (const [schema, fields] of [[value.input_schema, spec.inputs], [value.output_schema, spec.outputs]] as const) {
      if (!agentObject(schema) || schema.additionalProperties !== false || !agentObject(schema.properties) ||
        !isDeepStrictEqual(Object.keys(schema.properties).sort(), Object.keys(fields).sort())) return false
    }
  } else if (!member(value.tool_id, TOOL_IDS)) return false
  return keys(value, properties) && text(value.name, 200) && text(value.description, 4000) && objectJson(value.input_schema) && objectJson(value.output_schema) &&
    member(value.risk_level, ['LOW', 'MEDIUM', 'HIGH', 'BLOCKED']) && array(value.required_permissions, (item) => text(item, 200), 50) && integer(value.timeout, 1, 120000) &&
    array(value.capabilities, (item) => text(item, 200), 50) && text(value.verification_strategy, 2000) &&
    (value.tool_id !== 'desktop.app.open' || value.risk_level === 'HIGH' && value.timeout === 4000 &&
      isDeepStrictEqual(value.capabilities, ['open-app']) && isDeepStrictEqual(value.required_permissions, ['desktop.app.open']) &&
      value.verification_strategy === 'fresh_app_window')
}

// A launch is a standalone task. A successful request alone does not prove the same window still exists.
function appWindow({ task, steps, authorizations, executions }: TaskDetail): boolean {
  const { result } = task
  if (!steps.some(item => item.tool_id === 'desktop.app.open')) {
    return !authorizations.some(item => item.tool_id === 'desktop.app.open') && !executions.some(item => item.tool_id === 'desktop.app.open') &&
      !(agentObject(result?.acceptance_condition) && result.acceptance_condition.property === 'app_window') &&
      !(agentObject(result?.evidence) && result.evidence.property === 'app_window')
  }
  // A fresh grant after resume is valid only if every prior attempt was vetoed before launch.
  const last = steps.length - 1
  const { step_id, input, verification, status, execution_id } = steps[last]
  if (task.current_step_id !== step_id || authorizations.length !== steps.length ||
      executions.length !== last + (execution_id === null ? 0 : 1)) return false
  for (const [i, step] of steps.entries()) {
    const grant = authorizations[i]
    const { task_id, step_id, tool_id } = step
    if (tool_id !== 'desktop.app.open' || !isDeepStrictEqual(step.input, input) ||
        grant.authorization_id !== step.authorization_id || grant.tool_id !== tool_id ||
        !isDeepStrictEqual(grant.requested_scope, { task_id, step_id, tool_id, input, verification })) return false
    if (i === last) break
    const prior = executions[i]
    if (step.status !== 'FAILED' || grant.status !== 'CONSUMED' || prior.execution_id !== step.execution_id ||
        prior.step_id !== step_id || prior.tool_id !== tool_id || prior.status !== 'FAILED' || !prior.completed_at ||
        prior.executed !== false || prior.work_may_continue || prior.output !== null || prior.verification_status !== 'FAILED' ||
        !member(prior.error?.code, ['APP_OPEN_CANCELLED', 'DESKTOP_INPUT_CHANGED', 'DESKTOP_INPUT_UNAVAILABLE'])) return false
  }
  const grant = authorizations[last]
  if (result && (result.mode !== 'auto_step_condition' || !isDeepStrictEqual(result.acceptance_condition, verification))) return false
  if (execution_id === null) {
    return !task.active_execution_id && !task.active_verification_id && !result && grant.status !== 'CONSUMED' &&
      (status === 'PREPARED' || status === 'CANCELLED') && !['EXECUTING', 'VERIFYING', 'COMPLETED'].includes(task.status)
  }
  const attempt = executions[last]
  if (attempt.execution_id !== execution_id || attempt.step_id !== step_id || attempt.tool_id !== 'desktop.app.open' ||
      task.active_execution_id && task.active_execution_id !== execution_id ||
      grant.status !== 'CONSUMED' && !(grant.status === 'EXPIRED' && attempt.error?.code === 'AUTHORIZATION_EXPIRED' && attempt.executed === false)) return false
  if (attempt.status !== 'SUCCEEDED') {
    return attempt.output === null && attempt.verification_status !== 'VERIFIED' && task.status !== 'COMPLETED' &&
      result?.verification_status !== 'VERIFIED' && (status === 'EXECUTING' ? attempt.status === 'RUNNING' : status === attempt.status)
  }
  const { output } = attempt
  if (status !== 'SUCCEEDED' || !attempt.completed_at || attempt.executed !== true || attempt.error || attempt.work_may_continue ||
      attempt.verification_status !== 'VERIFIED' || attempt.evidence?.fresh !== true || !output ||
      !keys(output, ['app_id', 'hwnd', 'pid']) || output.app_id !== input.app_id || !integer(output.hwnd, 1) || !integer(output.pid, 1, 0xffffffff)) return false
  if (task.status === 'COMPLETED' && (task.recovery_required || task.active_execution_id || task.active_verification_id ||
      result?.verification_status !== 'VERIFIED')) return false
  return result?.verification_status !== 'VERIFIED' || isDeepStrictEqual(result.evidence, { fresh: true, property: 'app_window', observed: output })
}
// Runtime stores steps in insertion order. Rebuild only the snapshots the model actually saw.
function verifiedReads({ steps, executions }: TaskDetail, condition: QuoteVerification, length: unknown): boolean {
  const lengths = new Map<number, number>()
  let quoted = false
  // Earlier snapshots must still match, but only a newly read excerpt can prove the answer after resume.
  const expired = steps.findLastIndex(step => step.view_expired)
  for (const [i, step] of steps.entries()) {
    if (step.tool_id !== 'desktop.control.read-text') continue
    const read = executions.find(row => row.execution_id === step.execution_id && row.step_id === step.step_id && row.tool_id === step.tool_id)
    const output = read?.output
    if (step.status !== 'SUCCEEDED' || read?.status !== 'SUCCEEDED' || !output ||
        typeof output.start !== 'number' || typeof output.length !== 'number' || typeof output.text !== 'string') return false
    const index = condition.sources.findIndex(item => isDeepStrictEqual(item.source, step.input.source))
    if (index < 0 || condition.sources[index].digest !== output.digest) return false
    if (i <= expired) continue
    if (lengths.has(index)) {
      if (step.input.digest !== output.digest || lengths.get(index) !== output.length) return false
    } else {
      if (step.input.digest !== null || index !== lengths.size) return false
      lengths.set(index, output.length)
    }
    if (index !== condition.source_index || output.length !== length) continue
    // Python counts code points; JS string indices count UTF-16 units. Match only unique excerpts.
    const offset = output.text.indexOf(condition.quote)
    if (offset >= 0 && offset === output.text.lastIndexOf(condition.quote) &&
        output.start + [...output.text.slice(0, offset)].length === condition.quote_start) quoted = true
  }
  return quoted && lengths.size === condition.sources.length
}
function documentOutputs(detail: TaskDetail): boolean {
  const { task, steps, executions } = detail
  for (const item of executions) {
    if (item.tool_id !== 'desktop.control.read-text' && item.tool_id !== 'desktop.control.quote-text') continue
    const step = steps.find(row => row.step_id === item.step_id && row.execution_id === item.execution_id && row.tool_id === item.tool_id)
    if (!step) return false
    const output = item.output
    if (item.status !== 'SUCCEEDED') {
      if (output !== null) return false
      continue
    }
    if (!output || item.work_may_continue || !integer(output.length, 0, TEXT_LIMITS.document)) return false
    if (task.status === 'COMPLETED' && (step.status !== 'SUCCEEDED' || item.executed !== true ||
        item.verification_status !== 'VERIFIED' || item.evidence?.fresh !== true || item.error !== null || !item.completed_at)) return false
    if (item.tool_id === 'desktop.control.read-text') {
      const { start, digest: expected } = step.input
      if (!keys(output, ['length', 'start', 'text', 'digest']) || !digest(output.digest) ||
          (expected !== null && output.digest !== expected) || !integer(output.start, 1, Math.max(1, output.length)) ||
          output.start !== (start || Math.max(1, output.length - TEXT_LIMITS.chunk + 1)) ||
          !text(output.text, TEXT_LIMITS.chunk * 2) ||
          [...output.text].length !== Math.min(TEXT_LIMITS.chunk, output.length - output.start + 1)) return false
    } else {
      const condition = step.verification
      if (condition?.property !== 'quote_text' || !keys(output, ['title', 'length', 'quote', 'quote_start']) ||
          output.title !== condition.sources[condition.source_index].source.title || output.quote !== condition.quote ||
          output.quote_start !== condition.quote_start || condition.quote_start + [...condition.quote].length - 1 > output.length) return false
    }
  }
  if (task.status !== 'COMPLETED') return true
  const final = steps.find(row => row.step_id === task.current_step_id)
  const result = task.result
  if (result?.mode !== 'auto_text_answer' && final?.tool_id !== 'desktop.control.quote-text') return true
  const proof = executions.find(row => row.execution_id === final?.execution_id && row.step_id === final?.step_id && row.tool_id === 'desktop.control.quote-text')
  return !task.recovery_required && !task.active_execution_id && !task.active_verification_id &&
    final?.tool_id === 'desktop.control.quote-text' && final === steps.at(-1) && final.verification?.property === 'quote_text' &&
    proof?.status === 'SUCCEEDED' && verifiedReads(detail, final.verification, proof.output?.length) &&
    result?.mode === 'auto_text_answer' && result.answer === final.input.answer && result.verification_status === 'VERIFIED' &&
    isDeepStrictEqual(result.acceptance_condition, final.verification) &&
    isDeepStrictEqual(result.evidence, { fresh: true, property: 'quote_text', observed: proof.output })
}
// The label and runtime ID must each identify exactly one node, and it must be the same node.
function uniqueField(root: DesktopControl, field: string, observed: DesktopControl): boolean {
  const pending = [root]
  let found = false
  while (pending.length) {
    const node = pending.pop()!
    const label = field === node.name || field === node.automation_id
    const identity = isDeepStrictEqual(node.runtime_id, observed.runtime_id)
    if (label !== identity || label && (found || node.name !== observed.name ||
        node.automation_id !== observed.automation_id || node.control_type !== observed.control_type)) return false
    if (label) found = true
    pending.push(...node.children)
  }
  return found
}

// Only demand a complete chain when the Runtime actually proposes a write. A task may pause mid-read.
function observedField(view: AgentStep[], step: AgentStep, field: string, output: (read: AgentStep) => unknown, title?: string): boolean {
  const write = parseDesktopSetValueOptions(step.input)
  const inspectIndex = view.findLastIndex(read => read.tool_id === 'desktop.inspect')
  if (!write || view[0]?.tool_id !== 'desktop.windows.list' || inspectIndex < 1) return false
  const inspect = view[inspectIndex]
  const matches = (window: DesktopWindow) => window.hwnd === write.target.hwnd && window.pid === write.target.pid &&
    (title === undefined || window.title === title)
  const list = output(view[0]), tree = output(inspect)
  if (!listData(list) || !list.windows.some(matches) || !isDeepStrictEqual(inspect.input.target, write.target) ||
      title !== undefined && (list.truncated || list.windows.filter(item => item.title === title).length !== 1) ||
      !inspectData(tree) || tree.truncated || tree.warnings.length !== 0 || !matches(tree.window)) return false
  const read = view.findLast((row, i) => i > inspectIndex && row.tool_id === 'desktop.control.capabilities' &&
    isDeepStrictEqual(row.input.target, write.target) && isDeepStrictEqual(row.input.control, write.control))
  const capability = read && output(read)
  return capabilitiesData(capability) && capability.allowed_operations.includes('set-value') &&
    !capability.value_truncated && capability.current_value !== null && capability.current_value !== write.value &&
    matches(capability.window) && isDeepStrictEqual(write.control.runtime_id, capability.control.runtime_id) &&
    [capability.control.name, capability.control.automation_id].every(value => [...value].length < 256) &&
    uniqueField(tree.root, field, capability.control)
}

const DISCOVERY_TOOLS = ['desktop.windows.list', 'desktop.inspect', 'desktop.control.capabilities']
function plannedObservations({ task, steps }: TaskDetail, plan: NonNullable<AgentStep['observation_plan']>,
  output: (step: AgentStep) => unknown): boolean {
  if (!agentObject(plan) || !keys(plan, ['kind', 'titles', 'control', 'start'])) return false
  const { kind, titles, control, start } = plan
  const literal = (value: unknown) => boundedText(value, DESKTOP_LIMITS.titleLength) &&
    value === value.trim() && !/[\x00-\x1f\x7f]/u.test(value) && task.goal.includes(value)
  if (!member(kind, ['compare', 'read', 'locate']) || !Array.isArray(titles) ||
      !integer(titles.length, kind === 'compare' ? 2 : 1, kind === 'locate' ? 1 : TEXT_LIMITS.sources) ||
      !titles.every(literal) || new Set(titles).size !== titles.length ||
      (control === null ? kind === 'locate' : !literal(control)) ||
      (kind === 'read' ? !integer(start, 0, TEXT_LIMITS.document) : start !== null)) return false
  const query = steps[0].input.title
  if (query != null && (!boundedText(query, DESKTOP_LIMITS.titleLength) ||
      !titles.every(title => title.toLowerCase().includes(query.toLowerCase()) ||
        title.toUpperCase().includes(query.toUpperCase())))) return false
  const sources: ComparisonSource[] = []
  let viewStart = 0
  for (const [i, step] of steps.entries()) {
    if (i === viewStart && step.tool_id !== 'desktop.windows.list') return false
    if (step.tool_id === 'desktop.windows.list') viewStart = i
    if (kind === 'read' && step.tool_id === 'desktop.control.read-text') {
      const { source, digest } = step.input
      if (!textSource(source)) return false
      if (digest === null) {
        if (source.title !== titles[sources.length] || step.input.start !== start) return false
        sources.push(source)
      } else if (!sources.some(item => isDeepStrictEqual(item, source))) return false
    } else if (!member(step.tool_id, DISCOVERY_TOOLS)) {
      if (step !== steps.at(-1) || step.view_expired || step.continue_after_verify) return false
      const proof = step.verification
      if (kind === 'compare') return step.tool_id === 'desktop.control.compare-values' && proof?.property === 'compare_values' &&
        proof.left.title === titles[0] && proof.right.title === titles[1]
      if (kind === 'read') return step.tool_id === 'desktop.control.quote-text' && proof?.property === 'quote_text' &&
        sources.length === titles.length && isDeepStrictEqual(proof.sources.map(item => item.source), sources)
      const { value } = step.input
      return step.tool_id === 'desktop.control.set-value' && control !== null &&
        typeof value === 'string' && value.length > 0 && task.goal.includes(value) &&
        observedField(steps.slice(viewStart, i), step, control, output, titles[0])
    }
    if (step.view_expired) {
      if (!output(step)) return false
      sources.length = 0
      viewStart = i + 1
    }
  }
  return task.status !== 'COMPLETED'
}

// The initial plan is a checklist, never an authorization or a reusable control reference.
function plannedSteps(detail: TaskDetail): boolean {
  const { task, steps, executions } = detail
  if (steps.some((step, i) => i !== 0 && (step.field_plan != null || step.observation_plan != null))) return false
  const plan = steps[0]?.field_plan
  const observation = steps[0]?.observation_plan
  const unplanned = plan == null && observation == null
  if (unplanned && !steps.some(item => item.view_expired)) return true
  if (task.metadata.agent_mode !== 'auto') return false
  const attempts = new Map(executions.map(item => [item.execution_id, item]))
  function output(read: AgentStep): unknown {
    const proof = read.execution_id && attempts.get(read.execution_id)
    return read.status === 'SUCCEEDED' && proof && proof.status === 'SUCCEEDED' && proof.executed === true &&
      !proof.work_may_continue && proof.step_id === read.step_id && proof.tool_id === read.tool_id ? proof.output : null
  }
  if (unplanned) return steps.every(item => !item.view_expired ||
    (member(item.tool_id, DISCOVERY_TOOLS) || item.tool_id === 'desktop.control.read-text') && !!output(item))
  if (steps[0].tool_id !== 'desktop.windows.list') return false
  if (observation != null) return plan == null && plannedObservations(detail, observation, output)
  if (!Array.isArray(plan) || plan.length < 2) return false
  const names = new Set<string>()
  for (const item of plan) {
    if (!agentObject(item) || !keys(item, ['field', 'value']) || !boundedText(item.field, AGENT_LIMITS.goalLength) ||
        !text(item.value, DESKTOP_LIMITS.maxValueLength * 2) || !item.value || [...item.value].length > DESKTOP_LIMITS.maxValueLength ||
        !task.goal.includes(item.field) || !task.goal.includes(item.value) || names.has(item.field)) return false
    names.add(item.field)
  }
  const view: AgentStep[] = []
  let index = 0
  for (const step of steps) {
    if (step.tool_id === 'desktop.control.set-value') {
      const item = plan[index++]
      if (step.view_expired || !item || step.input.value !== item.value || step.continue_after_verify !== (index < plan.length) ||
          !observedField(view, step, item.field, output)) return false
      view.length = 0
    } else {
      if (!member(step.tool_id, DISCOVERY_TOOLS)) return false
      if (step.view_expired && !output(step)) return false
      if (step.view_expired || step.tool_id === 'desktop.windows.list') view.length = 0
      if (!step.view_expired) view.push(step)
    }
  }
  return task.status !== 'COMPLETED' || index === plan.length
}
// Located writes and linked writes share the same grant, attempt and fresh readback requirements.
function verifiedWrites({ task, steps, executions, authorizations }: TaskDetail): boolean {
  const writes = steps.filter(item => item.tool_id === 'desktop.control.set-value')
  const located = writes.length === 1 && steps[0]?.observation_plan?.kind === 'locate'
  const automatic = task.metadata.agent_mode === 'auto'
  const result = task.result
  if (!located && result?.mode !== 'auto_value_sequence' && !writes.some(item => item.continue_after_verify) &&
      (!automatic || writes.length < 2)) return true
  if (!automatic || (!located && !writes[0]?.continue_after_verify) ||
      steps.some(item => item.tool_id === 'desktop.control.invoke' || member(item.tool_id, AUTOMATIC_TOOLS))) return false
  const grants = new Map(authorizations.map(grant => [grant.authorization_id, grant]))
  const attempts = new Map(executions.map(attempt => [attempt.execution_id, attempt]))
  const fields = new Set<string>()
  const checks = []
  for (const write of writes) {
    const { task_id, step_id, tool_id, input, verification, continue_after_verify, verified_evidence } = write
    const condition = { target: input.target, control: input.control, property: 'value', expected: input.value }
    const field = parseDesktopSetValueOptions(input)
    if (!field || !isDeepStrictEqual(verification, condition)) return false
    const key = [field.target.hwnd, field.target.pid, ...field.control.runtime_id].join(':')
    if (fields.has(key)) return false
    fields.add(key)
    const grant = write.authorization_id && grants.get(write.authorization_id)
    const scope = { task_id, step_id, tool_id, input, verification, ...(continue_after_verify ? { continue_after_verify } : {}) }
    if (!grant || grant.step_id !== step_id || grant.tool_id !== tool_id || !isDeepStrictEqual(grant.requested_scope, scope) ||
        located && (grant.risk_level !== 'HIGH' || grant.action !== tool_id) ||
        grant.granted_scope !== null && !isDeepStrictEqual(grant.granted_scope, scope)) return false
    if (write !== steps.at(-1) && !verified_evidence) return false
    const evidence = { ...condition, fresh: true, observed: input.value }
    if (verified_evidence && !isDeepStrictEqual(verified_evidence, evidence)) return false
    if (verified_evidence || task.status === 'COMPLETED') {
      // A read-only recovery can establish the value without rewriting the historical UNKNOWN execution.
      const attempt = write.execution_id && attempts.get(write.execution_id)
      if (grant.status !== 'CONSUMED' || !grant.granted_scope || !attempt || attempt.step_id !== step_id ||
          attempt.tool_id !== tool_id || attempt.work_may_continue || attempt.status !== write.status ||
          located && (attempt.executed === false || write.status === 'SUCCEEDED' && attempt.executed !== true) ||
          !['SUCCEEDED', 'UNKNOWN'].includes(write.status)) return false
    }
    checks.push({ step_id, evidence })
  }
  // Pausing between final reads can leave a verified current value, but never a completed series.
  if (task.status !== 'COMPLETED') return result?.mode !== 'auto_value_sequence' ||
    (!located && result.checks === undefined && result.verification_status !== 'VERIFIED')
  const final = writes.at(-1)!
  return !task.recovery_required && !task.active_execution_id && !task.active_verification_id &&
    !final.continue_after_verify && final === steps.at(-1) && final.step_id === task.current_step_id &&
    result?.mode === (located ? 'auto_step_condition' : 'auto_value_sequence') && result.verification_status === 'VERIFIED' &&
    isDeepStrictEqual(result.acceptance_condition, final.verification) &&
    isDeepStrictEqual(result.evidence, checks.at(-1)?.evidence) && isDeepStrictEqual(result.checks, located ? undefined : checks)
}
function extensionSteps({ task, steps, executions, authorizations }: TaskDetail): boolean {
  const local = steps.filter(s => extensionId(s.tool_id))
  const grants = authorizations.filter(a => extensionId(a.tool_id))
  const attempts = executions.filter(e => extensionId(e.tool_id))
  if (local.length !== grants.length || local.filter(s => s.execution_id !== null).length !== attempts.length) return false
  const byStep = new Map(grants.map(item => [item.step_id, item]))
  const byAttempt = new Map(attempts.map(item => [item.step_id, item]))
  for (const step of local) {
    const { tool_id, task_id, step_id, input, verification } = step
    if (!extensionId(tool_id)) return false
    const spec = extensions[tool_id]
    if (task.metadata.agent_mode === 'auto' && (spec.entry !== 'both' || steps.length !== 1)) return false
    const grant = byStep.get(step_id)
    if (!grant || grant.authorization_id !== step.authorization_id || grant.tool_id !== tool_id || grant.action !== tool_id ||
        grant.risk_level !== spec.risk || !isDeepStrictEqual(grant.requested_scope, { task_id, step_id, tool_id, input, verification }) ||
        (grant.granted_scope === null ? ['CONSUMED', 'GRANTED'].includes(grant.status) :
          !isDeepStrictEqual(grant.granted_scope, grant.requested_scope))) return false
    const attempt = byAttempt.get(step_id)
    if (step.execution_id && (!attempt || attempt.tool_id !== tool_id || attempt.execution_id !== step.execution_id ||
        grant.status !== 'CONSUMED' && grant.status !== 'EXPIRED')) return false
    if (task.current_step_id === step_id && task.status === 'COMPLETED') {
      const result = task.result
      if (!verification || !attempt?.output || attempt.status !== 'SUCCEEDED' || !attempt.executed || attempt.work_may_continue ||
          step.status !== 'SUCCEEDED' || grant.status !== 'CONSUMED' || task.recovery_required || task.active_execution_id ||
          task.active_verification_id || result?.verification_status !== 'VERIFIED' || attempt.output.truncated ||
          !isDeepStrictEqual(result.acceptance_condition, verification) ||
          !isDeepStrictEqual(result.evidence, { ...verification, fresh: true, observed: attempt.output })) return false
    }
  }
  return true
}
export function validTaskDetail(value: unknown): value is TaskDetail {
  if (!agentObject(value) || !keys(value, ['task', 'steps', 'executions', 'authorizations']) || !task(value.task) ||
      !array(value.steps, step) || !array(value.executions, execution) || !array(value.authorizations, authorization)) return false
  const detail = value as unknown as TaskDetail
  return [...detail.steps, ...detail.executions, ...detail.authorizations].every((item) =>
    item.task_id === detail.task.task_id && (!member(item.tool_id, AUTOMATIC_TOOLS) || detail.task.metadata.agent_mode === 'auto')) &&
    [detail.steps.map((item) => item.step_id), detail.executions.map((item) => item.execution_id), detail.authorizations.map((item) => item.authorization_id)]
      .every((ids) => new Set(ids).size === ids.length) && extensionSteps(detail) && appWindow(detail) && documentOutputs(detail) && plannedSteps(detail) && verifiedWrites(detail)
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
  else if (method === 'listAgentTools') valid = keys(data, ['tools']) && array(data.tools, tool) &&
    new Set((data.tools as ObjectValue[]).map(item => item.tool_id)).size === data.tools.length
  else valid = validTaskDetail(data) && (!('task_id' in options) || data.task.task_id === options.task_id)
  return valid ? value as unknown as AgentResult<AgentResponseMap[K]> : null
}
