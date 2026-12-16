import type { AgentExecution, JsonObject, JsonValue } from '../shared/agent-contract';
import { useAgentSession } from './agent-session';
import { appName, TOOL_NAMES } from './task-status';
import { extensionId, extensions } from '../shared/tool-catalog';

function asObject(value: JsonValue | undefined) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

export function targetLabel(executions: AgentExecution[], input: JsonObject | null): string | null {
  const target = asObject(input?.target);
  const id = asObject(input?.control)?.runtime_id;
  if (typeof target?.hwnd !== 'number' || typeof target.pid !== 'number' || !Array.isArray(id) || !id.length) return null;
  const latest = executions.findLast(entry => {
    if (entry.tool_id !== 'desktop.control.capabilities' || entry.status !== 'SUCCEEDED') return false;
    const win = asObject(entry.output?.window);
    const observed = asObject(entry.output?.control)?.runtime_id;
    return win?.hwnd === target.hwnd && win.pid === target.pid && Array.isArray(observed) &&
      observed.length === id.length && observed.every((part, index) => part === id[index]);
  });
  const title = asObject(latest?.output?.window)?.title;
  const control = asObject(latest?.output?.control);
  const name = control?.name || control?.automation_id || control?.control_type;
  return [typeof title === 'string' && title ? title : '窗口 ' + target.hwnd,
    typeof name === 'string' && name ? name : '控件 ' + id.join('.')].join(' · ');
}

export function TaskAuthorizationRequests() {
  const agent = useAgentSession();
  const detail = agent.detail;
  if (!detail || detail.task.task_id !== agent.selectedId) return null;
  const { task } = detail;
  const automatic = task.metadata.agent_mode === 'auto';
  const step = detail.steps.find(item => item.step_id === task.current_step_id);
  const requests = detail.authorizations.filter(item => item.status === 'PENDING' && item.step_id === step?.step_id &&
    item.authorization_id === step.authorization_id && item.tool_id === step.tool_id);
  if (!requests.length) return null;
  return <div data-testid="task-authorizations">{requests.map((item) => {
    const input = asObject(item.requested_scope.input);
    const opening = item.tool_id === 'desktop.app.open';
    const extension = extensionId(item.tool_id) ? extensions[item.tool_id] : null;
    const target = extension ? JSON.stringify(input, null, 2) : opening ? appName(input?.app_id) : targetLabel(detail.executions, input);
    const expired = Date.parse(item.expires_at) <= Date.now();
    const disabled = !agent.connected || agent.busy || task.recovery_required || expired || task.cancel_requested ||
      (automatic && task.status !== 'AWAITING_CONFIRMATION');
    const decide = (decision: 'grant' | 'deny') => void agent.run('decideAgentAuthorization', {
      task_id: task.task_id, authorization_id: item.authorization_id, decision, command_id: crypto.randomUUID(),
    });
    return <section className="thread-authorization" key={item.authorization_id}>
      {opening ? <>
        <strong data-testid="authorization-target">打开{target ?? '应用'}</strong>
        <p>将在当前桌面查找或启动应用，可能切换前台窗口。</p>
      </> : <>
        <strong>{TOOL_NAMES[item.tool_id]}</strong>
        {extension ? <>
          {extension.permission === 'desktop.input' && <p>将激活下方指定的窗口并发送一次输入。</p>}
          <p>本次参数和输出会保留在本机任务记录中。</p>
          <pre data-testid="authorization-target">{target}</pre>
        </> : target && <p data-testid="authorization-target"><bdi>{target}</bdi></p>}
      </>}
      {item.tool_id === 'desktop.control.set-value' && typeof input?.value === 'string' && <>
        <p>以下内容将替换原有的全部文本：</p>
        <blockquote>{input.value || '（清空文本）'}</blockquote>
      </>}
      <details>
        <summary>核对完整授权范围 · {item.risk_level}</summary>
        <pre data-testid="authorization-scope">{JSON.stringify(item.requested_scope, null, 2)}</pre>
      </details>
      <small>{expired ? '这次授权已过期。' :
        <>{step?.continue_after_verify ? '仅确认这次写入，核对通过后继续规划' : automatic ? '确认后执行一次并核对结果' : '批准后仍需单独执行'}，有效期至 {new Date(item.expires_at).toLocaleTimeString('zh-CN', { hour12: false })}。</>}</small>
      <div className="thread-actions">
        <button className="thread-primary" data-testid="authorization-grant"
          disabled={disabled || task.status === 'PAUSED' || task.pause_requested || !target}
          onClick={() => decide('grant')}>{automatic ? '确认并执行' : '仅批准本次操作'}</button>
        <button data-testid="authorization-deny" disabled={disabled} onClick={() => decide('deny')}>拒绝</button>
      </div>
    </section>;
  })}</div>;
}
