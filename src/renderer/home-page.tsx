import type { FormEvent } from 'react';
import type { RuntimeSnapshot } from '../shared/runtime-contract';
import { AICore } from './ai-core';
import { Icon, type IconName } from './icons';
import { TaskStatusPanel } from './task-status';
import { taskCoreState, TASK_LABELS, type DesktopObservation, type GoalDraft } from './product-state';
import { useAgentSession } from './agent-session';
const IDEAS: { icon: IconName; label: string; goal: string }[] = [
  { icon: 'folder', label: '整理桌面文件', goal: '帮我整理桌面文件，按类型分类，并列出整理结果。' },
  { icon: 'chart', label: '分析 Excel 数据', goal: '分析销售数据表，找出主要变化并生成一份总结。' },
  { icon: 'file', label: '生成工作总结', goal: '把会议记录整理成工作总结，提取决策和待办事项。' },
];
export function CapabilityStrip() {
  return <div className="capability-strip" aria-label="产品能力与接入情况">{[
    { icon: 'spark', title: 'AI 理解任务', detail: '从你的目标出发', state: '待接入' },
    { icon: 'automation', title: '自主规划执行', detail: '将复杂目标化为行动', state: '待接入' },
    { icon: 'desktop', title: '操作真实桌面', detail: '窗口、控件与 UIA 操作', state: '已接入' },
    { icon: 'shield', title: '验证并交付结果', detail: '已有控件级结果验证', state: '交付待接入' },
  ].map((item) => <div key={item.title}><Icon name={item.icon as IconName} /><div><strong>{item.title}</strong><small>{item.detail}</small></div><span>{item.state}</span></div>)}</div>;
}
export function HomePage({ snapshot, draft, goals, observation, motion, onDraft, onSubmit, openGoal, openDesktop, openTasks }: {
  snapshot: RuntimeSnapshot; draft: string; goals: GoalDraft[]; observation: DesktopObservation | null; motion: boolean;
  onDraft: (value: string) => void; onSubmit: (event: FormEvent) => void; openGoal: (goal: GoalDraft) => void; openDesktop: () => void; openTasks: () => void;
}) {
  const agent = useAgentSession();
  const task = agent.detail?.task ?? null;
  return <section className="home-page page-enter" aria-labelledby="home-title">
    <div className="home-grid"><div className="hero-section">
      <div className="eyebrow"><span /> POWERFUL INTELLIGENCE. BEAUTIFUL EXPERIENCE.</div>
      <AICore state={taskCoreState(task, snapshot)} label={task ? TASK_LABELS[task.status] : undefined} motion={motion && snapshot.status === 'connected' && task?.status !== 'UNKNOWN'} />
      <div className="hero-copy"><h1 id="home-title">你好，我是 <span>OpenPilot</span></h1><p>从一句话开始，让目标与桌面上的行动相连。</p></div>
      <form className="composer glass" onSubmit={onSubmit}>
        <div className="composer-input"><Icon name="spark" /><label className="sr-only" htmlFor="goal-input">描述任务目标</label><textarea id="goal-input" data-testid="goal-input" maxLength={2000} value={draft} onChange={(event) => onDraft(event.target.value)} placeholder="比如：帮我整理桌面文件，并生成一份汇总…" rows={2} /></div>
        <div className="composer-bottom"><span>真实任务 · 本地持久保存</span><button data-testid="task-create" className="primary" type="submit" disabled={!draft.trim() || agent.busy || snapshot.status !== 'connected'}>{agent.busy ? '正在创建…' : '创建任务'} <Icon name="arrow" /></button></div>
      </form>
      <div className="suggestions">{IDEAS.map((idea) => <button key={idea.label} onClick={() => { onDraft(idea.goal); document.getElementById('goal-input')?.focus(); }}><Icon name={idea.icon} />{idea.label}</button>)}</div>
      <p className="honest-note">创建任务后，由你指定桌面步骤并确认授权。自然语言理解与自主规划尚未接入。</p>
    </div><TaskStatusPanel snapshot={snapshot} observation={observation} openDesktop={openDesktop} /></div>
    <section className="glass recent-goals" aria-labelledby="recent-title"><div className="panel-heading"><h2 id="recent-title"><Icon name="spark" />最近任务 <span>本地历史</span></h2><button className="text-button" onClick={openTasks}>任务工作台 <Icon name="arrow" /></button></div>
      {goals.length ? <ul>{goals.map((goal) => <li key={goal.id}><span className="goal-file"><Icon name="file" /></span><div><strong>{goal.text}</strong><small>{new Date(goal.createdAt).toLocaleTimeString('zh-CN', { hour12: false })} 创建</small></div><span className="draft-badge">{TASK_LABELS[agent.tasks.find((item) => item.task_id === goal.id)!.status]}</span><button className="secondary" onClick={() => openGoal(goal)}>查看任务<Icon name="chevron" /></button></li>)}</ul> : <div className="recent-empty"><span className="empty-orbit"><Icon name="tasks" /></span><div><strong>下一件值得完成的事，从这里开始。</strong><p>创建第一个真实任务。任务与执行证据将保留在本机。</p></div><span className="tag">尚无任务记录</span></div>}
    </section><CapabilityStrip />
  </section>;
}
