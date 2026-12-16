import { useState } from 'react';
import { extensionId, extensionNames } from '../shared/tool-catalog';
import type { AgentAuthorization, AgentStep, AgentTask, AgentToolId, JsonObject, JsonValue, OpenAppId } from '../shared/agent-contract';
import { OPEN_APP_IDS, TEXT_LIMITS } from '../shared/agent-contract';
import type { DesktopVerificationStatus } from '../shared/desktop-contract';
import { Icon } from './icons';
import { agentErrorLabel, TASK_LABELS, VERIFICATION_LABELS } from './product-state';
import { useAgentSession } from './agent-session';

export function VerificationBadge({ status }: { status: DesktopVerificationStatus }) {
  return <span className="verification-badge" data-status={status}>{status} · {VERIFICATION_LABELS[status]}</span>;
}

export const TOOL_NAMES: Record<AgentToolId, string> = {
  ...extensionNames,
  'desktop.app.open': '打开应用',
  'desktop.windows.list': '查看窗口',
  'desktop.inspect': '查看窗口控件',
  'desktop.control.capabilities': '读取控件状态',
  'desktop.control.compare-values': '比对两个窗口的文本',
  'desktop.control.read-text': '读取原文片段',
  'desktop.control.quote-text': '核对原文引文',
  'desktop.control.set-value': '替换控件内容',
  'desktop.control.invoke': '触发控件操作',
};

const APP_NAMES: Record<OpenAppId, string> = { dingtalk: '钉钉', notepad: '记事本', calculator: '计算器' };
export function appName(id: JsonValue | undefined): string | null {
  const key = OPEN_APP_IDS.find(item => item === id);
  return key ? APP_NAMES[key] : null;
}

function actionName(step: AgentStep) {
  return step.tool_id === 'desktop.app.open' ? '打开' + (appName(step.input.app_id) ?? '应用') : TOOL_NAMES[step.tool_id];
}

function expired(authorization?: AgentAuthorization) {
  return authorization?.status === 'EXPIRED' ||
    (authorization?.status === 'PENDING' || authorization?.status === 'GRANTED') && Date.parse(authorization.expires_at) <= Date.now();
}

function pausedMessage(task: AgentTask, step?: AgentStep, authorization?: AgentAuthorization) {
  const code = task.error?.code;
  const reason = code === 'DESKTOP_IN_USE' || code === 'DESKTOP_INPUT_UNAVAILABLE' ? agentErrorLabel(code) : null;
  const paused = (reason ?? '') + '任务已暂停。';
  if (task.active_execution_id || task.active_verification_id) return paused + '正在等待已发出的操作结束。';
  if (step?.tool_id === 'desktop.app.open' && step.status === 'FAILED') {
    return paused + '尚未启动应用。' + (task.metadata.agent_access === 'full' ? '准备好后可以继续。' : '继续后需重新确认。');
  }
  if (step?.tool_id === 'desktop.app.open' && step.status === 'SUCCEEDED') return paused + '操作已发出，继续后先核对结果，不会再次打开应用。';
  const prepared = step?.status === 'PREPARED' && !step.execution_id;
  if (prepared && expired(authorization)) return paused + '授权已过期，请重新发起任务。';
  if (!reason) return paused;
  if (!prepared) return paused + (step?.execution_id && step.verification && !step.verified_evidence
    ? '操作已发出，继续后先核对结果。' : '准备好后可以继续。');
  if (task.metadata.agent_mode !== 'auto' && authorization?.status === 'GRANTED') {
    return paused + '本步未执行。继续任务后请核对目标，再点「执行已授权步骤」。';
  }
  return paused + '本步未执行，准备好后可以继续。';
}

type Excerpt = { title: string; length: number; quote: string; quote_start: number };
function record(value: JsonValue | undefined): value is JsonObject {
  return value != null && typeof value === 'object' && !Array.isArray(value);
}
function excerpt(value: JsonValue): value is Excerpt {
  return record(value) && typeof value.title === 'string' && typeof value.quote === 'string' &&
    typeof value.length === 'number' && Number.isInteger(value.length) && value.length >= 0 && value.length <= TEXT_LIMITS.document &&
    typeof value.quote_start === 'number' && Number.isInteger(value.quote_start) && value.quote_start >= 1 &&
    value.quote_start - 1 + [...value.quote].length <= value.length;
}

export function verifiedComparison(task: AgentTask) {
  const result = task.result;
  if (task.status !== 'COMPLETED' || task.recovery_required || result?.mode !== 'auto_value_comparison' ||
      result.verification_status !== 'VERIFIED' || !record(result.evidence)) return null;
  const { fresh, property, observed } = result.evidence;
  if (fresh !== true || property !== 'compare_values' || !record(observed)) return null;
  const { left, right, equal, first_difference, single_change } = observed;
  if (!excerpt(left) || !excerpt(right) || typeof equal !== 'boolean' || typeof single_change !== 'boolean') return null;
  if (equal ? first_difference !== null || left.length !== right.length :
    typeof first_difference !== 'number' || !Number.isInteger(first_difference) || first_difference < 1 ||
    first_difference > Math.min(left.length, right.length) + 1 || first_difference > Math.max(left.length, right.length)) return null;
  return { left, right, equal, first_difference, single_change };
}

