import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test, vi } from 'vitest'
import { AgentSessionContext, type AgentSession } from '../src/renderer/agent-session'
import { TaskWorkbench } from '../src/renderer/task-workbench'
import { taskMessage } from '../src/renderer/task-status'
import type { AgentExecution, TaskDetail } from '../src/shared/agent-contract'

const target = { hwnd: 12, pid: 23 }, control = { runtime_id: [42, 1] }
const input = { target, control, value: '  新内容 <test>\n第二行  ' }
const now = new Date().toISOString()
function approval(): TaskDetail {
  const ref = { task_id: 'task', step_id: 'step', authorization_id: 'grant', tool_id: 'desktop.control.set-value', created_at: now } as const
  const read = (title: string, pid = target.pid, id = control.runtime_id): AgentExecution => ({
    execution_id: title, task_id: ref.task_id, step_id: title, tool_id: 'desktop.control.capabilities',
    request_id: title, status: 'SUCCEEDED', executed: true, verification_status: 'VERIFIED', evidence: null, error: null,
    started_at: now, completed_at: now, work_may_continue: false,
    output: { window: { ...target, title, pid }, control: { runtime_id: id, name: '正文' } },
  })
  return {
    task: { task_id: ref.task_id, goal: '编辑记事本', metadata: { agent_mode: 'auto' }, normalized_goal: null,
      status: 'AWAITING_CONFIRMATION', current_step_id: ref.step_id, error: null, result: null, version: 1,
      last_sequence: 1, recovery_required: false, created_at: now, updated_at: now, started_at: now, completed_at: null,
      active_execution_id: null, active_verification_id: null, pause_requested: false, cancel_requested: false },
    steps: [{ ...ref, input, status: 'PREPARED', execution_id: null,
      verification: { target, control, property: 'value', expected: input.value } }],
    authorizations: [{ ...ref, action: ref.tool_id, risk_level: 'HIGH', requested_scope: { input },
      granted_scope: null, status: 'PENDING', expires_at: new Date(Date.now() + 300_000).toISOString(), decided_at: null }],
    executions: [read('旧标题'), read('目标文档'), read('其他进程', 99), read('其他控件', target.pid, [42])],
  }
}

function render(detail: TaskDetail) {
  const session: AgentSession = { connected: true, tasks: [detail.task], selectedId: detail.task.task_id, detail,
    events: [], busy: false, problem: null, select: vi.fn(), refresh: vi.fn(), run: vi.fn() }
  return renderToStaticMarkup(<AgentSessionContext.Provider value={session}>
    <TaskWorkbench editGoal={vi.fn()} openDesktop={vi.fn()} />
  </AgentSessionContext.Provider>)
}

function appApproval(): TaskDetail {
  const detail = approval()
  const ref = { task_id: 'task', step_id: 'step', tool_id: 'desktop.app.open' } as const
  const input = { app_id: 'dingtalk', timeout_ms: 4000 }
  const verification = { app_id: 'dingtalk', property: 'app_window' } as const
  detail.task.goal = '帮我打开钉钉'
  detail.steps = [{ ...detail.steps[0], ...ref, input, verification }]
  detail.authorizations = [{ ...detail.authorizations[0], ...ref, action: ref.tool_id, requested_scope: { ...ref, input, verification } }]
  detail.executions = []
  return detail
}

