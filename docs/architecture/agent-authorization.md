# Agent Authorization Contract

授权模块位于 `agent/authorization.py`，最终准入位于 `agent/controller.py`。授权绑定任务中的一条具体操作，持久化到原 SQLite 数据库；网络 Bearer Token 只证明 Runtime 会话身份，不代表用户已批准桌面副作用。

## 风险策略

扩展工具先按注册状态和运行环境检查准入。手动扩展沿用精确步骤授权，LOW 用于本地计算与低风险观察，HIGH 用于文件、文档、剪贴板、截图、浏览器等敏感数据和副作用。HIGH 扩展须显示全部参数，逐步确认。任务完全访问仅覆盖下表既有三种自动动作。仅登记的工具无法申请授权。

手动窗口和输入授权包含窗口标题与进程，键鼠操作可激活所选窗口。仅允许前台命中目标的鼠标操作和指定非密码标准 Edit 的文本或有限导航按键。键鼠提交记录不触发目标完成，需进一步观察结果。任何独立复核都不得再次提交输入。

| 等级 | 本阶段行为 |
| --- | --- |
| LOW | 窗口列表、控件树、能力读取、双窗口文本比对、分段阅读和引文核验；后端按 `read_only_single_use` 策略为精确步骤自动批准 |
| MEDIUM | 契约预留；当前没有注册工具 |
| HIGH | Invoke、SetValue、单应用启动；默认等待用户确认。仅创建时选择完全访问的自动任务可为有验证条件的操作自动授权 |
| BLOCKED | 契约预留；准备步骤时拒绝执行 |

Invoke、SetValue 可能提交表单、覆盖内容或产生外部影响；打开应用可能启动进程、切换焦点。三者均按 HIGH 处理。风险级别由 Registry 决定，调用方不能降级风险或自行填写已授权范围。

## 记录与范围

Authorization 包含 `authorization_id`、`task_id`、`step_id`、`tool_id`、`action`、`risk_level`、`requested_scope`、`granted_scope`、`status`、`created_at`、`expires_at`、`decided_at`。

准确范围为：

```json
{
  "task_id": "<task UUID>",
  "step_id": "<step UUID>",
  "tool_id": "desktop.control.set-value",
  "input": {
    "target": {"hwnd": 123, "pid": 456},
    "control": {"runtime_id": [42, 1]},
    "value": "OpenPilot 验证成功",
    "timeout_ms": 4000
  },
  "verification": {
    "target": {"hwnd": 123, "pid": 456},
    "control": {"runtime_id": [42, 1]},
    "property": "value",
    "expected": "OpenPilot 验证成功"
  }
}
```

例中标识仅展示结构。范围由规范化、持久化的 TaskStep 生成，包括默认参数和最终验证条件。批准时完整复制 requested_scope，不接受调用方提供通配符、跨任务范围或自行扩大的 granted_scope。

自动任务连续写入时，每个字段都产生新的 HIGH 授权。仅中间步骤的范围在上述顶层另含 `"continue_after_verify": true`，参与指纹校验；单次写入及最后一步沿用原范围。批准本次操作允许验收后继续规划，不替下一次写入授权。完全访问也逐步生成、校验并消费各自的授权。

授权从创建起 **300 秒**有效，批准不会续期，只能消费一次。状态包含 PENDING、GRANTED、DENIED、EXPIRED、CONSUMED、REVOKED。

## 决策与执行边界

LOW 创建后直接 GRANTED，并产生授权事件。HIGH 默认创建为 PENDING，任务进入 AWAITING_CONFIRMATION，界面显示本次范围和到期时间。手动模式批准后需另行执行；自动模式在用户批准后由 Runtime 继续执行。

若自动任务创建时选择「完全访问」，Runtime 同时核对任务 metadata 和首条 `task.created` 事件中的选项。仅对有独立验收条件的 Invoke、SetValue 和 `desktop.app.open` 直接生成 GRANTED，策略为 `task_full_access`。风险仍为 HIGH，不能绕过[桌面选择](../api/agent-v1.md#桌面选择)或输入检查。旧任务自填的 metadata 不能触发此策略，模型输出也不能改变权限。新任务使用本机偏好，初始为「操作前确认」。偏好只决定输入框预选值；Runtime 仍按每个任务创建时的选项判断，已创建的任务不受修改影响。

决策经固定 Preload / Main 调用到后端。后端校验授权所属任务、PENDING 状态、有效期与任务状态。用户不能批准另一个任务的授权；拒绝或过期后不能执行。拥有执行权的 Runtime 在读取授权、决策和执行时检查过期，并保存 EXPIRED / `authorization.expired`；观察 Runtime 只返回持久化历史，不产生过期写入。

真正提交工具前，在同一事务中再次检查当前步骤、任务状态、有效期、GRANTED 状态，并对 requested_scope、granted_scope 与当前步骤范围的稳定 JSON 指纹做精确比较。然后将授权改为 CONSUMED、保存 RUNNING 执行记录与事件；事务提交后、进入 Worker 前再次检查到期，已过期时记录明确未执行和 EXPIRED。即使准入被 UIA_BUSY 拒绝，也不自动复用或重放该步骤。

取消任务或 Runtime 重启会撤销 PENDING / GRANTED 授权。提交前暂停不会消耗或延长授权。UNKNOWN 只允许新的只读恢复检查，不能凭旧授权重试动作。

单应用启动的范围绑定 `app_id`、固定超时和同一应用的 `app_window` 条件。若授权已消费、启动被暂停或输入检查拦截，只有[确定未发出且没有后续工作](task-state-machine.md#暂停取消与恢复)时，显式继续才可新建步骤和单次授权。旧授权保留 CONSUMED。确认模式再次等待批准，完全访问为新步骤单独批准。

## 防止旧接口绕过

原桌面 Invoke、SetValue HTTP 路径返回 403 `AUTHORIZATION_REQUIRED`，保持原错误信封与 FAILED / `work_may_continue: false`，不进入 Worker。原只读窗口、控件树和能力检测路径仍可用。权限选择信任已鉴权的创建请求，完全访问没有另一个独立于客户端的人工确认环节。

Renderer 没有 Runtime 令牌、端口、任意 HTTP 或任意函数入口；Main 校验可信 IPC 来源和固定请求，后端仍独立实施精确授权。模型输出、工具建议和前端展示状态均不能代替授权记录。

自动任务的步骤可由模型建议或由 Runtime 本地生成，等待确认时不占用规划线程。拒绝或过期结算会取消任务；读取自动任务详情也会检查授权是否过期。UIA 工作线程在动作前对照授权前观察的原值：SetValue 核对编辑区，Invoke 核对指定观察控件的 Value 或 Enabled。变化、无法读取或目标条件已满足时不执行。该检查与 UIA 写入不是原子操作。

本阶段不提供复杂业务风险分类、长期授权或批量授权。模型凭据继续由既有 Windows Credential Manager 管理，Agent 授权表不保存 API Key。
