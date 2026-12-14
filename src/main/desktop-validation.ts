import {
  DESKTOP_EXPAND_STATES, DESKTOP_LIMITS, DESKTOP_PATTERNS, DESKTOP_TOGGLE_STATES,
  type DesktopActionData, type DesktopBounds, type DesktopCapabilitiesData,
  type DesktopControl, type DesktopControlOptions, type DesktopControlRef, type DesktopError, type DesktopInspectData,
  type DesktopInspectOptions, type DesktopInvokeOptions, type DesktopListData, type DesktopListOptions,
  type DesktopObservedProperty, type DesktopResult, type DesktopSetValueOptions, type DesktopWindow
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

function runtimeId(value: unknown): value is number[] {
  return Array.isArray(value) && value.length >= 1 && value.length <= DESKTOP_LIMITS.maxRuntimeIdLength &&
    value.every((part) => integer(part, -0x80000000, 0x7fffffff))
}

function controlRef(value: unknown): value is DesktopControlRef {
  return record(value) && keys(value, ['runtime_id']) && runtimeId(value.runtime_id)
}

function boundedText(value: unknown, maxLength = DESKTOP_LIMITS.maxValueLength): value is string {
  return typeof value === 'string' && !/[\uD800-\uDFFF]/u.test(value) && !value.includes('\0') && [...value].length <= maxLength
}

function observedProperty(value: unknown): value is DesktopObservedProperty {
  return ['name', 'value', 'toggle_state', 'expand_collapse_state', 'is_enabled'].includes(value as string)
}

function propertyValue(property: DesktopObservedProperty, value: unknown): value is string | boolean {
  if (property === 'toggle_state') return DESKTOP_TOGGLE_STATES.includes(value as typeof DESKTOP_TOGGLE_STATES[number])
  if (property === 'expand_collapse_state') return DESKTOP_EXPAND_STATES.includes(value as typeof DESKTOP_EXPAND_STATES[number])
  return property === 'is_enabled' ? typeof value === 'boolean' : boundedText(value)
}

function parseControlOptions(value: unknown, extra: string[]): DesktopControlOptions | null {
  if (!record(value) || !keys(value, ['target', 'control', 'timeout_ms', ...extra]) ||
      !record(value.target) || !keys(value.target, ['hwnd', 'pid']) ||
      !integer(value.target.hwnd, 1, Number.MAX_SAFE_INTEGER) || !processId(value.target.pid) ||
      !controlRef(value.control) ||
      !optionalInteger(value.timeout_ms, DESKTOP_LIMITS.minTimeoutMs, DESKTOP_LIMITS.maxTimeoutMs)) return null
  return { target: { hwnd: value.target.hwnd, pid: value.target.pid },
    control: { runtime_id: [...value.control.runtime_id] }, timeout_ms: value.timeout_ms }
}

export function parseDesktopControlOptions(value: unknown): DesktopControlOptions | null {
  return parseControlOptions(value, [])
}

export function parseDesktopInvokeOptions(value: unknown): DesktopInvokeOptions | null {
  const base = parseControlOptions(value, ['verification'])
  if (!base || !record(value)) return null
  if (value.verification === undefined) return base
  const verification = value.verification
  if (!record(verification) || !keys(verification, ['control', 'property', 'expected']) ||
      !controlRef(verification.control) || !observedProperty(verification.property) ||
      !propertyValue(verification.property, verification.expected)) return null
  return { ...base, verification: { control: { runtime_id: [...verification.control.runtime_id] },
    property: verification.property, expected: verification.expected } }
}

export function parseDesktopSetValueOptions(value: unknown): DesktopSetValueOptions | null {
  const base = parseControlOptions(value, ['value'])
  return base && record(value) && boundedText(value.value) ? { ...base, value: value.value } : null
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
  return record(value) && keys(value, ['control_type', 'name', 'automation_id', 'class_name', 'bounds', 'children', 'runtime_id']) &&
    [value.control_type, value.name, value.automation_id, value.class_name].every((field) => typeof field === 'string') &&
    bounds(value.bounds) && Array.isArray(value.children) &&
    (value.runtime_id === undefined || value.runtime_id === null || runtimeId(value.runtime_id))
}

export function capabilitiesData(value: unknown): value is DesktopCapabilitiesData {
  if (!record(value) || !keys(value, ['window', 'control', 'exists', 'patterns', 'allowed_operations', 'is_enabled',
    'is_read_only', 'is_password', 'current_value', 'value_truncated', 'pattern_errors']) ||
      !desktopWindow(value.window) || !control(value.control) || value.control.children.length !== 0 || value.exists !== true ||
      !record(value.patterns) || !keys(value.patterns, DESKTOP_PATTERNS) ||
      !DESKTOP_PATTERNS.every((pattern) => typeof (value.patterns as JsonRecord)[pattern] === 'boolean' ||
        (value.patterns as JsonRecord)[pattern] === null) ||
      !Array.isArray(value.allowed_operations) || value.allowed_operations.length > 2 ||
      new Set(value.allowed_operations).size !== value.allowed_operations.length ||
      !value.allowed_operations.every((operation) => operation === 'invoke' || operation === 'set-value') ||
      typeof value.is_enabled !== 'boolean' || typeof value.is_password !== 'boolean' ||
      !(typeof value.is_read_only === 'boolean' || value.is_read_only === null) ||
      !(boundedText(value.current_value) || value.current_value === null) || typeof value.value_truncated !== 'boolean' ||
      !Array.isArray(value.pattern_errors) || value.pattern_errors.length > 16 ||
      !value.pattern_errors.every((entry) => record(entry) && keys(entry, ['pattern', 'code']) &&
        typeof entry.pattern === 'string' && DESKTOP_PATTERNS.includes(entry.pattern as typeof DESKTOP_PATTERNS[number]) &&
        typeof entry.code === 'string')) return false
  if (value.is_password && value.current_value !== null) return false
  return value.allowed_operations.every((operation) => value.is_enabled && !value.is_password &&
    (operation === 'invoke' ? (value.patterns as JsonRecord).InvokePattern === true
      : (value.patterns as JsonRecord).ValuePattern === true && value.is_read_only === false))
}

export function actionData(value: unknown): value is DesktopActionData {
  return record(value) && keys(value, ['operation', 'verification_status', 'action_performed', 'work_may_continue',
    'observed', 'diagnostics']) && (value.operation === 'invoke' || value.operation === 'set-value') &&
    ['VERIFIED', 'FAILED', 'UNKNOWN'].includes(value.verification_status as string) &&
    (typeof value.action_performed === 'boolean' || value.action_performed === null) &&
    typeof value.work_may_continue === 'boolean' &&
    (value.observed === null || record(value.observed) && keys(value.observed, ['property', 'value']) &&
      observedProperty(value.observed.property) && propertyValue(value.observed.property, value.observed.value)) &&
    Array.isArray(value.diagnostics) && value.diagnostics.length <= 32 &&
    value.diagnostics.every((entry) => record(entry) && keys(entry, ['code', 'message']) &&
      typeof entry.code === 'string' && typeof entry.message === 'string') &&
    (value.verification_status !== 'VERIFIED' || value.action_performed === true &&
      value.work_may_continue === false && value.observed !== null)
}

export function verifiedActionMatches(value: DesktopActionData, options: DesktopInvokeOptions | DesktopSetValueOptions): boolean {
  if (value.verification_status !== 'VERIFIED') return true
  const expected = 'value' in options ? { property: 'value', expected: options.value } : options.verification
  return expected !== undefined && value.observed?.property === expected.property && value.observed.value === expected.expected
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
  return record(value) && keys(value, ['code', 'message', 'work_may_continue', 'verification_status']) &&
    typeof value.code === 'string' && typeof value.message === 'string' &&
    typeof value.work_may_continue === 'boolean' &&
    (value.verification_status === undefined || ['FAILED', 'UNKNOWN'].includes(value.verification_status as string))
}

export function parseDesktopResponse<T>(
  value: unknown, requestId: string, httpStatus: number, dataValid: (value: unknown) => value is T,
  operation = false
): DesktopResult<T> | null {
  if (!record(value) || !keys(value, ['request_id', 'status', 'data', 'error']) ||
      value.request_id !== requestId) return null
  if (httpStatus >= 200 && httpStatus < 300 && value.status === 'ok' && dataValid(value.data) && value.error === null) {
    return { request_id: requestId, status: 'ok', data: value.data, error: null }
  }
  if ((httpStatus >= 200 && httpStatus < 300 || httpStatus >= 400 && httpStatus < 600) &&
      value.status === 'error' && value.data === null && desktopError(value.error) &&
      (!operation || value.error.verification_status !== undefined &&
        (value.error.verification_status === 'UNKNOWN' ? value.error.work_may_continue : !value.error.work_may_continue))) {
    return { request_id: requestId, status: 'error', data: null, error: value.error }
  }
  return null
}
