import type { CatalogId, ExtensionId } from './tool-catalog'

export const TASK_STATUSES = ['CREATED', 'UNDERSTANDING', 'ANALYZING', 'PLANNING', 'AWAITING_CONFIRMATION', 'EXECUTING', 'VERIFYING', 'COMPLETED', 'FAILED', 'UNKNOWN', 'PAUSED', 'CANCELLED'] as const
export type TaskStatus = typeof TASK_STATUSES[number]
export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue }
export type JsonObject = { [key: string]: JsonValue }
export type VerificationStatus = 'VERIFIED' | 'FAILED' | 'UNKNOWN'
export type RiskLevel = 'LOW' | 'MEDIUM' | 'HIGH' | 'BLOCKED'
type ManualToolId = 'desktop.windows.list' | 'desktop.inspect' | 'desktop.control.capabilities' | 'desktop.control.invoke' | 'desktop.control.set-value'
export const AUTOMATIC_TOOLS = ['desktop.control.compare-values', 'desktop.control.read-text', 'desktop.control.quote-text', 'desktop.app.open'] as const
export const OPEN_APP_IDS = ['dingtalk', 'notepad', 'calculator'] as const
export type OpenAppId = typeof OPEN_APP_IDS[number]
export interface AppWindowVerification { property: 'app_window'; app_id: OpenAppId }
export type AgentToolId = ManualToolId | typeof AUTOMATIC_TOOLS[number] | ExtensionId
export interface ToolOutputVerification { property: 'tool_output'; tool_id: ExtensionId }
export const TEXT_LIMITS = { document: 65536, chunk: 1024, quote: 256, answer: 512, sources: 2 } as const
export interface AgentTask {
  task_id: string; goal: string; normalized_goal: string | null; status: TaskStatus; current_step_id: string | null
  created_at: string; updated_at: string; started_at: string | null; completed_at: string | null
  error: JsonObject | null; result: JsonObject | null; metadata: JsonObject; version: number; last_sequence: number
  recovery_required: boolean; active_execution_id: string | null; active_verification_id: string | null; pause_requested: boolean; cancel_requested: boolean
}
export interface AgentEvent {
  event_id: string; task_id: string; sequence: number; type: string; timestamp: string; source: string
  data: JsonObject; correlation_id: string | null
}
export interface AgentVerification {
  target?: { hwnd: number; pid: number }; control: { runtime_id: number[] }
  property: 'value' | 'is_enabled'; expected: string | boolean
}
export interface ComparisonSource {
  target: { hwnd: number; pid: number }; control: { runtime_id: number[] }; title: string
}
export interface ComparisonVerification {
  property: 'compare_values'; left: ComparisonSource; right: ComparisonSource
}
export interface QuoteVerification {
  property: 'quote_text'; sources: { source: ComparisonSource; digest: string }[]
  source_index: number; quote_start: number; quote: string
}
export interface AgentStep {
  step_id: string; task_id: string; tool_id: AgentToolId; input: JsonObject; verification: AgentVerification | ComparisonVerification | QuoteVerification | AppWindowVerification | ToolOutputVerification | null
  field_plan?: { field: string; value: string }[] | null
  observation_plan?: { kind: 'compare' | 'read' | 'locate'; titles: string[]; control: string | null; start: number | null } | null
  view_expired?: boolean
  continue_after_verify?: boolean; verified_evidence?: JsonObject | null
  status: 'PREPARED' | 'EXECUTING' | 'SUCCEEDED' | 'FAILED' | 'UNKNOWN' | 'CANCELLED'
  created_at: string; execution_id: string | null; authorization_id: string | null
}
export interface AgentExecution {
  execution_id: string; task_id: string; step_id: string; tool_id: AgentToolId; request_id: string
  status: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'UNKNOWN'; executed: boolean | null; output: JsonObject | null
  verification_status: VerificationStatus; evidence: JsonObject | null; error: JsonObject | null
  started_at: string; completed_at: string | null; work_may_continue: boolean
}
export interface AgentAuthorization {
  authorization_id: string; task_id: string; step_id: string; tool_id: AgentToolId; action: string; risk_level: RiskLevel
  requested_scope: JsonObject; granted_scope: JsonObject | null
  status: 'PENDING' | 'GRANTED' | 'DENIED' | 'EXPIRED' | 'CONSUMED' | 'REVOKED'
  created_at: string; expires_at: string; decided_at: string | null
}
export interface AgentTool {
  tool_id: AgentToolId | CatalogId; name: string; description: string; input_schema: JsonObject; output_schema: JsonObject
  category?: string; entry?: 'manual' | 'both' | 'registered'; unavailable_reason?: string | null
  risk_level: RiskLevel; required_permissions: string[]; timeout: number; capabilities: string[]; verification_strategy: string
}
export interface TaskDetail { task: AgentTask; steps: AgentStep[]; executions: AgentExecution[]; authorizations: AgentAuthorization[] }
export type AgentResult<T> = { request_id: string } & (
  | { status: 'ok'; data: T; error: null }
  | { status: 'error'; data: null; error: { code: string; message: string } }
)
export interface TaskIdentity { task_id: string }
export interface TaskCommand extends TaskIdentity { command_id: string }
export interface AgentTaskOptions {
  mode?: 'manual' | 'auto'
  access?: 'confirm' | 'full'
  planner_model?: { channel_id: string; model_id: string; channel_updated_at: string }
}
export interface AgentRequestMap {
  createAgentTask: AgentTaskOptions & { command_id: string; goal: string; metadata?: JsonObject }
  getAgentTask: TaskIdentity
  listAgentTasks: { limit?: number }
  getAgentTaskEvents: TaskIdentity & { after_sequence?: number; limit?: number }
  pauseAgentTask: TaskCommand
  resumeAgentTask: TaskCommand
  cancelAgentTask: TaskCommand
  verifyAgentTask: TaskCommand
  recoverAgentTask: TaskCommand
  prepareAgentStep: TaskCommand & { tool_id: ManualToolId | ExtensionId; input: JsonObject; verification?: AgentVerification | null }
  executeAgentStep: TaskCommand & { step_id: string }
  listAgentAuthorizations: TaskIdentity
  decideAgentAuthorization: TaskCommand & { authorization_id: string; decision: 'grant' | 'deny' }
  listAgentTools: Record<string, never>
}
export interface AgentResponseMap {
  createAgentTask: TaskDetail; getAgentTask: TaskDetail; listAgentTasks: { tasks: AgentTask[] }
  getAgentTaskEvents: { events: AgentEvent[] }; pauseAgentTask: TaskDetail; resumeAgentTask: TaskDetail
  cancelAgentTask: TaskDetail; verifyAgentTask: TaskDetail; recoverAgentTask: TaskDetail
  prepareAgentStep: TaskDetail; executeAgentStep: TaskDetail
  listAgentAuthorizations: { authorizations: AgentAuthorization[] }; decideAgentAuthorization: TaskDetail
  listAgentTools: { tools: AgentTool[] }
}
export type AgentMethod = keyof AgentRequestMap
export interface TaskSubscription { task_id: string; after_sequence: number }
export interface TaskEventMessage { type: 'task.event'; event: AgentEvent }
export type AgentBridge = {
  [K in AgentMethod]: (options: AgentRequestMap[K]) => Promise<AgentResult<AgentResponseMap[K]>>
} & {
  subscribeTaskEvents(options: TaskSubscription): Promise<AgentResult<TaskSubscription>>
  unsubscribeTaskEvents(options: TaskIdentity): Promise<AgentResult<TaskIdentity>>
  onTaskEvent(callback: (event: AgentEvent) => void): () => void
}
export const AGENT_ROUTES: Record<AgentMethod, string> = {
  createAgentTask: '/v1/agent/tasks/create', getAgentTask: '/v1/agent/tasks/get', listAgentTasks: '/v1/agent/tasks/list',
  getAgentTaskEvents: '/v1/agent/tasks/events', pauseAgentTask: '/v1/agent/tasks/pause', resumeAgentTask: '/v1/agent/tasks/resume',
  cancelAgentTask: '/v1/agent/tasks/cancel', verifyAgentTask: '/v1/agent/tasks/verify', recoverAgentTask: '/v1/agent/tasks/recover',
  prepareAgentStep: '/v1/agent/steps/prepare', executeAgentStep: '/v1/agent/steps/execute',
  listAgentAuthorizations: '/v1/agent/authorizations/list', decideAgentAuthorization: '/v1/agent/authorizations/decide',
  listAgentTools: '/v1/agent/tools/list'
}
export const AGENT_IPC = {
  createAgentTask: 'openpilot:agent-tasks-create', getAgentTask: 'openpilot:agent-tasks-get', listAgentTasks: 'openpilot:agent-tasks-list',
  getAgentTaskEvents: 'openpilot:agent-tasks-events', pauseAgentTask: 'openpilot:agent-tasks-pause', resumeAgentTask: 'openpilot:agent-tasks-resume',
  cancelAgentTask: 'openpilot:agent-tasks-cancel', verifyAgentTask: 'openpilot:agent-tasks-verify', recoverAgentTask: 'openpilot:agent-tasks-recover',
  prepareAgentStep: 'openpilot:agent-steps-prepare', executeAgentStep: 'openpilot:agent-steps-execute',
  listAgentAuthorizations: 'openpilot:agent-authorizations-list', decideAgentAuthorization: 'openpilot:agent-authorizations-decide',
  listAgentTools: 'openpilot:agent-tools-list', subscribeTaskEvents: 'openpilot:agent-events-subscribe',
  unsubscribeTaskEvents: 'openpilot:agent-events-unsubscribe', taskEvent: 'openpilot:agent-event'
} as const
export const AGENT_LIMITS = { requestBytes: 64 * 1024, responseBytes: 4 * 1024 * 1024, eventBytes: 128 * 1024, timeoutMs: 16000, goalLength: 4096 } as const
