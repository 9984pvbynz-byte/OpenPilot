import { closeSync, fstatSync, lstatSync, openSync, readSync } from 'node:fs'
import { isIP } from 'node:net'
import { join } from 'node:path'
import {
  MODEL_AGENT_ROLES, MODEL_CAPABILITY_NAMES, MODEL_LIMITS, MODEL_PROVIDER_IDS,
  type ModelCapabilities, type ModelChannel, type ModelMethod, type ModelRequestMap, type ModelResponseMap,
  type ModelResult
} from '../shared/model-contract'

type JsonRecord = Record<string, unknown>
function record(value: unknown): value is JsonRecord {
  if (typeof value !== 'object' || value === null) return false
  const prototype: unknown = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}
function keys(value: JsonRecord, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key))
}
function text(value: unknown, min: number, max: number): value is string {
  return typeof value === 'string' && !/[\uD800-\uDFFF\u0000-\u001F\u007F]/u.test(value) &&
    [...value].length >= min && [...value].length <= max && (min === 0 || value.trim().length > 0)
}
function uuid(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value)
}
function channelId(value: unknown): value is string | null { return value === null || uuid(value) }
function taskType(value: unknown): value is string { return typeof value === 'string' && /^[a-z][a-z0-9_-]{0,63}$/.test(value) }
function integer(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= min && value <= max
}
function capabilities(value: unknown): value is ModelCapabilities {
  return record(value) && keys(value, [...MODEL_CAPABILITY_NAMES, 'source']) && value.source === 'user' &&
    MODEL_CAPABILITY_NAMES.every((name) => typeof value[name] === 'boolean')
}
function inputCapabilities(value: unknown): boolean {
  return record(value) && keys(value, [...MODEL_CAPABILITY_NAMES, 'source']) &&
    (value.source === undefined || value.source === 'user') &&
    MODEL_CAPABILITY_NAMES.every((name) => value[name] === undefined || typeof value[name] === 'boolean')
}
// Never normalize aliases (hex/octal hosts, dot paths, escaped segments) into a trusted URL.
function privateHttpUrl(value: string): string | undefined {
  const match = /^http:\/\/([0-9.]+):([1-9][0-9]{0,4})(?:\/[a-zA-Z0-9_-]+)*\/?$/.exec(value)
  if (!match || isIP(match[1]) !== 4 || Number(match[2]) > 65535) return
  if (!/^(?:10\.|172\.(?:1[6-9]|2[0-9]|3[01])\.|192\.168\.)/.test(match[1])) return
  return value.replace(/\/$/, '')
}

function trustedPrivateHttpUrl(endpoint: string): boolean {
  const root = process.env.LOCALAPPDATA
  if (process.platform !== 'win32' || !root || !/^[a-z]:[\\/]/i.test(root)) return false
  try {
    const dir = join(root, 'OpenPilot')
    const file = join(dir, 'trusted-model-http.txt')
    // Only this local regular file, never a renderer-supplied path, device or junction.
    if (!lstatSync(dir).isDirectory() || !lstatSync(file).isFile()) return false
    const fd = openSync(file, 'r')
    try {
      const stat = fstatSync(fd)
      if (!stat.isFile() || stat.size < 1 || stat.size > 2048) return false
      const data = Buffer.alloc(stat.size + 1)
      if (readSync(fd, data, 0, data.length, 0) !== stat.size) return false
      // latin1 preserves non-ASCII bytes, which must never match an ASCII endpoint.
      return data.toString('latin1', 0, stat.size).replace(/^[\t-\r ]+|[\t-\r ]+$/g, '') === endpoint
    } finally { closeSync(fd) }
  } catch { return false }
}

