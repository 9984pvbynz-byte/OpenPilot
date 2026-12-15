import { randomUUID } from 'node:crypto'
import { afterEach, expect, test, vi } from 'vitest'
import * as native from '../src/main/model-credential-prompt'
import * as transport from '../src/main/model-transport'
import { RuntimeSupervisor } from '../src/main/runtime-supervisor'
import type { ModelChannel } from '../src/shared/model-contract'

const identity = { channel_id: randomUUID() }
const owner = Buffer.from([1, 0, 0, 0])
const channel: ModelChannel = {
  id: identity.channel_id, provider_id: 'openai-compatible', base_url: 'https://example.com/v1',
  display_name: 'Example', model_id: 'test', api_key_reference: null, context_window: null,
  model_capabilities: { text_generation: true, tool_calling: false, structured_output: false,
    vision: false, streaming: false, source: 'user' },
  enabled: true, created_at: new Date().toISOString(), updated_at: new Date().toISOString()
}
function fixture() {
  vi.stubEnv('OPENPILOT_PYTHON', process.execPath)
  const supervisor = new RuntimeSupervisor('unused', () => {})
  Object.assign(supervisor, { runtimePort: 1234, snapshot: { ...supervisor.getSnapshot(), status: 'connected' } })
  const read = vi.spyOn(native, 'readModelCredential').mockResolvedValue({ status: 'cancelled' })
  const send = vi.spyOn(transport, 'sendModelRequest')
    .mockResolvedValueOnce({ request_id: randomUUID(), status: 'ok', data: { channels: [channel] }, error: null })
    .mockResolvedValue({ request_id: randomUUID(), status: 'ok', data: identity, error: null })
  return { supervisor, read, send }
}
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllEnvs() })

test('the renderer can request only a channel ID, never supply a secret, endpoint or native command', async () => {
  const { supervisor, read, send } = fixture()
  for (const extra of [{ api_key: randomUUID() }, { base_url: channel.base_url }, { command: 'anything' }, { channel_id: null }]) {
    await expect(supervisor.promptModelCredential({ ...identity, ...extra }, owner))
      .resolves.toMatchObject({ error: { code: 'INVALID_REQUEST' } })
  }
  expect(send).not.toHaveBeenCalled()
  await expect(supervisor.promptModelCredential({ channel_id: randomUUID() }, owner))
    .resolves.toMatchObject({ error: { code: 'CHANNEL_NOT_FOUND' } })
  expect(read).not.toHaveBeenCalled()
})

test('the private write pins both displayed endpoint fields and returns only its channel ID', async () => {
  const { supervisor, read, send } = fixture()
  const key = randomUUID()
  read.mockResolvedValue({ status: 'ok', key })
  const response = await supervisor.promptModelCredential(identity, owner)
  expect(read.mock.calls[0].slice(2, 4)).toEqual([owner, channel])
  expect(send.mock.calls[1].slice(4)).toEqual(['setModelCredential', {
    ...identity, api_key: key, expected_base_url: channel.base_url, expected_provider_id: channel.provider_id
  }])
  expect(response).toMatchObject({ status: 'ok', data: identity })
  expect(JSON.stringify(response)).not.toContain(key)
})

test.each([['cancelled', 'CREDENTIAL_INPUT_CANCELLED'], ['timeout', 'CREDENTIAL_INPUT_TIMEOUT'],
  ['failed', 'CREDENTIAL_INPUT_FAILED']] as const)('native input %s never writes', async (status, code) => {
  const { supervisor, read, send } = fixture()
  read.mockResolvedValue({ status })
  await expect(supervisor.promptModelCredential(identity, owner)).resolves.toMatchObject({ error: { code } })
  expect(send).toHaveBeenCalledTimes(1)
})

test('a second prompt is rejected; renderer shutdown discards even a late successful input', async () => {
  const { supervisor, read, send } = fixture()
  read.mockImplementation(async (_python, _dir, _owner, _channel, signal) => {
    await new Promise<void>(resolve => signal.addEventListener('abort', () => resolve(), { once: true }))
    return { status: 'ok', key: randomUUID() }
  })
  const first = supervisor.promptModelCredential(identity, owner)
  await expect(supervisor.promptModelCredential(identity, owner)).resolves.toMatchObject({ error: { code: 'CREDENTIAL_INPUT_BUSY' } })
  await vi.waitFor(() => expect(read).toHaveBeenCalledOnce())
  supervisor.cancelCredentialPrompt()
  await expect(first).resolves.toMatchObject({ error: { code: 'CREDENTIAL_INPUT_CANCELLED' } })
  expect(send).toHaveBeenCalledTimes(1)
})

test('native failures cannot forward exception text to the renderer', async () => {
  const { supervisor, read, send } = fixture()
  const secret = randomUUID()
  read.mockRejectedValue(new Error(secret))
  const result = await supervisor.promptModelCredential(identity, owner)
  expect(result.error?.code).toBe('CREDENTIAL_INPUT_FAILED')
  expect(JSON.stringify(result)).not.toContain(secret)
  expect(send).toHaveBeenCalledTimes(1)
})
