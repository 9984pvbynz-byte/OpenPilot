import { once } from 'node:events'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, test, vi } from 'vitest'
import { modelData, parseModelRequest, parseModelResponse } from '../src/main/model-validation'
import { sendModelRequest } from '../src/main/model-transport'
import * as modelTransport from '../src/main/model-transport'
import { RuntimeSupervisor } from '../src/main/runtime-supervisor'
import type { ModelMethod, ModelRequestMap, ModelResponseMap } from '../src/shared/model-contract'

const requestId = '5741ef97-7e47-4717-b967-243ae9365de3'
const channelId = '39ce5408-85f3-4ac6-a817-7248f7015b9c'
const sessionToken = 'fixture-session-token'
const fixtureSecret = 'fixture-write-only-key'
const config = { provider_id: 'openai-compatible' as const, model_id: 'fixture-model', display_name: 'Original fixture', base_url: 'https://example.com/v1' }
const channel = { ...config, id: channelId, api_key_reference: `openpilot:model-channel:${channelId}`,
  model_capabilities: { text_generation: false, tool_calling: false, structured_output: false, vision: false, streaming: false, source: 'user' as const },
  context_window: null, enabled: true, created_at: '2026-12-11T12:00:00Z', updated_at: '2026-12-11T12:00:00Z' }
const routing = { default_channel_id: channelId, roles: { main: channelId, planning: null, execution: null, verification: null }, task_types: { writing: channelId } }
const inputs: ModelRequestMap = {
  listModelProviders: {}, listModelChannels: {}, createModelChannel: config,
  updateModelChannel: { channel_id: channelId, changes: { display_name: 'Changed' } },
  deleteModelChannel: { channel_id: channelId }, testModelChannel: { channel_id: channelId, timeout_ms: 1000 },
  listChannelModels: { channel_id: channelId }, getModelRouting: {}, setDefaultModel: { channel_id: channelId },
  assignAgentModel: { role: 'main', channel_id: channelId }, assignTaskModel: { task_type: 'writing', channel_id: channelId },
  setModelCredential: { channel_id: channelId, api_key: fixtureSecret }, deleteModelCredential: { channel_id: channelId },
  getModelCredentialStatus: { channel_id: channelId }
}
const outputs: ModelResponseMap = {
  listModelProviders: { providers: [{ id: 'openai-compatible', display_name: 'OpenAI compatible', status: 'implemented_unverified', adapter_capabilities: ['text_generation'] }] },
  listModelChannels: { channels: [channel] }, createModelChannel: channel, updateModelChannel: { ...channel, display_name: 'Changed' },
  deleteModelChannel: { channel_id: channelId },
  testModelChannel: { channel_id: channelId, verified: true, adapter_status: 'implemented_unverified', model_id: 'fixture-model', usage: { input_tokens: 1, output_tokens: 2 } },
  listChannelModels: { models: [{ id: 'fixture-model', display_name: 'Original fixture' }] }, getModelRouting: routing,
  setDefaultModel: routing, assignAgentModel: routing, assignTaskModel: routing,
  setModelCredential: { channel_id: channelId }, deleteModelCredential: { channel_id: channelId },
  getModelCredentialStatus: { configured: true, storage: 'windows-credential-manager' }
}
const routes: Record<ModelMethod, string> = {
  listModelProviders: 'providers/list', listModelChannels: 'channels/list', createModelChannel: 'channels/create',
  updateModelChannel: 'channels/update', deleteModelChannel: 'channels/delete', testModelChannel: 'channels/test',
  listChannelModels: 'models/list', getModelRouting: 'routing/get', setDefaultModel: 'routing/default',
  assignAgentModel: 'routing/role', assignTaskModel: 'routing/task', setModelCredential: 'credentials/set',
  deleteModelCredential: 'credentials/delete', getModelCredentialStatus: 'credentials/status'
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
    server.close(); server.closeAllConnections()
    await closed
  })
  return { port: (server.address() as AddressInfo).port, signal }
}
afterEach(async () => { await Promise.all(cleanups.splice(0).map((cleanup) => cleanup())) })