test('opening an app names the foreground target and only confirms a fresh window, never retries an uncertain launch', () => {
  const detail = appApproval()
  const { task, steps: [step], authorizations: [grant] } = detail
  const pending = render(detail)
  expect(pending).toContain('data-testid="authorization-target">打开钉钉')
  expect(pending).toContain('将在当前桌面查找或启动应用')
  expect(pending).toMatch(/data-testid="authorization-grant"[^>]*>确认并执行/)
  expect(pending).not.toMatch(/data-testid="authorization-grant"[^>]*disabled/)
  task.metadata.agent_access = 'full'
  grant.status = 'GRANTED'
  expect(render(detail)).toContain('准备打开钉钉')
  expect(render(detail)).not.toContain('确认并执行')
  grant.status = 'CONSUMED'
  task.status = 'UNKNOWN'
  task.recovery_required = true
  step.status = 'UNKNOWN'
  step.execution_id = 'launch'
  expect(render(detail)).toContain('未能核实钉钉窗口，请手动确认')
  expect(render(detail)).not.toContain('data-testid="task-recover"')
  step.status = 'SUCCEEDED'
  expect(render(detail)).toContain('不会再次打开应用')
  expect(render(detail)).toContain('data-testid="task-recover"')
  task.recovery_required = false
  task.status = 'VERIFYING'
  expect(render(detail)).toContain('正在核对钉钉窗口')
  task.status = 'COMPLETED'
  expect(render(detail)).toContain('缺少有效的窗口核对结果')
  const evidence = { property: 'app_window', observed: { app_id: 'dingtalk', hwnd: 12, pid: 23 }, fresh: true }
  task.result = { mode: 'auto_step_condition', verification_status: 'VERIFIED', evidence }
  expect(render(detail)).toContain('已确认钉钉窗口可见。')
  evidence.fresh = false
  expect(render(detail)).not.toContain('已确认钉钉窗口可见。')
  task.status = 'FAILED'
  task.error = { code: 'APP_LAUNCH_EXPIRED' }
  expect(render(detail)).toContain('启动前检查超时，未打开应用')
})

test('a pause during installation checks explains whether a new grant or just a read is needed', () => {
  const detail = appApproval()
  const { task, steps: [step], authorizations: [grant] } = detail
  task.status = 'EXECUTING'
  task.pause_requested = true
  task.active_execution_id = step.execution_id = 'launch'
  grant.status = 'CONSUMED'
  expect(render(detail)).toContain('正在确认是否已启动钉钉')
  task.active_execution_id = null
  task.status = 'PAUSED'
  step.status = 'FAILED'
  expect(render(detail)).toContain('尚未启动应用。继续后需重新确认。')
  task.metadata.agent_access = 'full'
  expect(render(detail)).not.toContain('需重新确认')
  step.status = 'SUCCEEDED'
  expect(render(detail)).toContain('不会再次打开应用')
})

test('automatic approval matches the latest exact window and control and escapes the original replacement text', () => {
  const detail = approval()
  const view = render(detail)
  expect(view).toContain('目标文档 · 正文')
  expect(view).toContain('<blockquote>  新内容 &lt;test&gt;\n第二行  </blockquote>')
  expect(view).toContain('确认并执行')
  detail.task.status = 'PAUSED'
  expect(render(detail)).toMatch(/data-testid="authorization-grant"[^>]*disabled/)
  detail.task.status = 'AWAITING_CONFIRMATION'
  detail.authorizations[0].status = 'GRANTED'
  expect(render(detail)).not.toContain('data-testid="task-execute"')
  detail.task.metadata = {}
  expect(render(detail)).toContain('data-testid="task-execute"')
})

