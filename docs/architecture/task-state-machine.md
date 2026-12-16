# Task Contract 与任务状态机

Phase 3.0 在手动执行底座上增加自动模式。实际数据结构见 `runtime/openpilot_runtime/agent/contracts.py`，迁移校验见 `state_machine.py`。两种模式共用 `controller.py`；自动任务由 `loop.py` 推进，`planner.py` 每次只根据目标和观察建议下一步，不能执行工具或宣布成功。

## 任务与步骤

Task 必备字段为 `task_id`、`goal`、`normalized_goal`、`status`、`current_step_id`、`created_at`、`updated_at`、`started_at`、`completed_at`、`error`、`result`、`metadata`。ID 使用规范 UUID；时间使用 UTC ISO 8601。`normalized_goal` 当前为空，不伪造理解结果。

补充字段包括 `version`、`last_sequence`、`recovery_required`、`active_execution_id`、`active_verification_id`、`pause_requested`、`cancel_requested`。版本与事件游标由后端维护，Renderer 不能直接写状态。

TaskStep 绑定一个具体工具及规范化输入，记录 `step_id`、`task_id`、`tool_id`、`input`、`verification`、`status`、`created_at`、`execution_id`、`authorization_id`。自动连续填写的首个列窗步骤持有 `field_plan`（默认 null）。暂停恢复时用 `view_expired`（默认 false）标记失效的观察边界，保留任务证据。中间写入意图 `continue_after_verify` 默认 false，独立核验记录 `verified_evidence` 默认 null。每次只能准备一个当前步骤；未决步骤不能被新步骤覆盖。任务详情同时返回 Task、步骤、工具执行与授权记录。

手动和自动任务不设固定总步数。自动规划前及准备新步骤前检查已存详情的 JSON 大小，达到 1 MiB 时返回 `TASK_HISTORY_LIMIT`。单次工具结果超过 1 MiB 时不保存超大正文，记录 `EXECUTION_RESULT_TOO_LARGE` 并转 UNKNOWN；不会把截断结果当成成功证据。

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

