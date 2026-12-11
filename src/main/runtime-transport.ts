import { Agent, get } from 'node:http'
import WebSocket from 'ws'
import { PROTOCOL_VERSION, type RuntimeReadyMessage } from '../shared/runtime-contract'

// This non-global agent never consults system or environment proxy settings.
const loopbackAgent = new Agent({ keepAlive: false })
const MAX_MESSAGE_BYTES = 8 * 1024

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

export function parseRuntimeAddress(line: string): { port: number; pid: number } {
  let greeting: unknown
  try {
    greeting = JSON.parse(line)
  } catch {
    throw new Error('Runtime 返回了无效的启动消息。')
  }
  if (
    !isObject(greeting) || greeting.type !== 'runtime.listening' ||
    greeting.protocolVersion !== PROTOCOL_VERSION || typeof greeting.port !== 'number' ||
    !Number.isInteger(greeting.port) || greeting.port < 1 || greeting.port > 65535 ||
    typeof greeting.pid !== 'number' || !Number.isSafeInteger(greeting.pid) || greeting.pid < 1
  ) throw new Error('Runtime 返回了无效的启动消息。')

  return { port: greeting.port, pid: greeting.pid }
}

export async function checkHealth(port: number, token: string, signal: AbortSignal): Promise<void> {
  const data = await new Promise<unknown>((resolve, reject) => {
    const request = get({
      hostname: '127.0.0.1',
      port,
      path: '/health',
      headers: { Authorization: `Bearer ${token}` },
      agent: loopbackAgent,
      signal
    }, (response) => {
      response.on('error', reject)
      if (response.statusCode !== 200) {
        reject(new Error(`Runtime 健康检查失败（HTTP ${response.statusCode}）。`))
        response.destroy()
        return
      }
      let body = ''
      response.setEncoding('utf8')
      response.on('data', (chunk: string) => {
        body += chunk
        if (Buffer.byteLength(body) > MAX_MESSAGE_BYTES) {
          reject(new Error('Runtime 健康检查响应过长。'))
          response.destroy()
        }
      })
      response.on('end', () => {
        try { resolve(JSON.parse(body)) } catch {
          reject(new Error('Runtime 健康检查返回了无效的 JSON。'))
        }
      })
    })
    request.on('error', reject)
  })
  if (!isObject(data) || data.status !== 'ok' || data.protocolVersion !== PROTOCOL_VERSION) {
    throw new Error('Runtime 健康检查返回了不兼容的响应。')
  }
}

export function openRuntimeChannel(
  port: number,
  token: string,
  signal: AbortSignal,
  onDisconnect: () => void
): Promise<RuntimeReadyMessage> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(`ws://127.0.0.1:${port}/ws`, {
      headers: { Authorization: `Bearer ${token}` },
      followRedirects: false,
      agent: loopbackAgent,
      maxPayload: MAX_MESSAGE_BYTES
    })
    let ready = false

    const abort = () => {
      if (!ready) reject(signal.reason)
      if (socket.readyState === WebSocket.OPEN) socket.close(1000)
      else if (socket.readyState === WebSocket.CONNECTING) socket.terminate()
    }
    signal.addEventListener('abort', abort, { once: true })

    socket.once('message', (data, isBinary) => {
      try {
        const message: unknown = isBinary ? null : JSON.parse(data.toString())
        if (
          !isObject(message) || message.type !== 'runtime.ready' ||
          message.protocolVersion !== PROTOCOL_VERSION || typeof message.timestamp !== 'string' ||
          !Number.isFinite(Date.parse(message.timestamp))
        ) throw new Error('Invalid greeting')

        ready = true
        resolve({ type: 'runtime.ready', protocolVersion: PROTOCOL_VERSION, timestamp: message.timestamp })
      } catch {
        reject(new Error('Runtime 返回了无效的 WebSocket 消息。'))
        socket.close(1002)
      }
    })
    socket.on('error', () => {
      if (!ready) reject(new Error('Runtime WebSocket 连接失败。'))
    })
    socket.once('close', () => {
      signal.removeEventListener('abort', abort)
      if (!ready) reject(new Error('Runtime WebSocket 在就绪前关闭。'))
      else if (!signal.aborted) onDisconnect()
    })
  })
}
