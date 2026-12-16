import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { agentErrorLabel } from './product-state'
import type { AgentEvent, AgentMethod, AgentRequestMap, AgentResponseMap, AgentResult, AgentTask, TaskDetail } from '../shared/agent-contract'

/** Reject conflicting or missing sequence entries; HTTP replay remains authoritative. */
export function mergeAgentEvents(previous: AgentEvent[], incoming: AgentEvent[]): AgentEvent[] {
  const events = new Map(previous.map((event) => [event.sequence, event]))
  for (const event of incoming) {
    const existing = events.get(event.sequence)
    if (existing && (existing.event_id !== event.event_id || existing.task_id !== event.task_id)) throw new Error('任务事件序号冲突，请重新读取任务。')
    events.set(event.sequence, event)
  }
  const ordered = [...events.values()].sort((a, b) => a.sequence - b.sequence)
  if (ordered.some((event, index) => event.sequence !== index + 1 || event.task_id !== ordered[0].task_id)) throw new Error('任务事件缺失，正在等待重新同步。')
  return ordered
}
type Mutation = Exclude<AgentMethod, 'getAgentTask' | 'listAgentTasks' | 'getAgentTaskEvents' | 'listAgentAuthorizations' | 'listAgentTools'>
export interface AgentSession {
  connected: boolean; tasks: AgentTask[]; selectedId: string | null; detail: TaskDetail | null; events: AgentEvent[]
  busy: boolean; problem: string | null; select: (id: string | null) => void; refresh: () => Promise<void>
  run: <K extends Mutation>(method: K, options: AgentRequestMap[K]) => Promise<TaskDetail | null>
}
export const AgentSessionContext = createContext<AgentSession | null>(null)
export function useAgentSession(): AgentSession {
  const value = useContext(AgentSessionContext)
  if (!value) throw new Error('Task session is unavailable')
  return value
}

