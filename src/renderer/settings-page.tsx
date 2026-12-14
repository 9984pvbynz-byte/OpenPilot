import { useState } from 'react';
import { AICore } from './ai-core';
import { CORE_LABELS, CORE_STATES, type CoreState } from './product-state';
export function SettingsPage({ reducedMotion, onReducedMotion }: { reducedMotion: boolean; onReducedMotion: (value: boolean) => void }) {
  const [preview, setPreview] = useState<CoreState>('IDLE');
  return <section className="content-page settings-page page-enter" aria-labelledby="settings-title"><div className="page-heading"><div><div className="eyebrow">PREFERENCES</div><h1 id="settings-title">让工作空间适合你。</h1><p>当前设置仅在本次会话生效。</p></div></div>
    <div className="glass preference-row"><div><h2>减少动态效果</h2><p>停止 Core 呼吸、轨道运动与页面入场动画。系统的减少动态效果设置始终优先。</p></div><label className="toggle"><input type="checkbox" checked={reducedMotion} onChange={(event) => onReducedMotion(event.target.checked)} />减少动效</label></div>
    <details className="glass design-preview"><summary>AI Core 视觉规范预览 <span className="tag mock-tag">Mock · 仅设计演示</span></summary><p>与真实任务和正式 Core 状态隔离。手动切换不会调用 Runtime，也不代表真实执行。</p><label htmlFor="mock-stage">视觉状态</label><select id="mock-stage" data-testid="mock-stage" value={preview} onChange={(event) => setPreview(event.target.value as CoreState)}>{CORE_STATES.map((state) => <option key={state} value={state}>{state} · {CORE_LABELS[state]}</option>)}</select><AICore state={preview} motion={!reducedMotion} mock /><div className="mock-result" data-testid="mock-result" role="status">Mock · {preview} · {CORE_LABELS[preview]}。这是视觉示例，不是真实任务结果。</div></details>
  </section>;
}
