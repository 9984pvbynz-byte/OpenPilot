# Agent Tool Contract

工具定义与执行器位于 `agent/tools.py`、`agent/tool_executor.py`。原生调用链为 ExecutionController → ToolExecutor → DesktopWorker → UIA COM 专用线程。扩展调用链为 ExecutionController → ToolExecutor → Extensions，按共享目录分派到各领域处理器。控件树投影仍调用 DesktopWorker。

## Registry

原生工具继续使用下表中的 DesktopWorker 操作。扩展定义通过同一个 ToolRegistry 提供，按[工具目录协议](../api/agent-v1.md)附带分组、调用入口与不可用原因。扩展操作在独立的有界执行通道运行，涉及 UIA 的观察仍经过 DesktopWorker。只有显式绑定处理器的 ID 可调度。工具目录与规划器可选动作分别校验，目录数量不构成授权。

每个 ToolDefinition 包含 `tool_id`、`name`、`description`、`input_schema`、`output_schema`、`risk_level`、`required_permissions`、`timeout`、`capabilities`、`verification_strategy`。当前是固定白名单，不接受 Renderer 注册任意 Python 函数或加载代码。

| tool_id | Worker operation | 风险 / 权限 | 验证策略 |
| --- | --- | --- | --- |
| desktop.windows.list | list | LOW / desktop.read | 新的窗口快照 |
| desktop.inspect | inspect | LOW / desktop.read | 新的有界控件树 |
| desktop.control.capabilities | capabilities | LOW / desktop.read | 新的真实 Pattern 与属性读取 |
| desktop.control.invoke | invoke | HIGH / desktop.control.write | 原有 Invoke 验证，最终验收需另行读取 |
| desktop.control.set-value | set-value | HIGH / desktop.control.write | 原有完整 Value 读回，最终验收需另行读取 |
| desktop.control.compare-values | compare-values | LOW / desktop.read | 仅自动任务，重新读取两侧完整文本并比较两轮摘要与引文 |
| desktop.control.read-text | read-text | LOW / desktop.read | 仅自动任务，读取指定片段，后续读取绑定首次全文指纹 |
| desktop.control.quote-text | quote-text | LOW / desktop.read | 仅自动任务，核对所有已分段读取来源的全文指纹及一条引文，另行独立复读 |
| desktop.app.open | open-app | HIGH / desktop.app.open | 仅自动任务，`fresh_app_window` 独立核对可见窗口的应用标识、HWND 和 PID |

`set-value` 延续原 API 命名，不提供 `set_value` 别名。Invoke 和 SetValue 不能仅凭控件类型推断业务后果，统一按 HIGH 处理，按[授权策略](agent-authorization.md)确认或授予任务内权限。MEDIUM、BLOCKED 是风险契约预留值，当前没有对应已注册工具。

输入 Schema 使用 Pydantic 模型，去掉由控制器生成的 `request_id`。未知字段、调用方提供 request_id、非法类型和超长输入均拒绝。原生工具 `timeout` 定义值为 4000 毫秒，一般输入 `timeout_ms` 范围 50–10000，默认 4000。扩展工具使用固定预算 10000 毫秒，Office 转 PDF 使用 14000 毫秒。SetValue 文本最长 1024 字符。控件动作以 HWND、PID 和 Runtime ID 定位，禁止按名称猜测或自动退化为坐标、键盘操作。

