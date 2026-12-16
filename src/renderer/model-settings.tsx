import { useEffect, useRef, useState } from 'react';
import {
  MODEL_AGENT_ROLES, type ModelAgentRole, type ModelChannel, type ModelChannelConfig,
  type ModelCapabilities, type ModelResult, type ModelRouting,
} from '../shared/model-contract';
import { Icon } from './icons';
import './model-settings.css';

const roles: Record<ModelAgentRole, string> = { main: '主助手', planning: '规划', execution: '执行', verification: '验证' };
const capabilities = { text_generation: '文本生成', structured_output: '结构化 JSON', tool_calling: '工具调用' };
type Probe = 'text' | 'json';
type Draft = Required<ModelChannelConfig> & { model_capabilities: ModelCapabilities };
type Confirmation = 'key' | 'channel';
type Notice = { text: string; error?: boolean };

function draftFor(channel?: ModelChannel): Draft {
  return {
    provider_id: channel?.provider_id ?? 'openai-compatible',
    display_name: channel?.display_name ?? '', base_url: channel?.base_url ?? '', model_id: channel?.model_id ?? '',
    enabled: channel?.enabled ?? true, context_window: channel?.context_window ?? null,
    model_capabilities: channel?.model_capabilities ?? {
      source: 'user', text_generation: true, structured_output: true, tool_calling: false, vision: false, streaming: false,
    },
  };
}

// Only locally defined messages are displayed; upstream error text can contain private data.
const messages: Record<string, string> = {
  INVALID_REQUEST: '请核对渠道信息。地址不能含登录信息、查询参数或锚点；局域网 HTTP 地址需在本机单独授权。',
  INVALID_BASE_URL: '本机未授权此服务地址。请核对 IP、端口和路径，或改用 HTTPS。',
  INVALID_CONFIGURATION: '请输入正确的服务地址、渠道名称和模型 ID。',
  CREDENTIAL_INPUT_CANCELLED: '已取消密钥输入。',
  CREDENTIAL_INPUT_BUSY: '已有密钥输入窗口，请先完成或取消该窗口。',
  CREDENTIAL_INPUT_TIMEOUT: '密钥输入已超时，未提交新密钥。请重新打开输入窗口。',
  CREDENTIAL_INPUT_FAILED: 'Windows 密钥录入未完成，请重新读取本机凭据状态。',
  CREDENTIAL_READ_FAILED: '无法读取 Windows 凭据，请检查本机凭据管理器后重新读取。',
  CREDENTIAL_WRITE_FAILED: 'Windows 凭据写入失败，请重新读取并核对密钥状态。',
  CREDENTIAL_DELETE_FAILED: 'Windows 凭据移除失败，请重新读取并核对密钥状态。',
  CHANNEL_NOT_FOUND: '没有找到此渠道，请重新读取设置。',
  STORAGE_UNAVAILABLE: '无法访问本机模型配置，请检查存储状态后重新读取。',
  INVALID_CREDENTIAL: '密钥格式无效，请核对服务商提供的密钥。',
  CREDENTIAL_REBIND_BLOCKED: '渠道绑定发生变化，请重新读取设置。更换地址前需移除原密钥。',
  CREDENTIAL_NOT_FOUND: '本机未找到该密钥，请重新设置或移除引用。',
  CREDENTIAL_COMPENSATION_FAILED: '密钥状态无法确认，请重新读取并核对后再操作。',
  CHANNEL_IN_USE: '请先在模型分配中解除此渠道的所有引用。',
  CHANNEL_DISABLED: '请先启用并保存此渠道。',
  MODEL_CAPABILITY_UNAVAILABLE: '请先勾选本次测试需要的能力并保存。',
  PROVIDER_AUTH_FAILED: '服务拒绝了身份验证，请核对密钥和地址。',
  PROVIDER_ACCESS_DENIED: '服务拒绝访问，请检查模型权限。',
  PROVIDER_RATE_LIMITED: '服务已限流，请稍后再试。',
  PROVIDER_NETWORK_ERROR: '无法连接到服务，请检查地址和网络。',
  PROVIDER_TLS_FAILED: '无法验证服务的安全证书。',
  PROVIDER_HTTP_ERROR: '服务返回错误，请核对地址、模型 ID 和接口支持情况。',
  INVALID_PROVIDER_RESPONSE: '服务返回的内容不符合兼容协议。',
  MODEL_JSON_INVALID: '返回内容未通过本次 JSON 格式与字段校验。',
  MODEL_BUSY: '模型服务繁忙，请稍后再试。',
};

