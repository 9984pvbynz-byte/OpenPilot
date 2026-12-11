import { randomBytes } from 'node:crypto'
import { once } from 'node:events'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, test, vi } from 'vitest'
import { WebSocketServer } from 'ws'
import { parseInspectDesktopOptions, parseListDesktopOptions } from '../src/main/desktop-validation'
import { checkHealth, inspectDesktopWindow, listDesktopWindows, openRuntimeChannel, parseRuntimeAddress } from '../src/main/runtime-transport'

const token = randomBytes(32).toString('hex')
const ready = { type: 'runtime.ready', protocolVersion: 1, timestamp: '2026-01-01T00:00:00Z' }
const cleanups: Array<() => Promise<void>> = []

async function fakeRuntime(handler: (request: IncomingMessage, response: ServerResponse) => void) {
  const server = createServer(handler)
  const websocket = new WebSocketServer({ server, path: '/ws' })
  const signal = new AbortController()
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  cleanups.push(async () => {
    signal.abort()
    const closed = once(server, 'close')
    for (const socket of websocket.clients) socket.terminate()
    websocket.close()
    server.close()
    server.closeAllConnections()
    await closed
  })
  return { port: (server.address() as AddressInfo).port, websocket, signal }
}

afterEach(async () => {
  await Promise.all(cleanups.splice(0).map((cleanup) => cleanup()))
})

test('sends the session bearer in both headers and receives the ready event', async () => {
  const requests: Array<[string | undefined, string | undefined]> = []
  const { port, websocket, signal } = await fakeRuntime((req, res) => {
    requests.push([req.url, req.headers.authorization])
    res.setHeader('Content-Type', 'application/json')
    res.end(JSON.stringify({ status: 'ok', protocolVersion: 1 }))
  })
  websocket.on('connection', (socket, req) => {
    requests.push([req.url, req.headers.authorization])
    socket.send(JSON.stringify(ready))
  })

  await checkHealth(port, token, signal.signal)
  await expect(openRuntimeChannel(port, token, signal.signal, vi.fn())).resolves.toEqual(ready)
  expect(requests).toEqual([['/health', `Bearer ${token}`], ['/ws', `Bearer ${token}`]])
})

test('does not follow a health check redirect', async () => {
  const target = vi.fn((_req, res: ServerResponse) => res.end())
  const redirected = await fakeRuntime(target)
  const initial = await fakeRuntime((_req, res) => {
    res.writeHead(302, { Location: `http://127.0.0.1:${redirected.port}/health` }).end()
  })

  await expect(checkHealth(initial.port, token, initial.signal.signal)).rejects.toThrow()
  expect(target).not.toHaveBeenCalled()
})

test('rejects an incompatible WebSocket greeting after a successful upgrade', async () => {
  const { port, websocket, signal } = await fakeRuntime((_req, res) => res.end())
  websocket.on('connection', (socket) => socket.send(JSON.stringify({ ...ready, protocolVersion: 2 })))
  await expect(openRuntimeChannel(port, token, signal.signal, vi.fn())).rejects.toThrow('WebSocket')
})

test('reports a disconnected stream after receiving the ready event', async () => {
  const { port, websocket, signal } = await fakeRuntime((_req, res) => res.end())
  const accepted = once(websocket, 'connection')
  websocket.on('connection', (socket) => socket.send(JSON.stringify(ready)))
  let disconnected!: () => void
  const observed = new Promise<void>((resolve) => { disconnected = resolve })

  await openRuntimeChannel(port, token, signal.signal, disconnected)
  const [socket] = await accepted
  socket.close(1011)
  await observed
})

test('fails closed on malformed or incompatible process announcements', () => {
  const announcement = { type: 'runtime.listening', port: 54321, pid: 123, protocolVersion: 1 }
  expect(parseRuntimeAddress(JSON.stringify(announcement))).toEqual({ port: 54321, pid: 123 })
  for (const line of ['not JSON', ...[0, 65536, 123.5].map((port) => JSON.stringify({ ...announcement, port })),
    JSON.stringify({ ...announcement, protocolVersion: 2 }), JSON.stringify({ ...announcement, pid: -1 })]) {
    expect(() => parseRuntimeAddress(line)).toThrow('启动消息')
  }
})

const desktopRequestId = '5741ef97-7e47-4717-b967-243ae9365de3'
const bounds = { left: -200, top: 20, right: 0, bottom: 220, width: 200, height: 200 }
const desktopWindow = { title: '测试记事本', hwnd: 1234, pid: 5678, bounds }
const rootControl = { control_type: 'WindowControl', name: '', automation_id: '', class_name: 'Notepad', bounds, children: [] }

test('desktop IPC options only admit bounded fixed fields and valid window selectors', () => {
  expect(parseListDesktopOptions({ title: '  测试记事本  ', max_windows: 200 })).toMatchObject({ title: desktopWindow.title })
  expect(parseInspectDesktopOptions({ target: { hwnd: 1234, pid: 5678 }, max_depth: 0 })).not.toBeNull()
  for (const bad of [null, [], new Date(), { title: ' ' }, { timeout_ms: 49 }, { max_windows: '2' }, { port: 8080 }]) {
    expect(parseListDesktopOptions(bad)).toBeNull()
  }
  for (const bad of [undefined, { target: { hwnd: 1234 } }, { target: { title: 'x', hwnd: 1234, pid: 5678 } },
    { target: { title: 'x' }, max_depth: 13 }, { target: { title: 'x' }, max_nodes: 501 }]) {
    expect(parseInspectDesktopOptions(bad)).toBeNull()
  }
})

