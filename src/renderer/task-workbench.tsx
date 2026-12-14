import type { RuntimeSnapshot } from '../shared/runtime-contract';
import type { JsonObject } from '../shared/agent-contract';
import { AICore } from './ai-core';
import { Icon } from './icons';
import { TaskStatusPanel, VerificationBadge } from './task-status';
import { taskCoreState, TASK_LABELS, type DesktopObservation, type GoalDraft } from './product-state';
import { useAgentSession } from './agent-session';
import { TaskAuthorizationRequests } from './task-authorization';

function TaskResult({ result }: { result: JsonObject }) {
  const evidence = result.evidence && typeof result.evidence === 'object' && !Array.isArray(result.evidence) ? result.evidence : null;
  const observed = evidence?.observed;
  const verified = result.verification_status === 'VERIFIED' && evidence?.fresh === true;
  return <div className="task-result-summary" data-verification-status={result.verification_status}>
    <strong>{verified ? '已独立读取，结果符合本次验收条件。' : result.verification_status === 'FAILED' ? '实际读回结果与本次预期不一致。' : '验证结果待核查，请先重新感知。'}</strong>
    <p>结论仅对应你指定的控件、步骤与验收条件。</p>
    {(typeof observed === 'string' || typeof observed === 'boolean') && <div className="task-result-observed"><small>{evidence?.property === 'value' ? '完整读回内容' : '读回控件状态'}</small><blockquote>{typeof observed === 'boolean' ? observed ? '已启用' : '已禁用' : observed || '（空值）'}</blockquote></div>}
    <details><summary>查看完整原始验证证据</summary><pre data-testid="task-result">{JSON.stringify(result, null, 2)}</pre></details>
  </div>;
}

