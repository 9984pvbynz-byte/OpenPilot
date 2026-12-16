import { useEffect, useState, type FormEvent } from 'react';
import { AUTOMATIC_TOOLS, type AgentTool, type JsonObject } from '../shared/agent-contract';
import { catalogId, extensionId, extensions, fields, validExtensionInput, type ExtensionId } from '../shared/tool-catalog';
import { useAgentSession } from './agent-session';
import { TOOL_NAMES } from './task-status';
import './tool-catalog.css';

const labels: Record<string, string> = {
  text: '文本', query: '查找内容', destination: '新文件路径', path: '相对路径', sheet: '工作表名',
  range: '单元格范围', page: '页码', first: '起始页', last: '结束页', index: '索引（从 0 开始）',
  offset: '起始位置（从 0 开始）', left: '第一项', right: '第二项', template: '模板路径', csv: 'CSV 内容',
  actual: '实际值', expected: '预期值', width: '宽度', height: '高度', selector: 'CSS 选择器',
  value: '选项值', tab: '标签页 ID', delta: '滚动像素', url: 'HTTPS 地址', app_id: '应用',
  hwnd: '窗口句柄 HWND', pid: '进程 PID', automation_id: 'AutomationId',
  edit_hwnd: '焦点编辑框 HWND', title: '完整窗口标题', keys: '按键', language: 'OCR 语言（auto 或语言标签）',
  button: '鼠标按键', state: '目标状态', to_x: '终点 X', to_y: '终点 Y',
};

function name(tool: AgentTool) {
  return catalogId(tool.tool_id) ? tool.name : TOOL_NAMES[tool.tool_id];
}
function category(tool: AgentTool) {
  return tool.category ?? (tool.tool_id === 'desktop.app.open' ? '应用管理' : '桌面感知');
}
function entry(tool: AgentTool) {
  if (tool.unavailable_reason) return tool.entry === 'registered' ? '待接入' : '环境缺失';
  if (tool.entry === 'both') return '手动 · 本地自动';
  if (tool.entry === 'manual') return '手动';
  return AUTOMATIC_TOOLS.some(id => id === tool.tool_id) ? '自动' : '手动 · 自动';
}

function ToolForm({ id, onPrepared }: { id: ExtensionId; onPrepared: () => void }) {
  const agent = useAgentSession();
  const task = agent.detail?.task;
  const step = agent.detail?.steps.at(-1);
  const attach = task && task.task_id === agent.selectedId && task.metadata.agent_mode !== 'auto' &&
    !task.recovery_required && !task.active_verification_id && !task.active_execution_id &&
    (task.status === 'CREATED' || task.status === 'VERIFYING' || task.status === 'PLANNING' && step?.status !== 'PREPARED');
  const spec = extensions[id];
  const inputs = Object.entries(spec.inputs);
  const [problem, setProblem] = useState('');

  async function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const input: JsonObject = {};
    for (const [key, type] of inputs) {
      const value = String(data.get(key) ?? '');
      input[key] = fields[type].type === 'integer' ? Number(value) : value;
    }
    if (!validExtensionInput(id, input)) {
      setProblem('请核对参数的格式、长度和范围。');
      return;
    }
    setProblem('');
    const target = attach ? task : (await agent.run('createAgentTask', {
      command_id: crypto.randomUUID(), mode: 'manual', goal: spec.name,
    }))?.task;
    if (!target) return;
    const result = await agent.run('prepareAgentStep', {
      command_id: crypto.randomUUID(), task_id: target.task_id, tool_id: id, input,
    });
    if (result) onPrepared();
  }

  return <form onSubmit={prepare}>
    {spec.entry === 'both' && <p>自动模式可输入「{spec.name}{inputs.length ? '：待处理文本' : ''}」，由本机直接处理。</p>}
    {inputs.some(([, type]) => type === 'path') && <p>路径相对 OpenPilot 数据目录下的 workspace。用 . 表示根目录，输出须使用新文件名。</p>}
    {id.startsWith('browser.') && <p>使用任务独享的无头 Edge 会话，先新建标签页。跨步骤请沿用同一个手动任务。</p>}
    {spec.permission === 'desktop.input' && <p>将激活指定窗口。鼠标使用物理屏幕坐标，键盘仅支持有焦点的标准 Edit 编辑框。</p>}
    <div className="tool-fields">{inputs.map(([key, type]) => {
      const field = fields[type];
      return <label key={key}>{labels[key] ?? key}
        {field.enum ? <select name={key}>{field.enum.map(v => <option key={v}>{v}</option>)}</select>
          : type === 'text' ? <textarea rows={3} name={key} maxLength={4096} />
          : <input name={key} required type={field.type === 'integer' ? 'number' : 'text'}
            min={field.minimum} max={field.maximum} maxLength={field.maxLength} pattern={field.pattern}
            defaultValue={type === 'offset' ? 0 : key === 'language' ? 'auto' : key === 'path' && id === 'fs.list' ? '.' : undefined} />}
      </label>;
    })}</div>
    {problem && <p role="alert">{problem}</p>}
    <p>参数与结果保存在本机任务记录中。{spec.risk === 'HIGH' && '执行前需单独授权。'}</p>
    {attach && <p>当前任务 · <bdi>{task.goal}</bdi></p>}
    <button className="prepare-tool" disabled={!agent.connected || agent.busy} type="submit">
      {attach ? '添加到当前任务' : '新建手动任务并准备步骤'}
    </button>
  </form>;
}

