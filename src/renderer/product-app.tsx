import { useEffect, useRef, useState } from 'react';
import type { RuntimeSnapshot } from '../shared/runtime-contract';
import type { AgentTaskOptions } from '../shared/agent-contract';
import { DesktopDiscovery } from './desktop-discovery';
import { ToolCatalog } from './tool-catalog';
import { HomePage } from './home-page';
import { TaskWorkbench } from './task-workbench';
import { SettingsPage } from './settings-page';
import { readPreferences, savePreferences, type Preferences } from './preferences';
import { BrandMark, Icon } from './icons';
import { RUNTIME_LABELS, TASK_LABELS, taskCoreState } from './product-state';
import { AgentSessionContext, useAgentTasks } from './agent-session';
import './product.css';

type Page = 'home' | 'task' | 'desktop';
const narrowWindow = window.matchMedia('(max-width: 760px)');

function ConnectionDetails({ snapshot }: { snapshot: RuntimeSnapshot }) {
  return <details className="connection-details">
    <summary>连接详情</summary>
    <div data-testid="runtime-status" data-status={snapshot.status}>本机服务：{RUNTIME_LABELS[snapshot.status]}</div>
    <div data-testid="runtime-health" data-health={snapshot.health}>健康检查：{snapshot.health === 'ok' ? '正常' : snapshot.health === 'pending' ? '等待检查' : '不可用'}</div>
    <div>最近消息：<span data-testid="runtime-message">{snapshot.message?.type ?? '暂无'}</span></div>
  </details>;
}

