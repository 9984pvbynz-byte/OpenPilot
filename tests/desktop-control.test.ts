import { once } from 'node:events'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, test } from 'vitest'
import {
  actionData, capabilitiesData, inspectData, parseDesktopControlOptions, parseDesktopInvokeOptions,
  parseDesktopSetValueOptions
} from '../src/main/desktop-validation'
import { getDesktopControlCapabilities, invokeDesktopControl, setDesktopControlValue } from '../src/main/runtime-transport'
import { RuntimeSupervisor } from '../src/main/runtime-supervisor'
import type { DesktopActionData } from '../src/shared/desktop-contract'

const token = 'test-session-bearer'
const requestId = '5741ef97-7e47-4717-b967-243ae9365de3'
const target = { hwnd: 1234, pid: 5678 }
const control = { runtime_id: [42, -123, 456] }
const options = { target, control }
const bounds = { left: 0, top: 0, right: 300, bottom: 200, width: 300, height: 200 }
const node = { control_type: 'EditControl', name: 'Original fixture', automation_id: 'edit', class_name: 'EDIT',
  bounds, children: [], ...control }
const capabilities = {
  window: { ...target, title: 'Fixture', bounds }, control: node, exists: true,
  patterns: { InvokePattern: true, ValuePattern: true, TextPattern: false, SelectionPattern: null,
    TogglePattern: false, ExpandCollapsePattern: false },
  allowed_operations: ['invoke', 'set-value'], is_enabled: true, is_read_only: false, is_password: false,
  current_value: '', value_truncated: false, pattern_errors: [{ pattern: 'SelectionPattern', code: 'PATTERN_READ_FAILED' }]
}
const action: DesktopActionData = {
  operation: 'set-value', verification_status: 'VERIFIED', action_performed: true, work_may_continue: false,
  observed: { property: 'value', value: 'OpenPilot 验证成功' }, diagnostics: []
}
const cleanups: Array<() => Promise<void>> = []

async function fakeRuntime(handler: (request: IncomingMessage, response: ServerResponse) => void) {
  const server = createServer(handler)
  const signal = new AbortController()
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  cleanups.push(async () => {
    signal.abort()
    const closed = once(server, 'close')
    server.close()
    server.closeAllConnections()
    await closed
  })
  return { port: (server.address() as AddressInfo).port, signal }
}

afterEach(async () => { await Promise.all(cleanups.splice(0).map((cleanup) => cleanup())) })

test('control operations only accept exact HWND/PID and bounded signed runtime IDs', () => {
  expect(parseDesktopControlOptions(options)).toMatchObject(options)
  expect(parseDesktopControlOptions({ ...options, control: { runtime_id: [-2147483648, 2147483647] } })).not.toBeNull()
  for (const bad of [null, [], { ...options, target: { title: 'Fixture' } }, { ...options, target: { ...target, title: 'Fixture' } },
    { ...options, control: { name: 'edit' } }, { ...options, control: { ...control, name: 'edit' } },
    { ...options, control: { runtime_id: [] } }, { ...options, control: { runtime_id: Array(33).fill(1) } },
    { ...options, control: { runtime_id: [2147483648] } }, { ...options, control: { runtime_id: [-2147483649] } },
    { ...options, control: { runtime_id: [1.5] } }, { ...options, target: { hwnd: 0, pid: 1 } },
    { ...options, target: { hwnd: 1, pid: true } }, { ...options, timeout_ms: 49 },
    { ...options, function: 'eval' }, { ...options, port: 80 }, { ...options, request_id: requestId }]) {
    expect(parseDesktopControlOptions(bad)).toBeNull()
  }
})

test('SetValue admits empty and astral Unicode values while rejecting excessive lengths, NUL and lone surrogates', () => {
  for (const value of ['', 'OpenPilot 验证成功', '😀'.repeat(1024)]) {
    expect(parseDesktopSetValueOptions({ ...options, value })).toMatchObject({ ...options, value })
  }
  for (const value of [undefined, null, true, 123, 'x'.repeat(1025), '😀'.repeat(1025), 'a\0b', '\ud800', '\udfff']) {
    expect(parseDesktopSetValueOptions({ ...options, value })).toBeNull()
  }
  expect(parseDesktopInvokeOptions({ ...options, value: 'forbidden' })).toBeNull()
  expect(parseDesktopSetValueOptions({ ...options, value: '', verification: {} })).toBeNull()
})

test('Invoke verification only reads an identified control and a fixed typed property', () => {
  expect(parseDesktopInvokeOptions(options)).toMatchObject(options)
  for (const [property, expected] of [['name', 'Done'], ['value', 'Done'], ['toggle_state', 'On'],
    ['expand_collapse_state', 'Expanded'], ['is_enabled', true]]) {
    const verification = { control, property, expected }
    expect(parseDesktopInvokeOptions({ ...options, verification })).toMatchObject({ ...options, verification })
  }
  for (const verification of [null, {}, { control, property: 'execute', expected: 'x' },
    { control, property: 'name', expected: true }, { control, property: 'is_enabled', expected: 'true' },
    { control, property: 'toggle_state', expected: 'Banana' }, { control, property: 'expand_collapse_state', expected: 'Banana' },
    { control: { name: 'edit' }, property: 'name', expected: 'x' },
    { control, property: 'value', expected: '\ud800' }, { control, property: 'name', expected: 'x', callback: 'eval' }]) {
    expect(parseDesktopInvokeOptions({ ...options, verification })).toBeNull()
  }
})