test('every fixed model method admits its documented bounded request and returns a detached copy', () => {
  for (const method of Object.keys(inputs) as ModelMethod[]) expect(parseModelRequest(method, inputs[method])).toEqual(inputs[method])
  const parsed = parseModelRequest('createModelChannel', config)
  expect(parsed).not.toBe(config)
  expect(parseModelRequest('createModelChannel', { ...config, model_capabilities: { vision: true } }))
    .toMatchObject({ model_capabilities: { vision: true } })
  expect(parseModelRequest('updateModelChannel', { channel_id: channelId, changes: { context_window: null } })).not.toBeNull()
})

test('the native prompt must supply a complete endpoint binding or none for legacy callers', () => {
  const bound = { ...inputs.setModelCredential, expected_provider_id: config.provider_id, expected_base_url: config.base_url }
  expect(parseModelRequest('setModelCredential', bound)).toEqual(bound)
  expect(parseModelRequest('setModelCredential', { ...bound, expected_provider_id: undefined })).toBeNull()
  expect(parseModelRequest('setModelCredential', { ...bound, expected_base_url: 'http://example.com' })).toBeNull()
})

test('only a matching fixed probe can establish JSON verification', () => {
  const json = { channel_id: channelId, probe: 'json' as const }
  expect(parseModelRequest('testModelChannel', json)).toEqual(json)
  expect(parseModelRequest('listChannelModels', json)).toBeNull()
  expect(parseModelRequest('testModelChannel', { ...json, probe: 'custom' })).toBeNull()
  expect(parseModelRequest('testModelChannel', { ...json, messages: [] })).toBeNull()
  const reply = (probe?: string) => parseModelResponse('testModelChannel', {
    request_id: requestId, status: 'ok', error: null, data: { ...outputs.testModelChannel, probe },
  }, requestId, 200, json)
  expect(reply()).toBeNull()
  expect(reply('text')).toBeNull()
  expect(reply('custom')).toBeNull()
  expect(reply('json')).toMatchObject({ status: 'ok', data: { verified: true, probe: 'json' } })
})

test('provider configuration cannot set secret references or accept API keys and arbitrary fields', () => {
  for (const field of ['api_key', 'api_key_reference', 'authorization', 'id', 'created_at', 'command', 'port']) {
    expect(parseModelRequest('createModelChannel', { ...config, [field]: fixtureSecret })).toBeNull()
    expect(parseModelRequest('updateModelChannel', { channel_id: channelId, changes: { [field]: fixtureSecret } })).toBeNull()
  }
  for (const configChange of [{ provider_id: 'unknown' }, { model_id: '' }, { display_name: ' ' }, { context_window: true },
    { context_window: 20000001 }, { model_capabilities: { source: 'detected' } }, { model_capabilities: { vision: 'true' } },
    { model_capabilities: { function_calling: true } }, { model_id: '\ud800' }, { display_name: 'x\0y' }, { base_url: null }]) {
    expect(parseModelRequest('createModelChannel', { ...config, ...configChange })).toBeNull()
  }
})

test('model endpoints require HTTPS or loopback HTTP without credentials, queries, fragments or ambiguous backslashes', () => {
  for (const base_url of ['https://example.com/v1', 'http://localhost:11434/v1', 'http://127.0.0.1:1234', 'http://[::1]:11434/v1']) {
    expect(parseModelRequest('createModelChannel', { ...config, base_url })).not.toBeNull()
  }
  for (const base_url of ['http://example.com/v1', 'https://user:secret@example.com', 'https://example.com?api_key=x',
    'http://127.untrusted.example/v1',
    'https://example.com#fragment', 'https://example.com?', 'https://example.com\\path', 'https://example.com/space here',
    'https://@example.com', 'https:/example.com', 'https:///example.com', 'https://example..com',
    'file:///etc/passwd', 'https://example.com:0', 'javascript:alert(1)']) {
    expect(parseModelRequest('createModelChannel', { ...config, base_url })).toBeNull()
  }
})

test('stored private HTTP channels remain readable for cleanup but only with unambiguous RFC1918 URLs', () => {
  const readable = (base_url: string) => modelData('listModelChannels', { channels: [{ ...channel, base_url }] })
  for (const url of ['http://10.0.0.1:80', 'http://172.16.0.1:1/v1', 'http://172.31.2.3:65535', 'http://192.168.1.2:1234/my-api/v1']) {
    expect(readable(url), url).toBe(true)
  }
  for (const url of ['http://172.15.1.1:80', 'http://172.32.1.1:80', 'http://192.169.1.2:80', 'http://10.1.2.3',
    'http://10.1.2.3:0', 'http://10.1.2.3:65536', 'http://10.1.2.3:080', 'http://010.1.2.3:80', 'http://10.1.2.3:80/v1/..',
    'http://10.1.2.3:80/%76%31', 'http://10.1.2.3:80//v1', 'http://10.1.2.3:80/?q=x', 'http://user@10.1.2.3:80']) {
    expect(readable(url), url).toBe(false)
  }
})

