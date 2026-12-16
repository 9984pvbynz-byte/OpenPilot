# Agent Event Contract

事件由 Runtime 创建并持久化，是 Renderer 展示任务进展的事实来源。实现在 `agent/storage.py`、`agent/controller.py` 和 `agent_api.py`；不提供前端写入事件或指定任务状态的接口。

## 事件字段

| 字段 | 语义 |
| --- | --- |
| event_id | 规范 UUID，事件主键 |
| task_id | 所属任务 UUID |
| sequence | 本任务内从 1 开始的连续递增整数 |
| type | 下表中的事件类型 |
| timestamp | UTC ISO 8601 |
| source | 当前固定为 `runtime` |
| data | 有界业务数据，例如状态、步骤、执行或授权 ID |
| correlation_id | 发起操作的 `command_id`；后台恢复和晚到通知可为空 |

## 类型与实际发出范围

| 分类 | 类型 | 当前行为 |
| --- | --- | --- |
| 生命周期 | task.created、task.status.changed、task.paused、task.resumed、task.cancelled、task.completed、task.failed、task.unknown | 首条 task.created 的 data 除 status 外，按创建请求记录可选的 `access:"full"` 和 `planner_model`；其余由迁移、控制或恢复产生 |
| 手动步骤 | agent.planning.started、agent.planning.completed | `data.mode: manual`，表示明确步骤的校验与保存 |
| 自动规划 | agent.planning.started、agent.planning.completed、agent.planning.failed | 前两者 `data.mode: auto`，分别表示开始决策与已保存步骤；失败记录固定错误码。暂停或取消后的过时回复丢弃，不能推断每轮都有配对完成事件 |
| 理解与分析 | agent.understanding.started、agent.understanding.completed、agent.analysis.completed | 保留名称，本阶段不发出 |
| 授权 | authorization.required、authorization.granted、authorization.denied、authorization.expired | 策略授权也先产生 required；granted 的 data.policy 为 `read_only_single_use` 或 `task_full_access` 时表示系统批准，区别于用户逐步批准 |
| 工具 | tool.execution.started、tool.execution.completed、tool.execution.failed、tool.execution.unknown | 记录真实提交和返回结果；晚到结果带 `late: true` |
| 暂停请求 | task.pause.requested | 自动任务在独立核验期间收到暂停请求，等待在途读取结算；此时尚未进入 PAUSED |
| 独立验证 | verification.started、verification.completed、verification.failed、verification.unknown、verification.interrupted | 中间步骤及最终验收共用。多字段复核失败或不确定时，`data.step_id` 指向出问题的字段；暂停或取消中断整组复核时发 interrupted，不表示整组通过 |

进入 PAUSED、CANCELLED、COMPLETED、FAILED、UNKNOWN 时，除 `task.status.changed` 外还产生相应专用事件，两者有不同 sequence。读取成功、工具 VERIFIED、`verification.completed` 与任务 COMPLETED 各有明确范围；晚到验证事件不能被前端解释为任务已完成。恢复时先查看 Task 的实际状态。

独立验证的晚到回调只在任务仍为原版本 UNKNOWN 时记录，事件带 `late: true`、`settles_task: false`。已恢复或版本已改变时丢弃，避免影响新决策的版本校验。

## 一致性与幂等

事件与任务状态在同一 SQLite 事务内写入，`UNIQUE(task_id, sequence)` 阻止任务内重复序号。每次事件推进 Task 的 `last_sequence`、`version` 和 `updated_at`。提交后再通知订阅方，通知失败不回滚已经保存的任务和事件。

变更命令使用独立 `command_id`：相同 ID、相同规范化请求返回已存响应，不再执行；相同 ID、不同请求返回 `COMMAND_CONFLICT`。HTTP `request_id` 用于传输关联，不能替代持久化命令 ID。前端按 `(task_id, sequence)` 去重；跨任务没有全局事件排序承诺。

## HTTP 补取与 WebSocket

HTTP `POST /v1/agent/tasks/events` 使用 `task_id`、`after_sequence` 和 `limit`，返回 `sequence > after_sequence` 的升序事件，HTTP 每页最多 100 条。

WebSocket 复用带 Bearer 鉴权的 `/ws`，先保留原 `runtime.ready` 握手。之后发送：

```json
{"type":"task.subscribe","task_id":"<task UUID>","after_sequence":0}
```

接收消息：

```json
{"type":"task.event","event":{"event_id":"<event UUID>","task_id":"<task UUID>","sequence":1,"type":"task.created","timestamp":"2026-12-11T00:00:00+00:00","source":"runtime","data":{"status":"CREATED"},"correlation_id":"<command UUID>"}}
```

取消订阅使用 `{"type":"task.unsubscribe","task_id":"<task UUID>"}`。一次连接最多订阅 8 个任务；输入最多 4096 字节；不存在的任务、超前游标或非法消息关闭连接。

服务端从 SQLite 按游标每批最多读取 100 条，检查下一条序号必须恰为当前值加 1。没有无界内存推送队列，慢连接发送等待最多 5 秒后断开。数据库保留事件，客户端重连时从最后成功应用的 sequence 继续补取。

Electron Main 使用固定 TaskEventClient，校验握手、事件结构和连续序号，再经固定 IPC 发布；断线只恢复订阅，不重放创建、授权、执行等变更命令。Renderer 使用固定 Preload 方法创建任务、查询详情和订阅事件，不接触端口或 Bearer Token。