test('tree control IDs remain optional for Phase 1.1 and reject malformed identities', () => {
  const base = { window: capabilities.window, root: node, node_count: 1, truncated: false, warnings: [] }
  expect(inspectData(base)).toBe(true)
  expect(inspectData({ ...base, root: { ...node, runtime_id: null } })).toBe(true)
  const { runtime_id: _id, ...legacy } = node
  expect(inspectData({ ...base, root: legacy })).toBe(true)
  expect(inspectData({ ...base, root: { ...node, runtime_id: [1.1] } })).toBe(false)
})

test('capability results cannot invent missing patterns, supported operations or expose password values', () => {
  expect(capabilitiesData(capabilities)).toBe(true)
  const { TextPattern: _missing, ...missingPattern } = capabilities.patterns
  for (const bad of [
    { ...capabilities, patterns: missingPattern }, { ...capabilities, exists: false },
    { ...capabilities, patterns: { ...capabilities.patterns, InvokePattern: 'true' } },
    { ...capabilities, patterns: { ...capabilities.patterns, InvokePattern: false } },
    { ...capabilities, patterns: { ...capabilities.patterns, ValuePattern: null } },
    { ...capabilities, is_read_only: true }, { ...capabilities, is_enabled: false },
    { ...capabilities, is_password: true }, { ...capabilities, allowed_operations: ['invoke', 'invoke'] },
    { ...capabilities, allowed_operations: ['click'] },
    { ...capabilities, control: { ...node, children: [node] } }
  ]) expect(capabilitiesData(bad)).toBe(false)
})

test('fixed control routes forward the bearer and matching request IDs, preserving verified/unknown/failed results', async () => {
  const requests: unknown[] = []
  const { port, signal } = await fakeRuntime((req, res) => {
    let body = ''
    req.setEncoding('utf8').on('data', (chunk) => { body += chunk }).on('end', () => {
      const payload = JSON.parse(body)
      requests.push({ path: req.url, method: req.method, bearer: req.headers.authorization, payload })
      const data = req.url?.endsWith('capabilities') ? capabilities : req.url?.endsWith('set-value') ? action
        : { ...action, operation: 'invoke', verification_status: 'UNKNOWN', observed: null }
      res.end(JSON.stringify({ request_id: payload.request_id, status: 'ok', data, error: null }))
    })
  })
  await expect(getDesktopControlCapabilities(port, token, signal.signal, requestId, options))
    .resolves.toMatchObject({ status: 'ok', data: capabilities })
  await expect(invokeDesktopControl(port, token, signal.signal, requestId, options))
    .resolves.toMatchObject({ status: 'ok', data: { verification_status: 'UNKNOWN' } })
  await expect(setDesktopControlValue(port, token, signal.signal, requestId, { ...options, value: 'OpenPilot 验证成功' }))
    .resolves.toMatchObject({ status: 'ok', data: action })
  expect(requests).toEqual([
    { path: '/v1/desktop/control/capabilities', method: 'POST', bearer: `Bearer ${token}`, payload: { ...options, request_id: requestId } },
    { path: '/v1/desktop/control/invoke', method: 'POST', bearer: `Bearer ${token}`, payload: { ...options, request_id: requestId } },
    { path: '/v1/desktop/control/set-value', method: 'POST', bearer: `Bearer ${token}`,
      payload: { ...options, value: 'OpenPilot 验证成功', request_id: requestId } }
  ])
})

test('Invoke only accepts VERIFIED when a read observation matches the explicitly requested postcondition', async () => {
  const { port, signal } = await fakeRuntime((_req, res) => res.end(JSON.stringify({ request_id: requestId,
    status: 'ok', data: { ...action, operation: 'invoke', observed: { property: 'is_enabled', value: true } }, error: null })))
  await expect(invokeDesktopControl(port, token, signal.signal, requestId, options))
    .resolves.toMatchObject({ status: 'error', error: { code: 'INVALID_RUNTIME_RESPONSE', verification_status: 'UNKNOWN' } })
  await expect(invokeDesktopControl(port, token, signal.signal, requestId,
    { ...options, verification: { control, property: 'is_enabled', expected: true } }))
    .resolves.toMatchObject({ status: 'ok', data: { verification_status: 'VERIFIED' } })
  await expect(invokeDesktopControl(port, token, signal.signal, requestId,
    { ...options, verification: { control, property: 'is_enabled', expected: false } }))
    .resolves.toMatchObject({ status: 'error', error: { verification_status: 'UNKNOWN' } })
})

