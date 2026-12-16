import { expect, test, vi } from 'vitest'
import { parseAgentRequest, parseAgentResponse } from '../src/main/agent-validation'
import { extensions } from '../src/shared/tool-catalog'

// Simulate a larger supported catalog without adding fixture tools to the product.
const extraIds = vi.hoisted(() => Array.from({ length: 256 }, (_, index) => 'fixture.read-' + index))
vi.mock('../src/shared/agent-contract', async (importOriginal) => {
  const contract = await importOriginal<typeof import('../src/shared/agent-contract')>()
  return { ...contract, AUTOMATIC_TOOLS: [...contract.AUTOMATIC_TOOLS, ...extraIds] }
})

test('the complete tool catalog is delivered and its last entry is validated', () => {
  const requestId = '00000001-1111-4111-8111-111111111111'
  const tools = extraIds.map(tool_id => ({
    tool_id, name: tool_id, description: 'Read a fixture', input_schema: {}, output_schema: {},
    risk_level: 'LOW', required_permissions: ['desktop.read'], timeout: 4000,
    capabilities: ['read'], verification_strategy: 'fresh_observation'
  }))
  const parse = () => parseAgentResponse('listAgentTools', {
    request_id: requestId, status: 'ok', data: { tools }, error: null
  }, requestId, 200, {})

  const received = parse()?.data?.tools
  expect(received).toHaveLength(extraIds.length)
  expect(received?.map(tool => tool.tool_id)).toEqual(extraIds)
  tools.push(tools[0])
  expect(parse()).toBeNull()
  tools.pop()
  const last = tools[tools.length - 1]
  last.timeout = 0
  expect(parse()).toBeNull()
  last.timeout = 4000
  last.tool_id = 'unknown'
  expect(parse()).toBeNull()
})

test('the reviewed extension definitions and their calling permissions travel together', () => {
  const request_id = '00000001-1111-4111-8111-111111111111'
  const schema = (fields: object) => ({
    additionalProperties: false, properties: Object.fromEntries(Object.keys(fields).map(key => [key, {}]))
  })
  const tools = Object.entries(extensions).map(([tool_id, item]) => ({
    tool_id, name: item.name, description: item.name, category: item.category, entry: item.entry, unavailable_reason: null,
    input_schema: schema(item.inputs), output_schema: schema(item.outputs), verification_strategy: item.check,
    risk_level: item.risk, required_permissions: [item.permission], capabilities: [tool_id],
    timeout: tool_id === 'office.export-pdf' ? 14000 : 10000
  }))
  const parse = () => parseAgentResponse('listAgentTools', {
    request_id, status: 'ok', data: { tools }, error: null
  }, request_id, 200, {})
  expect(parse()?.data?.tools).toHaveLength(98)
  const writer = tools.find(tool => tool.tool_id === 'fs.write-text')!
  writer.risk_level = 'LOW'
  expect(parse()).toBeNull()
  writer.risk_level = 'HIGH'
  writer.entry = 'both'
  expect(parse()).toBeNull()
})

test('extension requests use their own strict fields and runtime-owned checks', () => {
  const request = { task_id: '00000001-1111-4111-8111-111111111111', command_id: '00000002-1111-4111-8111-111111111111' }
  const prepare = (tool_id: string, input: object, extra = {}) =>
    parseAgentRequest('prepareAgentStep', { ...request, tool_id, input, ...extra })
  expect(prepare('system.info', {})).not.toBeNull()
  expect(prepare('fs.read-text', { path: 'test.txt', offset: 0 })).not.toBeNull()
  expect(prepare('fs.read-text', { path: 'test.txt', offset: true })).toBeNull()
  expect(prepare('desktop.keyboard.press', { title: 'test', hwnd: 1, pid: 1, edit_hwnd: 2, keys: 'win+r' })).toBeNull()
  expect(prepare('fs.write-text', { destination: 'test.txt', text: 'a', replace: true })).toBeNull()
  expect(prepare('system.info', {}, { verification: { property: 'tool_output' } })).toBeNull()
  expect(prepare('desktop.app.open', { app_id: 'notepad' })).toBeNull()
  expect(prepare('system.exec', {})).toBeNull()
})