test('each confirmation covers only the current write and cancellation leaves earlier writes visible', () => {
  const detail = approval()
  const current = detail.steps[0], grant = detail.authorizations[0]
  current.continue_after_verify = true
  expect(render(detail)).toContain('仅确认这次写入，核对通过后继续规划')
  const firstInput = { target, control: { runtime_id: [42, 2] }, value: '第一项' }
  const verification = { target, control: firstInput.control, property: 'value' as const, expected: firstInput.value }
  const first = { ...current, step_id: 'first', authorization_id: 'first-grant', status: 'SUCCEEDED' as const, input: firstInput,
    verification, verified_evidence: { ...verification, fresh: true, observed: firstInput.value } }
  detail.steps.unshift(first)
  current.continue_after_verify = false
  detail.authorizations.unshift({ ...grant, step_id: first.step_id, authorization_id: 'first-grant', status: 'CONSUMED',
    requested_scope: { input: firstInput, continue_after_verify: true } })
  const next = render(detail)
  expect(next.match(/data-testid="authorization-grant"/g)).toHaveLength(1)
  expect(next).toContain('此前已核对 1 项写入。')
  expect(next).toContain('目标文档 · 正文')
  expect(next).not.toContain('<blockquote>第一项</blockquote>')
  grant.status = 'DENIED'
  detail.task.status = 'CANCELLED'
  const denied = render(detail)
  expect(denied).toContain('已拒绝这次操作')
  expect(denied).toContain('此前已核对 1 项写入，未自动撤销。')
  expect(denied).not.toContain('确认并执行')
  detail.task.status = 'FAILED'
  expect(render(detail)).toContain('未自动撤销')
  detail.task.result = { mode: 'auto_value_sequence', verification_status: 'FAILED',
    evidence: { ...verification, fresh: true, observed: '联动改写' } }
  expect(render(detail)).toContain('<bdi>窗口 12 · 控件 42.2</bdi> · 读回内容')
  grant.status = 'CONSUMED'
  current.status = 'SUCCEEDED'
  detail.task.status = 'COMPLETED'
  const evidence = { target, control, property: 'value', expected: input.value, observed: input.value, fresh: true }
  const checks = [{ step_id: first.step_id, evidence: first.verified_evidence }, { step_id: current.step_id, evidence }]
  detail.task.result = { mode: 'auto_value_sequence', verification_status: 'VERIFIED', evidence, checks }
  expect(render(detail)).toContain('已逐项复核，2 项写入均与预期一致。')
  for (const bad of [checks.slice(1), [...checks].reverse(), [{ ...checks[0], evidence: { ...first.verified_evidence, fresh: false } }, checks[1]]]) {
    detail.task.result.checks = bad
    expect(render(detail)).toContain('缺少完整的复核证据')
    expect(render(detail)).not.toContain('均与预期一致')
  }
})

test('task details show the original access and escaped model while waiting for readback', () => {
  const detail = approval()
  detail.task.metadata = { agent_mode: 'auto', agent_access: 'full', planner_model: { model_id: 'custom<model>' } }
  detail.authorizations[0].status = 'CONSUMED'
  detail.task.status = 'VERIFYING'
  const view = render(detail)
  expect(view).toContain('完全访问 · <bdi>custom&lt;model&gt;</bdi>')
  expect(view).not.toContain('确认并执行')
  expect(view).not.toContain('结果与预期一致')
})

test('automatic verification waits for fresh evidence and UNKNOWN still requires explicit recovery', () => {
  const detail = approval()
  detail.authorizations[0].status = 'CONSUMED'
  detail.steps[0].execution_id = 'execution'
  detail.steps[0].status = 'SUCCEEDED'
  detail.task.status = 'VERIFYING'
  expect(render(detail)).not.toContain('data-testid="task-verify"')
  expect(render(detail)).not.toContain('结果与预期一致')
  detail.task.status = 'UNKNOWN'
  detail.task.recovery_required = true
  expect(render(detail)).toContain('data-testid="task-recover"')
  detail.task.status = 'COMPLETED'
  detail.task.recovery_required = false
  detail.task.result = { verification_status: 'VERIFIED', evidence: { fresh: true, property: 'value', observed: '实际读回内容' } }
  expect(render(detail)).toContain('<blockquote>实际读回内容</blockquote>')
})