test('SetValue rejects a VERIFIED response for a different expected value', async () => {
  const { port, signal } = await fakeRuntime((_req, res) => res.end(JSON.stringify({ request_id: requestId,
    status: 'ok', data: action, error: null })))
  await expect(setDesktopControlValue(port, token, signal.signal, requestId, { ...options, value: 'different' }))
    .resolves.toMatchObject({ status: 'error', error: { verification_status: 'UNKNOWN', work_may_continue: true } })
  for (const patch of [{ action_performed: false }, { action_performed: null }, { work_may_continue: true }, { observed: null }]) {
    expect(actionData({ ...action, ...patch })).toBe(false)
  }
})

test('capabilities must belong to the exact requested window and control identity', async () => {
  let calls = 0
  const { port, signal } = await fakeRuntime((_req, res) => {
    const data = calls++ === 0 ? { ...capabilities, window: { ...capabilities.window, pid: target.pid + 1 } }
      : { ...capabilities, control: { ...node, runtime_id: [42, 999] } }
    res.end(JSON.stringify({ request_id: requestId, status: 'ok', data, error: null }))
  })
  for (let index = 0; index < 2; index++) {
    await expect(getDesktopControlCapabilities(port, token, signal.signal, requestId, options))
      .resolves.toMatchObject({ status: 'error', error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  }
})

test('preserves explicit preflight FAILED and timeout/duplicate UNKNOWN errors without retrying', async () => {
  let calls = 0
  const errors = [
    { code: 'PATTERN_UNSUPPORTED', verification_status: 'FAILED', work_may_continue: false },
    { code: 'UIA_TIMEOUT', verification_status: 'UNKNOWN', work_may_continue: true },
    { code: 'DUPLICATE_REQUEST', verification_status: 'UNKNOWN', work_may_continue: true }
  ]
  const { port, signal } = await fakeRuntime((_req, res) => {
    const error = { ...errors[calls++], message: 'Fixture' }
    res.writeHead(error.code === 'UIA_TIMEOUT' ? 504 : 409).end(JSON.stringify({ request_id: requestId,
      status: 'error', data: null, error }))
  })
  for (const error of errors) {
    await expect(invokeDesktopControl(port, token, signal.signal, requestId, options))
      .resolves.toMatchObject({ status: 'error', error })
  }
  expect(calls).toBe(3)
})

test('transport timeout returns UNKNOWN and makes exactly one side effect request', async () => {
  let calls = 0
  const { port, signal } = await fakeRuntime(() => { calls++ })
  await expect(setDesktopControlValue(port, token, signal.signal, requestId, { ...options, value: 'once', timeout_ms: 50 }))
    .resolves.toMatchObject({ request_id: requestId, status: 'error',
      error: { code: 'TRANSPORT_TIMEOUT', verification_status: 'UNKNOWN', work_may_continue: true } })
  expect(calls).toBe(1)
})

test('losing the runtime after request acceptance returns UNKNOWN without retrying', async () => {
  let calls = 0
  let accepted!: () => void
  const received = new Promise<void>((resolve) => { accepted = resolve })
  const { port, signal } = await fakeRuntime(() => { calls++; accepted() })
  const result = invokeDesktopControl(port, token, signal.signal, requestId, options)
  await received
  signal.abort()
  await expect(result).resolves.toMatchObject({ status: 'error',
    error: { code: 'RUNTIME_UNAVAILABLE', verification_status: 'UNKNOWN', work_may_continue: true } })
  expect(calls).toBe(1)
})

test('action transport refuses redirect and uncorrelated or malformed results as UNKNOWN', async () => {
  let redirectedCalls = 0
  const targetServer = await fakeRuntime((_req, res) => { redirectedCalls++; res.end() })
  const redirects = await fakeRuntime((_req, res) => res.writeHead(307,
    { Location: `http://127.0.0.1:${targetServer.port}/` }).end())
  await expect(invokeDesktopControl(redirects.port, token, redirects.signal.signal, requestId, options))
    .resolves.toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE', verification_status: 'UNKNOWN' } })
  expect(redirectedCalls).toBe(0)
  const invalid = await fakeRuntime((_req, res) => res.end(JSON.stringify({ request_id: 'unrelated',
    status: 'ok', data: action, error: null })))
  await expect(setDesktopControlValue(invalid.port, token, invalid.signal.signal, requestId,
    { ...options, value: 'OpenPilot 验证成功' }))
    .resolves.toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE', verification_status: 'UNKNOWN' } })
})

test('Main rejects unsafe action parameters and disconnected runtime as FAILED before transport', async () => {
  const supervisor = new RuntimeSupervisor('unused', () => {})
  await expect(supervisor.invokeDesktopControl({ ...options, arbitrary: 'function' }))
    .resolves.toMatchObject({ error: { code: 'INVALID_REQUEST', verification_status: 'FAILED', work_may_continue: false } })
  await expect(supervisor.setDesktopControlValue({ ...options, value: '\ud800' }))
    .resolves.toMatchObject({ error: { code: 'INVALID_REQUEST', verification_status: 'FAILED' } })
  await expect(supervisor.invokeDesktopControl(options))
    .resolves.toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE', verification_status: 'FAILED', work_may_continue: false } })
})
