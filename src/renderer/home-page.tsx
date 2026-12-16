import { useEffect, useRef, useState } from 'react';
import type { AgentTaskOptions } from '../shared/agent-contract';
import type { ModelChannel } from '../shared/model-contract';
import { BrandMark, Icon } from './icons';
import { useAgentSession } from './agent-session';
import { ComposerMenu } from './composer-menu';
import type { Preferences } from './preferences';

const permissions = [
  { id: 'confirm', name: '操作前确认', description: '自动查看桌面，执行操作前先询问你。' },
  { id: 'full', name: '完全访问', description: '仅本次任务直接执行已支持的桌面操作，不再逐步询问。' },
] as const;

type Selection = { channel: ModelChannel; id: string };
type ModelList = { channel: ModelChannel; ids: string[] | 'loading' | 'failed' };

// The two streams taper into the wing. Static geometry stays out of the typing path.
const flightLines = Array.from({ length: 17 }, (_, i) => (
  <path key={i} d={`M0 ${42 + i * 3} C135 ${148 - i * 3} 197 ${-48 + 5 * i} 350 66
    M410 66 C543 ${159 - i * 5} 638 ${-35 + 3 * i} 760 ${36 + i * 4}`} />
));

function FlightMark() {
  return <div className="flight-mark" aria-hidden="true">
    <svg className="flight-lines" viewBox="0 0 760 132" fill="none" stroke="currentColor" strokeWidth=".85">
      {flightLines}
    </svg>
    <BrandMark />
  </div>;
}

