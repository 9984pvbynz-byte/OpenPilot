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
  maxNodes: 500
} as const
