import { useAgentSession } from './agent-session'
import { Icon } from './icons'

export function TaskAuthorizationRequests() {
  const agent = useAgentSession()
  const task = agent.detail?.task
  const requests = agent.detail?.authorizations.filter((authorization) => authorization.status === 'PENDING') ?? []
  if (!task || !requests.length) return null
  return <div className="task-authorizations" data-testid="task-authorizations">{requests.map((authorization) => <section className="glass goal-card" key={authorization.authorization_id}>
    <div className="section-kicker"><Icon name="shield" />确认这一次操作<span>{authorization.risk_level}</span></div>
    <h3>{authorization.tool_id}</h3><p>授权只适用于此任务、目标控件、输入内容和验证条件。请核对完整范围；授权不会自动执行。</p>
    <details><summary>展开核对本次准确操作范围</summary><pre data-testid="authorization-scope">{JSON.stringify(authorization.requested_scope, null, 2)}</pre></details>
    <p>有效期至 {new Date(authorization.expires_at).toLocaleTimeString('zh-CN', { hour12: false })}</p>
    <div className="task-controls"><div>
      <button className="primary" data-testid="authorization-grant" disabled={!agent.connected || agent.busy || task.status === 'PAUSED' || Date.parse(authorization.expires_at) <= Date.now()} onClick={() => void agent.run('decideAgentAuthorization', { task_id: task.task_id, authorization_id: authorization.authorization_id, decision: 'grant', command_id: crypto.randomUUID() })}>仅批准本次操作</button>
      <button className="secondary" data-testid="authorization-deny" disabled={!agent.connected || agent.busy} onClick={() => void agent.run('decideAgentAuthorization', { task_id: task.task_id, authorization_id: authorization.authorization_id, decision: 'deny', command_id: crypto.randomUUID() })}>拒绝</button>
    </div></div>
  </section>)}</div>
}