test('fresh comparison evidence shows escaped excerpts, code point offsets, end of text and empty equality', () => {
  const detail = approval()
  detail.authorizations = []
  detail.steps = []
  detail.task.status = 'COMPLETED'
  const left = { title: '<标题>', length: 4, quote: '📄<>', quote_start: 2 }
  const right = { title: '', length: 5, quote: '📄<>尾', quote_start: 2 }
  const observed = { equal: false, first_difference: 5, single_change: true, left, right }
  const evidence = { fresh: true, property: 'compare_values', observed }
  detail.task.result = { mode: 'auto_value_comparison', verification_status: 'VERIFIED', evidence }
  const view = render(detail)
  expect(view).toContain('唯一一处差异在第 5 个字符')
  expect(view).toContain('<bdi>&lt;标题&gt;</bdi> · 4 字符 · 摘自第 2 个字符 · 此处已到文末')
  expect(view).toContain('<blockquote dir="auto">📄&lt;&gt;尾</blockquote>')
  expect(view).toContain('<bdi>窗口 2</bdi>')
  observed.single_change = false
  expect(taskMessage(detail.task)).toContain('首处差异在第 5 个字符')
  const empty = { title: '', length: 0, quote: '', quote_start: 1 }
  detail.task.result.evidence = { ...evidence, observed: { ...observed, equal: true, first_difference: null, left: empty, right: empty } }
  expect(render(detail)).toContain('两个窗口的文本完全一致。')
  expect(render(detail)).toContain('（空文本）')
  detail.task.result.evidence = { ...evidence, fresh: false }
  expect(render(detail)).not.toContain('data-testid="task-comparison"')
  expect(taskMessage(detail.task)).toContain('缺少有效的比对证据')
  detail.task.result.evidence = evidence
  detail.task.status = 'UNKNOWN'
  detail.task.error = { code: 'COMPARISON_CHANGED' }
  expect(render(detail)).not.toContain('data-testid="task-comparison"')
  expect(taskMessage(detail.task)).toContain('请重新核查')
})

test('a model answer is distinct from its verified quotation and disappears if evidence is stale or mismatched', () => {
  const detail = approval()
  detail.authorizations = []
  detail.steps = []
  detail.task.status = 'COMPLETED'
  const source = { title: '<文稿>', target, control }
  const quote = '📄<原文>\n甲'
  const condition = { property: 'quote_text', sources: [{ source, digest: 'b'.repeat(64) }], source_index: 0, quote_start: 6100, quote }
  const observed = { title: source.title, length: 6106, quote_start: 6100, quote }
  const evidence = { fresh: true, property: 'quote_text', observed }
  detail.task.result = { mode: 'auto_text_answer', verification_status: 'VERIFIED', answer: '<甲>', evidence, acceptance_condition: condition }
  const view = render(detail)
  expect(view).toContain('模型回答：&lt;甲&gt;')
  expect(view).toContain('已核对原文 · <bdi>&lt;文稿&gt;</bdi> · 全文 6106 字符 · 摘自第 6100 个字符')
  expect(view).toContain('<blockquote dir="auto">📄&lt;原文&gt;\n甲</blockquote>')
  expect(view).not.toContain('结果与预期一致')
  for (const change of [{ fresh: false }, { observed: { ...observed, length: 6105 } },
    { observed: { ...observed, quote: '伪造引文' } }, { observed: { ...observed, title: '其他文稿' } }]) {
    detail.task.result.evidence = { ...evidence, ...change }
    expect(render(detail)).not.toContain('data-testid="task-citation"')
    expect(taskMessage(detail.task)).toContain('缺少有效的原文引证')
  }
  detail.task.result.evidence = evidence
  detail.task.status = 'UNKNOWN'
  detail.task.error = { code: 'TEXT_CHANGED' }
  expect(taskMessage(detail.task)).toContain('阅读期间原文发生了变化')
  expect(render(detail)).not.toContain('模型回答：')
  expect(render(detail)).not.toContain('data-testid="task-citation"')
})

test('a failed planner uses a local error label instead of arbitrary model output or a success message', () => {
  const { task } = approval()
  task.status = 'FAILED'
  task.error = { code: 'PLANNER_UNAVAILABLE', message: 'untrusted' }
  expect(taskMessage(task)).toContain('模型')
  expect(taskMessage(task)).not.toContain('untrusted')
})