/** A fresh match verifies the quoted text, not the model's interpretation. */
export function citedAnswer(task: AgentTask) {
  const result = task.result;
  if (task.status !== 'COMPLETED' || task.recovery_required || task.metadata.agent_mode !== 'auto' ||
      result?.mode !== 'auto_text_answer' || result.verification_status !== 'VERIFIED' ||
      !record(result.evidence) || !record(result.acceptance_condition)) return null;
  const { answer, acceptance_condition: condition, evidence: { fresh, property, observed } } = result;
  if (fresh !== true || property !== 'quote_text' || condition.property !== property || !excerpt(observed) ||
      typeof answer !== 'string' || !answer.trim() || [...answer].length > TEXT_LIMITS.answer ||
      !observed.quote.trim() || [...observed.quote].length > TEXT_LIMITS.quote ||
      condition.quote !== observed.quote || condition.quote_start !== observed.quote_start ||
      !Array.isArray(condition.sources) || typeof condition.source_index !== 'number') return null;
  const selected = condition.sources[condition.source_index];
  if (!record(selected) || !record(selected.source) || selected.source.title !== observed.title) return null;
  return { answer, observed };
}

function sequenceMessage(task: AgentTask, steps: AgentStep[]): string {
  const writes = steps.filter(item => item.tool_id === 'desktop.control.set-value');
  const result = task.result;
  const checks = result?.checks;
  const valid = !task.recovery_required && task.metadata.agent_mode === 'auto' && result?.mode === 'auto_value_sequence' &&
    result.verification_status === 'VERIFIED' && Array.isArray(checks) && checks.length === writes.length && writes.length > 1 &&
    writes.at(-1)?.step_id === task.current_step_id && writes.every((write, i) => {
      const check = checks[i];
      if (!record(check) || check.step_id !== write.step_id || !record(check.evidence)) return false;
      const { fresh, property, expected, observed } = check.evidence;
      return fresh === true && property === 'value' && typeof observed === 'string' && observed === expected &&
        expected === write.input.value && (i === writes.length - 1 ? !write.continue_after_verify :
          write.continue_after_verify && write.verified_evidence?.fresh === true && write.verified_evidence.observed === observed);
    });
  return valid ? `已逐项复核，${writes.length} 项写入均与预期一致。` : '缺少完整的复核证据，请查看任务详情。';
}