test.runIf(process.platform === 'win32')('one local HTTP exception is checked on each edit and credential binding', async () => {
  const root = await mkdtemp(join(tmpdir(), 'openpilot-model-trust-'))
  const dir = join(root, 'OpenPilot')
  const file = join(dir, 'trusted-model-http.txt')
  const base_url = 'http://10.22.33.44:8080/my-api/v1'
  const create = (url: string) => parseModelRequest('createModelChannel', { ...config, base_url: url })
  const update = () => parseModelRequest('updateModelChannel', { channel_id: channelId, changes: { base_url } })
  const bind = () => parseModelRequest('setModelCredential', {
    ...inputs.setModelCredential, expected_provider_id: config.provider_id, expected_base_url: base_url
  })
  vi.stubEnv('LOCALAPPDATA', root)
  try {
    expect(create(base_url)).toBeNull()
    await mkdir(dir)
    await writeFile(file, '\t' + base_url + '\r\n')
    expect(create(base_url + '/')).not.toBeNull()
    expect(update()).not.toBeNull()
    expect(bind()).not.toBeNull()
    for (const url of [base_url.replace('.44', '.45'), base_url.replace('8080', '8081'), base_url.replace('v1', 'V1'),
      base_url + '/other', base_url + '?x', base_url + '/../v1', base_url + '//']) {
      expect(create(url), url).toBeNull()
    }
    await rm(file)
    expect(update()).toBeNull()
    expect(bind()).toBeNull()
    expect(parseModelRequest('deleteModelCredential', { channel_id: channelId })).not.toBeNull()
    for (const content of [base_url + '/', base_url + '\n' + base_url, base_url.padEnd(2049), '\ufeff' + base_url]) {
      await writeFile(file, content)
      expect(create(base_url)).toBeNull()
    }
  } finally {
    vi.unstubAllEnvs()
    await rm(root, { recursive: true, force: true })
  }
})

test('routing, IDs and connection deadlines only accept defined values', () => {
  expect(parseModelRequest('setDefaultModel', { channel_id: null })).not.toBeNull()
  expect(parseModelRequest('assignTaskModel', { task_type: 'image_analysis-v2', channel_id: null })).not.toBeNull()
  for (const channel_id of ['', channelId.toUpperCase(), 'not-a-uuid', 1, true]) {
    expect(parseModelRequest('deleteModelChannel', { channel_id })).toBeNull()
  }
  for (const timeout_ms of [999, 120001, 1234.5, '1000', true]) {
    expect(parseModelRequest('testModelChannel', { channel_id: channelId, timeout_ms })).toBeNull()
  }
  expect(parseModelRequest('assignAgentModel', { role: 'admin', channel_id: channelId })).toBeNull()
  for (const task_type of ['../exec', '__proto__', 'with space', 'a'.repeat(65)]) {
    expect(parseModelRequest('assignTaskModel', { task_type, channel_id: channelId })).toBeNull()
  }
  expect(parseModelRequest('listModelProviders', { request_id: requestId })).toBeNull()
})

test('write-only credentials enforce UTF-8 bytes and reject malformed Unicode/control characters', () => {
  expect(parseModelRequest('setModelCredential', { channel_id: channelId, api_key: 'x'.repeat(2048) })).not.toBeNull()
  expect(parseModelRequest('setModelCredential', { channel_id: channelId, api_key: '界'.repeat(682) })).not.toBeNull()
  for (const api_key of ['', 'x'.repeat(2049), '界'.repeat(683), '\ud800', 'a\0b', 'a\nb', null, true]) {
    expect(parseModelRequest('setModelCredential', { channel_id: channelId, api_key })).toBeNull()
  }
})

