import type { RuntimeSnapshot } from '../shared/runtime-contract';
import type { DesktopVerificationStatus } from '../shared/desktop-contract';
import { Icon } from './icons';
import { RUNTIME_LABELS, TASK_PHASES, TASK_LABELS, VERIFICATION_LABELS, type DesktopObservation } from './product-state';
import { useAgentSession } from './agent-session';
export function VerificationBadge({ status }: { status: DesktopVerificationStatus }) {
  return <span className="verification-badge" data-status={status}>{status} · {VERIFICATION_LABELS[status]}</span>;
}
export function TaskControls() {
  const agent = useAgentSession();
  const task = agent.detail?.task;
  const terminal = !agent.connected || !task || ['COMPLETED', 'FAILED', 'CANCELLED'].includes(task.status);
  return <div className="task-controls"><p>{task?.active_execution_id || task?.active_verification_id ? '控制请求阻止后续步骤；正在进行的原生调用仍可能继续。' : '任务控制由后端校验。结果不确定时先重新读取验证。'}</p><div>
    <button data-testid="task-pause" disabled={terminal || task?.status === 'PAUSED' || task?.status === 'UNKNOWN' || task?.pause_requested} onClick={() => { if (task) void agent.run('pauseAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() }); }}><Icon name="pause" />暂停</button>
    <button data-testid="task-resume" disabled={!agent.connected || !task || task.status !== 'PAUSED' || task.recovery_required || agent.busy} onClick={() => { if (task) void agent.run('resumeAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() }); }}><Icon name="arrow" />继续</button>
    <button data-testid="task-cancel" disabled={terminal || task?.cancel_requested} onClick={() => { if (task) void agent.run('cancelAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() }); }}><Icon name="stop" />取消</button>
  </div></div>;
}
export function TaskStatusPanel({ snapshot, observation, openDesktop }: { snapshot: RuntimeSnapshot; observation: DesktopObservation | null; openDesktop: () => void }) {
  const connected = snapshot.status === 'connected';
  const agent = useAgentSession();
  const task = agent.detail?.task;
  const active = task?.status;
  const groups = [['UNDERSTANDING'], ['ANALYZING'], ['PLANNING', 'AWAITING_CONFIRMATION'], ['EXECUTING'], ['VERIFYING', 'COMPLETED']];
  return <aside className="glass status-panel" aria-labelledby="agent-status-title">
    <div className="panel-heading"><h2 id="agent-status-title">桌面状态，清晰可见</h2><span className="waveform" aria-hidden="true">⌁</span></div>
    <div className="agent-availability"><span className={`signal ${connected ? 'online' : ''}`} /><div><strong data-testid="agent-state" data-task-status={task?.status}>{task ? TASK_LABELS[task.status] : connected ? '桌面连接就绪' : `Runtime ${RUNTIME_LABELS[snapshot.status]}`}</strong><small>{task?.recovery_required ? '重启恢复检查 · 不会重放操作' : task ? '真实任务状态 · 手动步骤执行' : '请选择或创建任务 · 自主规划尚未接入'}</small></div></div>
    <ol className="status-phases">{TASK_PHASES.map((phase, index) => <li key={phase} aria-current={active && groups[index].includes(active) ? 'step' : undefined}><span>{index + 1}</span><div>{phase}</div><small>{active && groups[index].includes(active) ? '当前' : index < 2 ? '自主能力待接入' : '未处于此阶段'}</small></li>)}</ol>
    <div className="observed-context"><div className="section-kicker"><Icon name="desktop" />最近桌面观察<span>{observation ? connected ? '快照' : '历史快照 · 已断连' : '未读取'}</span></div>
      {observation ? <><strong data-testid="observed-context">{observation.kind === 'windows' ? `${observation.count} 个匹配窗口` : observation.window.title || '无标题窗口'}</strong><p>{observation.kind === 'inspection' ? `${observation.nodeCount} 个控件 · PID ${observation.window.pid}` : '来自真实窗口枚举'}{observation.truncated ? ' · 已截断' : ''}</p><time dateTime={new Date(observation.observedAt).toISOString()}>读取于 {new Date(observation.observedAt).toLocaleTimeString('zh-CN', { hour12: false })}</time></> : <><div className="desktop-outline"><Icon name="desktop" /><span>按需感知，真实反馈</span></div><p>读取窗口后，展示实际环境摘要。截图能力尚未接入。</p></>}
      <button className="text-button" onClick={openDesktop}>查看桌面环境 <Icon name="arrow" /></button>
    </div><TaskControls />
  </aside>;
}
