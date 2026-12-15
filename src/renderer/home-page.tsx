import type { FormEvent } from 'react';
import { Icon } from './icons';
import { useAgentSession } from './agent-session';

export function HomePage({ draft, onDraft, onSubmit }: {
  draft: string; onDraft: (value: string) => void; onSubmit: (event: FormEvent) => void;
}) {
  const { connected, busy } = useAgentSession();
  const disabled = !draft.trim() || busy || !connected;
  return <section className="home-page" aria-labelledby="home-title">
    <h1 id="home-title">想在电脑上做什么？</h1>
    <form className="composer" onSubmit={onSubmit}>
      <textarea autoFocus id="goal-input" data-testid="goal-input" aria-label="任务目标"
        value={draft} maxLength={2000} rows={2} placeholder="描述你的任务…"
        onChange={(event) => onDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          if (!disabled && !event.repeat) event.currentTarget.form?.requestSubmit();
        }} />
      <div className="composer-bottom">
        <span><Icon name="desktop" />本机桌面</span>
        <button data-testid="task-create" type="submit" disabled={disabled} aria-label="创建任务" title="创建任务 (Enter)">
          <Icon name="arrow" />
        </button>
      </div>
    </form>
  </section>;
}