export function ToolCatalog({ onPrepared }: { onPrepared: () => void }) {
  const { connected } = useAgentSession();
  const [tools, setTools] = useState<AgentTool[]>();
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState('');
  const [group, setGroup] = useState('');
  const [available, setAvailable] = useState(false);
  const [selected, setSelected] = useState('');
  useEffect(() => {
    let active = true;
    setTools(undefined);
    setFailed(false);
    if (connected) void window.openPilot.listAgentTools({}).then(response => {
      if (!active) return;
      if (response.status === 'ok') setTools(response.data.tools);
      else setFailed(true);
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [connected, revision]);

  if (!connected) return <p role="status">等待连接本机服务…</p>;
  if (failed) return <p role="alert">无法读取工具目录。<button onClick={() => setRevision(revision + 1)}>重新读取</button></p>;
  if (!tools) return <p role="status">正在读取工具目录…</p>;
  const groups = [...new Set(tools.map(category))];
  const filtered = tools.filter(tool => (!group || group === category(tool)) && (!available || !tool.unavailable_reason) &&
    [tool.tool_id, name(tool), category(tool)].some(value => value.toLowerCase().includes(query.trim().toLowerCase())));
  return <section className="tool-catalog" aria-label="工具目录">
    <h2>工具目录</h2>
    <p data-testid="catalog-count">{tools.length} 项已注册 · {tools.filter(t => !t.unavailable_reason).length} 项已接入 · {groups.length} 个类别</p>
    <div className="catalog-filters">
      <input type="search" aria-label="搜索工具" placeholder="搜索工具名称或 ID" value={query} onChange={e => setQuery(e.target.value)} />
      <select aria-label="工具类别" value={group} onChange={e => setGroup(e.target.value)}>
        <option value="">全部类别</option>{groups.map(item => <option key={item}>{item}</option>)}
      </select>
      <label><input type="checkbox" checked={available} onChange={e => setAvailable(e.target.checked)} /> 仅已接入</label>
    </div>
    {!filtered.length && <p role="status">没有匹配的工具</p>}
    {filtered.map(tool => {
      const id = tool.tool_id;
      const open = selected === id;
      return <article key={id} data-tool={id}>
        <button className="catalog-row" aria-expanded={open} onClick={() => setSelected(open ? '' : id)}>
          <span>{name(tool)}<small>{id}</small></span>
          <span>{category(tool)}</span><span data-disabled={!!tool.unavailable_reason}>{entry(tool)}</span>
          <span aria-hidden="true">{open ? '−' : '+'}</span>
        </button>
        {open && <div className="catalog-detail">
          <small>{tool.risk_level} · {tool.required_permissions.join(' · ')} · {tool.timeout / 1000} 秒</small>
          {tool.unavailable_reason ? <p>{tool.unavailable_reason}</p>
            : extensionId(id) ? <ToolForm id={id} onPrepared={onPrepared} />
            : <p>{entry(tool) === '自动' ? '由自动任务调用。' : '可在「控件操作」中选择窗口和控件。'}</p>}
          <details><summary>参数、返回值和核验方式</summary>
            <pre>{JSON.stringify({ verification: tool.verification_strategy, input: tool.input_schema, output: tool.output_schema }, null, 2)}</pre>
          </details>
        </div>}
      </article>;
    })}
  </section>;
}
