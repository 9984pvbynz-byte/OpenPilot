import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import type { RuntimeSnapshot } from '../shared/runtime-contract';
import { ProductApp } from './product-app';


const INITIAL_SNAPSHOT: RuntimeSnapshot = {
  revision: -1,
  status: 'starting',
  health: 'pending',
  message: null,
  error: null,
};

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

function OpenPilot() { return <ProductApp snapshot={useRuntimeSnapshot()} />; }

const root = document.getElementById('root');
if (!root) throw new Error('OpenPilot root element is missing');

createRoot(root).render(<StrictMode><OpenPilot /></StrictMode>);
