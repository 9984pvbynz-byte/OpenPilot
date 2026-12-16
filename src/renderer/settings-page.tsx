import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ComposerMenu } from './composer-menu';
import { Icon } from './icons';
import { ModelSettings, type EditorState } from './model-settings';
import { DEFAULT_PREFERENCES, DEPTH_OPTIONS, NODE_OPTIONS, TIMEOUT_OPTIONS, type Preferences } from './preferences';
import './settings-page.css';

const sections = {
  general: { title: '常规', icon: 'settings', subtitle: '设置输入方式和侧栏显示偏好。' },
  tasks: { title: '任务与权限', icon: 'shield', subtitle: '下次新建任务时生效。发送前可以在输入框中单独调整。' },
  models: { title: '模型渠道', icon: 'models', subtitle: '管理模型连接，为不同任务角色分配模型。' },
  desktop: { title: '桌面工具', icon: 'desktop', subtitle: '仅影响手动查找窗口和读取控件树，自动任务使用独立的读取范围。' },
} as const;
type Section = keyof typeof sections;
const sectionIds = Object.keys(sections) as Section[];
type OptionKey = Exclude<keyof Preferences, 'startCollapsed' | 'showRecent'>;
type Row = { title: string; detail: string; control: ReactNode; keywords?: string };
type Group = { section: Section; name: string; rows: Row[] };