test('all fourteen model routes use private bearer headers and matching Main-generated request IDs', async () => {
  const received: unknown[] = []
  const { port, signal } = await fakeRuntime((req, res) => {
    let body = ''
    req.setEncoding('utf8').on('data', (chunk) => { body += chunk }).on('end', () => {
      const payload = JSON.parse(body)
      const method = (Object.keys(routes) as ModelMethod[]).find((key) => req.url === `/v1/models/${routes[key]}`)!
      received.push({ method: req.method, path: req.url, bearer: req.headers.authorization, payload })
      res.end(JSON.stringify({ request_id: payload.request_id, status: 'ok', data: outputs[method], error: null }))
    })
  })
  for (const method of Object.keys(inputs) as ModelMethod[]) {
    await expect(sendModelRequest(port, sessionToken, signal.signal, requestId, method, inputs[method]))
      .resolves.toEqual({ request_id: requestId, status: 'ok', data: outputs[method], error: null })
  }
  expect(received).toEqual((Object.keys(inputs) as ModelMethod[]).map((method) => ({ method: 'POST', path: `/v1/models/${routes[method]}`,
    bearer: `Bearer ${sessionToken}`, payload: { ...inputs[method], request_id: requestId } })))
})

test('response parsers reject credential leaks and unknown nested fields', () => {
  for (const method of Object.keys(outputs) as ModelMethod[]) expect(modelData(method, outputs[method])).toBe(true)
  for (const data of [{ ...channel, api_key: fixtureSecret }, { ...channel, api_key_reference: fixtureSecret },
    { ...channel, api_key_reference: 'openpilot:model-channel:not-a-uuid' },
    { ...channel, model_capabilities: { ...channel.model_capabilities, api_key: fixtureSecret } }]) {
    expect(modelData('createModelChannel', data)).toBe(false)
  }
  expect(modelData('getModelCredentialStatus', { configured: true, storage: 'windows-credential-manager', api_key: fixtureSecret })).toBe(false)
  expect(modelData('testModelChannel', { ...outputs.testModelChannel, usage: { secret: fixtureSecret } })).toBe(false)
  expect(modelData('listModelProviders', { providers: [{ ...outputs.listModelProviders.providers[0], status: 'verified' }] })).toBe(false)
})

test('public errors retain safe codes and retry hints while dropping upstream secret-bearing messages', () => {
  const response = parseModelResponse('testModelChannel', { request_id: requestId, status: 'error', data: null,
    error: { code: 'MODEL_RATE_LIMITED', message: `Upstream echoed ${fixtureSecret}`, retry_after_seconds: 12.5 } },
  requestId, 429, inputs.testModelChannel)
  expect(response).toMatchObject({ error: { code: 'MODEL_RATE_LIMITED', retry_after_seconds: 12.5 } })
  expect(JSON.stringify(response)).not.toContain(fixtureSecret)
  for (const error of [{ code: 'Unsafe-code', message: fixtureSecret }, { code: 'MODEL_TIMEOUT', message: '', api_key: fixtureSecret },
    { code: 'MODEL_TIMEOUT', message: '', retry_after_seconds: -1 }, { code: 'MODEL_TIMEOUT', message: '', retry_after_seconds: Infinity }]) {
    expect(parseModelResponse('testModelChannel', { request_id: requestId, status: 'error', data: null, error }, requestId, 502, inputs.testModelChannel)).toBeNull()
  }
})

test('response IDs and returned channel identities must match the outstanding request', () => {
  expect(parseModelResponse('setModelCredential', { request_id: 'unrelated', status: 'ok', data: { channel_id: channelId }, error: null }, requestId, 200, inputs.setModelCredential)).toBeNull()
  expect(parseModelResponse('deleteModelChannel', { request_id: requestId, status: 'ok', data: { channel_id: requestId }, error: null }, requestId, 200, inputs.deleteModelChannel)).toBeNull()
  expect(parseModelResponse('updateModelChannel', { request_id: requestId, status: 'ok', data: { ...channel, id: requestId }, error: null }, requestId, 200, inputs.updateModelChannel)).toBeNull()
  expect(parseModelResponse('setDefaultModel', { request_id: requestId, status: 'ok', data: { ...routing, default_channel_id: null }, error: null }, requestId, 200, inputs.setDefaultModel)).toBeNull()
  expect(parseModelResponse('assignAgentModel', { request_id: requestId, status: 'ok', data: routing, error: null }, requestId, 200, { role: 'main', channel_id: null })).toBeNull()
  expect(parseModelResponse('assignTaskModel', { request_id: requestId, status: 'ok', data: routing, error: null }, requestId, 200, { task_type: 'writing', channel_id: null })).toBeNull()
})

