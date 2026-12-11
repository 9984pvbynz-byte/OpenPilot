import { randomBytes } from 'node:crypto'
import { once } from 'node:events'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { afterEach, expect, test, vi } from 'vitest'
import { WebSocketServer } from 'ws'
import { checkHealth, openRuntimeChannel, parseRuntimeAddress } from '../src/main/runtime-transport'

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