export function taskMessage(task: AgentTask, step?: AgentStep, authorization?: AgentAuthorization, steps: AgentStep[] = []): string {
  const app = step?.tool_id === 'desktop.app.open' ? appName(step.input.app_id) : null;
  if (task.status === 'VERIFYING' && !task.recovery_required) {
    if (task.pause_requested && task.active_verification_id) return '正在等待本次核对结束，再暂停任务…';
    if (app) return '正在核对' + app + '窗口…';
    if (task.active_verification_id) return '正在核对结果…';
  }
  if (task.status === 'FAILED' && (task.error?.code === 'DESKTOP_IN_USE' || task.error?.code === 'DESKTOP_INPUT_UNAVAILABLE')) {
    return agentErrorLabel(task.error.code) + '本步未执行。';
  }
  if (task.status === 'FAILED' || task.status === 'UNKNOWN') {
    switch (task.error?.code) {
      case 'PRECONDITION_CHANGED': return agentErrorLabel(task.error.code) ?? '这次操作未执行。';
      case 'COMPARISON_TOO_LONG': return '单份文本超过 65,536 个字符，无法完整读取。';
      case 'COMPARISON_UNAVAILABLE': return '无法读取完整文本，请检查窗口和控件。';
      case 'COMPARISON_CHANGED': return '复核时文本发生了变化，请重新核查。';
      case 'COMPARISON_TARGET_CHANGED': return '目标窗口或控件已变化，请确认目标后重新发起任务。';
      case 'TEXT_CHANGED': return '阅读期间原文发生了变化，请重新读取。';
      case 'TEXT_RANGE_INVALID': return '指定位置超出了原文范围。';
      case 'TEXT_QUOTE_INVALID': return '引文与指定位置的原文不符。';
      case 'QUOTATION_UNAVAILABLE': return '缺少可复核的引文，请重新读取。';
    }
  }
  if (task.status === 'UNKNOWN' || task.recovery_required) {
    if (task.active_execution_id) return '操作可能仍在进行，请稍后核查结果。';
    if (task.active_verification_id) return '正在重新核查结果…';
    if (!step?.execution_id || !step.verification) return '缺少可核查的执行记录或验证条件，请先查看桌面。';
    if (app && step.status !== 'SUCCEEDED') return '未能核实' + app + '窗口，请手动确认，避免重复打开。';
    if (app) return (agentErrorLabel(task.error?.code) ?? '暂时无法确认' + app + '窗口。') + '重新核查只会查看窗口，不会再次打开应用。';
    return '暂时无法确认结果。重新核查只会读取当前状态，不会重复操作。';
  }
  if (task.status === 'PAUSED') return pausedMessage(task, step, authorization);
  if (task.status === 'CANCELLED') {
    if (authorization?.status === 'DENIED') return '已拒绝这次操作，任务已取消。';
    if (authorization?.status === 'EXPIRED') return '授权已过期，任务已取消。';
    return agentErrorLabel(task.error?.code) ?? '任务已取消。';
  }
  if (task.status === 'FAILED') return agentErrorLabel(task.error?.code) ??
    (task.result?.verification_status === 'FAILED' ? '实际结果与预期不一致。' : '这一步没有成功，请查看任务详情。');
  if (task.status === 'COMPLETED') {
    if (step && extensionId(step.tool_id)) return '已独立核对「' + TOOL_NAMES[step.tool_id] + '」的结果。';
    if (step?.tool_id === 'desktop.app.open') {
      const result = task.result;
      const evidence = result?.evidence;
      return app && task.metadata.agent_mode === 'auto' && result?.mode === 'auto_step_condition' &&
        result.verification_status === 'VERIFIED' && record(evidence) && evidence.fresh === true &&
        evidence.property === 'app_window' && record(evidence.observed) && evidence.observed.app_id === step.input.app_id
        ? '已确认' + app + '窗口可见。' : '缺少有效的窗口核对结果，请查看任务详情。';
    }
    if (task.result?.mode === 'auto_value_sequence' || steps.some(item => item.continue_after_verify)) {
      return sequenceMessage(task, steps);
    }
    if (task.result?.mode === 'auto_text_answer' || step?.tool_id === 'desktop.control.quote-text') {
      const citation = citedAnswer(task);
      return citation ? '模型回答：' + citation.answer : '缺少有效的原文引证，请查看任务详情。';
    }
    if (task.result?.mode === 'auto_value_comparison' || step?.tool_id === 'desktop.control.compare-values') {
      const comparison = verifiedComparison(task);
      if (!comparison) return '缺少有效的比对证据，请查看任务详情。';
      if (comparison.equal) return '两个窗口的文本完全一致。';
      return `${comparison.single_change ? '唯一一处' : '首处'}差异在第 ${comparison.first_difference} 个字符。`;
    }
    return '已重新读取控件，结果与预期一致。';
  }
  if (app && task.active_execution_id && task.pause_requested) return '已请求暂停，正在确认是否已启动' + app + '…';
  if (step && task.active_execution_id) return '正在' + actionName(step) + '…';
  if (task.metadata.agent_mode === 'auto') {
    if (authorization?.status === 'PENDING') return '请确认这次操作。';
    if (task.status === 'VERIFYING') return step?.verification ? '正在核对结果…' : '正在分析读取结果…';
    if (step && authorization?.status === 'GRANTED') return '准备' + actionName(step) + '…';
    if (task.status === 'CREATED' || task.status === 'PLANNING') return '正在规划下一步…';
    return TASK_LABELS[task.status];
  }
  if (task.status === 'VERIFYING' && step && extensionId(step.tool_id)) return step.verification
    ? '已取得工具输出。可以独立核对这一步，或继续添加工具。'
    : '已返回操作记录，请添加读取步骤核对实际结果。';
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

export function TaskControls({ task, authorization }: { task: AgentTask; authorization?: AgentAuthorization }) {
  const agent = useAgentSession();
  const [resuming, setResuming] = useState(false);
  if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(task.status)) return null;
  const command = () => ({ task_id: task.task_id, command_id: crypto.randomUUID() });
  const resume = async () => {
    setResuming(true);
    try { await agent.run('resumeAgentTask', command()); }
    finally { setResuming(false); }
  };
  return <>
    {task.status === 'PAUSED' && !task.recovery_required && !expired(authorization) &&
      <button className="thread-primary" data-testid="task-resume" aria-busy={resuming}
        disabled={!agent.connected || agent.busy || resuming || !!task.active_verification_id || !!task.active_execution_id}
        onClick={() => void resume()}>{resuming ? '正在恢复…' : task.metadata.agent_mode === 'auto' ? '继续执行' : '继续任务'}</button>}
    {task.status !== 'PAUSED' && task.status !== 'UNKNOWN' && !task.recovery_required &&
      <button data-testid="task-pause" disabled={!agent.connected || task.pause_requested}
        onClick={() => void agent.run('pauseAgentTask', command())}><Icon name="pause" />暂停</button>}
    <button data-testid="task-cancel" disabled={!agent.connected || task.cancel_requested}
      onClick={() => void agent.run('cancelAgentTask', command())}>取消任务</button>
  </>;
}
