import type { RuntimeSnapshot } from '../shared/runtime-contract';
import type { AgentTask, TaskStatus } from '../shared/agent-contract';
export const CORE_STATES = ['IDLE', 'THINKING', 'PLANNING', 'EXECUTING', 'VERIFYING', 'COMPLETED', 'FAILED', 'PAUSED'] as const;
export type CoreState = typeof CORE_STATES[number];
export const RUNTIME_LABELS: Record<RuntimeSnapshot['status'], string> = {
  starting: '正在连接', connected: '已连接', failed: '连接失败', 'stop-requested': '已请求停止',
  stopping: '正在关闭', stopped: '已停止', 'stop-timeout': '停止超时', 'stop-failed': '停止失败',
};
export function runtimeCoreState(snapshot: RuntimeSnapshot): CoreState {
  return snapshot.status === 'failed' || snapshot.status === 'stop-failed' || snapshot.status === 'stop-timeout' ? 'FAILED' : 'IDLE';
}
export const TASK_LABELS: Record<TaskStatus, string> = {
  CREATED: '已创建', UNDERSTANDING: '理解目标', ANALYZING: '分析环境', PLANNING: '准备步骤',
  AWAITING_CONFIRMATION: '等待操作授权', EXECUTING: '正在执行工具', VERIFYING: '核对结果',
  COMPLETED: '指定步骤结果已验证', FAILED: '已明确失败', UNKNOWN: '结果待核查 · 禁止重放', PAUSED: '已暂停', CANCELLED: '已取消',
};
export function taskCoreState(task: AgentTask | null, snapshot: RuntimeSnapshot): CoreState {
  if (!task) return runtimeCoreState(snapshot);
  if (task.recovery_required) return 'PAUSED';
  switch (task.status) {
    case 'UNDERSTANDING': case 'ANALYZING': return 'THINKING';
    case 'PLANNING': return 'PLANNING';
    case 'EXECUTING': return 'EXECUTING';
    case 'VERIFYING': return 'VERIFYING';
    case 'COMPLETED': return 'COMPLETED';
    case 'FAILED': return 'FAILED';
    case 'PAUSED': case 'UNKNOWN': case 'AWAITING_CONFIRMATION': return 'PAUSED';
    default: return 'IDLE';
  }
}
export const VERIFICATION_LABELS = { VERIFIED: '结果已验证', FAILED: '明确失败', UNKNOWN: '结果无法确认' } as const;

export function agentErrorLabel(code: unknown): string | null {
  switch (code) {
    case 'AUTO_TASK_MANAGED': return '这个任务由自动模式管理，请返回任务查看进度。';
    case 'DESKTOP_IN_USE': return '检测到你正在使用电脑。';
    case 'DESKTOP_INPUT_UNAVAILABLE': return '无法确认鼠标和键盘的使用状态。';
    case 'DESKTOP_ISOLATION_UNAVAILABLE': return '此任务需要独立桌面，当前尚未就绪，未在当前桌面执行。';
    case 'APP_UNSUPPORTED': return '暂不支持打开这个应用。';
    case 'APP_NOT_AVAILABLE': return '没有找到可靠的启动入口，请检查应用是否已安装。';
    case 'APP_GUARD_UNAVAILABLE': return '无法核对当前任务的启动权限，未打开应用。';
    case 'APP_LAUNCH_EXPIRED': return '启动前检查超时，未打开应用。';
    case 'APP_OPEN_CANCELLED': return '启动请求已取消，未打开应用。';
    case 'APP_OPEN_FAILED': return 'Windows 未能启动应用，请检查安装状态和权限。';
    case 'APP_OPEN_UNKNOWN': return '已请求打开应用，暂时无法确认结果。';
    case 'APP_NOT_VISIBLE': return '尚未找到应用的可见窗口。';
    case 'APP_WINDOW_CHANGED': return '核对时应用窗口已变化。';
    case 'APP_WINDOW_UNCONFIRMED': return '暂时无法确认应用窗口。';
    case 'DESKTOP_INPUT_CHANGED': return '执行前检测到新的输入，本步未执行。请先核对目标窗口和内容。';
    case 'UIA_FOCUS_UNAVAILABLE': return '无法确认已关闭自动聚焦，为避免打断你的操作，本步未执行。';
    case 'PRECONDITION_CHANGED': return '执行前控件状态已改变，这次操作未执行。请核对后重新发起任务。';
    case 'PLANNER_SELECTION_INVALID': return '所选模型或渠道已变更或不可用。请重新选择模型，或在设置中检查渠道。';
    case 'PRECONDITION_UNAVAILABLE': return '无法重新确认控件的原始状态，未执行操作。';
    case 'PLANNER_INVALID_RESPONSE': return '模型返回的步骤无法执行，请检查模型设置或调整目标。';
    case 'PLANNER_NO_PROGRESS': return '继续操作不会有新进展，任务已停止。请补充目标或要查找的内容。';
    case 'PLANNER_PLAN_MISMATCH': return '填写清单与目标、当前控件或下一步不一致，已停止。请核对字段名和值。';
    case 'PLANNER_HISTORY_CHANGED': return '规划期间任务记录发生变化，已停止执行。请核对当前状态。';
    case 'PLANNER_CONTEXT_LIMIT': return '已读取的内容太多，模型无法一次处理。请指定要查找的段落或拆分问题。';
    case 'PLANNER_UNAVAILABLE': return '规划模型暂时不可用，请检查模型设置和连接。';
    case 'PLANNER_STOPPED': return '规划已停止，未能确认任务完成。';
    case 'TASK_HISTORY_LIMIT': return '任务记录容量已满。请缩小查找范围后新建任务。';
    case 'AGENT_BUSY': return '自动任务繁忙，请稍后再试。';
    case 'AGENT_LOOP_FAILED': return '自动任务无法继续，请查看任务详情。';
    case 'AUTHORIZATION_EXPIRED': return '这次授权已过期，未执行。';
    default: return null;
  }
}
