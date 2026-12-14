import { useState, type FormEvent } from 'react';
import type { RuntimeSnapshot } from '../shared/runtime-contract';
import { DesktopDiscovery } from './desktop-discovery';
import { HomePage } from './home-page';
import { TaskWorkbench } from './task-workbench';
import { SettingsPage } from './settings-page';
import { BrandMark, Icon, type IconName } from './icons';
import { RUNTIME_LABELS, type DesktopObservation, type GoalDraft } from './product-state';
import { AgentSessionContext, useAgentTasks } from './agent-session';
import './product.css';

type Page = 'home' | 'task' | 'desktop' | 'automation' | 'settings';
const NAV: { id: Page; icon: IconName; label: string; caption: string }[] = [
  { id: 'home', icon: 'home', label: '首页', caption: '从目标开始' },
  { id: 'task', icon: 'tasks', label: '任务中心', caption: '理解、行动与结果' },
  { id: 'desktop', icon: 'desktop', label: '桌面环境', caption: '真实环境感知' },
  { id: 'automation', icon: 'automation', label: '自动化中心', caption: '工具与技能 · 规划中' },
  { id: 'settings', icon: 'settings', label: '设置中心', caption: '工作空间偏好' },
];
export function ProductApp({ snapshot }: { snapshot: RuntimeSnapshot }) {
  const [page, setPage] = useState<Page>('home');
  const [draft, setDraft] = useState('');
  const agent = useAgentTasks(snapshot.status === 'connected');
  const goals: GoalDraft[] = agent.tasks.map((task) => ({ id: task.task_id, text: task.goal, createdAt: Date.parse(task.created_at) }));
  const [observation, setObservation] = useState<DesktopObservation | null>(null);
  const [reducedMotion, setReducedMotion] = useState(false);
  const selectedGoal = goals.find((goal) => goal.id === agent.selectedId) ?? null;
  function saveGoal(event: FormEvent) {
    event.preventDefault();
    if (!draft.trim()) return;
    void agent.run('createAgentTask', { command_id: crypto.randomUUID(), goal: draft.trim() }).then((result) => { if (result) setPage('task'); });
  }
  function openGoal(goal: GoalDraft) { agent.select(goal.id); setDraft(goal.text); setPage('task'); }
  const connected = snapshot.status === 'connected';
  return <AgentSessionContext.Provider value={agent}><div className="app-shell" data-reduced-motion={reducedMotion}>
    <a href="#main-content" className="skip-link">跳转到内容</a>
    <aside className="sidebar"><a className="brand" href="#" onClick={(event) => { event.preventDefault(); setPage('home'); }} aria-label="OpenPilot 首页"><BrandMark /><span>OpenPilot<small>AI Desktop Agent</small></span></a>
      <nav aria-label="主导航">{NAV.map((item) => <button key={item.id} title={item.label} aria-label={item.label} aria-current={page === item.id ? 'page' : undefined} onClick={() => setPage(item.id)} data-testid={`nav-${item.id}`}><Icon name={item.icon} /><span>{item.label}<small>{item.caption}</small></span></button>)}</nav>
      <button className="new-task" aria-label="新的目标" title="新的目标" onClick={() => { setDraft(''); agent.select(null); setPage('home'); }}><Icon name="plus" /><span>新的目标</span></button>
      <div className="sidebar-manifesto"><div className="manifesto-orbits" aria-hidden="true" /><BrandMark /><p>让 AI<br />成为你的生产力伙伴。</p><span>POWERFUL INTELLIGENCE.<br />BEAUTIFUL EXPERIENCE.</span></div>
      <div className="local-profile"><span className="avatar"><BrandMark /></span><div>本地工作空间<small><i className={`signal ${connected ? 'online' : ''}`} />{connected ? 'Runtime 已连接' : RUNTIME_LABELS[snapshot.status]}</small></div><span className="version">0.1</span></div>
    </aside>
    <div className="main-shell"><div className="space-backdrop" aria-hidden="true"><div className="space-planet" /><div className="space-horizon" /><div className="space-stars" /></div>
      <header className="topbar"><div><span className="breadcrumb">工作空间</span><span className="slash">/</span>{NAV.find((item) => item.id === page)?.label}</div><div className="connection" data-status={snapshot.status} data-testid="runtime-status" role="status"><i className={`signal ${connected ? 'online' : ''}`} />Runtime {RUNTIME_LABELS[snapshot.status]}</div></header>
      <main id="main-content" tabIndex={-1}>
        {snapshot.error && <p className="issue global-error" role="alert" data-testid="runtime-error">{snapshot.error}</p>}
        {agent.problem && <p className="issue global-error" role="alert" data-testid="task-error">{agent.problem}</p>}
        {page === 'home' && <HomePage snapshot={snapshot} draft={draft} goals={goals} observation={observation} motion={!reducedMotion} onDraft={setDraft} onSubmit={saveGoal} openGoal={openGoal} openDesktop={() => setPage('desktop')} openTasks={() => setPage('task')} />}
        {page === 'task' && <TaskWorkbench snapshot={snapshot} goal={selectedGoal} observation={observation} motion={!reducedMotion} editGoal={() => { if (selectedGoal) setDraft(selectedGoal.text); setPage('home'); }} openDesktop={() => setPage('desktop')} />}
        <section className="content-page desktop-page" hidden={page !== 'desktop'} aria-labelledby="environment-title"><div className="page-heading"><div><div className="eyebrow">DESKTOP CONTEXT</div><h1 id="environment-title">看见真实的工作环境。</h1><p>从当前窗口，到每一个可访问控件。</p></div><span className="tag live-tag">真实 Runtime 数据</span></div><div className="glass environment-banner"><Icon name="desktop" /><div><strong>按需读取，明确验证。</strong><p>这里展示 Windows UIA 快照，不是实时屏幕。手动操作的验证结果不等于自然语言目标已完成。</p></div></div>{!connected && <p className="issue" role="status">Runtime 尚未连接；已有内容仅为历史快照，暂时无法进行新的读取和操作。</p>}<div className="glass desktop-panel"><DesktopDiscovery connected={connected} onObserved={setObservation} /></div></section>
        {page === 'automation' && <section className="content-page page-enter" aria-labelledby="automation-title"><div className="page-heading"><div><div className="eyebrow">TOOLS & SKILLS</div><h1 id="automation-title">让经验，成为下一次的能力。</h1><p>自动化中心 · 规划中的产品位置</p></div></div><div className="glass automation-empty"><Icon name="automation" /><h2>技能与经验复用，尚待接入。</h2><p>当前没有 Workflow 引擎、可运行技能或调度服务。已有的真实控件工具可在桌面环境页手动使用。</p><button className="secondary" onClick={() => setPage('desktop')}>查看已接入的桌面能力<Icon name="arrow" /></button></div></section>}
        {page === 'settings' && <SettingsPage reducedMotion={reducedMotion} onReducedMotion={setReducedMotion} />}
      </main><footer className="runtime-footer"><span>OpenPilot <b>DEVELOPMENT PREVIEW</b></span><span data-testid="runtime-health" data-health={snapshot.health}>健康检查：{snapshot.health === 'ok' ? '正常' : snapshot.health === 'pending' ? '等待检查' : '不可用'}</span><span data-testid="runtime-message">{snapshot.message?.type ?? '等待 Runtime 消息'}</span></footer>
    </div>
  </div></AgentSessionContext.Provider>;
}