function baseUrl(value: unknown, mode: 'request' | 'stored' = 'request'): value is string {
  if (!text(value, 1, 2048) || /[\s\\]/u.test(value)) return false
  // Revoked channels remain readable for credential removal and deletion. Never cache consent.
  const endpoint = privateHttpUrl(value)
  if (endpoint) return mode === 'stored' || trustedPrivateHttpUrl(endpoint)
  try {
    const authority = /^https?:\/\/([^/]+)/i.exec(value)?.[1]
    if (!authority || authority.includes('@')) return false
    const url = new URL(value)
    const loopback = url.hostname === 'localhost' || url.hostname === '[::1]' || isIP(url.hostname) === 4 && /^127\./.test(url.hostname)
    return (url.protocol === 'https:' || url.protocol === 'http:' && loopback) && Boolean(url.hostname) &&
      !url.hostname.includes('..') && !url.username && !url.password && !url.search && !url.hash && !value.includes('?') && !value.includes('#') &&
      (!url.port || Number(url.port) >= 1)
  } catch { return false }
}
const CONFIG_FIELDS = ['provider_id', 'model_id', 'display_name', 'base_url', 'model_capabilities', 'context_window', 'enabled'] as const
function configuration(value: unknown, partial: boolean): value is JsonRecord {
  return record(value) && keys(value, CONFIG_FIELDS) && (!partial || Object.keys(value).length > 0) &&
    (partial && value.provider_id === undefined || MODEL_PROVIDER_IDS.includes(value.provider_id as typeof MODEL_PROVIDER_IDS[number])) &&
    (partial && value.model_id === undefined || text(value.model_id, 1, 200)) &&
    (partial && value.display_name === undefined || text(value.display_name, 1, 200)) &&
    (partial && value.base_url === undefined || baseUrl(value.base_url)) &&
    (value.model_capabilities === undefined || inputCapabilities(value.model_capabilities)) &&
    (value.context_window === undefined || value.context_window === null || integer(value.context_window, 1, 20000000)) &&
    (value.enabled === undefined || typeof value.enabled === 'boolean')
}
function timeout(value: unknown): boolean {
  return value === undefined || integer(value, MODEL_LIMITS.minTimeoutMs, MODEL_LIMITS.maxTimeoutMs)
}

export function parseModelRequest<K extends ModelMethod>(method: K, value: unknown): ModelRequestMap[K] | null {
  if (['listModelProviders', 'listModelChannels', 'getModelRouting'].includes(method)) {
    return (value === undefined || record(value) && keys(value, [])) ? {} as ModelRequestMap[K] : null
  }
  if (!record(value)) return null
  let valid = false
  switch (method) {
    case 'createModelChannel': valid = configuration(value, false); break
    case 'updateModelChannel':
      valid = keys(value, ['channel_id', 'changes']) && uuid(value.channel_id) && configuration(value.changes, true); break
    case 'testModelChannel':
      valid = keys(value, ['channel_id', 'timeout_ms', 'probe']) && uuid(value.channel_id) && timeout(value.timeout_ms) &&
        (value.probe === undefined || value.probe === 'text' || value.probe === 'json'); break
    case 'listChannelModels':
      valid = keys(value, ['channel_id', 'timeout_ms']) && uuid(value.channel_id) && timeout(value.timeout_ms); break
    case 'setDefaultModel': valid = keys(value, ['channel_id']) && channelId(value.channel_id); break
    case 'assignAgentModel': valid = keys(value, ['role', 'channel_id']) && channelId(value.channel_id) &&
      MODEL_AGENT_ROLES.includes(value.role as typeof MODEL_AGENT_ROLES[number]); break
    case 'assignTaskModel': valid = keys(value, ['task_type', 'channel_id']) && channelId(value.channel_id) && taskType(value.task_type); break
    case 'setModelCredential': valid = keys(value, ['channel_id', 'api_key', 'expected_base_url', 'expected_provider_id']) && uuid(value.channel_id) &&
      (value.expected_base_url === undefined && value.expected_provider_id === undefined ||
        baseUrl(value.expected_base_url) && MODEL_PROVIDER_IDS.includes(value.expected_provider_id as typeof MODEL_PROVIDER_IDS[number])) &&
      text(value.api_key, 1, MODEL_LIMITS.maxApiKeyBytes) && Buffer.byteLength(value.api_key, 'utf8') <= MODEL_LIMITS.maxApiKeyBytes; break
    case 'deleteModelChannel': case 'deleteModelCredential': case 'getModelCredentialStatus':
      valid = keys(value, ['channel_id']) && uuid(value.channel_id); break
  }
  if (!valid) return null
  // Detach caller-owned objects before forwarding through the private transport.
  return JSON.parse(JSON.stringify(value)) as ModelRequestMap[K]
}