export function TaskWorkbench({ snapshot, goal, observation, motion, editGoal, openDesktop }: {
  snapshot: RuntimeSnapshot; goal: GoalDraft | null; observation: DesktopObservation | null; motion: boolean; editGoal: () => void; openDesktop: () => void;
}) {
  const agent = useAgentSession();
  const detail = agent.detail;
  const task = detail?.task ?? null;
  const terminal = !task || ['COMPLETED', 'FAILED', 'CANCELLED'].includes(task.status);
  return <section className="content-page page-enter" aria-labelledby="task-title">
    <div className="page-heading"><div><div className="eyebrow">MISSION WORKSPACE</div><h1 id="task-title">每一步，都向结果靠近。</h1><p>理解、行动与验证，应当清晰可见。</p></div><span className="tag" data-testid="task-status" data-status={task?.status}>{task ? TASK_LABELS[task.status] : '请选择真实任务'}</span></div>
    <div className="workbench-grid"><div className="workbench-main">
      <article className="glass goal-card"><div className="section-kicker"><Icon name="tasks" />原始目标<span>本地任务历史</span></div><h2 data-testid="saved-goal">{task?.goal || goal?.text || '你想完成什么？'}</h2>
        <p>本阶段由你指定桌面步骤与验收条件。任务不会自动理解自然语言，也不会自主规划。</p>
        <label htmlFor="task-selection">查看任务</label><select id="task-selection" data-testid="task-selection" value={agent.selectedId ?? ''} onChange={(event) => agent.select(event.target.value || null)}><option value="">选择任务…</option>{agent.tasks.map((item) => <option key={item.task_id} value={item.task_id}>{item.goal} · {TASK_LABELS[item.status]}</option>)}</select>
        <button className="text-button" onClick={editGoal}>创建另一个目标<Icon name="arrow" /></button><button className="text-button" data-testid="task-refresh" disabled={!agent.connected} onClick={() => void agent.refresh()}>重新读取任务</button>
        {task && <div data-testid="task-identity" data-task-id={task.task_id} data-status={task.status}><small data-testid="task-id" data-task-id={task.task_id}>{task.task_id}</small></div>}
      </article>
      <div className="intent-plan-grid"><article className="glass empty-section"><div className="section-kicker"><Icon name="spark" />AI 对目标的理解</div><h3>{task?.normalized_goal || '自然语言理解尚未接入'}</h3><p>原始目标已保留。手动指定的工具步骤不代表 AI 已理解整个目标。</p><span className="tag">保留独立能力边界</span></article>
        <article className="glass empty-section"><div className="section-kicker"><Icon name="automation" />本次手动步骤</div>{detail?.steps.length ? <ol>{detail.steps.map((step) => <li key={step.step_id}><strong>{step.tool_id}</strong><small> · {step.status}</small><details><summary>查看参数和预期结果</summary><pre>{JSON.stringify({ input: step.input, verification: step.verification }, null, 2)}</pre></details></li>)}</ol> : <><h3>尚未指定步骤</h3><div className="plan-placeholder" aria-hidden="true"><i /><i /><i /></div><p>进入桌面环境，选择真实控件，准备一次明确的操作。</p></>}</article></div>
      <TaskAuthorizationRequests />
      <article className="glass execution-section"><div className="panel-heading"><h2><Icon name="desktop" />实际执行反馈</h2><span className="tag">{task ? TASK_LABELS[task.status] : '尚未开始'}</span></div><div className="execution-empty"><AICore state={taskCoreState(task, snapshot)} label={task ? TASK_LABELS[task.status] : undefined} compact motion={motion && snapshot.status === 'connected' && task?.status !== 'UNKNOWN'} /><div><h3>{task?.recovery_required ? '需要恢复检查，不会重放操作。' : task ? TASK_LABELS[task.status] : '准备好环境，等待真实行动。'}</h3><p>只执行用户指定并经后端校验的步骤。工具返回成功后仍需独立读取，核对预期结果。</p><button className="secondary" onClick={openDesktop}>查看桌面环境<Icon name="arrow" /></button></div></div>
        {detail?.steps.filter((step) => step.status === 'PREPARED').map((step) => { const granted = detail.authorizations.some((item) => item.authorization_id === step.authorization_id && item.status === 'GRANTED'); return <button className="primary" key={step.step_id} data-testid="task-execute" disabled={!agent.connected || agent.busy || !granted || terminal || task?.status === 'PAUSED' || task?.status === 'UNKNOWN' || task?.recovery_required} onClick={() => void agent.run('executeAgentStep', { task_id: step.task_id, step_id: step.step_id, command_id: crypto.randomUUID() })}>{granted ? '执行已授权步骤' : '等待本次操作授权'}</button>; })}
        {detail?.executions.map((execution) => <div className="control-result" key={execution.execution_id} data-testid="task-execution" data-status={execution.status}><strong>{execution.tool_id} · {execution.status}</strong><VerificationBadge status={execution.verification_status} /><p>{execution.executed === true ? '底层报告已执行' : execution.executed === false ? '底层报告未执行' : '无法确认底层执行情况'}{execution.work_may_continue ? ' · 底层工作可能继续' : ''}</p><small>{execution.execution_id}</small>{execution.evidence && <details><summary>执行证据</summary><pre>{JSON.stringify(execution.evidence, null, 2)}</pre></details>}</div>)}
      </article>
      <article className="glass delivery-section"><div className="panel-heading"><h2><Icon name="shield" />验证与交付</h2><span className="tag">{task?.status === 'COMPLETED' ? '独立读取已验证' : '以真实证据为准'}</span></div><p>完成状态仅对应用户指定的步骤与验收条件。UNKNOWN 表示结果待核查，不能重试副作用操作；恢复命令只会重新感知和验证。</p>
        <div className="task-controls"><div><button data-testid="task-verify" className="primary" disabled={!agent.connected || agent.busy || task?.status !== 'VERIFYING' || !!task?.active_execution_id || !!task?.active_verification_id} onClick={() => { if (task) void agent.run('verifyAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() }); }}>独立读取并验证结果</button><button data-testid="task-recover" disabled={!agent.connected || agent.busy || !task || !(task.status === 'UNKNOWN' || task.recovery_required)} onClick={() => { if (task) void agent.run('recoverAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() }); }}>重新感知与恢复检查</button></div></div>
        <div className="verification-legend" aria-label="验证状态说明">{(['VERIFIED', 'FAILED', 'UNKNOWN'] as const).map((status) => <VerificationBadge key={status} status={status} />)}</div>
        {task?.result ? <TaskResult result={task.result} /> : <div className="delivery-placeholder"><Icon name="file" /><span>尚无最终验证证据。</span></div>}
        {task?.error && <pre className="issue">{JSON.stringify(task.error, null, 2)}</pre>}
      </article>
      <article className="glass execution-section"><div className="panel-heading"><h2><Icon name="tasks" />真实任务事件</h2><span className="tag" data-testid="task-event-count">{agent.events.length} 条 · sequence 可核对</span></div><ol data-testid="task-event-list">{agent.events.map((event) => <li key={event.event_id} data-testid="task-event" data-event-type={event.type} data-sequence={event.sequence} data-type={event.type}><strong>#{event.sequence} {event.type}</strong><time dateTime={event.timestamp}> · {new Date(event.timestamp).toLocaleTimeString('zh-CN', { hour12: false })}</time><details><summary>事件详情</summary><pre>{JSON.stringify(event.data, null, 2)}</pre></details></li>)}</ol>{!agent.events.length && <p>选择任务后，从后端读取持久化事件；随后实时接收新事件。</p>}</article>
    </div><TaskStatusPanel snapshot={snapshot} observation={observation} openDesktop={openDesktop} /></div>
  </section>;
}
