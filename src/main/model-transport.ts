import { Agent, request } from 'node:http'
import { MODEL_LIMITS, type ModelMethod, type ModelRequestMap, type ModelResponseMap, type ModelResult } from '../shared/model-contract'
import { modelFailure, parseModelResponse } from './model-validation'

// Explicit direct loopback traffic must never consult environment/system proxies.
const loopbackAgent = new Agent({ keepAlive: false })
const ROUTES: Record<ModelMethod, string> = {
  listModelProviders: '/v1/models/providers/list', listModelChannels: '/v1/models/channels/list',
  createModelChannel: '/v1/models/channels/create', updateModelChannel: '/v1/models/channels/update',
  deleteModelChannel: '/v1/models/channels/delete', testModelChannel: '/v1/models/channels/test',
  listChannelModels: '/v1/models/models/list', getModelRouting: '/v1/models/routing/get',
  setDefaultModel: '/v1/models/routing/default', assignAgentModel: '/v1/models/routing/role',
  assignTaskModel: '/v1/models/routing/task', setModelCredential: '/v1/models/credentials/set',
  deleteModelCredential: '/v1/models/credentials/delete', getModelCredentialStatus: '/v1/models/credentials/status'
}

export async function sendModelRequest<K extends ModelMethod>(port: number, token: string, lifetime: AbortSignal,
  requestId: string, method: K, options: ModelRequestMap[K]): Promise<ModelResult<ModelResponseMap[K]>> {
  if (lifetime.aborted) return modelFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 尚未连接。')
  const body = JSON.stringify({ ...options, request_id: requestId })
  if (Buffer.byteLength(body) > MODEL_LIMITS.maxRequestBytes) return modelFailure(requestId, 'INVALID_REQUEST', '模型请求超过允许大小。')
  const timeoutMs = 'timeout_ms' in options && typeof options.timeout_ms === 'number' ? options.timeout_ms : MODEL_LIMITS.defaultTimeoutMs
  const deadline = AbortSignal.timeout(timeoutMs + MODEL_LIMITS.httpGraceMs)
  const signal = AbortSignal.any([lifetime, deadline])
  const invalid = () => modelFailure(requestId, 'INVALID_RUNTIME_RESPONSE', 'Runtime 返回了无效的模型响应。')
  try {
    return await new Promise<ModelResult<ModelResponseMap[K]>>((resolve, reject) => {
      const outgoing = request({ hostname: '127.0.0.1', port, path: ROUTES[method], method: 'POST', agent: loopbackAgent, signal,
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) }
      }, (response) => {
        response.on('error', reject)
        const status = response.statusCode ?? 0
        if (status < 200 || status >= 600 || status >= 300 && status < 400) {
          resolve(invalid()); response.destroy(); return
        }
        let bytes = 0
        const chunks: Buffer[] = []
        response.on('data', (chunk: Buffer) => {
          bytes += chunk.length
          if (bytes > MODEL_LIMITS.maxResponseBytes) { resolve(invalid()); response.destroy(); return }
          chunks.push(chunk)
        })
        response.on('end', () => {
          try { resolve(parseModelResponse(method, JSON.parse(Buffer.concat(chunks, bytes).toString('utf8')), requestId, status, options) ?? invalid()) }
          catch { resolve(invalid()) }
        })
      })
      outgoing.on('error', reject)
      outgoing.end(body)
    })
  } catch {
    if (lifetime.aborted) return modelFailure(requestId, 'RUNTIME_UNAVAILABLE', 'Runtime 连接已关闭。')
    if (deadline.aborted) return modelFailure(requestId, 'TRANSPORT_TIMEOUT', '等待模型请求响应超时，未自动重试。')
    return modelFailure(requestId, 'TRANSPORT_ERROR', '无法完成模型请求。')
  }
}
