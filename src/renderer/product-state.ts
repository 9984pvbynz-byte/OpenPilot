import type { RuntimeSnapshot } from '../shared/runtime-contract';
import type { DesktopWindow } from '../shared/desktop-contract';
import type { AgentTask, TaskStatus } from '../shared/agent-contract';
export const CORE_STATES = ['IDLE', 'THINKING', 'PLANNING', 'EXECUTING', 'VERIFYING', 'COMPLETED', 'FAILED', 'PAUSED'] as const;
export type CoreState = typeof CORE_STATES[number];
export const CORE_LABELS: Record<CoreState, string> = { IDLE: '空闲', THINKING: '理解目标', PLANNING: '制定计划', EXECUTING: '执行操作', VERIFYING: '验证结果', COMPLETED: '已完成', FAILED: '异常', PAUSED: '已暂停' };
export const RUNTIME_LABELS: Record<RuntimeSnapshot['status'], string> = {
  starting: '正在连接', connected: '已连接', failed: '连接失败', 'stop-requested': '已请求停止',
  stopping: '正在关闭', stopped: '已停止', 'stop-timeout': '停止超时', 'stop-failed': '停止失败',
};
export function runtimeCoreState(snapshot: RuntimeSnapshot): CoreState {
  return snapshot.status === 'failed' || snapshot.status === 'stop-failed' || snapshot.status === 'stop-timeout' ? 'FAILED' : 'IDLE';
}
export interface GoalDraft { id: string; text: string; createdAt: number }
export const TASK_LABELS: Record<TaskStatus, string> = {
  CREATED: '已创建 · 等待手动步骤', UNDERSTANDING: '理解目标', ANALYZING: '分析环境', PLANNING: '手动步骤已准备',
  AWAITING_CONFIRMATION: '等待操作授权', EXECUTING: '正在执行工具', VERIFYING: '等待独立读取验证',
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
export type DesktopObservation = { observedAt: number } & (
  | { kind: 'windows'; count: number; truncated: boolean }
  | { kind: 'inspection'; window: DesktopWindow; nodeCount: number; truncated: boolean }
);
export const TASK_PHASES = ['理解任务需求', '分析桌面环境', '制定执行计划', '跨应用执行', '验证并交付结果'];
export const VERIFICATION_LABELS = { VERIFIED: '结果已验证', FAILED: '明确失败', UNKNOWN: '结果无法确认' } as const;