- `CREATED → PLANNING`：手动任务在准备步骤时进入；自动任务在创建时进入。自动任务用版本号防止暂停、取消或继续后采用先前的模型回复。
- [桌面选择](../api/agent-v1.md#桌面选择)默认本机。若原始目标命中明确要求隔离的固定措辞，Windows 子会话尚未就绪时，手动和自动任务均在创建时走 `CREATED → PLANNING → FAILED`，记录 `DESKTOP_ISOLATION_UNAVAILABLE`。不调用模型、不发授权、不回落到本机执行。
- `VERIFYING → PLANNING`：手动可准备下一步；自动在只读观察成功或中间 SetValue 独立核验通过后继续规划。写操作默认等待用户授权，不占用规划线程，拒绝或确认过期结算后取消自动任务。完全访问由策略授予精确的单次权限，不经过 AWAITING_CONFIRMATION。
- 暂停可发生在准备、授权或验证阶段；继续时根据已持久化步骤和授权回到 PLANNING、AWAITING_CONFIRMATION 或 VERIFYING。手动等待用户，自动唤醒原任务；仅有未消费且有效的授权才可执行对应步骤。
- `UNKNOWN → VERIFYING` 仅用于显式只读恢复检查；没有 UNKNOWN 到 EXECUTING 的迁移。
- 未完成任务在 Runtime 重启后进入 UNKNOWN，原因是先前进程的执行结果无法由新进程证明。

UNDERSTANDING、ANALYZING 目前只保留契约，Controller 不模拟进入这些阶段。

## 执行、验证与完成

准备步骤会规范化输入、保存最终验收条件并建立精确授权。执行前再次验证步骤、状态与授权，在同一事务中消费授权、保存 RUNNING 执行记录并产生事件，再提交已有 UIA Worker。`execution_id` 同时作为底层 `request_id`，便于跨层追踪。

工具返回成功后任务进入 VERIFYING。工具的 `verification_status: VERIFIED` 不能直接使任务 COMPLETED。手动由用户发起 `tasks/verify`，自动由 Runtime 在动作后调用同一独立验证器，重新读取 capabilities 并比较精确的 Value 或 Enabled。单项验收以 `manual_step_condition` 或 `auto_step_condition` 保存条件和证据。多字段任务仅在[整组复核](agent-tools.md#多字段写入)通过后以 `auto_value_sequence` 完成。只证明所声明的条件成立，例如正文正确不能证明文件已保存。

自动任务的 `compare-values` 是具有最终条件的只读步骤。进入 VERIFYING 后不再规划，独立重读两侧，对照首次结果和正文指纹。一致时以 `auto_value_comparison` 完成，正文有差异也是有效结论；两轮内容发生变化、缺失基线或复核失败则进入 UNKNOWN。恢复只对照原基线，不接受晚到结果自动完成。

`read-text` 是中间观察，成功后继续只读规划。`quote-text` 是最终步骤：执行时已读来源变化则 FAILED，独立复核时变化则 UNKNOWN。只有复核一致并进入 COMPLETED，才在 `auto_text_answer` 结果里给出 `answer`。暂停、取消及未决复核均不发布答案。

明确读到不符合条件时为 FAILED。无法确定操作是否已生效、读取不完整或超时时为 UNKNOWN，`recovery_required` 为 true。只有 VERIFIED 的独立新读回可完成任务。

## 暂停、取消与恢复

没有在途动作时，暂停转 PAUSED，取消转 CANCELLED；取消同时撤销未消费授权。自动任务在途的只读观察可继续结算，结算前不能恢复推进。写操作在途时，暂停或取消先记录意图并进入 UNKNOWN，底层调用可能继续。已无在途执行的 UNKNOWN 可显式取消，清除待核查提示，保留历史不确定性。

`desktop.app.open` 在途时，暂停先记录 `task.pause.requested`，保留 EXECUTING 等待结算。取消先转 UNKNOWN。根据当次执行证据处理：

- 本次执行为 FAILED、`executed: false` 且 `work_may_continue: false`，才可确认启动未发出。此时取消转 CANCELLED。因暂停（`APP_OPEN_CANCELLED`）或输入检查（`DESKTOP_INPUT_CHANGED`、`DESKTOP_INPUT_UNAVAILABLE`）被拦截则转 PAUSED。显式继续时重查上述证据和原目标，为同一应用新建步骤与授权，不复用已消费的授权。
- 已有成功的窗口观察时，暂停转 PAUSED，继续只核验该窗口。启动结果不明或在途取消后无法确认未发出时保留 UNKNOWN；只读核查不能再次打开应用。

自动任务在独立核验期间收到暂停请求时，等待当前读取结算，保留不符或不确定结果。若在多字段最终复核期间暂停且已读项匹配，仅保留当前写入的单项证据；继续后重新核验整组。

暂停时发生写入结果不明，显式恢复读回成功后可回到 PAUSED。中间写入即使未请求暂停，恢复核验通过也先转 PAUSED；显式继续后再次读回，通过才恢复规划。历史 UNKNOWN 不重放。多字段写入已明确失败时，后续读值相同也不能改判；原执行仍标记 `work_may_continue: true` 时，匹配值不足以继续写入。

短期 dispatch 锁覆盖“持久化占位到真正提交 Worker”，与暂停、取消、关闭共用；等待 UIA 结果时释放，不长期占用数据库锁。数据库的同任务 RUNNING 唯一索引、控制器占位和按数据库文件的进程级 OS 锁共同防止并发执行。第二个 Runtime 可查询历史，写操作返回 `EXECUTION_OWNER_UNAVAILABLE`。

超时后保留原 Future。晚到工具结果更新原执行记录并标记事件 `late: true`，不自动推进任务。晚到独立验证仅在任务仍为原版本 UNKNOWN 时写入 `result.late_verification`，仍需用户显式恢复检查。

重启不重放操作：启动时将未完成任务置为 UNKNOWN，将未结算执行标为 UNKNOWN，撤销未消费授权并清除旧进程占位。显式 `tasks/recover` 先核对当前步骤和执行记录，仅发起新读取；没有可读条件或没有已提交执行证据时明确拒绝。仍在本进程运行的动作不能被恢复检查提前结算。

## 持久化

AgentStore 复用 ModelStore 的同一个 SQLite 数据库，使用独立 `schema_metadata.agent_schema_version = 2`，全库版本仍为 1。`tasks`、`task_steps`、`agent_events`、`tool_executions`、`authorizations`、命令表 `agent_commands` 和变更历史 `agent_record_versions` 在每次登记或结算时同事务提交。详见[命令回执与旧库升级](agent-receipts-and-rust.md)。模型配置与凭据引用原表继续保留，Agent 不建立独立数据库或明文 API Key 存储。

API 与连接细节见 [Agent API v1](../api/agent-v1.md)；事件、工具和授权分别见同目录契约文档。
