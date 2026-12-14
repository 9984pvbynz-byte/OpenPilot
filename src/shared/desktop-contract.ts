export interface DesktopBounds {
  left: number
  top: number
  right: number
  bottom: number
  width: number
  height: number
}

export interface DesktopWindow {
  hwnd: number
  pid: number
  title: string
  bounds: DesktopBounds
}

export interface DesktopControl {
  control_type: string
  name: string
  automation_id: string
  class_name: string
  bounds: DesktopBounds
  children: DesktopControl[]
  runtime_id?: number[] | null
}

export interface DesktopListOptions {
  title?: string
  max_windows?: number
  timeout_ms?: number
}

export interface DesktopInspectOptions {
  target: { title: string } | { hwnd: number; pid: number }
  max_depth?: number
  max_nodes?: number
  timeout_ms?: number
}

export interface DesktopListData {
  windows: DesktopWindow[]
  truncated: boolean
}

export interface DesktopInspectData {
  window: DesktopWindow
  root: DesktopControl
  node_count: number
  truncated: boolean
  warnings: Array<{ code: 'CONTROL_UNAVAILABLE'; count: number }>
}

export interface DesktopError {
  code: string
  message: string
  work_may_continue: boolean
  verification_status?: DesktopVerificationStatus
}

export type DesktopVerificationStatus = 'VERIFIED' | 'FAILED' | 'UNKNOWN'
export type DesktopOperation = 'invoke' | 'set-value'
export type DesktopObservedProperty = 'name' | 'value' | 'toggle_state' | 'expand_collapse_state' | 'is_enabled'
export const DESKTOP_TOGGLE_STATES = ['Off', 'On', 'Indeterminate'] as const
export const DESKTOP_EXPAND_STATES = ['Collapsed', 'Expanded', 'PartiallyExpanded', 'LeafNode'] as const
export interface DesktopControlRef { runtime_id: number[] }
export interface DesktopControlOptions {
  target: { hwnd: number; pid: number }
  control: DesktopControlRef
  timeout_ms?: number
}
export interface DesktopInvokeOptions extends DesktopControlOptions {
  verification?: { control: DesktopControlRef; property: DesktopObservedProperty; expected: string | boolean }
}
export interface DesktopSetValueOptions extends DesktopControlOptions { value: string }
export const DESKTOP_PATTERNS = [
  'InvokePattern', 'ValuePattern', 'TextPattern', 'SelectionPattern', 'TogglePattern', 'ExpandCollapsePattern'
] as const
export type DesktopPattern = typeof DESKTOP_PATTERNS[number]
export interface DesktopCapabilitiesData {
  window: DesktopWindow
  control: DesktopControl
  exists: true
  patterns: Record<DesktopPattern, boolean | null>
  allowed_operations: DesktopOperation[]
  is_enabled: boolean
  is_read_only: boolean | null
  is_password: boolean
  current_value: string | null
  value_truncated: boolean
  pattern_errors: Array<{ pattern: string; code: string }>
}
export interface DesktopActionData {
  operation: DesktopOperation
  verification_status: DesktopVerificationStatus
  action_performed: boolean | null
  work_may_continue: boolean
  observed: { property: DesktopObservedProperty; value: string | boolean } | null
  diagnostics: Array<{ code: string; message: string }>
}

export type DesktopResult<T> = { request_id: string } & (
  | { status: 'ok'; data: T; error: null }
  | { status: 'error'; data: null; error: DesktopError }
)

export const DESKTOP_LIMITS = {
  titleLength: 256,
  defaultTimeoutMs: 4_000,
  minTimeoutMs: 50,
  maxTimeoutMs: 10_000,
  maxWindows: 200,
  maxDepth: 12,
  maxNodes: 500,
  maxRuntimeIdLength: 32,
  maxValueLength: 1024
} as const
