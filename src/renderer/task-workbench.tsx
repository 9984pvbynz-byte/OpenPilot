import type { TaskDetail } from '../shared/agent-contract';
import { extensionId } from '../shared/tool-catalog';
import { useAgentSession } from './agent-session';
import { targetLabel, TaskAuthorizationRequests } from './task-authorization';
import { citedAnswer, TaskControls, taskMessage, TOOL_NAMES, VerificationBadge, verifiedComparison } from './task-status';
import './task-thread.css';

function Readback({ task, executions }: TaskDetail) {
  const { result } = task;
  if (!result || result.mode === 'auto_value_sequence' && task.status !== 'FAILED') return null;
  if (result.mode === 'auto_text_answer') {
    const citation = citedAnswer(task);
    if (!citation) return null;
    const { title, length, quote, quote_start } = citation.observed;
    return <div className="thread-readback" data-testid="task-citation" data-verification-status="VERIFIED">
      <small>已核对原文 · <bdi>{title || '无标题窗口'}</bdi> · 全文 {length} 字符 · 摘自第 {quote_start} 个字符</small>
      <blockquote dir="auto">{quote}</blockquote>
    </div>;
  }
  if (result.mode === 'auto_value_comparison') {
    const comparison = verifiedComparison(task);
    if (!comparison) return null;
    return <div className="thread-readback" data-testid="task-comparison" data-verification-status="VERIFIED">
      {[comparison.left, comparison.right].map(({ title, length, quote, quote_start }, index) =>
        <div key={index}>
          <small><bdi>{title || `窗口 ${index + 1}`}</bdi> · {length} 字符
            {quote && [...quote].length < length && ` · 摘自第 ${quote_start} 个字符`}
            {comparison.first_difference === length + 1 && ' · 此处已到文末'}
          </small>
          <blockquote dir="auto">{quote || (length ? '（文末）' : '（空文本）')}</blockquote>
        </div>)}
    </div>;
  }
  const evidence = result.evidence;
  if (!evidence || typeof evidence !== 'object' || Array.isArray(evidence)) return null;
  const value = evidence.observed;
  if (typeof value !== 'string' && typeof value !== 'boolean') return null;
  const failedTarget = result.mode === 'auto_value_sequence' ? targetLabel(executions, evidence) : null;
  return <div className="thread-readback" data-verification-status={result.verification_status}>
    <small>{failedTarget && <><bdi>{failedTarget}</bdi> · </>}{evidence.property === 'value' ? '读回内容' : '控件状态'}</small>
    <blockquote>{typeof value === 'boolean' ? value ? '已启用' : '已禁用' : value || '（空值）'}</blockquote>
  </div>;
}

function TaskDetails({ detail, editGoal }: { detail: TaskDetail; editGoal: () => void }) {
  const agent = useAgentSession();
  const { task, steps, executions } = detail;
  const selected = task.metadata.planner_model;
  const modelId = selected && typeof selected === 'object' && !Array.isArray(selected) &&
    typeof selected.model_id === 'string' ? selected.model_id : null;
  return <details className="thread-details" data-testid="task-details">
    <summary>任务详情</summary>
    <div className="thread-actions">
      <button data-testid="task-refresh" disabled={!agent.connected} onClick={() => void agent.refresh()}>刷新状态</button>
      <button data-testid="task-duplicate" onClick={editGoal}>用此目标新建任务</button>
    </div>
    {task.metadata.agent_mode === 'auto' && <small data-testid="task-options">
      {task.metadata.agent_access === 'full' ? '完全访问' : '操作前确认'}{modelId && <> · <bdi>{modelId}</bdi></>}
    </small>}
    <small data-testid="task-id" data-task-id={task.task_id}>任务 ID：{task.task_id}</small>
    {task.normalized_goal && <p>整理后的目标：{task.normalized_goal}</p>}
    {task.error && <pre>{JSON.stringify(task.error, null, 2)}</pre>}
    {steps.map((step, index) => <details key={step.step_id}>
      <summary>步骤 {index + 1} · {TOOL_NAMES[step.tool_id]} · {step.status}</summary>
      <pre>{JSON.stringify({ input: step.input, verification: step.verification, verified_evidence: step.verified_evidence ?? undefined }, null, 2)}</pre>
    </details>)}
    {executions.map((execution) => <details key={execution.execution_id} data-testid="task-execution" data-status={execution.status}>
      <summary>{TOOL_NAMES[execution.tool_id]} · {execution.status}</summary>
      <VerificationBadge status={execution.verification_status} />
      <p>{execution.executed === true ? '已执行' : execution.executed === false ? '未执行' : '执行情况未知'}
        {execution.work_may_continue && ' · 操作可能仍在进行'}</p>
      <small>执行 ID：{execution.execution_id}</small>
      {execution.error && <pre>{JSON.stringify(execution.error, null, 2)}</pre>}
      {execution.output && extensionId(execution.tool_id) && <pre>{JSON.stringify(execution.output, null, 2)}</pre>}
      {execution.evidence && <pre>{JSON.stringify(execution.evidence, null, 2)}</pre>}
    </details>)}
    {task.result && <details>
      <summary>验证证据</summary>
      <pre data-testid="task-result">{JSON.stringify(task.result, null, 2)}</pre>
    </details>}
    <details>
      <summary data-testid="task-event-count">任务事件（{agent.events.length}）</summary>
      <ol data-testid="task-event-list">{agent.events.map((event) =>
        <li key={event.event_id} data-testid="task-event" data-event-type={event.type} data-sequence={event.sequence} data-type={event.type}>
          <details>
            <summary>#{event.sequence} {event.type} · <time dateTime={event.timestamp}>
              {new Date(event.timestamp).toLocaleTimeString('zh-CN', { hour12: false })}
            </time></summary>
            <pre>{JSON.stringify(event.data, null, 2)}</pre>
          </details>
        </li>)}</ol>
    </details>
  </details>;
}