export function ProductApp({ snapshot }: { snapshot: RuntimeSnapshot }) {
  const [page, setPage] = useState<Page>('home');
  const [catalog, setCatalog] = useState(false);
  const [settings, setSettings] = useState<'general' | 'models' | null>(null);
  const [preferences, setPreferences] = useState(readPreferences);
  const [saveFailed, setSaveFailed] = useState(false);
  const [modelRevision, setModelRevision] = useState(0);
  const [draft, setDraft] = useState('');
  const [composerKey, setComposerKey] = useState(0);
  const [narrow, setNarrow] = useState(narrowWindow.matches);
  const [collapsed, setCollapsed] = useState(preferences.startCollapsed);
  const [drawer, setDrawer] = useState(false);
  const [sidebarToggled, setSidebarToggled] = useState(false);
  const [search, setSearch] = useState<string | null>(null);
  const main = useRef<HTMLElement>(null);
  const connected = snapshot.status === 'connected';
  const agent = useAgentTasks(connected);
  const sidebarOpen = narrow ? drawer : !collapsed;
  const query = search?.trim().toLowerCase();
  const tasks = search === null && !preferences.showRecent ? [] :
    query ? agent.tasks.filter(task => task.goal.toLowerCase().includes(query)) : agent.tasks;

  useEffect(() => {
    function resize() { setNarrow(narrowWindow.matches); setDrawer(false); setSidebarToggled(false); }
    narrowWindow.addEventListener('change', resize);
    return () => narrowWindow.removeEventListener('change', resize);
  }, []);
  useEffect(() => {
    main.current?.scrollTo(0, 0);
  }, [page, agent.selectedId]);

  function toggleSidebar() {
    setSidebarToggled(true);
    if (narrow) setDrawer(!drawer);
    else setCollapsed(!collapsed);
    requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(sidebarOpen ? '.open-sidebar' : '.close-sidebar')?.focus());
  }
  function navigate(next: Page) {
    setSettings(null);
    setDrawer(false);
    setSearch(null);
    setPage(next);
    requestAnimationFrame(() => {
      if (next === 'home') document.getElementById('goal-input')?.focus();
      else main.current?.focus({ preventScroll: true });
    });
  }
  function openSettings(section: 'general' | 'models') {
    setSidebarToggled(false);
    setDrawer(false);
    setSearch(null);
    setSettings(section);
  }
  function changePreferences(next: Preferences) {
    if (!savePreferences(next)) { setSaveFailed(true); return; }
    setSaveFailed(false);
    setPreferences(next);
  }
  function newTask() {
    // Reset task-specific permissions and model even when already on Home.
    setComposerKey(key => key + 1);
    agent.select(null);
    navigate('home');
  }
  async function saveGoal(options: AgentTaskOptions) {
    const goal = draft.trim();
    if (!goal || !connected || agent.busy) return;
    const result = await agent.run('createAgentTask', {
      command_id: crypto.randomUUID(), goal, ...options,
    });
    if (result) {
      setDraft(current => current.trim() === goal ? '' : current);
      navigate('task');
    }
  }
  return <AgentSessionContext.Provider value={agent}>
    <div className="app-shell" onKeyDown={event => {
      if (event.nativeEvent.isComposing || settings) return;
      if (event.key === 'Escape' && search !== null && sidebarOpen) {
        setSearch(null);
        requestAnimationFrame(() => document.querySelector<HTMLButtonElement>('.search-open')?.focus());
      } else if (event.key === 'Escape' && drawer) toggleSidebar();
      else if (event.ctrlKey && event.key.toLowerCase() === 'n') { event.preventDefault(); newTask(); }
    }}>
      <div className="drawer-shade" hidden={!drawer} aria-hidden="true" onClick={toggleSidebar} />
      <aside className="sidebar" id="sidebar" data-toggled={sidebarToggled} hidden={!!settings || !sidebarOpen}
        inert={!sidebarOpen || !!settings} aria-label="任务导航">
        <div className="brand">
          <BrandMark />OpenPilot
          <button className="icon-button close-sidebar" data-testid="sidebar-close" onClick={toggleSidebar}
            aria-label="收起侧栏" title="收起侧栏"><Icon name="sidebar" /></button>
        </div>
        <button className="nav-item new-task" data-testid="nav-home" onClick={newTask} title="新建任务 (Ctrl+N)">
          <Icon name="compose" />新建任务<kbd aria-hidden="true">Ctrl N</kbd>
        </button>
        {search === null ? <button className="nav-item search-open" data-testid="search-open" onClick={() => setSearch('')}>
          <Icon name="search" />搜索任务
        </button> : <div className="task-search">
          <Icon name="search" />
          <input autoFocus id="task-search" aria-label="搜索最近任务" placeholder="搜索最近任务" value={search}
            onChange={event => setSearch(event.target.value)} />
          <button className="icon-button" aria-label="关闭搜索" onClick={() => setSearch(null)}><Icon name="close" /></button>
        </div>}
        <nav className="history" aria-label="最近任务">
          {(tasks.length > 0 || search !== null) && <h2>最近任务</h2>}
          {search !== null && tasks.length === 0 && <p>没有匹配的任务</p>}
          {tasks.map(task => <button key={task.task_id} className="nav-item history-item" data-testid="history-task"
            title={task.goal + ' · ' + TASK_LABELS[task.status]} data-state={taskCoreState(task, snapshot)}
            aria-current={page === 'task' && task.task_id === agent.selectedId ? 'page' : undefined}
            onClick={() => { agent.select(task.task_id); navigate('task'); }}>
            <Icon name="history" /><span>{task.goal}</span>
          </button>)}
        </nav>
        <button className="nav-item" data-testid="nav-desktop" onClick={() => navigate('desktop')}
          aria-current={page === 'desktop' ? 'page' : undefined}><Icon name="desktop" />桌面工具</button>
        <button className="nav-item nav-settings" data-testid="nav-settings" onClick={() => openSettings('general')}>
          <Icon name="settings" />设置</button>
      </aside>
      <main ref={main} id="main-content" data-page={page} hidden={!!settings} inert={drawer} tabIndex={-1}>
        {(!sidebarOpen || narrow || (page === 'desktop' && agent.selectedId)) && <header className="page-bar">
          {(!sidebarOpen || narrow) && <button className="icon-button open-sidebar" data-testid="sidebar-open"
            aria-label="打开侧栏" title="打开侧栏" aria-controls="sidebar" aria-expanded={sidebarOpen}
            onClick={toggleSidebar}><Icon name="sidebar" /></button>}
          {page === 'desktop' && agent.selectedId && <button className="back-task" data-testid="nav-task"
            onClick={() => navigate('task')}><Icon name="arrow" />返回任务</button>}
        </header>}
        {snapshot.error ? <p className="issue" role="alert" data-testid="runtime-error">{snapshot.error}</p>
          : !connected && <p className="connection-notice" role="status">本机服务{RUNTIME_LABELS[snapshot.status]}</p>}
        {agent.problem && <p className="issue" role="alert" data-testid="task-error">{agent.problem}</p>}
        {page === 'home' && <HomePage key={composerKey} draft={draft} onDraft={setDraft} onSubmit={saveGoal}
          preferences={preferences} modelRevision={modelRevision} onSettings={() => openSettings('models')} />}
        {page === 'task' && <TaskWorkbench editGoal={() => { setDraft(agent.detail?.task.goal ?? draft); newTask(); }}
          openDesktop={() => navigate('desktop')} />}
        <section className="content-page desktop-page" hidden={page !== 'desktop'} aria-label="桌面工具">
          <div className="desktop-tabs">
            <button aria-pressed={!catalog} onClick={() => setCatalog(false)}>控件操作</button>
            <button data-testid="nav-catalog" aria-pressed={catalog} onClick={() => setCatalog(true)}>工具目录</button>
          </div>
          {!connected && <p className="issue">连接已断开，以下仅为上次读取的内容。</p>}
          <div hidden={catalog}><DesktopDiscovery connected={connected} preferences={preferences} /></div>
          {page === 'desktop' && catalog && <ToolCatalog onPrepared={() => navigate('task')} />}
        </section>
      </main>
      {settings ? <SettingsPage initial={settings} connected={connected} preferences={preferences}
        saveFailed={saveFailed} onChange={changePreferences} onBack={modelsChanged => {
          if (modelsChanged) setModelRevision(value => value + 1);
          navigate(page);
        }}>
        <ConnectionDetails snapshot={snapshot} />
      </SettingsPage> : <div hidden><ConnectionDetails snapshot={snapshot} /></div>}
    </div>
  </AgentSessionContext.Provider>;
}