class ModelFailure extends Error {}
async function read<T>(request: Promise<ModelResult<T>>): Promise<T> {
  const result = await request;
  if (result.status === 'ok') return result.data;
  throw new ModelFailure(result.error.code);
}

function explain(error: unknown): Notice {
  if (!(error instanceof ModelFailure)) return { text: '未收到本地服务响应，请重新读取设置确认结果。', error: true };
  const code = error.message;
  if (code === 'CREDENTIAL_INPUT_CANCELLED') return { text: messages[code] };
  const message = messages[code] ?? (code.endsWith('TIMEOUT')
    ? '等待超时，请求可能仍在处理，未自动重试。'
    : '操作未完成，请核对渠道配置和本机凭据。');
  return { text: message + ' · ' + code, error: true };
}

function channelLabel(channel: ModelChannel) {
  return channel.display_name + ' · ' + channel.model_id + (channel.enabled ? '' : '（已停用）');
}

export type EditorState = 'busy' | 'dirty' | 'ready';

export function ModelSettings({ onChanged, onEditorState }: {
  onChanged: () => void; onEditorState: (state: EditorState) => void;
}) {
  const bridge = window.openPilot;
  const [channels, setChannels] = useState<ModelChannel[]>([]);
  const [routes, setRoutes] = useState<ModelRouting>();
  const [selected, setSelected] = useState<ModelChannel>();
  const [draft, setDraft] = useState(draftFor);
  const [credential, setCredential] = useState<boolean>();
  const [models, setModels] = useState<string[]>([]);
  const [verified, setVerified] = useState<Partial<Record<Probe, boolean>>>({});
  const [confirm, setConfirm] = useState<Confirmation>();
  const [notice, setNotice] = useState<Notice>();
  const [busy, setBusy] = useState('正在读取本机设置…');
  const pending = useRef(false);

  // Serialize actions, including selection changes, until the persisted state has been read back.
  async function run(progress: string, operation: () => Promise<string | void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(progress); setNotice(undefined); setConfirm(undefined);
    try {
      const text = await operation();
      if (text) setNotice({ text });
    } catch (error) {
      setNotice(explain(error));
    } finally {
      pending.current = false;
      setBusy('');
    }
  }

  async function select(channel?: ModelChannel, expectedKey?: boolean) {
    setSelected(channel); setDraft(draftFor(channel)); setCredential(undefined);
    setModels([]); setVerified({});
    if (!channel) return;
    const { configured } = await read(bridge.getModelCredentialStatus({ channel_id: channel.id }));
    if (expectedKey !== undefined && (configured !== expectedKey || !!channel.api_key_reference !== expectedKey))
      throw new ModelFailure('CREDENTIAL_READ_FAILED');
    setCredential(configured);
  }

  async function reload(id?: string, expectedKey?: boolean) {
    const [listed, routing] = await Promise.all([read(bridge.listModelChannels({})), read(bridge.getModelRouting({}))]);
    setChannels(listed.channels); setRoutes(routing);
    const current = listed.channels.find((item) => item.id === id);
    if (expectedKey !== undefined && !current) {
      await select(listed.channels[0]);
      throw new ModelFailure('CHANNEL_NOT_FOUND');
    }
    await select(current ?? listed.channels[0], expectedKey);
  }

  useEffect(() => { void run('正在读取本机设置…', () => reload()); }, []);

  const dirty = JSON.stringify(draft) !== JSON.stringify(draftFor(selected));
  useEffect(() => { onEditorState(busy ? 'busy' : dirty ? 'dirty' : 'ready'); }, [busy, dirty, onEditorState]);
  const compatible = draft.provider_id === 'openai-compatible';
  const hasKey = !!selected?.api_key_reference;
  const unknownKey = !!selected && (credential === undefined || (credential && !hasKey));
  const canCall = selected && compatible && !dirty && selected.enabled && credential === hasKey;
  const binding = selected && routes ? [
    ...(routes.default_channel_id === selected.id ? ['默认模型'] : []),
    ...MODEL_AGENT_ROLES.filter((role) => routes.roles[role] === selected.id).map((role) => roles[role]),
    ...Object.keys(routes.task_types).filter((task) => routes.task_types[task] === selected.id),
  ] : [];

  function edit(changes: Partial<Draft>) {
    setDraft({ ...draft, ...changes }); setNotice(undefined); setVerified({}); setConfirm(undefined);
    if (changes.base_url !== undefined) setModels([]);
  }

  function save() {
    const config = { ...draft, display_name: draft.display_name.trim(), base_url: draft.base_url.trim(), model_id: draft.model_id.trim() };
    // Never send login details or query credentials pasted into the address field over IPC.
    if (/[?#]/.test(config.base_url) || /^https?:\/\/[^/]*@/i.test(config.base_url)) {
      setNotice({ text: messages.INVALID_REQUEST, error: true });
      return;
    }
    void run('正在保存渠道…', async () => {
      const saved = selected
        ? await read(bridge.updateModelChannel({ channel_id: selected.id, changes: config }))
        : await read(bridge.createModelChannel(config));
      onChanged();
      setChannels(selected ? channels.map((item) => item.id === saved.id ? saved : item) : [...channels, saved]);
      await select(saved);
      return '渠道已保存。' + (!selected ? '需要认证时，请在「密钥与连接」中设置密钥。' : '');
    });
  }

  function changeKey(channel: ModelChannel, remove: boolean) {
    void run(remove ? '正在移除密钥…' : '请在 Windows 窗口中输入密钥…', async () => {
      const identity = { channel_id: channel.id };
      try {
        await read(remove ? bridge.deleteModelCredential(identity) : bridge.promptModelCredential(identity));
      } catch (error) {
        if (!(error instanceof ModelFailure && ['CREDENTIAL_INPUT_CANCELLED', 'CREDENTIAL_INPUT_TIMEOUT', 'CREDENTIAL_INPUT_BUSY'].includes(error.message))) {
          setCredential(undefined); setVerified({}); setModels([]);
        }
        throw error;
      }
      onChanged();
      setCredential(undefined); setVerified({}); setModels([]);
      await reload(channel.id, !remove);
      return remove ? '本机密钥已移除。' : '已更新本机密钥，请测试连接。';
    });
  }

  function probe(channel: ModelChannel, kind: Probe) {
    void run(kind === 'text' ? '正在测试文本连接…' : '正在验证 JSON 输出…', async () => {
      setVerified({ ...verified, [kind]: undefined });
      try {
        const result = await read(bridge.testModelChannel({ channel_id: channel.id, probe: kind }));
        if (!result.verified || result.model_id !== channel.model_id || (result.probe ?? 'text') !== kind)
          throw new ModelFailure('MODEL_RESPONSE_INVALID');
        setVerified({ ...verified, [kind]: true });
        return (kind === 'text' ? '文本连接' : 'JSON 校验') + '通过 · ' + result.model_id;
      } catch (error) {
        setVerified({ ...verified, [kind]: false });
        throw error;
      }
    });
  }

  function assign(operation: () => Promise<ModelResult<ModelRouting>>) {
    void run('正在保存模型分配…', async () => {
      setRoutes(await read(operation()));
      onChanged();
      return '模型分配已保存。';
    });
  }

  function options() {
    return channels.map((item) => <option key={item.id} value={item.id} disabled={!item.enabled || item.provider_id !== 'openai-compatible'}>
      {channelLabel(item)}
    </option>);
  }

  const canSave = compatible && dirty && !!draft.display_name.trim() && !!draft.base_url.trim() && !!draft.model_id.trim();
  return <fieldset className="model-settings" aria-label="模型设置" data-testid="model-settings" aria-busy={!!busy} disabled={!!busy}>
    <div className="model-editor">
      <div className="model-row">
        <h2>模型渠道</h2>
        <div className="model-actions">
          <button className="model-link" disabled={dirty} data-testid="model-reload"
            onClick={() => void run('正在读取本机设置…', () => reload(selected?.id))}>重新读取</button>
          {channels.length > 0 && <button className="secondary" data-testid="model-new" disabled={!selected || dirty}
            onClick={() => void run('新建渠道…', () => select())}><Icon name="plus" />新增渠道</button>}
        </div>
      </div>
      <div data-testid="model-notice" className="model-notice" role={notice?.error ? 'alert' : 'status'} data-error={notice?.error}>
        {busy || notice?.text || (dirty ? '有未保存的更改，请先保存或撤销。' : '')}
      </div>
      {routes && <>
        {channels.length > 0 && <select className="model-picker" aria-label="当前渠道" value={selected?.id ?? ''} disabled={dirty} data-testid="model-channel"
          onChange={(event) => void run('正在切换渠道…', () => select(channels.find((item) => item.id === event.target.value)))}>
          {!selected && <option value="">新增渠道</option>}
          {channels.map((item) => <option key={item.id} value={item.id}>{channelLabel(item)}{routes.default_channel_id === item.id ? ' · 默认' : ''}</option>)}
        </select>}
        <div className="model-row model-provider">
          <span>{compatible ? 'OpenAI Compatible' : draft.provider_id + ' · 暂未适配'}</span>
          <label className="model-check"><input type="checkbox" data-testid="model-enabled" checked={draft.enabled}
            disabled={!compatible} onChange={(event) => edit({ enabled: event.target.checked })} />启用渠道</label>
        </div>
        <form onSubmit={(event) => { event.preventDefault(); if (canSave) save(); }} autoComplete="off">
          <fieldset className="model-fields" disabled={!compatible}>
            <label>渠道名称<input required data-testid="model-name" placeholder="例如：日常助手" value={draft.display_name} maxLength={200}
              onChange={(event) => edit({ display_name: event.target.value })} /></label>
            <label>服务地址（Base URL）<input required type="url" data-testid="model-url" placeholder="https://api.example.com/v1" spellCheck={false}
              readOnly={hasKey || unknownKey} maxLength={2048} value={draft.base_url} onChange={(event) => edit({ base_url: event.target.value })} />
              <small>{hasKey ? '移除密钥后可修改地址。' : '填写服务根地址，不含密钥或 /chat/completions。'}</small>
              {/^http:\/\/(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)/.test(draft.base_url.trim()) &&
                <small className="model-warning">局域网 HTTP 需在本机单独授权，密钥和请求将以明文传输。</small>}
            </label>
            <label htmlFor="model-id">模型 ID</label>
            <div className="model-input-row"><input required id="model-id" data-testid="model-id" placeholder="服务商提供的模型标识" spellCheck={false} maxLength={200}
              value={draft.model_id} onChange={(event) => edit({ model_id: event.target.value })} />
              {selected && <button className="secondary" type="button" data-testid="model-fetch" disabled={!canCall}
                onClick={() => void run('正在从服务读取模型…', async () => {
                  setModels([]);
                  const result = await read(bridge.listChannelModels({ channel_id: selected.id }));
                  setModels(result.models.map((model) => model.id));
                  return result.models.length ? '已读取 ' + result.models.length + ' 个模型。选择后请保存渠道。' : '服务没有返回模型，可手动填写模型 ID。';
                })}>获取列表</button>}
            </div>
            {models.length > 0 && <select aria-label="从服务返回的模型中选择" data-testid="model-choices"
              value={models.includes(draft.model_id) ? draft.model_id : ''} onChange={(event) => edit({ model_id: event.target.value })}>
              <option disabled value="">从列表选择模型</option>
              {models.map((id) => <option key={id} value={id}>{id}</option>)}
            </select>}
            {!selected && <p>首次请手填模型 ID，保存后可设置密钥、获取列表。</p>}
            <details data-testid="model-more">
              <summary>模型能力与上下文</summary>
              <p>按服务说明勾选。声明不代表测试通过，当前协议不支持视觉或流式输出。</p>
              <div className="model-actions">
                {(Object.keys(capabilities) as Array<keyof typeof capabilities>).map((key) => <label className="model-check" key={key}>
                  <input type="checkbox" data-testid={'model-cap-' + key} checked={draft.model_capabilities[key]}
                    onChange={(event) => edit({ model_capabilities: { ...draft.model_capabilities, [key]: event.target.checked } })} />
                  {capabilities[key]}
                </label>)}
              </div>
              <label>上下文窗口（可选）<input type="number" data-testid="model-context" min={1} max={20000000} placeholder="Token 数量，未知可留空"
                onInvalid={(event) => { const details = event.currentTarget.closest('details'); if (details) details.open = true; }}
                value={draft.context_window ?? ''} onChange={(event) => edit({ context_window: event.target.value ? Number(event.target.value) : null })} /></label>
            </details>
          </fieldset>
          <div className="model-row model-save-row">
            <div className="model-actions">
              <button className="primary" type="submit" data-testid="model-save" disabled={!canSave}>保存渠道</button>
              {dirty && <button type="button" className="model-link" data-testid="model-reset"
                onClick={() => void run('正在撤销…', () => select(selected))}>撤销更改</button>}
            </div>
            {selected && <button type="button" className="model-link model-danger" data-testid="model-delete" disabled={dirty}
              onClick={() => { setNotice(undefined); setConfirm('channel'); }}>删除渠道</button>}
          </div>
        </form>
        {selected && confirm === 'channel' && (binding.length
          ? <p role="alert" className="model-warning">请先在模型分配中解除引用：{binding.join('、')}。</p>
          : <ConfirmAction text={'确认删除「' + selected.display_name + '」及其本机密钥？'} cancel={() => setConfirm(undefined)}
            accept={() => void run('正在删除渠道…', async () => {
              await read(bridge.deleteModelChannel({ channel_id: selected.id }));
              onChanged();
              const remaining = channels.filter((channel) => channel.id !== selected.id);
              setChannels(remaining);
              await select(remaining[0]);
              return '渠道已删除。';
            })} />)}
      </>}
    </div>
    <div className="model-side">
      <section>
        <div className="model-row"><h2>密钥与连接</h2>
          {selected && <span className="model-state" data-testid="model-key-status" data-active={!unknownKey && credential}>
            {unknownKey ? '状态未知' : credential ? '已设置' : hasKey ? '密钥缺失' : '未设置密钥'}
          </span>}
        </div>
        <p>密钥仅保存在本机的 Windows 凭据管理器中。</p>
        {!busy && unknownKey && <p className="model-warning">请先重新读取设置，确认本机密钥状态。</p>}
        {!busy && hasKey && credential === false && <p className="model-warning">本机缺少已绑定的密钥，请重新设置或移除密钥引用。</p>}
        <div className="model-actions">
          <button className="secondary" data-testid="model-key" disabled={!selected || !compatible || dirty || unknownKey}
            onClick={() => selected && changeKey(selected, false)}>{credential ? '更换密钥' : '设置密钥'}</button>
          {selected && hasKey && <button className="model-link model-danger" data-testid="model-clear-key" disabled={dirty || unknownKey}
            onClick={() => { setConfirm('key'); setNotice(undefined); }}>移除密钥</button>}
        </div>
        {selected && confirm === 'key' && <ConfirmAction text="确认移除此渠道的本机密钥？渠道配置会保留。" accept={() => changeKey(selected, true)} cancel={() => setConfirm(undefined)} />}
        <div className="model-probes">
          {(['text', 'json'] as const).map((kind) => <div className="model-row" key={kind}>
            <button className="secondary" data-testid={'model-test-' + kind}
              disabled={!canCall || !draft.model_capabilities.text_generation || (kind === 'json' && !draft.model_capabilities.structured_output)}
              onClick={() => selected && probe(selected, kind)}>{kind === 'text' ? '测试连接' : '验证 JSON'}</button>
            <span className="model-state" data-testid={'model-result-' + kind} data-active={verified[kind]}>
              {verified[kind] === undefined ? '未测试' : verified[kind] ? '通过' : '未通过'}
            </span>
          </div>)}
          <p>{!selected ? '保存渠道后可测试。' : !draft.enabled ? '启用并保存渠道后可测试。' :
            !draft.model_capabilities.text_generation || !draft.model_capabilities.structured_output ? '请先勾选并保存对应的模型能力。' : ''}
            每次测试会发送一次请求，可能消耗配额。</p>
        </div>
      </section>
      {routes && <section>
        <h2>模型分配</h2>
        <label>默认模型<select data-testid="model-default" value={routes.default_channel_id ?? ''} disabled={dirty || channels.length === 0}
          onChange={(event) => assign(() => bridge.setDefaultModel({ channel_id: event.target.value || null }))}>
          <option value="">未设置</option>{options()}
        </select></label>
        <details data-testid="model-roles">
          <summary>按角色分配</summary>
          <p>选择后立即保存。未指定时优先沿用任务类型设置，其次使用默认模型。</p>
          {MODEL_AGENT_ROLES.map((role) => <label key={role}>{roles[role]}
            <select data-testid={'model-role-' + role} value={routes.roles[role] ?? ''} disabled={dirty}
              onChange={(event) => assign(() => bridge.assignAgentModel({ role, channel_id: event.target.value || null }))}>
              <option value="">继承设置</option>{options()}
            </select>
          </label>)}
          {Object.entries(routes.task_types).map(([task_type, id]) => <label key={task_type}>任务类型 · {task_type}
            <select value={id} disabled={dirty} onChange={(event) => assign(() => bridge.assignTaskModel({ task_type, channel_id: event.target.value || null }))}>
              <option value="">解除分配</option>{options()}
            </select>
          </label>)}
        </details>
        {channels.some((item) => !item.enabled && [routes.default_channel_id, ...Object.values(routes.roles), ...Object.values(routes.task_types)].includes(item.id))
          && <p className="model-warning">存在已停用的分配，使用时不会自动切换到其他模型。</p>}
      </section>}
    </div>
  </fieldset>;
}

function ConfirmAction({ text, accept, cancel }: { text: string; accept: () => void; cancel: () => void }) {
  return <div className="model-confirm" role="group" aria-label={text}>
    <p>{text}</p><div className="model-actions">
      <button className="secondary" data-testid="model-cancel" onClick={cancel}>取消</button>
      <button className="secondary model-danger" data-testid="model-confirm" onClick={accept}>确认删除</button>
    </div>
  </div>;
}
