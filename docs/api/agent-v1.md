# Agent API v1

本契约实现于 Phase 2.0。自然语言理解和 Planner 未接入；用户创建真实 Task，显式选择一个桌面工具步骤及验收条件。

## 进程与认证

Runtime 仅绑定 `127.0.0.1`；所有 HTTP/WS 使用 Main 持有的会话 Bearer Token。Renderer 只能调用固定 Preload 方法，无端口、Token、原始请求或 WebSocket 权限。旧桌面读取路径保持兼容；旧 `/v1/desktop/control/invoke` 与 `/set-value` 对合法动作请求返回 `403 AUTHORIZATION_REQUIRED`，参数错误仍 `422`，未鉴权仍 `401`。

所有下面的接口都是 POST，前缀 `/v1/agent/`。请求含 Main 新生成的 `request_id`（规范 UUID），mutations 另含调用方为一次用户意图生成并保留的 `command_id`。同 command_id 同规范化参数返回已持久化响应；不同参数返回 `409 COMMAND_CONFLICT`。传输层不会重试动作。

```json
{"request_id":"UUID","status":"ok","data":{},"error":null}
```

错误同样返回四个字段，`status:"error"`、`data:null`、`error:{code,message}`。Main 返回本地化安全错误；不转发底层异常文本。请求最大 64 KiB、HTTP 命令等待 15 秒；超时为 `AGENT_COMMAND_PENDING`，命令可能仍运行，应查询现状，不新建副作用命令。

## 路由

表中省略通用 request_id；★ 还需要 command_id。

| 后缀 | 参数 | data |
| --- | --- | --- |
| tasks/create ★ | goal（1–4096 字符），metadata 可选 | TaskDetail |
| tasks/get | task_id | TaskDetail |
| tasks/list | limit 可选（1–100，默认50） | `{tasks:Task[]}` |
| tasks/events | task_id，after_sequence 默认0，limit 默认100/最多100 | `{events:AgentEvent[]}` |
| tasks/pause ★ | task_id | TaskDetail |
| tasks/resume ★ | task_id | TaskDetail |
| tasks/cancel ★ | task_id | TaskDetail |
| steps/prepare ★ | task_id，tool_id，input，verification 可选 | TaskDetail |
| steps/execute ★ | task_id，step_id | TaskDetail |
| tasks/verify ★ | task_id | TaskDetail |
| tasks/recover ★ | task_id | TaskDetail |
| authorizations/list | task_id | `{authorizations:Authorization[]}` |
| authorizations/decide ★ | task_id，authorization_id，decision=`grant\|deny` | TaskDetail |
| tools/list | 无 | `{tools:ToolDefinition[]}` |

`TaskDetail={task,steps,executions,authorizations}`。详情与 task.last_sequence 在一个事务读取。字段定义见 Python `agent/contracts.py` 与 TypeScript `shared/agent-contract.ts`；未知参数拒绝，不接受 Renderer 提交状态、事件、风险等级、授权范围或执行输出。

## 显式步骤

`steps/prepare` 输入复用现有 UIA Schema，移除外部 request_id；timeout_ms 50–10000，默认4000。工具 ID：`desktop.windows.list`、`desktop.inspect`、`desktop.control.capabilities`、`desktop.control.invoke`、`desktop.control.set-value`。后者沿用既有路径命名。准备不执行。

SetValue 自动声明独立的完整 Value 等值条件；Invoke 可显式提供如下最终条件：

```json
{"target":{"hwnd":123,"pid":456},"control":{"runtime_id":[42,1]},"property":"value","expected":"指定文本"}
```

仅支持 `value`（字符串）或 `is_enabled`（布尔），必须是同一窗口。独立验证会再次调用 capabilities，拒绝截断值、密码控件及不确定结果。原生 Invoke 的 Name/Toggle 等工具内置验证仍可保留，但不能作为本阶段独立最终验收条件。没有最终条件的动作不会完成 Task。

所有副作用按 HIGH 请求五分钟、绑定 task/step/tool/全部规范参数/验证条件的单次授权。LOW 只读步骤由后端生成同样准确的单次策略授权。execute 在后端事务中重新校验并消费授权；决定接口只能对已有授权 grant/deny，不能扩大范围。工具成功进入 VERIFYING；独立 verify 通过才完成声明的手动条件，并不表示理解了任意自然语言目标。

## WebSocket

仍为鉴权 `/ws`，第一条仍是 `runtime.ready` 协议1。原 Supervisor 连接保持原生命周期；另一个 Main TaskEventClient 管理任务流。

客户端仅支持：

```json
{"type":"task.subscribe","task_id":"UUID","after_sequence":0}
{"type":"task.unsubscribe","task_id":"UUID"}
```

每连接最多8个任务，cursor 不得超出当前持久化序号；不认识的命令/伪造事件以1008关闭。服务端发送：

```json
{"type":"task.event","event":{"event_id":"UUID","task_id":"UUID","sequence":1,"type":"task.created","timestamp":"ISO UTC","source":"runtime","data":{"status":"CREATED"},"correlation_id":"UUID或null"}}
```

发送端每约100 ms 检查已提交记录，按 task/sequence 补取，每批100；没有无界内存事件队列。慢连接发送等待最多5秒，失败关闭并由 Main 有界退避重连。Main 校验形状、任务范围、重复和连续 sequence；出现缺口从最后已交付序号重新订阅。仅订阅可重连，执行命令不会重发。HTTP events 与 WS 共享持久化来源，推送失败不改动事件记录。

## 恢复和限制

进程级数据库伴随锁的持有者才能执行和进行启动恢复；观察 Runtime 可读历史。进程重启后所有非终态明确标记 UNKNOWN/recovery_required、旧未用授权撤销，未决执行标记 UNKNOWN；没有自动调用。recover 必须有原执行及已声明可独立读取的条件；无步骤或无执行证据的历史需取消并新建任务。

同 task 一次只有一个未结束步骤，最多8步；准备时已存详情预算1 MiB，单工具结果上限1 MiB。超大结果转 UNKNOWN 并明确错误，不保存截断正文作为证据。UIA 仍全 Runtime 单 COM 作业且不排队。暂停/取消不能停止已提交原生调用，可能进入 UNKNOWN 并保留意图。迟到结果仅补证据；继续需明确只读恢复。数据库记录可能包含用户输入及 UIA 文本，它不是凭据库；不要把密钥作为目标、metadata 或控件测试文本输入。

完整语义见[状态机](../architecture/task-state-machine.md)、[事件](../architecture/agent-events.md)、[工具](../architecture/agent-tools.md)、[授权](../architecture/agent-authorization.md)。