function timestamp(value: unknown): value is string {
  return text(value, 1, 64) && Number.isFinite(Date.parse(value))
}
function credentialReference(value: unknown): value is string | null {
  return value === null || typeof value === 'string' && value.startsWith('openpilot:model-channel:') &&
    uuid(value.slice('openpilot:model-channel:'.length))
}
function channel(value: unknown): value is ModelChannel {
  return record(value) && keys(value, ['id', ...CONFIG_FIELDS, 'api_key_reference', 'created_at', 'updated_at']) &&
    uuid(value.id) && MODEL_PROVIDER_IDS.includes(value.provider_id as typeof MODEL_PROVIDER_IDS[number]) &&
    text(value.model_id, 1, 200) && text(value.display_name, 1, 200) && baseUrl(value.base_url, 'stored') &&
    credentialReference(value.api_key_reference) && capabilities(value.model_capabilities) &&
    (value.context_window === null || integer(value.context_window, 1, 20000000)) &&
    typeof value.enabled === 'boolean' && timestamp(value.created_at) && timestamp(value.updated_at)
}
function routing(value: unknown): boolean {
  return record(value) && keys(value, ['default_channel_id', 'roles', 'task_types']) && channelId(value.default_channel_id) &&
    record(value.roles) && keys(value.roles, MODEL_AGENT_ROLES) && MODEL_AGENT_ROLES.every((role) => channelId((value.roles as JsonRecord)[role])) &&
    record(value.task_types) && Object.keys(value.task_types).length <= 256 &&
    Object.entries(value.task_types).every(([name, id]) => taskType(name) && uuid(id))
}
function usage(value: unknown): boolean {
  return value === undefined || value === null || record(value) && Object.keys(value).length <= 32 &&
    Object.entries(value).every(([name, count]) => /^[a-z][a-z_]{0,63}$/.test(name) &&
      !['api_key', 'api_key_reference', 'authorization', 'access_token', 'refresh_token', 'secret', 'token', 'password'].includes(name) &&
      (count === null || integer(count, 0, Number.MAX_SAFE_INTEGER)))
}

export function modelData<K extends ModelMethod>(method: K, value: unknown): value is ModelResponseMap[K] {
  if (!record(value)) return false
  switch (method) {
    case 'listModelProviders': return keys(value, ['providers']) && Array.isArray(value.providers) && value.providers.length <= MODEL_PROVIDER_IDS.length &&
      value.providers.every((provider) => record(provider) && keys(provider, ['id', 'display_name', 'status', 'adapter_capabilities']) &&
        MODEL_PROVIDER_IDS.includes(provider.id as typeof MODEL_PROVIDER_IDS[number]) && text(provider.display_name, 1, 200) &&
        ['planned', 'implemented_unverified'].includes(provider.status as string) && Array.isArray(provider.adapter_capabilities) &&
        provider.adapter_capabilities.length <= MODEL_CAPABILITY_NAMES.length &&
        provider.adapter_capabilities.every((name) => MODEL_CAPABILITY_NAMES.includes(name as typeof MODEL_CAPABILITY_NAMES[number])))
    case 'listModelChannels': return keys(value, ['channels']) && Array.isArray(value.channels) && value.channels.length <= 256 && value.channels.every(channel)
    case 'createModelChannel': case 'updateModelChannel': return channel(value)
    case 'deleteModelChannel': case 'setModelCredential': case 'deleteModelCredential': return keys(value, ['channel_id']) && uuid(value.channel_id)
    case 'getModelCredentialStatus': return keys(value, ['configured', 'storage']) && typeof value.configured === 'boolean' && value.storage === 'windows-credential-manager'
    case 'getModelRouting': case 'setDefaultModel': case 'assignAgentModel': case 'assignTaskModel': return routing(value)
    case 'listChannelModels': return keys(value, ['models']) && Array.isArray(value.models) && value.models.length <= 2048 &&
      value.models.every((model) => record(model) && keys(model, ['id', 'display_name']) && text(model.id, 1, 200) &&
        (model.display_name === undefined || text(model.display_name, 1, 200)))
    case 'testModelChannel': return keys(value, ['channel_id', 'probe', 'verified', 'adapter_status', 'model_id', 'usage']) &&
      (value.probe === undefined || value.probe === 'text' || value.probe === 'json') &&
      uuid(value.channel_id) && typeof value.verified === 'boolean' && value.adapter_status === 'implemented_unverified' &&
      text(value.model_id, 1, 200) && usage(value.usage)
  }
}

