import { expect, it } from 'vitest'
import { withNotepadRestore } from '../scripts/smoke-agent.mjs'

const target = { hwnd: 23, pid: 42 }
const control = { runtime_id: [1, 2, 3] }
const initialValue = 'initial'
const expected = 'fixture text'
const unexpected = 'private-editor-text'
const tool_id = 'desktop.control.set-value'
const timestamp = '2026-12-15T00:00:00Z'
const events = ['verification.started', 'verification.completed'].map((type, i) => ({ type, timestamp, sequence: i + 1 }))

function completed(value, task_id) {
  const verification = { target, control, property: 'value', expected: value }
  const evidence = { ...verification, fresh: true, observed: value }
  const output = { operation: 'set-value', verification_status: 'VERIFIED', action_performed: true,
    work_may_continue: false, observed: { property: 'value', value }, diagnostics: [] }
  return {
    task: { task_id, status: 'COMPLETED', result: { verification_status: 'VERIFIED', evidence } },
    steps: [{ task_id, tool_id, step_id: 'step', input: { target, control, value, timeout_ms: 4000 }, verification }],
    executions: [{ tool_id, step_id: 'step', started_at: timestamp, completed_at: timestamp, output,
      status: 'SUCCEEDED', executed: true, verification_status: 'VERIFIED', work_may_continue: false }],
  }
}

function fixture() {
  const rows = [], writes = []
  const notepad = { name: 'owned.txt', initialValue, preserve: false,
    assertOwned: async () => {}, record: async row => { rows.push(row) } }
  const state = { current_value: initialValue, window: { ...target, title: notepad.name }, control,
    exists: true, is_enabled: true, is_read_only: false, is_password: false, value_truncated: false,
    patterns: { ValuePattern: true }, allowed_operations: ['set-value'] }
  const restore = completed(initialValue, 'restore')
  let prepared
  const bridge = {
    getDesktopControlCapabilities: () => ({ ...state }),
    createAgentTask: () => ({ task: { task_id: 'restore' } }),
    prepareAgentStep: ({ input }) => {
      prepared = input
      return { steps: restore.steps, authorizations: [{ status: 'PENDING', authorization_id: 'grant',
        step_id: 'step', requested_scope: structuredClone(restore.steps[0]) }] }
    },
    decideAgentAuthorization: () => ({}),
    executeAgentStep: () => {
      writes.push(prepared)
      state.current_value = prepared.value
      return restore
    },
    verifyAgentTask: () => restore,
    getAgentTaskEvents: () => ({ events }),
  }
  const evaluate = async expr => {
    const [, method, args] = /^window\.openPilot\.(\w+)\((.*)\)$/.exec(expr)
    return { status: 'ok', data: bridge[method](JSON.parse(args)) }
  }
  const detail = completed(expected, 'acceptance')
  const run = (afterWrite = () => {}) => withNotepadRestore(evaluate, target, control, notepad, expected, async ({ checkTask }) => {
    state.current_value = expected
    afterWrite()
    await checkTask(detail, events)
  })
  return { notepad, state, rows, writes, bridge, detail, run }
}

it('keeps the original failure even when the editor now matches the expected value', async () => {
  const { run, writes, notepad } = fixture()
  const failure = new Error('readback failed')
  await expect(run(() => { throw failure })).rejects.toBe(failure)
  expect(writes).toEqual([])
  expect(notepad.preserve).toBe(true)
})

it.each([
  ['transient text drift', ({ bridge }) => {
    const read = bridge.getDesktopControlCapabilities
    bridge.getDesktopControlCapabilities = () => {
      bridge.getDesktopControlCapabilities = read
      return { ...read(), current_value: unexpected }
    }
  }],
  ['changed editor', ({ state }) => { state.control = { runtime_id: [99] } }],
  ['truncated text', ({ state }) => { state.value_truncated = true }],
  ['missing independent evidence', ({ detail }) => { delete detail.task.result.evidence }],
  ['possibly ongoing work', ({ detail }) => { detail.executions[0].work_may_continue = true }],
  ['lost ownership', ({ notepad }) => { notepad.assertOwned = async () => { throw Error('different process') } }],
  ['failed independent readback after a verified tool result', ({ detail }) => {
    detail.task.status = 'FAILED'
    detail.task.result.verification_status = 'FAILED'
    detail.task.result.evidence.observed = unexpected
  }],
  ['text changed while authorizing cleanup', ({ bridge, state }) => {
    bridge.decideAgentAuthorization = () => { state.current_value = unexpected; return {} }
  }],
  ['a different target on the proposed recovery grant', ({ bridge }) => {
    const prepare = bridge.prepareAgentStep
    bridge.prepareAgentStep = options => {
      const task = prepare(options)
      task.authorizations[0].requested_scope.input.target.hwnd++
      return task
    }
  }],
])('preserves the fixture without a restoration write on %s', async (_, change) => {
  const f = fixture()
  const error = await f.run(() => change(f)).then(() => null, reason => reason)
  expect(error).toBeInstanceOf(Error)
  expect(f.notepad.preserve).toBe(true)
  expect(f.writes).toEqual([])
  expect(f.rows.length).toBeGreaterThan(0)
  expect(JSON.stringify(f.rows) + error.message).not.toContain(unexpected)
})

it('preserves a one-character prefix mismatch even though the live editor already matches again', async () => {
  const { run, writes, rows, detail, state, notepad } = fixture()
  const drift = 'q' + expected
  await expect(run(() => {
    detail.task.status = 'FAILED'
    detail.task.result.verification_status = 'FAILED'
    detail.task.result.evidence.observed = drift
  })).rejects.toThrow('independent readback')
  expect(state.current_value).toBe(expected)
  expect(rows.find(row => row.stage === 'write')).toMatchObject({
    tool: { matches: true }, independent: { matches: false, extra_prefix_length: 1 },
  })
  expect(rows.at(-1)).toMatchObject({ stage: 'failure', last_stage: 'write', outcome: 'preserved' })
  expect(JSON.stringify(rows)).not.toContain(expected)
  expect(notepad.preserve).toBe(true)
  expect(writes).toEqual([])
})

it('never retries restoration if the restored value changes after verification', async () => {
  const { run, bridge, writes, rows, notepad } = fixture()
  const read = bridge.getDesktopControlCapabilities
  let afterRestore = 0
  bridge.getDesktopControlCapabilities = () => writes.length && ++afterRestore === 2
    ? { ...read(), current_value: unexpected } : read()
  await expect(run()).rejects.toThrow('post-restore-150')
  expect(notepad.preserve).toBe(true)
  expect(writes).toHaveLength(1)
  expect(afterRestore).toBe(2)
  expect(JSON.stringify(rows)).not.toContain(unexpected)
})

it('restores the original document exactly once and allows cleanup on success', async () => {
  const { run, writes, notepad, state } = fixture()
  await run()
  expect(writes).toEqual([{ target, control, value: initialValue }])
  expect(state.current_value).toBe(initialValue)
  expect(notepad.preserve).toBe(false)
})
