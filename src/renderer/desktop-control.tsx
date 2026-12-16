import { useRef, useState } from 'react';
import { VerificationBadge } from './task-status';
import { useAgentSession } from './agent-session';
import { TaskAuthorizationRequests } from './task-authorization';
import { TASK_LABELS } from './product-state';
import type { JsonObject } from '../shared/agent-contract';
import {
  DESKTOP_EXPAND_STATES, DESKTOP_LIMITS, DESKTOP_PATTERNS, DESKTOP_TOGGLE_STATES,
  type DesktopActionData, type DesktopCapabilitiesData, type DesktopControl,
  type DesktopInspectData, type DesktopInvokeOptions, type DesktopObservedProperty, type DesktopResult,
} from '../shared/desktop-contract';

function identifiableControls(root: DesktopControl): DesktopControl[] {
  return [root, ...root.children.flatMap(identifiableControls)].filter((node) => node.runtime_id);
}

export function DesktopControlPanel({ node, inspection, connected, onBusyChange }: {
  node: DesktopControl; inspection: DesktopInspectData; connected: boolean; onBusyChange: (busy: boolean) => void;
}) {
  const [capabilities, setCapabilities] = useState<DesktopCapabilitiesData | null>(null);
  const [capabilityProblem, setCapabilityProblem] = useState<string | null>(null);
  const [capabilityRequestId, setCapabilityRequestId] = useState<string | null>(null);
  const agent = useAgentSession();
  const detail = agent.detail?.task.task_id === agent.selectedId ? agent.detail : null;
  const task = detail?.task;
  const automatic = task?.metadata.agent_mode === 'auto';
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [verifyInvoke, setVerifyInvoke] = useState(false);
  const [verificationControl, setVerificationControl] = useState(JSON.stringify(node.runtime_id));
  const [property, setProperty] = useState<DesktopObservedProperty>('value');
  const [expected, setExpected] = useState('');
  const [expectedEnabled, setExpectedEnabled] = useState(true);
  const pending = useRef(false);
  const target = { hwnd: inspection.window.hwnd, pid: inspection.window.pid };
  const control = { runtime_id: node.runtime_id! };
  const controls = identifiableControls(inspection.root);
  const verificationNode = controls.find((entry) => JSON.stringify(entry.runtime_id) === verificationControl);
  const validText = (text: string) => !/[\uD800-\uDFFF]/u.test(text) && !text.includes('\0') && [...text].length <= DESKTOP_LIMITS.maxValueLength;
  const latestStep = detail?.steps.filter((step) => {
    const stepTarget = step.input.target as { hwnd?: number; pid?: number } | null;
    const stepControl = step.input.control as { runtime_id?: number[] } | null;
    return stepTarget?.hwnd === target.hwnd && stepTarget.pid === target.pid && JSON.stringify(stepControl?.runtime_id) === JSON.stringify(control.runtime_id);
  }).at(-1);
  const execution = detail?.executions.find((item) => item.execution_id === latestStep?.execution_id);
  const status = execution?.verification_status;
  const expectedStates = property === 'toggle_state' ? DESKTOP_TOGGLE_STATES : property === 'expand_collapse_state' ? DESKTOP_EXPAND_STATES : null;
  const validExpected = property === 'is_enabled' || (expectedStates ? expectedStates.some((state) => state === expected) : validText(expected));

  async function perform(operation: () => Promise<void>, action = false) {
    if (!connected || pending.current) return;
    pending.current = true;
    setBusy(true);
    onBusyChange(true);
    setCapabilityProblem(null);
    try {
      await operation();
    } catch {
      if (action) setCapabilityProblem('未收到步骤响应，请读取任务状态。不会自动重试。');
      else setCapabilityProblem('未能收到能力检测响应。');
    } finally {
      pending.current = false;
      setBusy(false);
      onBusyChange(false);
    }
  }

  function refreshCapabilities() {
    void perform(async () => {
      setCapabilities(null);
      const response = await window.openPilot.getDesktopControlCapabilities({ target, control });
      setCapabilityRequestId(response.request_id);
      if (response.status === 'ok') {
        setCapabilities(response.data);
        setNeedsRefresh(false);
      } else setCapabilityProblem(`${response.error.code}：${response.error.message}`);
    });
  }

  function invoke() {
    void perform(async () => {
      const options: DesktopInvokeOptions = { target, control };
      if (verifyInvoke && verificationNode?.runtime_id) options.verification = {
        control: { runtime_id: verificationNode.runtime_id }, property,
        expected: property === 'is_enabled' ? expectedEnabled : expected,
      };
      if (!task) return;
      const verification = options.verification && (property === 'value' || property === 'is_enabled') ? { ...options.verification, target, property } : null;
      await agent.run('prepareAgentStep', { task_id: task.task_id, command_id: crypto.randomUUID(), tool_id: 'desktop.control.invoke', input: options as unknown as JsonObject, verification });
    }, true);
  }

  function setControlValue() {
    void perform(async () => {
      if (!task) return;
      await agent.run('prepareAgentStep', { task_id: task.task_id, command_id: crypto.randomUUID(), tool_id: 'desktop.control.set-value', input: { target, control, value } });
    }, true);
  }

  const canOperate = connected && !busy && !needsRefresh;
  const canPrepare = canOperate && !automatic && !agent.busy && task && ['CREATED', 'PLANNING', 'VERIFYING'].includes(task.status) && !task.recovery_required && !detail?.steps.some((step) => ['PREPARED', 'EXECUTING', 'UNKNOWN'].includes(step.status));
  return <section className="control-panel" aria-labelledby="control-heading" aria-busy={busy}>
    <h3 id="control-heading">选中控件：{node.control_type} {node.name || '（无名称）'}</h3>
    <p>{task ? `当前任务：${task.goal} · ${TASK_LABELS[task.status]}` : '请先新建任务，或从侧栏选择一个任务。未选任务时只能查看控件。'}</p>
    <small>Runtime ID：{JSON.stringify(node.runtime_id)}</small>
    <button type="button" data-testid="control-capabilities" disabled={!connected || busy} onClick={refreshCapabilities}>
      {capabilities || needsRefresh ? '重新检测并读取当前状态' : '检测控件能力'}
    </button>
    {capabilityRequestId && <small>检测请求：{capabilityRequestId}</small>}
    {capabilityProblem && <p className="issue" role="alert">{capabilityProblem}</p>}
    {capabilities && <>
      <dl className="control-patterns" data-testid="control-patterns">
        {DESKTOP_PATTERNS.map((pattern) => <div key={pattern} data-pattern={pattern}
          data-supported={String(capabilities.patterns[pattern])}>
          <dt>{pattern}</dt><dd>{capabilities.patterns[pattern] === null ? '检测失败' : capabilities.patterns[pattern] ? '支持' : '不支持'}</dd>
        </div>)}
      </dl>
      <p>控件{capabilities.is_enabled ? '已启用' : '已禁用'} · {capabilities.is_read_only === null ? '只读状态不可用' : capabilities.is_read_only ? '只读' : '可写'}
        {capabilities.is_password && ' · 密码控件禁止操作'}</p>
      {capabilities.pattern_errors.map((error, index) => <p key={`${error.pattern}:${error.code}:${index}`}>{error.pattern}：{error.code}</p>)}
      <label htmlFor="control-current-value">当前 Value</label>
      <pre id="control-current-value" data-testid="control-current-value">{capabilities.current_value === null ? '无法读取或不支持' : capabilities.current_value || '（空值）'}</pre>
      {capabilities.value_truncated && <p>当前 Value 超过显示上限，已截断。</p>}
    </>}
    {capabilities && !automatic && <>
      <label htmlFor="control-value">设置内容（最多 {DESKTOP_LIMITS.maxValueLength} 字符）</label>
      <textarea id="control-value" data-testid="control-value" value={value} maxLength={DESKTOP_LIMITS.maxValueLength * 2}
        onChange={(event) => setValue(event.currentTarget.value)} disabled={!connected || busy} rows={3} />
      {!validText(value) && <p role="alert">内容超长或包含无效字符。</p>}
      <button type="button" data-testid="control-set-value" onClick={setControlValue}
        disabled={!canPrepare || !validText(value) || !capabilities.allowed_operations.includes('set-value')}>准备 SetValue 步骤 · 待授权</button>
      <details className="control-invoke-verification">
        <summary>Invoke 后的读取验证（可选）</summary>
        <label><input type="checkbox" checked={verifyInvoke} disabled={busy} onChange={(event) => setVerifyInvoke(event.currentTarget.checked)} />指定预期状态</label>
        {verifyInvoke && <>
          <label htmlFor="control-verification-target">读取哪个控件</label>
          <select id="control-verification-target" disabled={busy} value={verificationControl}
            onChange={(event) => setVerificationControl(event.currentTarget.value)}>
            {controls.map((entry) => <option key={JSON.stringify(entry.runtime_id)} value={JSON.stringify(entry.runtime_id)}>
              {entry.control_type} {entry.name || entry.automation_id || '（无名称）'} · {JSON.stringify(entry.runtime_id)}
            </option>)}
          </select>
          <label htmlFor="control-verification-property">读取属性</label>
          <select id="control-verification-property" disabled={busy} value={property}
            onChange={(event) => { setProperty(event.currentTarget.value as DesktopObservedProperty); setExpected(''); }}>
            <option value="value">Value</option><option value="is_enabled">IsEnabled</option>
          </select>
          {property === 'is_enabled' ? <label><input type="checkbox" checked={expectedEnabled} disabled={busy}
            onChange={(event) => setExpectedEnabled(event.currentTarget.checked)} />预期启用</label>
            : <><label htmlFor="control-verification-expected">预期值（精确比较）</label>
              {expectedStates ? <select id="control-verification-expected" value={expected} disabled={busy}
                onChange={(event) => setExpected(event.currentTarget.value)}>
                <option value="">请选择预期状态</option>
                {expectedStates.map((state) => <option key={state} value={state}>{state}</option>)}
              </select> : <input id="control-verification-expected" value={expected} disabled={busy} maxLength={DESKTOP_LIMITS.maxValueLength * 2}
                onChange={(event) => setExpected(event.currentTarget.value)} />}</>}
        </>}
      </details>
      <p>准备步骤不会操作电脑。核对本次授权范围后，单独点击执行；完成后仍需独立读取验证。</p>
      <button type="button" data-testid="control-invoke" onClick={invoke}
        disabled={!canPrepare || !capabilities.allowed_operations.includes('invoke') ||
          verifyInvoke && (!verificationNode || !validExpected)}>准备 Invoke 步骤 · 待授权</button>
    </>}
    {!automatic && <TaskAuthorizationRequests />}
    {!automatic && latestStep?.status === 'PREPARED' && <button data-testid="task-execute" disabled={!connected || agent.busy || !detail?.authorizations.some((item) => item.authorization_id === latestStep.authorization_id && item.status === 'GRANTED') || task?.status === 'PAUSED' || task?.status === 'UNKNOWN' || task?.recovery_required} onClick={() => { if (task) void agent.run('executeAgentStep', { task_id: task.task_id, step_id: latestStep.step_id, command_id: crypto.randomUUID() }).then(() => setNeedsRefresh(true)); }}>执行已授权步骤</button>}
    {!automatic && task?.status === 'VERIFYING' && <button data-testid="task-verify" disabled={!connected || agent.busy || !!task.active_execution_id || !!task.active_verification_id} onClick={() => void agent.run('verifyAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() })}>独立读取并验证结果</button>}
    {(task?.status === 'UNKNOWN' || task?.recovery_required) && <button data-testid="task-recover" disabled={!connected || agent.busy} onClick={() => void agent.run('recoverAgentTask', { task_id: task.task_id, command_id: crypto.randomUUID() })}>重新感知与恢复检查</button>}
    {execution && <div className="control-result" data-testid="control-result" data-verification-status={status} role="status">
      <VerificationBadge status={status || 'UNKNOWN'} />
      <small>请求：{execution.request_id} · 执行：{execution.execution_id}</small>
      <p>{execution.executed === true ? '底层报告已执行操作' : execution.executed === false ? '未执行操作' : '无法确认是否已执行'}</p>
      {execution.evidence && <pre>{JSON.stringify(execution.evidence, null, 2)}</pre>}
      {execution.error && <p>{JSON.stringify(execution.error)}</p>}
      {status === 'UNKNOWN' && <p>操作可能已经生效。不会自动重试；请先点击「重新检测并读取当前状态」查看实际结果。</p>}
    </div>}
  </section>;
}