export function SettingsPage({ initial, connected, preferences, saveFailed, onChange, onBack, children }: {
  initial: 'general' | 'models'; connected: boolean; preferences: Preferences; saveFailed: boolean;
  onChange: (next: Preferences) => void; onBack: (modelsChanged: boolean) => void; children: ReactNode;
}) {
  const [section, setSection] = useState<Section>(initial);
  const [visitedModels, setVisitedModels] = useState(initial === 'models');
  const [editorState, setEditorState] = useState<EditorState>('ready');
  const modelsChanged = useRef(false);
  const [search, setSearch] = useState('');
  const query = search.trim().toLowerCase();
  const searchBox = useRef<HTMLInputElement>(null);
  const content = useRef<HTMLElement>(null);
  useEffect(() => { content.current?.scrollTo(0, 0); }, [section, query]);

  function select(next: Section) {
    setSearch('');
    setSection(next);
    if (next === 'models') setVisitedModels(true);
    content.current?.focus({ preventScroll: true });
  }
  function back() {
    if (connected && editorState !== 'ready') {
      select('models');
      content.current?.scrollTo(0, 0);
      return;
    }
    onBack(modelsChanged.current);
  }
  function toggle(key: 'startCollapsed' | 'showRecent', title: string) {
    return <button type="button" className="preference-switch" role="switch" data-testid={'pref-' + key}
      aria-label={title} aria-checked={preferences[key]} onClick={() => onChange({ ...preferences, [key]: !preferences[key] })} />;
  }
  function picker<K extends OptionKey>(key: K, label: string, options: readonly Preferences[K][],
    display: (value: Preferences[K]) => string) {
    const current = preferences[key];
    return <ComposerMenu name={`pref-${key}`} label={label} title={display(current)} disabled={false} trigger={display(current)}
      data-access={key === 'defaultAccess' ? String(current) : undefined}>
      {options.map(option => <button type="button" role="menuitemradio" tabIndex={-1} key={option}
        data-testid={`pref-${key}-${option}`} aria-checked={current === option} data-access={key === 'defaultAccess' ? option : undefined}
        onClick={() => onChange({ ...preferences, [key]: option })}>
        <span>{display(option)}</span>{current === option && <Icon name="check" />}
      </button>)}
    </ComposerMenu>;
  }

  const groups: Group[] = [
    { section: 'general', name: '输入', rows: [
      { title: '发送快捷键', keywords: 'Enter Ctrl 回车 换行 键盘', detail: preferences.sendKey === 'enter'
        ? '按 Enter 发送任务，Shift + Enter 换行。' : '按 Ctrl + Enter 发送任务，Enter 换行。',
        control: picker('sendKey', '发送快捷键', ['enter', 'ctrl-enter'], key => key === 'enter' ? 'Enter' : 'Ctrl + Enter') },
    ] },
    { section: 'general', name: '侧栏', rows: [
      { title: '启动时收起侧栏', detail: '下次打开应用时生效。窄窗口下始终收起。',
        control: toggle('startCollapsed', '启动时收起侧栏') },
      { title: '显示最近任务', detail: '隐藏列表后，仍可通过搜索找到历史任务。',
        control: toggle('showRecent', '显示最近任务') },
    ] },
    { section: 'general', name: '本机偏好', rows: [
      { title: '恢复默认设置', detail: '重置常规、任务权限和桌面读取偏好。保留模型渠道、密钥和任务记录。',
        control: <button className="secondary" data-testid="settings-reset" onClick={() => onChange(DEFAULT_PREFERENCES)}
          disabled={Object.keys(DEFAULT_PREFERENCES).every(key =>
            preferences[key as keyof Preferences] === DEFAULT_PREFERENCES[key as keyof Preferences])}>恢复默认</button> },
    ] },
    { section: 'tasks', name: '新建任务', rows: [
      { title: '默认模式', keywords: '规划 自动 手动', detail: '自动模式由模型规划步骤。没有可用的规划模型时，使用手动模式。',
        control: picker('defaultMode', '默认模式', ['auto', 'manual'], mode => mode === 'auto' ? '自动' : '手动') },
      { title: '自动任务默认权限', keywords: '确认 完全访问 授权', detail: '选择完全访问后，新建的自动任务可直接执行支持的控件操作，不再逐步询问。手动任务仍需确认。',
        control: picker('defaultAccess', '自动任务默认权限', ['confirm', 'full'], access => access === 'full' ? '完全访问' : '操作前确认') },
    ] },
    { section: 'desktop', name: '控件树', rows: [
      { title: '最大深度', detail: '从窗口向下查找的层数。找不到嵌套控件时可以调高。',
        control: picker('maxDepth', '最大深度', DEPTH_OPTIONS, count => count + ' 层') },
      { title: '节点上限', detail: '每个窗口最多读取的控件数。达到上限时只显示部分结果。',
        control: picker('maxNodes', '节点上限', NODE_OPTIONS, count => count + ' 个') },
    ] },
    { section: 'desktop', name: '响应时间', rows: [
      { title: '读取超时', detail: '查找窗口和读取控件树的最长等待时间。超时后，底层操作可能仍在运行。',
        control: picker('timeoutMs', '读取超时', TIMEOUT_OPTIONS, ms => ms / 1000 + ' 秒') },
    ] },
    { section: 'models', name: '连接与分配', rows: [
      { title: '模型渠道', keywords: 'API Key Base URL JSON 默认模型 模型设置 规划 上下文',
        detail: '管理服务地址、模型 ID、密钥、连接测试和角色分配。',
        control: <button className="secondary" onClick={() => select('models')}>前往设置<Icon name="arrow" /></button> },
    ] },
  ];
  const results = groups.map(group => ({ ...group, rows: group.rows.filter(row =>
    query ? [sections[group.section].title, group.name, row.title, row.detail, row.keywords]
      .some(text => text?.toLowerCase().includes(query)) : group.section === section && section !== 'models',
  ) })).filter(group => group.rows.length);
  const diagnostics = query ? '连接详情 本机服务 健康检查 最近消息 runtime'.includes(query) : section === 'general';
  const showModels = !query && section === 'models';

  return <div className="settings-view" onKeyDown={event => {
    if (event.nativeEvent.isComposing || event.defaultPrevented) return;
    if (event.key === 'Escape' && search) { setSearch(''); searchBox.current?.focus(); }
    else if (event.key === 'Escape' && section !== 'models') back();
  }}>
    <aside className="settings-nav" aria-label="设置导航">
      <div className="settings-nav-title">
        <button className="icon-button" data-testid="settings-back" title="返回 OpenPilot" aria-label="返回 OpenPilot"
          disabled={connected && editorState === 'busy'} onClick={back}><Icon name="arrow" /></button>
        设置
      </div>
      <div className="task-search settings-search">
        <Icon name="search" />
        <input ref={searchBox} data-testid="settings-search" placeholder="搜索设置" aria-label="搜索设置" value={search}
          onChange={event => setSearch(event.target.value)} />
        {search && <button className="icon-button" aria-label="清空搜索" onClick={() => { setSearch(''); searchBox.current?.focus(); }}>
          <Icon name="close" /></button>}
      </div>
      <nav aria-label="设置分类">
        {sectionIds.map(key => <button key={key} data-testid={'settings-' + key} className="nav-item"
          onClick={() => select(key)} aria-current={!query && key === section ? 'page' : undefined}>
          <Icon name={sections[key].icon} />{sections[key].title}
        </button>)}
      </nav>
    </aside>
    <main ref={content} tabIndex={-1} autoFocus className="settings-content" aria-labelledby="settings-title">
      <div className="settings-page" data-models={showModels}>
        <header>
          <h1 id="settings-title">{query ? '搜索结果' : sections[section].title}</h1>
          <p>{query ? (results.length || diagnostics ? '可以直接修改匹配的设置。' : '没有找到匹配的设置，请尝试其他关键词。')
            : sections[section].subtitle}</p>
        </header>
        {saveFailed && <p className="issue" role="alert">无法保存到本机，本次偏好更改未生效。</p>}
        {results.map(group => <section className="preference-group" key={group.name}>
          <h2>{query && sections[group.section].title + ' · '}{group.name}</h2>
          {group.rows.map(row => <div className="preference-row" key={row.title}>
            <div><h3>{row.title}</h3><p>{row.detail}</p></div>
            {row.control}
          </div>)}
        </section>)}
        {visitedModels && <div hidden={!showModels}>
          {connected ? <ModelSettings onEditorState={setEditorState} onChanged={() => { modelsChanged.current = true; }} />
            : <p className="model-offline" role="status">连接本机服务后即可查看和修改模型设置。</p>}
        </div>}
        <div hidden={!diagnostics}>{children}</div>
      </div>
    </main>
  </div>;
}
