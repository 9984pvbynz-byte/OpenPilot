import { BrandMark } from './icons';
import { CORE_LABELS, type CoreState } from './product-state';
export function AICore({ state, compact = false, motion = true, mock = false, label }: { state: CoreState; compact?: boolean; motion?: boolean; mock?: boolean; label?: string }) {
  return <div className={`ai-core ${compact ? 'compact' : ''}`} data-state={state} data-motion={motion ? 'on' : 'off'} data-testid={mock ? 'mock-core' : 'ai-core'} role="img" aria-label={`${mock ? 'Mock 视觉预览' : 'AI Core'}：${label ?? CORE_LABELS[state]}`}>
    <div className="core-halo" /><div className="core-dust" /><div className="core-orbit orbit-back" /><div className="core-orbit orbit-mid" />
    <div className="core-sphere"><div className="sphere-shine" /><BrandMark /><div className="core-state-glyph">{state === 'COMPLETED' ? '✓' : state === 'PAUSED' ? 'Ⅱ' : state === 'FAILED' ? '!' : ''}</div></div>
    <div className="core-orbit orbit-front"><i /></div><div className="core-platform" /><div className="core-particle p-one" /><div className="core-particle p-two" /><div className="core-particle p-three" />
  </div>;
}
