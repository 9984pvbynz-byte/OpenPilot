import assert from 'node:assert/strict'
import { setTimeout as delay } from 'node:timers/promises'
import { isDeepStrictEqual } from 'node:util'

// Never include titles, editor text, diagnostic messages or whole protocol objects in the trace.
function comparison(value, expected) {
  const length = typeof value === 'string' ? value.length : null
  const extraPrefix = expected.length > 0 && length > expected.length && value.endsWith(expected)
  return { length, expected_length: expected.length, matches: value === expected,
    extra_prefix_length: extraPrefix ? length - expected.length : undefined }
}

export function notepadReadback(notepad, target, control, expected, mode, read) {
  const start = performance.now()
  const elapsed = () => Math.round(performance.now() - start)
  const sameControl = (window, ref) => window?.pid === target.pid && window.hwnd === target.hwnd &&
    isDeepStrictEqual(ref?.runtime_id, control.runtime_id)
  let stage = 'start'
  let task_id
  let confirmed = false
  const record = fields => notepad.record({ mode, ...target, runtime_id: control.runtime_id,
    task_id, stage, elapsed_ms: elapsed(), ...fields })

  async function sample(label, wanted = expected, checkOwner = false, id = task_id) {
    stage = label
    task_id = id
    if (checkOwner) await notepad.assertOwned()
    const started_at = new Date().toISOString()
    const started_ms = elapsed()
    const state = await read()
    const identity = sameControl(state.window, state.control) && state.window.title.includes(notepad.name)
    const writable = state.exists === true && state.is_enabled === true && state.is_password === false &&
      state.patterns?.ValuePattern === true && state.allowed_operations?.includes('set-value') === true
    const value = comparison(state.current_value, wanted)
    await record({ started_at, started_ms, owner_checked: checkOwner, observed_pid: state.window?.pid, observed_hwnd: state.window?.hwnd,
      observed_runtime_id: state.control?.runtime_id, identity, writable, truncated: state.value_truncated, ...value })
    assert.ok(identity && writable && state.value_truncated === false && value.matches,
      `Notepad ${label}: identity, capability or full value mismatch (length: ${value.length ?? 'unreadable'})`)
    return state
  }

  async function task(detail, events, wanted, label) {
    stage = label
    task_id = detail.task.task_id
    const writes = detail.executions.filter(item => item.tool_id === 'desktop.control.set-value')
    const action = writes.at(-1)
    const input = detail.steps.find(step => step.step_id === action?.step_id && step.tool_id === action?.tool_id)?.input
    const observed = action?.output?.observed
    const result = detail.task.result
    const evidence = result?.evidence
    const actionMatch = sameControl(input?.target, input?.control) && input.value === wanted
    const freshMatch = sameControl(evidence?.target, evidence?.control) && evidence.fresh === true &&
      evidence.property === 'value' && evidence.expected === wanted
    // These are execution and event intervals, not timestamps of native COM calls.
    await record({ status: detail.task.status, write_count: writes.length,
      tool: { started_at: action?.started_at, completed_at: action?.completed_at, input_matches: actionMatch,
        status: action?.status, verification: action?.verification_status, executed: action?.executed,
        work_may_continue: action?.work_may_continue, code: action?.output?.diagnostics?.[0]?.code ?? action?.error?.code,
        ...comparison(observed?.value, wanted) },
      independent: { verification: result?.verification_status, fresh_target_matches: freshMatch,
        ...comparison(evidence?.observed, wanted), events: events.filter(e => e.type.startsWith('verification.') && !e.data?.late)
          .map(({ type, timestamp, sequence }) => ({ type, timestamp, sequence })) } })
    assert.ok(writes.length === 1 && actionMatch && action.status === 'SUCCEEDED' && action.executed === true &&
      action.work_may_continue === false && action.verification_status === 'VERIFIED' &&
      observed?.property === 'value' && observed.value === wanted && detail.task.status === 'COMPLETED' &&
      result?.verification_status === 'VERIFIED' && freshMatch && evidence.observed === wanted,
      `Notepad ${label}: unconfirmed action or independent readback (${detail.task.status})`)
  }

  // Fixed offsets from the start of each observation series, never retry a mismatch.
  async function observe(label, wanted) {
    const origin = performance.now()
    for (const ms of [0, 150, 500]) {
      if (ms) await delay(Math.max(0, origin + ms - performance.now()))
      await sample(label + '-' + ms, wanted)
    }
  }

  return {
    sample,
    async checkTask(detail, events) {
      await task(detail, events, expected, 'write')
      await observe('post', expected)
      confirmed = true
    },
    async beforeRestore() {
      assert.ok(confirmed, 'Missing independent Notepad verification')
      return sample('before-restore', expected, true)
    },
    async checkRestore(detail, events) {
      await task(detail, events, notepad.initialValue, 'restore')
      await observe('post-restore', notepad.initialValue)
      await sample('restored', notepad.initialValue, true)
    },
    failed: () => record({ stage: 'failure', last_stage: stage, outcome: 'preserved' }),
  }
}