export function HomePage({ draft, onDraft, onSubmit, preferences, onSettings, modelRevision }: {
  draft: string; onDraft: (value: string) => void; onSubmit: (options: AgentTaskOptions) => void;
  preferences: Preferences; modelRevision: number; onSettings: () => void;
}) {
  const { connected, busy } = useAgentSession();
  const [welcome, setWelcome] = useState(!draft);
  const [channels, setChannels] = useState<ModelChannel[]>();
  const [selection, setSelection] = useState<Selection>();
  const explicitModel = useRef<Selection | undefined>(undefined);
  const [listing, setListing] = useState<ModelList>();
  const [preferAuto, setPreferAuto] = useState(preferences.defaultMode === 'auto');
  const [chosenAccess, setAccess] = useState<Preferences['defaultAccess']>(preferAuto ? preferences.defaultAccess : 'confirm');
  const hasConnected = useRef(false);
  const [failed, setFailed] = useState(false);
  // Apply new defaults on new tasks only. Revoking full access also protects an open draft.
  useEffect(() => {
    if (preferences.defaultAccess === 'confirm') setAccess('confirm');
  }, [preferences.defaultAccess]);
  useEffect(() => {
    setChannels(undefined);
    setSelection(undefined);
    setListing(undefined);
    setFailed(false);
    if (!connected) {
      // Initial startup can precede Runtime readiness. Only reset a live session.
      explicitModel.current = undefined;
      if (hasConnected.current) setAccess('confirm');
      return;
    }
    let active = true;
    function unavailable() {
      if (!active) return;
      setAccess('confirm');
      setFailed(true);
      setChannels([]);
    }
    void Promise.all([window.openPilot.getModelRouting({}), window.openPilot.listModelChannels({})]).then(([routing, listed]) => {
      if (!active) return;
      if (routing.status !== 'ok' || listed.status !== 'ok') return unavailable();
      // Only a completed read counts: development StrictMode can restart the initial effect.
      const refreshing = hasConnected.current;
      hasConnected.current = true;
      const available = listed.data.channels.filter(channel => channel.enabled && channel.provider_id === 'openai-compatible'
        && channel.model_capabilities.text_generation && channel.model_capabilities.structured_output);
      const pinned = explicitModel.current;
      const route = pinned?.channel.id ?? routing.data.roles.planning ?? routing.data.default_channel_id;
      const channel = available.find(item => item.id === route);
      if (channel && (!pinned || channel.updated_at === pinned.channel.updated_at)) {
        setSelection({ channel, id: pinned?.id ?? channel.model_id });
        if (refreshing && !pinned) setAccess('confirm');
      } else {
        // Never silently redirect a task to another provider when its selection became stale.
        setAccess('confirm');
      }
      setChannels(available);
    }, unavailable);
    return () => { active = false; };
  }, [connected, modelRevision]);

  // Only opening the picker contacts a provider. Keep its configured ID usable
  // even for channels that don't implement model discovery.
  async function discover() {
    const channel = selection?.channel;
    if (!channel || (listing?.channel === channel && listing.ids !== 'failed')) return;
    const pending: ModelList = { channel, ids: 'loading' };
    setListing(pending);
    let ids: ModelList['ids'] = 'failed';
    try {
      const result = await window.openPilot.listChannelModels({ channel_id: channel.id, timeout_ms: 8000 });
      if (result.status === 'ok') ids = result.data.models.map(model => model.id).filter(id => id.trim() === id);
    } catch { /* A failed IPC call must not discard the selected channel. */ }
    setListing(current => current === pending ? { channel, ids } : current);
  }

  const automatic = !!selection && preferAuto;
  const access = automatic ? chosenAccess : 'confirm';
  const ctrlToSend = preferences.sendKey === 'ctrl-enter';
  const disabled = !draft.trim() || busy || !connected || !channels;
  const permission = access === 'full' ? permissions[1] : permissions[0];
  const modelLabel = automatic ? selection.id : !channels ? '模型' : channels.length ? '选择模型' : '配置模型';

  return <section className="home-page" aria-labelledby="home-title" data-welcome={welcome}
    onAnimationEnd={event => { if (event.animationName === 'flight') setWelcome(false); }}>
    <FlightMark />
    <h1 id="home-title">想在电脑上做什么？</h1>
    <form className="composer" onSubmit={event => {
      event.preventDefault();
      if (!disabled) onSubmit(automatic ? {
        mode: 'auto', access, planner_model: {
          channel_id: selection.channel.id, channel_updated_at: selection.channel.updated_at, model_id: selection.id,
        },
      } : { mode: 'manual' });
    }}>
      <textarea autoFocus id="goal-input" data-testid="goal-input" aria-label="任务目标"
        value={draft} maxLength={2000} rows={2} placeholder="描述你的任务…"
        onChange={(event) => onDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (ctrlToSend && !event.ctrlKey) return;
          event.preventDefault();
          if (!disabled && !event.repeat) event.currentTarget.form?.requestSubmit();
        }} />
      <div className="composer-bottom">
        <ComposerMenu name="task-access" label="访问权限" data-access={access}
          title={automatic ? permission.name : '手动任务需逐步确认'} disabled={busy || !automatic}
          trigger={<><Icon name="shield" />{permission.name}</>}>
          {permissions.map(item => <button key={item.id} type="button" role="menuitemradio" tabIndex={-1}
            data-testid="task-access-option" data-access={item.id} aria-checked={item.id === access}
            onClick={() => setAccess(item.id)}>
            <span>{item.name}<small>{item.description}</small></span>
            {item.id === access && <Icon name="check" />}
          </button>)}
        </ComposerMenu>
        <button className="composer-mode" type="button" data-testid="task-mode"
          data-mode={automatic ? 'auto' : 'manual'} aria-pressed={automatic} aria-label="自动规划"
          title={automatic ? '自动规划，点击切换为手动。' : selection ? '手动选择步骤，点击切换为自动。' : '选择模型后可自动规划。'}
          disabled={busy || !selection} onClick={() => { setAccess('confirm'); setPreferAuto(!automatic); }}>
          <Icon name={automatic ? 'bolt' : 'manual'} />{automatic ? '自动' : '手动'}
        </button>
        <ComposerMenu name="task-model" label="规划模型" data-channel-id={selection?.channel.id}
          data-model-id={selection?.id} onOpen={discover} disabled={!channels || busy}
          title={automatic ? selection.channel.display_name + ' · ' + selection.id : modelLabel}
          trigger={<><Icon name="models" /><span>{modelLabel}</span></>}>
          {channels?.length === 0 && <p>{failed ? '读取模型设置失败。' : '需启用支持文本和结构化 JSON 的模型渠道。'}</p>}
          {channels?.map(channel => {
            const ids = listing?.channel === channel ? listing.ids : undefined;
            const models = new Set([channel.model_id, ...Array.isArray(ids) ? ids : []]);
            if (selection?.channel === channel) models.add(selection.id);
            return <div role="group" aria-label={channel.display_name} key={channel.id}>
              <p>{channel.display_name}</p>
              {[...models].map(id => {
                const selected = automatic && selection.channel === channel && selection.id === id;
                return <button type="button" key={id} role="menuitemradio" tabIndex={-1}
                  data-testid="task-model-option" data-channel-id={channel.id} data-model-id={id} aria-checked={selected}
                  onClick={() => {
                    if (!automatic) setAccess('confirm');
                    explicitModel.current = { channel, id };
                    setSelection(explicitModel.current);
                    setPreferAuto(true);
                  }}>
                  <span>{id}</span>{selected && <Icon name="check" />}
                </button>;
              })}
              {ids === 'loading' && <p role="status">正在获取更多模型…</p>}
              {ids === 'failed' && <p role="status">未能获取更多模型，重新展开可重试。</p>}
            </div>;
          })}
          <button type="button" role="menuitem" tabIndex={-1} data-testid="task-model-settings" onClick={onSettings}>
            <Icon name="settings" />模型设置
          </button>
        </ComposerMenu>
        <button className="composer-send" data-testid="task-create" type="submit" disabled={disabled} aria-label="创建任务"
          title={ctrlToSend ? '创建任务 (Ctrl+Enter)' : '创建任务 (Enter)'}>
          <Icon name="arrow" />
        </button>
      </div>
    </form>
  </section>;
}
