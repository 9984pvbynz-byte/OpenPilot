import { Agent, get, request } from 'node:http'
import WebSocket from 'ws'
import {
  DESKTOP_LIMITS, type DesktopActionData, type DesktopCapabilitiesData, type DesktopControlOptions, type DesktopInspectOptions,
  type DesktopInvokeOptions, type DesktopListOptions, type DesktopResult, type DesktopSetValueOptions,
  type DesktopVerificationStatus
} from '../shared/desktop-contract'
import { PROTOCOL_VERSION, type RuntimeReadyMessage } from '../shared/runtime-contract'
import { actionData, capabilitiesData, inspectData, listData, parseDesktopResponse, verifiedActionMatches } from './desktop-validation'

// This non-global agent never consults system or environment proxy settings.
const loopbackAgent = new Agent({ keepAlive: false })
const MAX_MESSAGE_BYTES = 8 * 1024
const MAX_DESKTOP_RESPONSE_BYTES = 2 * 1024 * 1024
const DESKTOP_HTTP_GRACE_MS = 1_000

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

export function desktopFailure(requestId: string, code: string, message: string, workMayContinue = false,
  verificationStatus?: DesktopVerificationStatus): DesktopResult<never> {
  return { request_id: requestId, status: 'error', data: null,
    error: { code, message, work_may_continue: workMayContinue,
      ...(verificationStatus ? { verification_status: verificationStatus } : {}) } }
}

export function listDesktopWindows(
  port: number, token: string, lifetime: AbortSignal, requestId: string, options: DesktopListOptions
) {
  return postDesktop(port, token, lifetime, requestId, '/v1/desktop/windows/list', options, listData)
}

export function inspectDesktopWindow(
  port: number, token: string, lifetime: AbortSignal, requestId: string, options: DesktopInspectOptions
) {
  return postDesktop(port, token, lifetime, requestId, '/v1/desktop/inspect', options, inspectData)
}

export function getDesktopControlCapabilities(
  port: number, token: string, lifetime: AbortSignal, requestId: string, options: DesktopControlOptions
) {
  return postDesktop(port, token, lifetime, requestId, '/v1/desktop/control/capabilities', options,
    (value): value is DesktopCapabilitiesData => capabilitiesData(value) &&
      value.window.hwnd === options.target.hwnd && value.window.pid === options.target.pid &&
      JSON.stringify(value.control.runtime_id) === JSON.stringify(options.control.runtime_id))
}

export function invokeDesktopControl(
  port: number, token: string, lifetime: AbortSignal, requestId: string, options: DesktopInvokeOptions
) {
  return postDesktop(port, token, lifetime, requestId, '/v1/desktop/control/invoke', options,
    (value): value is DesktopActionData => actionData(value) && value.operation === 'invoke' && verifiedActionMatches(value, options), true)
}

export function setDesktopControlValue(
  port: number, token: string, lifetime: AbortSignal, requestId: string, options: DesktopSetValueOptions
) {
  return postDesktop(port, token, lifetime, requestId, '/v1/desktop/control/set-value', options,
    (value): value is DesktopActionData => actionData(value) && value.operation === 'set-value' && verifiedActionMatches(value, options), true)
}

async function postDesktop<T>(
  port: number, token: string, lifetime: AbortSignal, requestId: string,
  path: '/v1/desktop/windows/list' | '/v1/desktop/inspect' | '/v1/desktop/control/capabilities' |
    '/v1/desktop/control/invoke' | '/v1/desktop/control/set-value',
  options: DesktopListOptions | DesktopInspectOptions | DesktopControlOptions,
  dataValid: (value: unknown) => value is T, operation = false
): Promise<DesktopResult<T>> {
  if (lifetime.aborted) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。', false,
    operation ? 'FAILED' : undefined)
  // Let Runtime report its own wait deadline before timing out at the HTTP layer.
  const deadline = AbortSignal.timeout((options.timeout_ms ?? DESKTOP_LIMITS.defaultTimeoutMs) + DESKTOP_HTTP_GRACE_MS)
  const signal = AbortSignal.any([lifetime, deadline])
  const body = JSON.stringify({ ...options, request_id: requestId })
  const invalid = () => desktopFailure(requestId, 'INVALID_RUNTIME_RESPONSE', 'Runtime 返回了无效的桌面控件响应。', true,
    operation ? 'UNKNOWN' : undefined)

  try {
    return await new Promise<DesktopResult<T>>((resolve, reject) => {
      const outgoing = request({
        hostname: '127.0.0.1', port, path, method: 'POST', agent: loopbackAgent, signal,
        headers: {
          Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body)
        }
      }, (response) => {
        response.on('error', reject)
        const status = response.statusCode ?? 0
        if (status < 200 || status >= 600 || (status >= 300 && status < 400)) {
          resolve(invalid())
          response.destroy()
          return
        }
        let bytes = 0
        const chunks: Buffer[] = []
        response.on('data', (chunk: Buffer) => {
          bytes += chunk.length
          if (bytes > MAX_DESKTOP_RESPONSE_BYTES) {
            resolve(invalid())
            response.destroy()
            return
          }
          chunks.push(chunk)
        })
        response.on('end', () => {
          try {
            const value: unknown = JSON.parse(Buffer.concat(chunks, bytes).toString('utf8'))
            resolve(parseDesktopResponse(value, requestId, status, dataValid, operation) ?? invalid())
          } catch {
            resolve(invalid())
          }
        })
      })
      outgoing.on('error', reject)
      outgoing.end(body)
    })
  } catch {
    if (deadline.aborted) return desktopFailure(requestId, 'TRANSPORT_TIMEOUT', '等待 Runtime 响应超时。', true,
      operation ? 'UNKNOWN' : undefined)
    if (lifetime.aborted) return desktopFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 连接已关闭。', true,
      operation ? 'UNKNOWN' : undefined)
    return desktopFailure(requestId, 'TRANSPORT_ERROR', '无法完成对 Runtime 的请求。', true,
      operation ? 'UNKNOWN' : undefined)
  }
}