[单应用启动](../api/agent-v1.md#单应用启动)由 Runtime 根据完整目标匹配，只接受固定的 `app_id`（`dingtalk`、`notepad`、`calculator`）和固定的 `timeout_ms: 4000`。已有可见窗口就复用，否则在启动前再检查任务、授权、输入和时限。核验仅证明同一窗口可见，不保证置顶、登录成功或业务已就绪。没有任意路径或命令入口。

输出也有严格 Schema，覆盖窗口、树、Pattern、控件和动作证据；检查真实返回的目标身份、操作类型和精确预期值，拒绝缺少证据的 VERIFIED。密码控件不暴露 Value。

## 执行记录

ToolExecution 字段为 `execution_id`、`task_id`、`step_id`、`tool_id`、`request_id`、`status`、`executed`、`output`、`verification_status`、`evidence`、`error`、`started_at`、`completed_at`、`work_may_continue`。ID 和时间由 Controller 维护；`execution_id = request_id`，一次执行只有一次原生提交。

| 字段 | 取值与含义 |
| --- | --- |
| status | PENDING、RUNNING、SUCCEEDED、FAILED、UNKNOWN；当前执行路径从持久化 RUNNING 开始 |
| executed | true：已执行或读取；false：确定未执行；null：无法确定是否已经生效 |
| verification_status | VERIFIED：有对应读回证据；FAILED：明确失败或不一致；UNKNOWN：无法确认 |
| work_may_continue | 底层工作或其影响可能仍未确定；不是任务成功标记，也不等同于本地 Future 一定仍运行 |

只读工具 SUCCEEDED / VERIFIED 表示获得了一次有效新快照。动作结果依据原生验证映射为 SUCCEEDED、FAILED 或 UNKNOWN，并保留 `action_performed`、观测与诊断。工具执行成功不能单独完成 Task。

## 两层验证

原生 Invoke 继续支持同窗口控件的 `name`、`value`、`toggle_state`、`expand_collapse_state`、`is_enabled` 预期；不提供条件时动作可执行，结果为 UNKNOWN。SetValue 使用原有 ValuePattern 执行并精确读回。

写操作的独立最终验收支持完整 `value` 与布尔 `is_enabled`，重新调用 capabilities，核对窗口和 Runtime ID 后比较。SetValue 未额外指定验收条件时，使用同一控件与输入值；Invoke 的原生 Value / Enabled 条件可以派生为独立条件。

只读比对从本任务已成功读取能力的两个窗口生成来源，核对 HWND、PID、Runtime ID、所属关系、标题和密码标志。优先读取 TextPattern.DocumentRange，ValuePattern 回退时拒绝已知截断范围。首次结果保存两侧 SHA-256、长度、首差位置和各最多 49 码点的引文；验证时另发一次 UIA 作业，逐项确认一致。跨窗口读取不是原子快照；结论只覆盖应用通过 UIA 提供的文本，无法发现所有第三方提供程序的静默截断。见[比对契约](../api/agent-v1.md#双窗口只读比对)。

Name 当前最多截取 256 字符且没有截断标志；capabilities 没有提供 Toggle / Expand 的实际状态，因此不能可靠地独立核验这些属性。原生 Invoke 的上述能力保留，但不会自动派生最终条件；显式要求这些独立验收属性时返回 `UNSUPPORTED_VERIFICATION`。没有可读最终条件的任务不能宣称 COMPLETED。

Value 被截断、密码控件、控件失效或读取失败均不能形成独立 VERIFIED。证据保存目标、控件、属性、期望、实际值及 `fresh: true`；最终条件仅代表用户指定的步骤验收范围。

分段阅读复用上述完整读取与身份检查，在本机计算全文 SHA-256，仅取所选片段放进工具输出。Controller 从已成功的步骤重建来源、指纹和引文位置。模型回答随步骤保存，不传入 UIA 核验作业，也不充当原文证据。见[问答契约](../api/agent-v1.md#分段阅读与引文核验)。

## 本地观察计划

[ObservationRoute](../../runtime/openpilot_runtime/agent/observation_plan.py) 只保存目标约束和已绑定的身份。窗口按完整标题解析，控件按唯一标签或唯一正文控件解析。每次工具返回后，规划器只推导下一步；授权、工具执行和独立核验仍经过原来的 Controller。历史回放、增量更新和接受决定的事务都重查范围。计划内出现歧义、标题变化或无可靠证据时停止，不自行扩大搜索范围。

比对时不向模型发送正文。问答时只附本次读取的片段和来源；单字段替换只附目标字段和能力，模型不能重选控件。观察后暂停会丢弃实时引用；等批准时则保留原操作，原生写入前复查标题、控件类型、名称、AutomationId 和原值。独立读回身份不符时为 UNKNOWN。已确定失败的写入不能因他人随后填对而获得成功证明。见[计划契约](../api/agent-v1.md#本地观察计划)。

## 多字段写入

仅支持同一张表内的无条件替换。首次请求模型列出字段和值，并选择列窗条件。自然语言中的条件由模型判断，Runtime 不能证明模型已正确理解全部要求。

初次列窗只返回一个窗口且列表完整时，`ModelPlanner` 检查标题是否精确匹配查询，或是否为未指定标题的纯键值清单。满足其一就用 `local_form_step()` 根据最新观察逐步选择工具，正常路径只请求一次模型。初次未找到、部分匹配或有多个候选时可回到模型筛选；无法区分的重名窗口不允许写入。绑定窗口后，每次重新定位都核对 HWND、PID 和标题，身份改变即停止。

本地和模型决策复用同一套工具解析、授权、执行、核验和事件记录。`desktop.control.set-value-and-continue` 是规划器内部的中间步骤选择，Controller 实际准备的工具仍为 `desktop.control.set-value`。最后一个字段使用普通 SetValue。该序列只允许穿插窗口列表、控件树和能力查询，不能混入 Invoke、比对或分段阅读。

首步清单与独立核验记录是任务工作记忆的来源。规划和 Controller 落库事务均校验清单。每轮从本任务的步骤和执行记录重建已完成前缀与待办，不接受模型自报完成。Electron 主进程另行核对清单、观察与授权记录。没有新增记忆表、跨任务检索或重启后自动续写。

中间字段独立核验通过后清空观察引用，下一字段必须重新列窗、检查控件树并读取能力。执行前的原值检查也只采用上次写入之后的观察。同一任务重复写入相同 HWND、PID、Runtime ID 组合，或提议写入当前值，均触发 `PLANNER_NO_PROGRESS`。

清单项必须按名称或 AutomationId 唯一匹配当前窗口的一处控件。控件树有警告或截断、两次观察的名称或 AutomationId 不同、标识达到 256 码点显示边界时不授权。写入前检查原始名称、AutomationId 和原值；独立读回与恢复也校验身份。若读回发现身份改变，返回 `UNKNOWN / VERIFICATION_UNAVAILABLE`，不能仅凭同值判定成功。应用复用完全相同的标识或在最后检查与写入之间切换状态，仍可能无法察觉。

最终先读最后一个字段，再按原写入顺序逐个重读先前字段，检查联动修改。每次读取有独立请求 ID 和超时，任一项未通过即停止。这个过程不是原子快照，也不会自动回滚。返回结构见[多字段连续写入](../api/agent-v1.md#多字段连续写入)。

## 超时与准入

沿用单一 COM Worker 的忙碌保护。Future 等待超时不取消作业，返回 UNKNOWN、`executed: null`、`work_may_continue: true`，保留原 Future；后续原生准入仍受 UIA_BUSY 约束。不重试、不新建工作线程、不回退其他输入方式。

Controller 先持久化超时结果，再登记晚到回调，避免晚到结果被初始写入覆盖。晚到结果不自动恢复任务；[在途取消](task-state-machine.md#暂停取消与恢复)后明确证实应用未启动的，可结算为 CANCELLED。明确错误只保留固定安全文本与错误代码，原生异常文本不进入 Agent 错误。

所有副作用由精确任务授权控制。旧 `POST /v1/desktop/control/invoke` 和 `/set-value` 保留路径及错误外形，但拒绝有效动作请求，返回 HTTP 403 / `AUTHORIZATION_REQUIRED` / FAILED / `work_may_continue: false`；只读路径继续可用。手动控件操作使用 Agent 的 prepare → authorize → execute 链，单应用启动只能由自动任务推进。Bearer 鉴权不代表用户授权。
