import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import type { RuntimeSnapshot } from '../shared/runtime-contract';
import { DesktopDiscovery } from './desktop-discovery';
import './styles.css';

const INITIAL_SNAPSHOT: RuntimeSnapshot = {
  revision: -1,
  status: 'starting',
  health: 'pending',
  message: null,
  error: null,
};

const STATUS_LABEL: Record<RuntimeSnapshot['status'], string> = {
  starting: '正在启动',
  connected: '已连接',
  'stop-requested': '已请求停止',
  stopping: '正在关闭',
  stopped: '已停止',
  'stop-timeout': '停止超时',
  'stop-failed': '停止失败',
  failed: '连接失败',
};

const HEALTH_LABEL: Record<RuntimeSnapshot['health'], string> = {
  pending: '等待检查',
  ok: '正常',
  unavailable: '不可用',
};

const eventTimeFormat = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

function useRuntimeSnapshot(): RuntimeSnapshot {
  const [snapshot, setSnapshot] = useState(INITIAL_SNAPSHOT);

  useEffect(() => {
    let active = true;
    let unsubscribe: (() => void) | undefined;

    function receive(next: RuntimeSnapshot) {
      if (active) {
        setSnapshot((previous) => (next.revision > previous.revision ? next : previous));
      }
    }

    function showBridgeFailure() {
      if (active) {
        setSnapshot((previous) => previous.revision >= 0 ? previous : {
          ...previous,
          status: 'failed',
          health: 'unavailable',
          error: '无法读取桌面应用的运行状态。关闭窗口并重新启动 OpenPilot。',
        });
      }
    }

    try {
      const bridge = window.openPilot;
      // Listen first; revisions protect against an older IPC reply arriving later.
      unsubscribe = bridge.onRuntimeSnapshot(receive);
      void bridge.getRuntimeSnapshot().then(receive, showBridgeFailure);
    } catch {
      showBridgeFailure();
    }

    return () => {
      active = false;
      unsubscribe?.();
    };
  }, []);

  return snapshot;
}

function OpenPilot() {
  const { status, health, message, error } = useRuntimeSnapshot();
  const lastEventTime = message ? Date.parse(message.timestamp) : NaN;
  const streamLabel = {
    starting: '等待连接',
    connected: '已连接',
    'stop-requested': '正在关闭',
    stopping: '正在关闭',
    stopped: '已关闭',
    'stop-timeout': '不可用',
    'stop-failed': '不可用',
    failed: '不可用',
  }[status];

  return (
    <div className="workspace">
      <header className="masthead">
        <div className="wordmark">
          <svg viewBox="0 0 36 36" fill="none" aria-hidden="true">
            <rect width="36" height="36" rx="10" fill="currentColor" />
            <path d="M9.5 23.5 18 11l8.5 12.5L18 20l-8.5 3.5Z" stroke="white" strokeWidth="1.7" strokeLinejoin="round" />
            <circle cx="18" cy="25.4" r="1.15" fill="white" />
          </svg>
          <span>OpenPilot</span>
        </div>
        <span className="phase">Phase 1.1</span>
      </header>

      <main className="console" data-status={status} aria-labelledby="page-title">
        <div className="summary">
          <div>
            <h1 id="page-title">运行时连接</h1>
            <p>本地 Python Runtime</p>
          </div>
          <div className="status" role="status" data-testid="runtime-status" data-status={status}>
            <span className="status-dot" aria-hidden="true" />
            {STATUS_LABEL[status]}
          </div>
        </div>

        <dl className="checks" aria-label="连接检查">
          <div className="check">
            <dt>健康检查 <code>GET /health</code></dt>
            <dd data-testid="runtime-health" data-health={health}>{HEALTH_LABEL[health]}</dd>
          </div>
          <div className="check">
            <dt>WebSocket <code>/ws</code></dt>
            <dd>{streamLabel}</dd>
          </div>
        </dl>

        <section className="event" aria-label="最近收到的消息" data-testid="runtime-message">
          <span className="event-marker" aria-hidden="true">›</span>
          <div className="event-content">
            <div className="event-label">最近收到的消息</div>
            {message ? <code>{message.type}</code> : <span className="event-empty">暂无消息</span>}
          </div>
          {message && Number.isFinite(lastEventTime) && (
            <time dateTime={message.timestamp} title={message.timestamp}>{eventTimeFormat.format(lastEventTime)}</time>
          )}
        </section>

        {error && <p className="issue" role="alert" data-testid="runtime-error">{error}</p>}
        <DesktopDiscovery connected={status === 'connected'} />
      </main>
    </div>
  );
}

const root = document.getElementById('root');
if (!root) throw new Error('OpenPilot root element is missing');

createRoot(root).render(<StrictMode><OpenPilot /></StrictMode>);