export function useAgentTasks(connected: boolean): AgentSession {
  const [tasks, setTasks] = useState<AgentTask[]>([])
  const [selectedId, select] = useState<string | null>(null)
  const [detail, setDetail] = useState<TaskDetail | null>(null)
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const pending = useRef(new Set<string>())
  const selected = useRef(selectedId); selected.current = selectedId
  const update = useCallback((next: TaskDetail) => {
    setTasks((previous) => {
      const current = previous.find((task) => task.task_id === next.task.task_id);
      const newer = current && (current.version > next.task.version || current.last_sequence > next.task.last_sequence) ? current : next.task;
      return [newer, ...previous.filter((task) => task.task_id !== next.task.task_id)].sort((a, b) => b.created_at.localeCompare(a.created_at));
    })
    if (selected.current === next.task.task_id) setDetail((previous) => previous && previous.task.task_id === next.task.task_id &&
      (previous.task.version > next.task.version || previous.task.last_sequence > next.task.last_sequence) ? previous : next)
  }, [])
  const refresh = useCallback(async () => {
    if (!connected) return
    try {
      const listed = await window.openPilot.listAgentTasks({ limit: 100 })
      if (listed.status === 'ok') setTasks(listed.data.tasks)
      else setProblem(`${listed.error.code}：${listed.error.message}`)
      const id = selected.current
      if (id) {
        const response = await window.openPilot.getAgentTask({ task_id: id })
        if (response.status === 'ok') update(response.data)
        else setProblem(`${response.error.code}：${response.error.message}`)
      }
    } catch { setProblem('未能读取任务，请检查 Runtime 连接。') }
  }, [connected, update])
  useEffect(() => { if (connected) void refresh() }, [connected, refresh])
  const expires = detail?.task.task_id === selectedId && (detail.task.metadata.agent_mode === 'auto' || detail.task.status === 'PAUSED')
    ? detail.authorizations.find(item => item.step_id === detail.task.current_step_id &&
      (item.status === 'PENDING' || detail.task.status === 'PAUSED' && item.status === 'GRANTED'))?.expires_at
    : null
  useEffect(() => {
    if (!connected || !selectedId || !expires) return
    // Runtime owns expiration. Ask once at the deadline and let its events settle the task.
    const timer = setTimeout(() => {
      void window.openPilot.listAgentAuthorizations({ task_id: selectedId }).then(result => {
        if (selected.current === selectedId && result.status !== 'ok') setProblem('未能读取授权状态，请刷新任务。')
      }, () => { if (selected.current === selectedId) setProblem('未能读取授权状态，请刷新任务。') })
    }, Math.max(0, Date.parse(expires) - Date.now() + 50))
    return () => clearTimeout(timer)
  }, [connected, selectedId, expires])
  useEffect(() => {
    setDetail(null); setEvents([])
    if (!connected || !selectedId) return
    let active = true
    let cursor = 0
    let received: AgentEvent[] = []
    let detailSequence = 0
    let reading = false
    // A burst of planning events needs only one snapshot plus any events received during that read.
    const syncDetail = async () => {
      if (!active || reading || cursor <= detailSequence) return
      reading = true
      const requested = cursor
      try {
        const result = await window.openPilot.getAgentTask({ task_id: selectedId })
        if (!active) return
        if (result.status === 'ok') {
          detailSequence = result.data.task.last_sequence
          update(result.data)
        } else setProblem(`${result.error.code}：${result.error.message}`)
      } catch {
        if (active) setProblem('任务事件已收到，详情读取失败，请重新读取。')
      } finally {
        reading = false
        if (cursor > requested) void syncDetail()
      }
    }
    const stop = window.openPilot.onTaskEvent((event) => {
      if (!active || event.task_id !== selectedId) return
      try {
        received = mergeAgentEvents(received, [event]); cursor = received.at(-1)?.sequence ?? 0
        setEvents(received)
        void syncDetail()
      } catch (error) {
        setProblem(error instanceof Error ? error.message : '任务事件需要重新同步。')
        void window.openPilot.subscribeTaskEvents({ task_id: selectedId, after_sequence: cursor })
      }
    })
    void (async () => {
      const response = await window.openPilot.getAgentTask({ task_id: selectedId })
      if (!active) return
      if (response.status === 'ok') {
        detailSequence = response.data.task.last_sequence
        update(response.data)
      }
      else { setProblem(`${response.error.code}：${response.error.message}`); return }
      // Replay before subscribing; the subscription resumes from the last fetched sequence.
      for (;;) {
        const replay = await window.openPilot.getAgentTaskEvents({ task_id: selectedId, after_sequence: cursor, limit: 100 })
        if (!active) return
        if (replay.status !== 'ok') { setProblem(`${replay.error.code}：${replay.error.message}`); return }
        received = mergeAgentEvents(received, replay.data.events); cursor = received.at(-1)?.sequence ?? 0
        setEvents(received)
        if (replay.data.events.length < 100) break
      }
      // The replay can include a confirmation or terminal event missing from the initial snapshot.
      void syncDetail()
      const subscription = await window.openPilot.subscribeTaskEvents({ task_id: selectedId, after_sequence: cursor })
      if (active && subscription.status !== 'ok') setProblem(`${subscription.error.code}：事件订阅失败。`)
    })().catch(() => { if (active) setProblem('任务同步未能完成，请重新读取任务。') })
    return () => { active = false; stop(); void window.openPilot.unsubscribeTaskEvents({ task_id: selectedId }) }
  }, [connected, selectedId, update])
  const run = useCallback(async <K extends Mutation,>(method: K, options: AgentRequestMap[K]): Promise<TaskDetail | null> => {
    const key = method + ('task_id' in options ? options.task_id : '')
    const control = method === 'pauseAgentTask' || method === 'cancelAgentTask'
    if (!connected || pending.current.has(key) || pending.current.size > 0 && !control) return null
    pending.current.add(key); setBusy(true); setProblem(null)
    try {
      const call = window.openPilot[method] as (options: AgentRequestMap[K]) => Promise<AgentResult<AgentResponseMap[K]>>
      const response = await call(options)
      if (response.status !== 'ok') {
        const { code, message } = response.error
        setProblem(agentErrorLabel(code) ?? `${code}：${message} 操作不会自动重试。`)
        await refresh()
        return null
      }
      const next = response.data as TaskDetail
      if (method === 'createAgentTask') { selected.current = next.task.task_id; select(next.task.task_id) }
      update(next)
      return next
    } catch { setProblem('未收到任务响应，操作可能已被接受。请读取当前状态，不会自动重试。'); await refresh(); return null }
    finally { pending.current.delete(key); setBusy(pending.current.size > 0) }
  }, [connected, refresh, update])
  return { connected, tasks, selectedId, detail, events, busy, problem, select, refresh, run }
}