test('posts only the fixed desktop routes with a session bearer and a matching request id', async () => {
  const requests: unknown[] = []
  const { port, signal } = await fakeRuntime((req, res) => {
    let body = ''
    req.setEncoding('utf8').on('data', (chunk) => { body += chunk }).on('end', () => {
      const payload = JSON.parse(body)
      requests.push({ method: req.method, url: req.url, authorization: req.headers.authorization, payload })
      const data = req.url === '/v1/desktop/windows/list' ? { windows: [desktopWindow], truncated: false }
        : { window: desktopWindow, root: rootControl, node_count: 1, truncated: false, warnings: [] }
      res.end(JSON.stringify({ request_id: payload.request_id, status: 'ok', data, error: null }))
    })
  })

  const listOptions = { title: desktopWindow.title }
  const inspectOptions = { target: { hwnd: desktopWindow.hwnd, pid: desktopWindow.pid } }
  await expect(listDesktopWindows(port, token, signal.signal, desktopRequestId, listOptions))
    .resolves.toMatchObject({ request_id: desktopRequestId, status: 'ok', data: { windows: [desktopWindow] } })
  await expect(inspectDesktopWindow(port, token, signal.signal, desktopRequestId, inspectOptions))
    .resolves.toMatchObject({ request_id: desktopRequestId, status: 'ok', data: { root: rootControl, node_count: 1 } })
  expect(requests).toEqual([
    { method: 'POST', url: '/v1/desktop/windows/list', authorization: `Bearer ${token}`, payload: { ...listOptions, request_id: desktopRequestId } },
    { method: 'POST', url: '/v1/desktop/inspect', authorization: `Bearer ${token}`, payload: { ...inspectOptions, request_id: desktopRequestId } },
  ])
})

test('does not forward an authenticated desktop POST on HTTP redirect', async () => {
  const redirectTarget = vi.fn((_req, res: ServerResponse) => res.end())
  const redirected = await fakeRuntime(redirectTarget)
  const initial = await fakeRuntime((_req, res) => {
    res.writeHead(307, { Location: `http://127.0.0.1:${redirected.port}/` }).end()
  })
  await expect(listDesktopWindows(initial.port, token, initial.signal.signal, desktopRequestId, {}))
    .resolves.toMatchObject({ status: 'error', error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  expect(redirectTarget).not.toHaveBeenCalled()
})

test('rejects an unrelated request id and an inconsistent tree count', async () => {
  const { port, signal } = await fakeRuntime((req, res) => {
    const response = req.url === '/v1/desktop/windows/list' ? {
      request_id: 'another request', status: 'ok', error: null, data: { windows: [], truncated: false },
    } : {
      request_id: desktopRequestId, status: 'ok', error: null,
      data: { window: desktopWindow, root: rootControl, node_count: 2, truncated: false, warnings: [] },
    }
    res.end(JSON.stringify(response))
  })
  const expected = { status: 'error', data: null, error: { code: 'INVALID_RUNTIME_RESPONSE' } }
  await expect(listDesktopWindows(port, token, signal.signal, desktopRequestId, {})).resolves.toMatchObject(expected)
  await expect(inspectDesktopWindow(port, token, signal.signal, desktopRequestId, { target: { title: 'x' } }))
    .resolves.toMatchObject(expected)
})

test('preserves Runtime timeout uncertainty and independently bounds an unresponsive HTTP call', async () => {
  const error = { code: 'UIA_TIMEOUT', message: 'Native operation may still be running.', work_may_continue: true }
  const { port, signal } = await fakeRuntime((req, res) => {
    if (req.url === '/v1/desktop/inspect') {
      res.writeHead(504).end(JSON.stringify({ request_id: desktopRequestId, status: 'error', data: null, error }))
    }
  })
  await expect(inspectDesktopWindow(port, token, signal.signal, desktopRequestId, { target: { title: 'x' } }))
    .resolves.toEqual({ request_id: desktopRequestId, status: 'error', data: null, error })
  await expect(listDesktopWindows(port, token, signal.signal, desktopRequestId, { timeout_ms: 50 }))
    .resolves.toMatchObject({ status: 'error', error: { code: 'TRANSPORT_TIMEOUT', work_may_continue: true } })
})

test('cancels waiting for a desktop response when the Runtime lifetime ends', async () => {
  let received!: () => void
  const accepted = new Promise<void>((resolve) => { received = resolve })
  const { port, signal } = await fakeRuntime(() => received())
  const result = listDesktopWindows(port, token, signal.signal, desktopRequestId, {})
  await accepted
  signal.abort()
  await expect(result).resolves.toMatchObject({ status: 'error', error: { code: 'RUNTIME_UNAVAILABLE', work_may_continue: true } })
})
