import type { JsonValue } from '../shared/agent-contract';
import { useAgentSession } from './agent-session';
import { TOOL_NAMES } from './task-status';

function asObject(value: JsonValue | undefined) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

export function TaskAuthorizationRequests() {
  const agent = useAgentSession();
  const task = agent.detail?.task;
  const requests = agent.detail?.authorizations.filter((item) => item.status === 'PENDING') ?? [];
  if (!task || task.task_id !== agent.selectedId || !requests.length) return null;
  return <div data-testid="task-authorizations">{requests.map((item) => {
    const input = asObject(item.requested_scope.input);
    const target = asObject(input?.target);
    const controlId = asObject(input?.control)?.runtime_id;
    const expired = Date.parse(item.expires_at) <= Date.now();
    const disabled = !agent.connected || agent.busy || task.recovery_required || expired;
    const decide = (decision: 'grant' | 'deny') => void agent.run('decideAgentAuthorization', {
      task_id: task.task_id, authorization_id: item.authorization_id, decision, command_id: crypto.randomUUID(),
    });
    return <section className="thread-authorization" key={item.authorization_id}>
      <strong>{TOOL_NAMES[item.tool_id]}</strong>
      {item.tool_id === 'desktop.control.set-value' && typeof input?.value === 'string' && <>
        <p>以下内容将替换原有的全部文本：</p>
        <blockquote>{input.value || '（清空文本）'}</blockquote>
      </>}
      {typeof target?.hwnd === 'number' && Array.isArray(controlId) &&
        <small>窗口 {target.hwnd} · 控件 {controlId.join('.')}</small>}
      <details>
        <summary>核对完整授权范围 · {item.risk_level}</summary>
        <pre data-testid="authorization-scope">{JSON.stringify(item.requested_scope, null, 2)}</pre>
      </details>
      <small>{expired ? '这次授权已过期。' :
        <>批准后仍需单独执行，有效期至 {new Date(item.expires_at).toLocaleTimeString('zh-CN', { hour12: false })}。</>}</small>
      <div className="thread-actions">
        <button className="thread-primary" data-testid="authorization-grant" disabled={disabled || task.status === 'PAUSED'}
          onClick={() => decide('grant')}>仅批准本次操作</button>
        <button data-testid="authorization-deny" disabled={disabled} onClick={() => decide('deny')}>拒绝</button>
      </div>
    </section>;
  })}</div>;
}
