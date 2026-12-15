import type { JsonObject, TaskDetail } from '../shared/agent-contract';
import { useAgentSession } from './agent-session';
import { TaskAuthorizationRequests } from './task-authorization';
import { TaskControls, taskMessage, TOOL_NAMES, VerificationBadge } from './task-status';
import './task-thread.css';

function Readback({ result }: { result: JsonObject }) {
  const evidence = result.evidence;
  if (!evidence || typeof evidence !== 'object' || Array.isArray(evidence)) return null;
  const value = evidence.observed;
  if (typeof value !== 'string' && typeof value !== 'boolean') return null;
  return <div className="thread-readback" data-verification-status={result.verification_status}>
    <small>{evidence.property === 'value' ? '读回内容' : '控件状态'}</small>
    <blockquote>{typeof value === 'boolean' ? value ? '已启用' : '已禁用' : value || '（空值）'}</blockquote>
  </div>;
}

function TaskDetails({ detail, editGoal }: { detail: TaskDetail; editGoal: () => void }) {
  const agent = useAgentSession();
  const { task, steps, executions } = detail;
  return <details className="thread-details" data-testid="task-details">
    <summary>任务详情</summary>
    <div className="thread-actions">
      <button data-testid="task-refresh" disabled={!agent.connected} onClick={() => void agent.refresh()}>刷新状态</button>
      <button data-testid="task-duplicate" onClick={editGoal}>用此目标新建任务</button>
    </div>
    <small data-testid="task-id" data-task-id={task.task_id}>任务 ID：{task.task_id}</small>
    {task.normalized_goal && <p>整理后的目标：{task.normalized_goal}</p>}
    {task.error && <pre>{JSON.stringify(task.error, null, 2)}</pre>}
    {steps.map((step, index) => <details key={step.step_id}>
      <summary>步骤 {index + 1} · {TOOL_NAMES[step.tool_id]} · {step.status}</summary>
      <pre>{JSON.stringify({ input: step.input, verification: step.verification }, null, 2)}</pre>
    </details>)}
    {executions.map((execution) => <details key={execution.execution_id} data-testid="task-execution" data-status={execution.status}>
      <summary>{TOOL_NAMES[execution.tool_id]} · {execution.status}</summary>
      <VerificationBadge status={execution.verification_status} />
      <p>{execution.executed === true ? '已执行' : execution.executed === false ? '未执行' : '执行情况未知'}
        {execution.work_may_continue && ' · 操作可能仍在进行'}</p>
      <small>执行 ID：{execution.execution_id}</small>
      {execution.error && <pre>{JSON.stringify(execution.error, null, 2)}</pre>}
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
  const step = detail.steps.find((item) => item.step_id === task.current_step_id);
  const authorization = detail.authorizations.find((item) => item.authorization_id === step?.authorization_id);
  const active = !!task.active_execution_id || !!task.active_verification_id;
  const disabled = !agent.connected || agent.busy || active;
  const canExecute = (task.status === 'PLANNING' || task.status === 'AWAITING_CONFIRMATION')
    && !task.recovery_required && !task.pause_requested && !task.cancel_requested
    && step?.status === 'PREPARED' && authorization?.status === 'GRANTED';
  const canCheck = !!step?.verification && !!step.execution_id;
  const canPrepare = task.status === 'CREATED' || task.status === 'PLANNING' && step?.status !== 'PREPARED';
  const command = () => ({ task_id: task.task_id, command_id: crypto.randomUUID() });
  return <section key={task.task_id} className="task-thread" aria-label="当前任务" data-testid="task-identity"
    data-task-id={task.task_id} data-status={task.status}>
    <p className="thread-goal" data-testid="saved-goal">{task.goal}</p>
    <p role="status" data-testid="task-status" data-status={task.status}>{taskMessage(task, step, authorization)}</p>
    {task.active_execution_id && <small>暂停或取消后，已发出的操作仍可能继续。</small>}
    {task.result && <Readback result={task.result} />}
    <TaskAuthorizationRequests />
    <div className="thread-actions">
      {canExecute && <button className="thread-primary" data-testid="task-execute" disabled={disabled}
        onClick={() => void agent.run('executeAgentStep', { ...command(), step_id: step.step_id })}>执行已授权步骤</button>}
      {task.status === 'VERIFYING' && canCheck && <button className="thread-primary" data-testid="task-verify" disabled={disabled}
        onClick={() => void agent.run('verifyAgentTask', command())}>验证结果</button>}
      {task.status === 'UNKNOWN' && canCheck && <button className="thread-primary" data-testid="task-recover" disabled={disabled}
        onClick={() => void agent.run('recoverAgentTask', command())}>重新核查</button>}
      {(canPrepare || task.status === 'VERIFYING' || task.status === 'UNKNOWN') && <button
        className={canPrepare || !canCheck ? 'thread-primary' : undefined} data-testid="task-open-desktop"
        onClick={openDesktop}>{canPrepare ? '选择窗口和控件' : '查看桌面'}</button>}
      <TaskControls task={task} />
    </div>
    <TaskDetails detail={detail} editGoal={editGoal} />
  </section>;
}
