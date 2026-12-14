# Agent Tool Contract

工具定义与执行器位于 `agent/tools.py`、`agent/tool_executor.py`。调用链为 ExecutionController → ToolExecutor → 现有 DesktopWorker → 原 UIA COM 专用线程。Agent 不直接访问原生 UIA，不通过第二次 HTTP 请求转发本地工具，也不创建替代 COM 线程。

## Registry

每个 ToolDefinition 包含 `tool_id`、`name`、`description`、`input_schema`、`output_schema`、`risk_level`、`required_permissions`、`timeout`、`capabilities`、`verification_strategy`。当前是固定白名单，不接受 Renderer 注册任意 Python 函数或加载代码。

| tool_id | Worker operation | 风险 / 权限 | 验证策略 |
| --- | --- | --- | --- |
| desktop.windows.list | list | LOW / desktop.read | 新的窗口快照 |
| desktop.inspect | inspect | LOW / desktop.read | 新的有界控件树 |
| desktop.control.capabilities | capabilities | LOW / desktop.read | 新的真实 Pattern 与属性读取 |
| desktop.control.invoke | invoke | HIGH / desktop.control.write | 原有 Invoke 验证，最终验收需另行读取 |
| desktop.control.set-value | set-value | HIGH / desktop.control.write | 原有完整 Value 读回，最终验收需另行读取 |

`set-value` 延续原 API 命名，不提供 `set_value` 别名。Invoke 和 SetValue 不能仅凭控件类型推断业务后果，统一按 HIGH 明确确认。MEDIUM、BLOCKED 是风险契约预留值，当前没有对应已注册工具。

输入 Schema 直接复用原桌面 Pydantic 模型，去掉由控制器生成的 `request_id`。未知字段、调用方提供 request_id、非法类型和超长输入均拒绝。`timeout` 定义值为 4000 毫秒；输入 `timeout_ms` 范围 50–10000，默认 4000。SetValue 文本最长 1024 字符；动作以 HWND、PID 和 Runtime ID 定位，禁止按名称猜测或自动退化为坐标、键盘操作。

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

Task 的独立最终验收只支持完整 `value` 与布尔 `is_enabled`，重新调用 capabilities，核对窗口和 Runtime ID 后比较。SetValue 未额外指定验收条件时，使用同一控件与输入值；Invoke 的原生 Value / Enabled 条件可以派生为独立条件。

Name 当前最多截取 256 字符且没有截断标志；capabilities 没有提供 Toggle / Expand 的实际状态，因此不能可靠地独立核验这些属性。原生 Invoke 的上述能力保留，但不会自动派生最终条件；显式要求这些独立验收属性时返回 `UNSUPPORTED_VERIFICATION`。没有可读最终条件的任务不能宣称 COMPLETED。

Value 被截断、密码控件、控件失效或读取失败均不能形成独立 VERIFIED。证据保存目标、控件、属性、期望、实际值及 `fresh: true`；最终条件仅代表用户指定的步骤验收范围。

## 超时与准入

沿用单一 COM Worker 的忙碌保护。Future 等待超时不取消作业，返回 UNKNOWN、`executed: null`、`work_may_continue: true`，保留原 Future；后续原生准入仍受 UIA_BUSY 约束。不重试、不新建工作线程、不回退其他输入方式。

Controller 先持久化超时结果，再登记晚到回调，避免晚到结果被初始写入覆盖。晚到结果只补充记录，不自动恢复任务。明确错误只保留固定安全文本与错误代码，原生异常文本不进入 Agent 错误。

所有副作用由精确任务授权控制。旧 `POST /v1/desktop/control/invoke` 和 `/set-value` 保留路径及错误外形，但拒绝有效动作请求，返回 HTTP 403 / `AUTHORIZATION_REQUIRED` / FAILED / `work_may_continue: false`；只读路径继续可用。操作调用方应使用 Agent 的 prepare → authorize → execute 链，不能把 Bearer 鉴权当成用户授权。
