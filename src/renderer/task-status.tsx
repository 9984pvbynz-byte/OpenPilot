import type { AgentAuthorization, AgentStep, AgentTask, AgentToolId } from '../shared/agent-contract';
import type { DesktopVerificationStatus } from '../shared/desktop-contract';
import { Icon } from './icons';
import { TASK_LABELS, VERIFICATION_LABELS } from './product-state';
import { useAgentSession } from './agent-session';

export function VerificationBadge({ status }: { status: DesktopVerificationStatus }) {
  return <span className="verification-badge" data-status={status}>{status} · {VERIFICATION_LABELS[status]}</span>;
}

export const TOOL_NAMES: Record<AgentToolId, string> = {
  'desktop.windows.list': '查看窗口',
  'desktop.inspect': '查看窗口控件',
  'desktop.control.capabilities': '读取控件状态',
  'desktop.control.set-value': '替换控件内容',
  'desktop.control.invoke': '触发控件操作',
};

export function taskMessage(task: AgentTask, step?: AgentStep, authorization?: AgentAuthorization): string {
  if (task.status === 'UNKNOWN' || task.recovery_required) {
    if (task.active_execution_id) return '操作可能仍在进行，请稍后核查结果。';
    if (!step?.execution_id || !step.verification) return '缺少可核查的执行记录或验证条件，请先查看桌面。';
    return '暂时无法确认结果。重新核查只会读取当前状态，不会重复操作。';
  }
  if (task.status === 'PAUSED') return '任务已暂停。';
  if (task.status === 'CANCELLED') return '任务已取消。';
  if (task.status === 'FAILED') return task.result?.verification_status === 'FAILED'
    ? '实际结果与预期不一致。' : '这一步没有成功，请查看任务详情。';
  if (task.status === 'COMPLETED') return '已重新读取控件，结果与预期一致。';
  if (task.active_verification_id) return '正在核对结果…';
  if (task.status === 'VERIFYING') return step?.verification
    ? '操作已执行，请重新读取控件，核对结果。'
    : '这一步已执行，尚未指定验证条件。可以继续添加步骤。';
  if (step?.status === 'PREPARED') {
    if (authorization?.status === 'GRANTED') return '已授权，等待执行：' + TOOL_NAMES[step.tool_id] + '。';
    if (authorization?.status === 'DENIED') return '你已拒绝这次操作，未执行。';
    if (authorization?.status === 'EXPIRED') return '这次授权已过期，未执行。';
    return '请确认这次操作。';
  }
  if (task.status === 'CREATED' || task.status === 'PLANNING') return '任务已创建。请选择要操作的窗口和控件。';
  return TASK_LABELS[task.status];
}

export function TaskControls({ task }: { task: AgentTask }) {
  const agent = useAgentSession();
  if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(task.status)) return null;
  const command = () => ({ task_id: task.task_id, command_id: crypto.randomUUID() });
  return <>
    {task.status === 'PAUSED' && !task.recovery_required &&
      <button className="thread-primary" data-testid="task-resume"
        disabled={!agent.connected || agent.busy || !!task.active_verification_id || !!task.active_execution_id}
        onClick={() => void agent.run('resumeAgentTask', command())}>继续任务</button>}
    {task.status !== 'PAUSED' && task.status !== 'UNKNOWN' && !task.recovery_required &&
      <button data-testid="task-pause" disabled={!agent.connected || task.pause_requested}
        onClick={() => void agent.run('pauseAgentTask', command())}><Icon name="pause" />暂停</button>}
    <button data-testid="task-cancel" disabled={!agent.connected || task.cancel_requested}
      onClick={() => void agent.run('cancelAgentTask', command())}>取消任务</button>
  </>;
}
