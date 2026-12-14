import { useRef, useState, type FormEvent } from 'react';
import {
  DESKTOP_LIMITS, type DesktopBounds, type DesktopControl, type DesktopError,
  type DesktopInspectData, type DesktopListData, type DesktopWindow,
} from '../shared/desktop-contract';
import { DesktopControlPanel } from './desktop-control';
import type { DesktopObservation } from './product-state';

function describeBounds(bounds: DesktopBounds): string {
  return `(${bounds.left}, ${bounds.top}) · ${bounds.width} × ${bounds.height}`;
}

function ControlNode({ node, depth = 0, selected, disabled, select }: {
  node: DesktopControl; depth?: number; selected: DesktopControl | null; disabled: boolean; select: (node: DesktopControl) => void;
}) {
  return (
    <li>
      <div className="desktop-control" style={{ paddingInlineStart: depth * 12 }}
        data-testid="desktop-control-node" data-control-type={node.control_type}
        data-automation-id={node.automation_id} data-class-name={node.class_name} data-runtime-id={JSON.stringify(node.runtime_id)}>
        <button type="button" className="desktop-control-select" data-testid="control-select"
          data-runtime-id={JSON.stringify(node.runtime_id)} disabled={disabled || !node.runtime_id}
          aria-pressed={selected === node} onClick={() => select(node)}>
          <code>{node.control_type}</code> {node.name || '（无名称）'}
        </button>
        <small>AutomationId：{node.automation_id || '—'} · ClassName：{node.class_name || '—'}</small>
        <small>{describeBounds(node.bounds)}{!node.runtime_id && ' · 无法取得控件标识，仅可查看'}</small>
      </div>
      {node.children.length > 0 && (
        <ul>{node.children.map((child, index) => <ControlNode key={index} node={child} depth={depth + 1}
          selected={selected} disabled={disabled} select={select} />)}</ul>
      )}
    </li>
  );
}

export function DesktopDiscovery({ connected, onObserved }: { connected: boolean; onObserved?: (observation: DesktopObservation) => void }) {
  const [title, setTitle] = useState('');
  const [listing, setListing] = useState<DesktopListData | null>(null);
  const [inspection, setInspection] = useState<DesktopInspectData | null>(null);
  const [selectedControl, setSelectedControl] = useState<DesktopControl | null>(null);
  const [problem, setProblem] = useState<DesktopError | null>(null);
  const [busy, setBusy] = useState<'listing' | 'inspecting' | 'controlling' | null>(null);
  const pending = useRef(false);

  async function perform(kind: 'listing' | 'inspecting', operation: () => Promise<void>) {
    if (!connected || pending.current) return;
    pending.current = true;
    setBusy(kind);
    setProblem(null);
    setInspection(null);
    setSelectedControl(null);
    try {
      await operation();
    } catch {
      setProblem({ code: 'IPC_ERROR', message: '未能收到桌面控件发现响应。', work_may_continue: true });
    } finally {
      pending.current = false;
      setBusy(null);
    }
  }

  function listWindows(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void perform('listing', async () => {
      setListing(null);
      const filter = title.trim();
      const result = await window.openPilot.listDesktopWindows(filter ? { title: filter } : {});
      if (result.status === 'ok') {
        setListing(result.data);
        onObserved?.({ kind: 'windows', count: result.data.windows.length, truncated: result.data.truncated, observedAt: Date.now() });
      }
      else setProblem(result.error);
    });
  }

  function inspectWindow({ hwnd, pid }: DesktopWindow) {
    void perform('inspecting', async () => {
      const result = await window.openPilot.inspectDesktopWindow({ target: { hwnd, pid } });
      if (result.status === 'ok') {
        setInspection(result.data);
        onObserved?.({ kind: 'inspection', window: result.data.window, nodeCount: result.data.node_count, truncated: result.data.truncated, observedAt: Date.now() });
      }
      else setProblem(result.error);
    });
  }

  return (
    <section className="desktop-discovery" aria-labelledby="desktop-heading" aria-busy={busy !== null}>
      <h2 id="desktop-heading">桌面控件操作</h2>
      <p>先选择窗口和控件，再检测能力、执行操作并查看验证结果。</p>
      <form onSubmit={listWindows}>
        <label htmlFor="desktop-title-filter">窗口标题（可选）</label>
        <div className="desktop-search">
          <input id="desktop-title-filter" data-testid="desktop-title-filter" maxLength={DESKTOP_LIMITS.titleLength}
            value={title} onChange={(event) => setTitle(event.currentTarget.value)} disabled={busy !== null}
            placeholder="例如：记事本" />
          <button type="submit" data-testid="desktop-list-submit" disabled={!connected || busy !== null}>查找窗口</button>
        </div>
      </form>

      {busy && <p role="status">{busy === 'listing' ? '正在查找窗口…' : busy === 'inspecting' ? '正在读取控件树…' : '正在处理控件请求…'}</p>}
      {problem && <p className="issue" role="alert" data-testid="desktop-error" data-error-code={problem.code}>
        {problem.message}{problem.work_may_continue && ' 底层操作可能仍在运行。'}
      </p>}
      {listing && (
        listing.windows.length === 0 ? <p role="status">未找到匹配的可见窗口。</p> : (
          <div className="desktop-result">
            <h3>找到 {listing.windows.length} 个窗口{listing.truncated && '（列表已截断）'}</h3>
            <ul className="desktop-windows">
              {listing.windows.map((window) => (
                <li key={`${window.hwnd}:${window.pid}`}>
                  <button type="button" data-testid="desktop-window-option" data-hwnd={window.hwnd} data-pid={window.pid}
                    disabled={!connected || busy !== null} onClick={() => inspectWindow(window)}
                    aria-pressed={inspection?.window.hwnd === window.hwnd && inspection.window.pid === window.pid}>
                    <span>{window.title || '（无标题）'}</span>
                    <small>HWND {window.hwnd} · PID {window.pid} · {describeBounds(window.bounds)}</small>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )
      )}
      {inspection && (
        <div className="desktop-result">
          <h3>{inspection.window.title || '（无标题）'}：{inspection.node_count} 个控件</h3>
          {inspection.truncated && <p>已达到读取上限，控件树只显示部分结果。</p>}
          {inspection.warnings.map(({ code, count }) => <p key={code}>有 {count} 处控件信息无法读取。</p>)}
          <ul className="desktop-tree" data-testid="desktop-tree" tabIndex={0} aria-label="控件树">
            <ControlNode node={inspection.root} selected={selectedControl} disabled={!connected || busy !== null} select={setSelectedControl} />
          </ul>
          {selectedControl?.runtime_id && <DesktopControlPanel key={JSON.stringify(selectedControl.runtime_id)}
            node={selectedControl} inspection={inspection} connected={connected}
            onBusyChange={(pending) => setBusy(pending ? 'controlling' : null)} />}
        </div>
      )}
    </section>
  );
}
