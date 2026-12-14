# Task Contract 与任务状态机

本文对应 Phase 2.0 的手动有界执行底座。实际模型见 `runtime/openpilot_runtime/agent/contracts.py`，迁移校验见 `state_machine.py`，公开操作由 `controller.py` 进一步限制。用户目标保留为原文，当前没有自然语言理解或自主 Planner。

## 任务与步骤

Task 必备字段为 `task_id`、`goal`、`normalized_goal`、`status`、`current_step_id`、`created_at`、`updated_at`、`started_at`、`completed_at`、`error`、`result`、`metadata`。ID 使用规范 UUID；时间使用 UTC ISO 8601。`normalized_goal` 当前为空，不伪造理解结果。

补充字段包括 `version`、`last_sequence`、`recovery_required`、`active_execution_id`、`active_verification_id`、`pause_requested`、`cancel_requested`。版本与事件游标由后端维护，Renderer 不能直接写状态。

TaskStep 绑定一个具体工具及规范化输入，记录 `step_id`、`task_id`、`tool_id`、`input`、`verification`、`status`、`created_at`、`execution_id`、`authorization_id`。每次只能准备一个当前步骤；未决步骤不能被新步骤覆盖。任务详情同时返回 Task、步骤、工具执行与授权记录。

本阶段每任务最多 8 个步骤；准备新步骤前，已存详情的 JSON 预算为 1 MiB。超限返回 `TASK_HISTORY_LIMIT`。单次工具结果超过 1 MiB 时不保存超大正文，记录 `EXECUTION_RESULT_TOO_LARGE` 并转 UNKNOWN；不会把截断结果当成成功证据。

## 合法迁移

| 当前状态 | 允许的目标状态 |
| --- | --- |
| CREATED | UNDERSTANDING、PLANNING、PAUSED、CANCELLED、UNKNOWN |
| UNDERSTANDING | ANALYZING、PAUSED、CANCELLED、FAILED、UNKNOWN |
| ANALYZING | PLANNING、PAUSED、CANCELLED、FAILED、UNKNOWN |
| PLANNING | AWAITING_CONFIRMATION、EXECUTING、PAUSED、CANCELLED、FAILED、UNKNOWN |
| AWAITING_CONFIRMATION | EXECUTING、PAUSED、CANCELLED、UNKNOWN |
| EXECUTING | VERIFYING、PAUSED、CANCELLED、FAILED、UNKNOWN |
| VERIFYING | COMPLETED、FAILED、UNKNOWN、PAUSED、CANCELLED、PLANNING |
| PAUSED | EXECUTING、PLANNING、AWAITING_CONFIRMATION、VERIFYING、CANCELLED、UNKNOWN |
| UNKNOWN | VERIFYING、CANCELLED |
| COMPLETED、FAILED、CANCELLED | 无，终态 |

上表为契约允许范围，公开接口没有任意状态修改入口。额外迁移的用途：

- `CREATED → PLANNING` 接收用户明确提供的单个步骤；无需虚构理解与分析过程。
- `VERIFYING → PLANNING` 允许在最终验收前准备下一条明确步骤。
- 暂停可发生在准备、授权或验证阶段；继续时根据已持久化步骤和授权回到 PLANNING、AWAITING_CONFIRMATION 或 VERIFYING，不自动启动工具。
- `UNKNOWN → VERIFYING` 仅用于显式只读恢复检查；没有 UNKNOWN 到 EXECUTING 的迁移。
- 未完成任务在 Runtime 重启后进入 UNKNOWN，原因是先前进程的执行结果无法由新进程证明。

UNDERSTANDING、ANALYZING 目前只保留契约，Controller 不模拟进入这些阶段。

## 执行、验证与完成

准备步骤会规范化输入、保存最终验收条件并建立精确授权。执行前再次验证步骤、状态与授权，在同一事务中消费授权、保存 RUNNING 执行记录并产生事件，再提交已有 UIA Worker。`execution_id` 同时作为底层 `request_id`，便于跨层追踪。

工具返回成功后任务进入 VERIFYING。工具的 `verification_status: VERIFIED` 只说明本次工具已得到相应证据；它不能直接使任务 COMPLETED。最终验收需要显式 `tasks/verify`，以新的 capabilities 读取比较当前步骤的精确 Value 或 Enabled 条件。Task `result` 保存验收条件、证据和 `mode: manual_step_condition`；这不代表系统理解了任意自然语言目标。

明确读到不符合条件时为 FAILED。无法确定操作是否已生效、读取不完整或超时时为 UNKNOWN，`recovery_required` 为 true。只有 VERIFIED 的独立新读回可完成任务。

## 暂停、取消与恢复

没有在途动作时，暂停转 PAUSED，取消转 CANCELLED；取消同时撤销未消费授权。存在在途动作时，暂停或取消先记录意图并进入 UNKNOWN，保持执行记录，底层调用继续受原 Worker 管理。禁止把停止等待当作安全终止。

短期 dispatch 锁覆盖“持久化占位到真正提交 Worker”，与暂停、取消、关闭共用；等待 UIA 结果时释放，不长期占用数据库锁。数据库的同任务 RUNNING 唯一索引、控制器占位和按数据库文件的进程级 OS 锁共同防止并发执行。第二个 Runtime 可查询历史，写操作返回 `EXECUTION_OWNER_UNAVAILABLE`。

超时后保留原 Future。晚到工具结果更新原执行记录并标记事件 `late: true`，不自动推进任务。晚到最终验证写入 `result.late_verification`，事件另带 `settles_task: false`，仍需用户显式恢复检查。

重启不重放操作：启动时将未完成任务置为 UNKNOWN，将未结算执行标为 UNKNOWN，撤销未消费授权并清除旧进程占位。显式 `tasks/recover` 先核对当前步骤和执行记录，仅发起新读取；没有可读条件或没有已提交执行证据时明确拒绝。仍在本进程运行的动作不能被恢复检查提前结算。

## 持久化

AgentStore 复用 ModelStore 的同一个 SQLite 数据库，使用独立 `schema_metadata.agent_schema_version = 1`。新增 `tasks`、`task_steps`、`agent_events`、`tool_executions`、`authorizations` 和幂等命令表 `agent_commands`；任务状态和相应事件在同一事务提交。模型配置与凭据引用原表继续保留，Agent 不建立独立数据库或明文 API Key 存储。

API 与连接细节见 [Agent API v1](../api/agent-v1.md)；事件、工具和授权分别见同目录契约文档。
