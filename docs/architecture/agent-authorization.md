# Agent Authorization Contract

授权模块位于 `agent/authorization.py`，最终准入位于 `agent/controller.py`。授权绑定任务中的一条具体操作，持久化到原 SQLite 数据库；网络 Bearer Token 只证明 Runtime 会话身份，不代表用户已批准桌面副作用。

## 风险策略

| 等级 | 本阶段行为 |
| --- | --- |
| LOW | 三项桌面只读工具；后端按 `read_only_single_use` 策略为精确步骤自动批准 |
| MEDIUM | 契约预留；当前没有注册工具 |
| HIGH | Invoke、SetValue；需用户明确批准当前操作 |
| BLOCKED | 契约预留；准备步骤时拒绝执行 |

统一将 Invoke、SetValue 按 HIGH 处理，因为 UIA Pattern 本身不能证明点击或写入是否会提交表单、覆盖内容或产生外部影响。风险级别由 Registry 决定，调用方不能降级风险或自行填写已授权范围。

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

授权从创建起 **300 秒**有效，批准不会续期，只能消费一次。状态包含 PENDING、GRANTED、DENIED、EXPIRED、CONSUMED、REVOKED。

## 决策与执行边界

LOW 创建后直接 GRANTED，并产生授权事件。HIGH 创建后为 PENDING，任务进入 AWAITING_CONFIRMATION；界面显示本次完整范围和到期时间，提供“仅批准本次操作”与“拒绝”。批准只改变授权，不自动启动工具。

决策经固定 Preload / Main 调用到后端。后端校验授权所属任务、PENDING 状态、有效期与任务状态。用户不能批准另一个任务的授权；拒绝或过期后不能执行。拥有执行权的 Runtime 在读取授权、决策和执行时检查过期，并保存 EXPIRED / `authorization.expired`；观察 Runtime 只返回持久化历史，不产生过期写入。

真正提交工具前，在同一事务中再次检查当前步骤、任务状态、有效期、GRANTED 状态，并对 requested_scope、granted_scope 与当前步骤范围的稳定 JSON 指纹做精确比较。然后将授权改为 CONSUMED、保存 RUNNING 执行记录与事件；事务提交后、进入 Worker 前再次检查到期，已过期时记录明确未执行和 EXPIRED。即使准入被 UIA_BUSY 拒绝，也不自动复用或重放该步骤。

取消任务或 Runtime 重启会撤销 PENDING / GRANTED 授权。暂停不会触发新动作；继续仍需符合原授权期限和范围。UNKNOWN 只允许新的只读恢复检查，不能凭旧授权重试动作。

## 防止旧接口绕过

原桌面 Invoke、SetValue HTTP 路径返回 403 `AUTHORIZATION_REQUIRED`，保持原错误信封与 FAILED / `work_may_continue: false`，不进入 Worker。原只读窗口、控件树和能力检测路径仍可用。没有“调试页免授权”或“拥有 Bearer 即可执行”的生产例外。

Renderer 没有 Runtime 令牌、端口、任意 HTTP 或任意函数入口；Main 校验可信 IPC 来源和固定请求，后端仍独立实施精确授权。模型输出、工具建议和前端展示状态均不能代替授权记录。

本阶段不提供复杂业务风险分类、长期授权、批量授权或自主 Planner。模型凭据继续由既有 Windows Credential Manager 管理，Agent 授权表不保存 API Key。