test('HTTP redirects cannot forward session authentication or write-only credentials to another host', async () => {
  let calls = 0
  const destination = await fakeRuntime((_req, res) => { calls++; res.end() })
  const initial = await fakeRuntime((_req, res) => res.writeHead(307, { Location: `http://127.0.0.1:${destination.port}/` }).end())
  await expect(sendModelRequest(initial.port, sessionToken, initial.signal.signal, requestId, 'setModelCredential', inputs.setModelCredential))
    .resolves.toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  expect(calls).toBe(0)
})

test('oversized responses and malformed JSON return fixed errors without reflecting provider content', async () => {
  const oversized = await fakeRuntime((_req, res) => res.end('x'.repeat(1024 * 1024 + 1)))
  await expect(sendModelRequest(oversized.port, sessionToken, oversized.signal.signal, requestId, 'listModelProviders', {}))
    .resolves.toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  const malformed = await fakeRuntime((_req, res) => res.end(`broken-json-${fixtureSecret}`))
  const result = await sendModelRequest(malformed.port, sessionToken, malformed.signal.signal, requestId, 'listModelProviders', {})
  expect(result).toMatchObject({ error: { code: 'INVALID_RUNTIME_RESPONSE' } })
  expect(JSON.stringify(result)).not.toContain(fixtureSecret)
})

test('oversized request bodies are rejected before network access', async () => {
  const result = await sendModelRequest(1, sessionToken, new AbortController().signal, requestId, 'setModelCredential',
    { channel_id: channelId, api_key: 'x'.repeat(65536) })
  expect(result).toMatchObject({ error: { code: 'INVALID_REQUEST' } })
})

test('model timeout performs one request and never retries a potentially billable provider test', async () => {
  let calls = 0
  const { port, signal } = await fakeRuntime(() => { calls++ })
  await expect(sendModelRequest(port, sessionToken, signal.signal, requestId, 'testModelChannel', inputs.testModelChannel))
    .resolves.toMatchObject({ error: { code: 'TRANSPORT_TIMEOUT' } })
  expect(calls).toBe(1)
})

test('runtime shutdown cancels waiting for model HTTP without retrying or logging input secrets', async () => {
  let accepted!: () => void
  const received = new Promise<void>((resolve) => { accepted = resolve })
  let calls = 0
  const { port, signal } = await fakeRuntime(() => { calls++; accepted() })
  const result = sendModelRequest(port, sessionToken, signal.signal, requestId, 'setModelCredential', inputs.setModelCredential)
  await received
  signal.abort()
  expect(await result).toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE' } })
  expect(calls).toBe(1)
})

test('Main validates every model request before checking the private runtime connection', async () => {
  const supervisor = new RuntimeSupervisor('unused', () => {})
  await expect(supervisor.createModelChannel({ ...config, api_key: fixtureSecret })).resolves.toMatchObject({ error: { code: 'INVALID_REQUEST' } })
  await expect(supervisor.setModelCredential({ channel_id: channelId, api_key: '\ud800' })).resolves.toMatchObject({ error: { code: 'CREDENTIAL_INPUT_REQUIRES_MAIN' } })
  await expect(supervisor.listModelProviders({})).resolves.toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE' } })
  await expect(supervisor.getModelCredentialStatus({ channel_id: channelId })).resolves.toMatchObject({ error: { code: 'RUNTIME_UNAVAILABLE' } })
})

test('Renderer credential input fails closed before any HTTP transport even when Runtime is connected', async () => {
  const transport = vi.spyOn(modelTransport, 'sendModelRequest')
  const supervisor = new RuntimeSupervisor('unused', () => {})
  Object.assign(supervisor, { runtimePort: 1234, snapshot: { ...supervisor.getSnapshot(), status: 'connected' } })
  try {
    await expect(supervisor.setModelCredential({ channel_id: channelId, api_key: fixtureSecret })).resolves.toMatchObject({ error: { code: 'CREDENTIAL_INPUT_REQUIRES_MAIN' } })
    expect(transport).not.toHaveBeenCalled()
  } finally { transport.mockRestore() }
})