export function TaskWorkbench({ editGoal, openDesktop }: { editGoal: () => void; openDesktop: () => void }) {
  const agent = useAgentSession();
  const detail = agent.detail;
  if (!detail || detail.task.task_id !== agent.selectedId) {
    return <section className="task-thread" role="status">
      {!agent.connected ? '连接中断，暂时无法读取任务。' : agent.problem ? '任务读取失败。' : '正在读取任务…'}
      {agent.connected && agent.problem && <div className="thread-actions">
        <button data-testid="task-refresh" onClick={() => void agent.refresh()}>重新读取</button>
      </div>}
    </section>;
  }
  const { task } = detail;
  const automatic = task.metadata.agent_mode === 'auto';
  const step = detail.steps.find((item) => item.step_id === task.current_step_id);
  const authorization = detail.authorizations.find((item) => item.authorization_id === step?.authorization_id);
  const active = !!task.active_execution_id || !!task.active_verification_id;
  const disabled = !agent.connected || agent.busy || active;
  const canExecute = !automatic && (task.status === 'PLANNING' || task.status === 'AWAITING_CONFIRMATION')
    && !task.recovery_required && !task.pause_requested && !task.cancel_requested
    && step?.status === 'PREPARED' && authorization?.status === 'GRANTED';
  const canCheck = !!step?.verification && !!step.execution_id && (step.tool_id !== 'desktop.app.open' || step.status === 'SUCCEEDED');
  const canPrepare = !automatic && (task.status === 'CREATED' || task.status === 'PLANNING' && step?.status !== 'PREPARED');
  const manualCheck = !automatic && task.status === 'VERIFYING';
  const output = step && extensionId(step.tool_id) && detail.executions.find(item => item.execution_id === step.execution_id)?.output;
  const confirmed = detail.steps.filter(item => item.continue_after_verify && item.verified_evidence?.fresh === true).length;
  const planned = detail.steps[0]?.field_plan?.length;
  const command = () => ({ task_id: task.task_id, command_id: crypto.randomUUID() });
  return <section key={task.task_id} className="task-thread" aria-label="当前任务" data-testid="task-identity"
    data-task-id={task.task_id} data-status={task.status} data-mode={automatic ? 'auto' : 'manual'}>
    <p className="thread-goal" data-testid="saved-goal">{task.goal}</p>
    <p role="status" aria-atomic="true" className="thread-status" data-testid="task-status" data-status={task.status}>
      {taskMessage(task, step, authorization, detail.steps)}
    </p>
    {confirmed > 0 && task.status !== 'COMPLETED' && <small>此前已核对 {confirmed} 项写入{planned ? `，清单共 ${planned} 项` : ''}{['CANCELLED', 'FAILED', 'UNKNOWN'].includes(task.status) ? '，未自动撤销。' : '。'}</small>}
    {task.status === 'EXECUTING' && task.active_execution_id && <small>暂停或取消后，已发出的操作仍可能继续。</small>}
    <Readback {...detail} />
    {output && <div className="thread-readback" data-testid="tool-output">
      <small>{TOOL_NAMES[step!.tool_id]} · 本次输出</small>
      <pre>{typeof output.text === 'string' && Object.keys(output).length === 1 ? output.text : JSON.stringify(output, null, 2)}</pre>
    </div>}
    <TaskAuthorizationRequests />
    <div className="thread-actions">
      {canExecute && <button className="thread-primary" data-testid="task-execute" disabled={disabled}
        onClick={() => void agent.run('executeAgentStep', { ...command(), step_id: step.step_id })}>执行已授权步骤</button>}
      {manualCheck && canCheck && <button className="thread-primary" data-testid="task-verify" disabled={disabled}
        onClick={() => void agent.run('verifyAgentTask', command())}>验证结果</button>}
      {task.status === 'UNKNOWN' && canCheck && <button className="thread-primary" data-testid="task-recover" disabled={disabled}
        onClick={() => void agent.run('recoverAgentTask', command())}>重新核查</button>}
      {(canPrepare || manualCheck || task.status === 'UNKNOWN') && <button
        className={canPrepare || !canCheck ? 'thread-primary' : undefined} data-testid="task-open-desktop"
        onClick={openDesktop}>{canPrepare ? '选择窗口和控件' : '查看桌面'}</button>}
      <TaskControls task={task} authorization={authorization} />
    </div>
    <TaskDetails detail={detail} editGoal={editGoal} />
  </section>;
}
