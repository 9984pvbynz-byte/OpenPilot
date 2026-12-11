import {
  DESKTOP_LIMITS, type DesktopBounds, type DesktopControl, type DesktopError, type DesktopInspectData,
  type DesktopInspectOptions, type DesktopListData, type DesktopListOptions, type DesktopResult, type DesktopWindow
} from '../shared/desktop-contract'

type JsonRecord = Record<string, unknown>

function record(value: unknown): value is JsonRecord {
  if (typeof value !== 'object' || value === null) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}

function keys(value: JsonRecord, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}

function integer(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max
}

function optionalInteger(value: unknown, min: number, max: number): value is number | undefined {
  return value === undefined || integer(value, min, max)
}

function title(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0 && [...value.trim()].length <= DESKTOP_LIMITS.titleLength
}

function processId(value: unknown): value is number {
  return integer(value, 1, 0xffffffff)
}

export function parseListDesktopOptions(value: unknown): DesktopListOptions | null {
  if (value === undefined) return {}
  if (!record(value) || !keys(value, ['title', 'max_windows', 'timeout_ms']) ||
      (value.title !== undefined && !title(value.title)) ||
      !optionalInteger(value.max_windows, 1, DESKTOP_LIMITS.maxWindows) ||
      !optionalInteger(value.timeout_ms, DESKTOP_LIMITS.minTimeoutMs, DESKTOP_LIMITS.maxTimeoutMs)) return null
  return { title: value.title?.trim(), max_windows: value.max_windows, timeout_ms: value.timeout_ms }
}

export function parseInspectDesktopOptions(value: unknown): DesktopInspectOptions | null {
  if (!record(value) || !keys(value, ['target', 'max_depth', 'max_nodes', 'timeout_ms']) ||
      !optionalInteger(value.max_depth, 0, DESKTOP_LIMITS.maxDepth) ||
      !optionalInteger(value.max_nodes, 1, DESKTOP_LIMITS.maxNodes) ||
      !optionalInteger(value.timeout_ms, DESKTOP_LIMITS.minTimeoutMs, DESKTOP_LIMITS.maxTimeoutMs)) return null
  const { target } = value
  if (!record(target)) return null
  const parsed = keys(target, ['title']) && title(target.title) ? { title: target.title.trim() }
    : keys(target, ['hwnd', 'pid']) && integer(target.hwnd, 1, Number.MAX_SAFE_INTEGER) && processId(target.pid)
      ? { hwnd: target.hwnd, pid: target.pid } : null
  if (!parsed) return null
  return { target: parsed, max_depth: value.max_depth, max_nodes: value.max_nodes, timeout_ms: value.timeout_ms }
}

function bounds(value: unknown): value is DesktopBounds {
  return record(value) && keys(value, ['left', 'top', 'right', 'bottom', 'width', 'height']) &&
    [value.left, value.top, value.right, value.bottom, value.width, value.height].every(Number.isSafeInteger)
}

function desktopWindow(value: unknown): value is DesktopWindow {
  return record(value) && keys(value, ['title', 'hwnd', 'pid', 'bounds']) &&
    typeof value.title === 'string' && integer(value.hwnd, 1, Number.MAX_SAFE_INTEGER) &&
    processId(value.pid) && bounds(value.bounds)
}

export function listData(value: unknown): value is DesktopListData {
  return record(value) && keys(value, ['windows', 'truncated']) &&
    Array.isArray(value.windows) && value.windows.length <= DESKTOP_LIMITS.maxWindows &&
    value.windows.every(desktopWindow) && typeof value.truncated === 'boolean'
}

function control(value: unknown): value is DesktopControl {
  return record(value) && keys(value, ['control_type', 'name', 'automation_id', 'class_name', 'bounds', 'children']) &&
    [value.control_type, value.name, value.automation_id, value.class_name].every((field) => typeof field === 'string') &&
    bounds(value.bounds) && Array.isArray(value.children)
}

export function inspectData(value: unknown): value is DesktopInspectData {
  if (!record(value) || !keys(value, ['window', 'root', 'node_count', 'truncated', 'warnings']) ||
      !desktopWindow(value.window) || !integer(value.node_count, 1, DESKTOP_LIMITS.maxNodes) ||
      typeof value.truncated !== 'boolean' || !Array.isArray(value.warnings) ||
      !value.warnings.every((warning) => record(warning) && keys(warning, ['code', 'count']) &&
        warning.code === 'CONTROL_UNAVAILABLE' && integer(warning.count, 1, Number.MAX_SAFE_INTEGER))) return false

  // A malformed response cannot force an unbounded recursion in the main process or UI.
  let count = 0
  const pending: Array<{ node: unknown; depth: number }> = [{ node: value.root, depth: 0 }]
  while (pending.length) {
    const { node, depth } = pending.pop()!
    if (!control(node) || depth > DESKTOP_LIMITS.maxDepth || ++count > value.node_count ||
        count + pending.length + node.children.length > value.node_count) return false
    for (const child of node.children) pending.push({ node: child, depth: depth + 1 })
  }
  return count === value.node_count
}

function desktopError(value: unknown): value is DesktopError {
  return record(value) && keys(value, ['code', 'message', 'work_may_continue']) &&
    typeof value.code === 'string' && typeof value.message === 'string' &&
    typeof value.work_may_continue === 'boolean'
}

export function parseDesktopResponse<T>(
  value: unknown, requestId: string, httpStatus: number, dataValid: (value: unknown) => value is T
): DesktopResult<T> | null {
  if (!record(value) || !keys(value, ['request_id', 'status', 'data', 'error']) ||
      value.request_id !== requestId) return null
  if (httpStatus >= 200 && httpStatus < 300 && value.status === 'ok' && dataValid(value.data) && value.error === null) {
    return { request_id: requestId, status: 'ok', data: value.data, error: null }
  }
  if ((httpStatus >= 200 && httpStatus < 300 || httpStatus >= 400 && httpStatus < 600) &&
      value.status === 'error' && value.data === null && desktopError(value.error)) {
    return { request_id: requestId, status: 'error', data: null, error: value.error }
  }
  return null
}