export function modelFailure(requestId: string, code: string, message: string): ModelResult<never> {
  return { request_id: requestId, status: 'error', data: null, error: { code, message } }
}

export function parseModelResponse<K extends ModelMethod>(method: K, value: unknown, requestId: string,
  httpStatus: number, options: ModelRequestMap[K]): ModelResult<ModelResponseMap[K]> | null {
  if (!record(value) || !keys(value, ['request_id', 'status', 'data', 'error']) || value.request_id !== requestId) return null
  if (httpStatus >= 200 && httpStatus < 300 && value.status === 'ok' && value.error === null && modelData(method, value.data)) {
    const data = value.data as ModelResponseMap[K]
    // Older runtimes only tested text. Never accept their reply as JSON evidence.
    if (method === 'testModelChannel' && record(data) &&
        ('probe' in data ? data.probe ?? 'text' : 'text') !==
        ('probe' in options ? options.probe ?? 'text' : 'text')) return null
    if ('channel_id' in options && options.channel_id !== null && record(data) && 'channel_id' in data && data.channel_id !== options.channel_id) return null
    if (method === 'updateModelChannel' && 'channel_id' in options && (!record(data) || !('id' in data) || data.id !== options.channel_id)) return null
    if (method === 'setDefaultModel' && 'channel_id' in options && record(data) &&
        (!('default_channel_id' in data) || data.default_channel_id !== options.channel_id)) return null
    if (method === 'assignAgentModel' && 'role' in options && record(data) &&
        (!('roles' in data) || !record(data.roles) || data.roles[options.role] !== options.channel_id)) return null
    if (method === 'assignTaskModel' && 'task_type' in options && record(data) &&
        (!('task_types' in data) || !record(data.task_types) || (data.task_types[options.task_type] ?? null) !== options.channel_id)) return null
    return { request_id: requestId, status: 'ok', data, error: null }
  }
  if (httpStatus >= 400 && httpStatus < 600 && value.status === 'error' && value.data === null && record(value.error) &&
      keys(value.error, ['code', 'message', 'retry_after_seconds']) && typeof value.error.code === 'string' &&
      /^[A-Z][A-Z0-9_]{0,63}$/.test(value.error.code) && typeof value.error.message === 'string' &&
      (value.error.retry_after_seconds === undefined || typeof value.error.retry_after_seconds === 'number' &&
        Number.isFinite(value.error.retry_after_seconds) && value.error.retry_after_seconds >= 0 && value.error.retry_after_seconds <= 86400)) {
    // Never forward provider/SDK error text: it may contain the submitted credential.
    return { request_id: requestId, status: 'error', data: null, error: {
      code: value.error.code,
      message: '模型请求未能完成，请检查渠道配置、凭据状态或稍后重试。',
      ...(value.error.retry_after_seconds === undefined ? {} : { retry_after_seconds: value.error.retry_after_seconds })
    } }
  }
  return null
}