test.each([
  ['DESKTOP_IN_USE', '正在使用电脑'],
  ['DESKTOP_INPUT_UNAVAILABLE', '无法确认鼠标和键盘'],
])('a paused write explains %s without promising execution or replaying a grant', (code, reason) => {
  const detail = approval()
  const { task, steps: [step], authorizations: [grant] } = detail
  grant.status = 'GRANTED'
  task.status = 'PAUSED'
  task.pause_requested = true
  task.error = { code, message: 'untrusted' }
  const message = () => taskMessage(task, step, grant)
  expect(message()).toContain(reason)
  expect(message()).toContain('本步未执行')
  expect(render(detail).match(/继续执行/g)).toHaveLength(1)
  expect(message()).not.toContain('执行已授权步骤')
  expect(message()).not.toContain('untrusted')
  expect(render(detail)).toContain('data-testid="task-resume"')
  task.metadata = {}
  expect(message()).toContain('执行已授权步骤')
  expect(render(detail)).not.toContain('data-testid="task-execute"')
  grant.expires_at = new Date(0).toISOString()
  expect(message()).toContain('授权已过期')
  expect(message()).not.toContain('执行已授权步骤')
  expect(render(detail)).not.toContain('data-testid="task-resume"')
  grant.expires_at = new Date(Date.now() + 300_000).toISOString()
  task.error = null
  expect(message()).toBe('任务已暂停。')
})

test('a pause before planning, during execution, or before readback never claims a submitted action did not run', () => {
  const detail = appApproval()
  const { task, steps: [step], authorizations: [grant] } = detail
  task.status = 'PAUSED'
  task.pause_requested = true
  task.error = { code: 'DESKTOP_IN_USE' }
  expect(taskMessage(task)).not.toContain('本步未执行')
  grant.status = 'CONSUMED'
  grant.expires_at = new Date(0).toISOString()
  step.execution_id = task.active_execution_id = 'launch'
  step.status = 'EXECUTING'
  expect(render(detail)).toMatch(/data-testid="task-resume"[^>]*disabled/)
  expect(render(detail)).toContain('正在等待已发出的操作结束')
  task.active_execution_id = null
  step.status = 'SUCCEEDED'
  const paused = render(detail)
  expect(paused).toContain('操作已发出，继续后先核对结果')
  expect(paused).not.toContain('本步未执行')
  expect(paused).not.toContain('授权已过期')
  expect(paused).toContain('继续执行')
  task.active_verification_id = 'verify'
  task.status = 'VERIFYING'
  expect(render(detail)).toContain('正在等待本次核对结束')
})

test('a task requiring isolation does not suggest switching to the current desktop', () => {
  const detail = appApproval()
  detail.steps = []
  detail.authorizations = []
  detail.task.status = 'FAILED'
  detail.task.current_step_id = null
  detail.task.error = { code: 'DESKTOP_ISOLATION_UNAVAILABLE' }
  const failed = render(detail)
  expect(failed).toContain('未在当前桌面执行')
  expect(failed).not.toMatch(/data-testid="(?:task-resume|authorization-grant|task-execute)"/)
})

test.each([
  ['DESKTOP_INPUT_CHANGED', '新的输入'],
  ['DESKTOP_INPUT_UNAVAILABLE', '无法确认鼠标和键盘'],
  ['UIA_FOCUS_UNAVAILABLE', '自动聚焦'],
])('only a definite refusal reports that a write did not run: %s', (code, reason) => {
  const { task } = approval()
  task.status = 'FAILED'
  task.error = { code, message: 'untrusted' }
  expect(taskMessage(task)).toContain(reason)
  expect(taskMessage(task)).toContain('本步未执行')
  expect(taskMessage(task)).not.toContain('untrusted')
  task.status = 'UNKNOWN'
  task.active_execution_id = 'pending'
  expect(taskMessage(task)).toContain('操作可能仍在进行')
})
