# Phase 2.0 — Agent 基础契约与执行底座

## 实施范围与架构

本次在 Phase 1.2 和模型基础层上迭代。保留 WindowsUIA、DesktopWorker 的单 COM 线程、原生超时占用与 UIA_BUSY；没有修改原生 UIA 实现。新执行链为：

`Renderer → 固定 Preload → Main AgentClient → 鉴权 Agent API → Controller → ToolExecutor → 原 DesktopWorker`

Controller 不依赖 HTTP、Electron 或厂商 SDK。工具适配器复用现有 Pydantic 输入模型，继续调用同一 Worker。独立 Provider Registry / Model Configuration / Model Adapter / Router / Credential Manager 继续存在；本阶段不调用模型。OpenAI Compatible 仍为 implemented_unverified，其余四类仍 planned，真实服务按用户决定另行配置。

任务为手动规划模式：首页创建持久 Task，在已有桌面面板选择确切控件准备步骤；界面展示真实授权、执行、独立验证、事件和控制。没有虚构理解/分析结果，也没有自动生成步骤。COMPLETED 明确限定为已声明的控件验收条件。

## 模块与文件

| 责任 | 文件 |
| --- | --- |
| 四份 Pydantic 契约 | `runtime/openpilot_runtime/agent/contracts.py` |
| 状态校验、持久化和进程所有权 | `agent/state_machine.py`、`storage.py`、`ownership.py` |
| 准确单次授权与执行控制 | `agent/authorization.py`、`controller.py` |
| 五个工具与原 UIA 适配 | `agent/tools.py`、`tool_executor.py` |
| HTTP/WS、有界后台工作与 composition | `agent_api.py`、`agent_worker.py`、`app.py` |
| 旧路径 fail closed、关闭共享存储 | `desktop_api.py`、`model_api.py` |
| 桌面稳定契约与安全 transport | `src/shared/agent-contract.ts`、`src/main/agent-client.ts`、`agent-validation.ts` |
| Main/Preload wiring | `src/main/index.ts`、`runtime-supervisor.ts`、`src/preload/index.ts`、`src/shared/runtime-contract.ts` |
| 原产品布局接入 | `src/renderer/agent-session.tsx`、`task-authorization.tsx`、`product-app.tsx`、`home-page.tsx`、`task-workbench.tsx`、`task-status.tsx`、`desktop-control.tsx`、`product-state.ts`、`product.css` |
| 自动与实机验收 | `runtime/tests/test_agent_*.py`、`test_control_api.py`、Agent TS 测试、`scripts/smoke-agent.mjs` 及原 smoke 脚本 |

精确工作区文件见 `git status --short`；本仓库还保留此前 Phase 1.2、模型和前端未提交改动，不能将整个 diff 当作本次新增。当前 main、HEAD 基准 `165680e1b84788b9d453ad5666e9186dc54251d8`，没有提交或推送。

## 数据库与并发决定

复用现有 ModelStore 的连接、RLock、BEGIN IMMEDIATE 事务和 SQLite 文件；没有新增分离数据库。保留 `schema_metadata.schema_version=1`，新增组件键 `agent_schema_version=1`。现有渠道及路由不迁移、不重写。

新增表为 tasks、task_steps、agent_events、tool_executions、authorizations、agent_commands。ID 主键、任务外键、task/sequence 唯一索引、request_id 唯一和每 task 一个 RUNNING 执行的部分唯一索引形成第二道约束。状态及事件同事务提交，command_id 的参数指纹和响应也持久化。

伴随 OS 文件锁防止另一个 Runtime 抢执行或错误恢复活任务。Controller 提交锁覆盖“校验授权→持久化执行→实际 submit”，等待原生结果前释放，避免暂停/取消后仍有新动作被提交。Agent 命令使用最多8个 daemon 工作线程，无等待队列；模型和 UIA 工作者保持独立。关闭不在 ASGI 上等待原生或存储锁。Phase 2.0 当时每 task 最多 8 步（[现行规则已取消固定总步数](../architecture/task-state-machine.md#任务与步骤)）；准备时已存详情预算1 MiB，单结果上限1 MiB。超大结果记录 UNKNOWN，不以截断正文证明成功；大树应先缩小 inspect 范围。

## 安全与兼容决定

- 无法从 UIA 判断控件业务影响，Invoke/SetValue 一律 HIGH；不把输入框外观当成可恢复的证明。LOW 仅含只读步骤。
- 旧副作用 URL 保留结构并返回 AUTHORIZATION_REQUIRED，界面改走任务授权链。没有可开启的无授权调试模式。
- Renderer 的旧 setModelCredential 签名保留但 Main 立即返回 CREDENTIAL_INPUT_REQUIRES_MAIN，不转发输入。将来需主进程可信凭据输入流程；本阶段没有新增密钥输入 UI。Runtime 的受控凭据管理接口和 WinCred 基础保留，不读回密钥。
- 单次工具验证与最终 Task 验证分开。最终验证只接受完整 Value/Enabled 新读取，无法读取或仍在运行是 UNKNOWN；明确不匹配才 FAILED。
- UNKNOWN 不能 resume、prepare 或 execute。重启不重放，旧授权撤销。没有执行及验收条件的未完成任务只可取消后新建。
- Core 保留八态设计；AWAITING_CONFIRMATION/UNKNOWN 使用暂停视觉、CANCELLED 回到空闲，并单独标明准确状态，不更改后端语义。理解/规划的视觉组件存在不等于已实现对应 AI 能力。

## 验收记录

| 检查 | 最终实际结果 |
| --- | --- |
| 项目解释器和依赖 | 项目虚拟环境 CPython 3.12.10，满足原 `>=3.12`；uiautomation/comtypes 可用，`pip check` 通过。Node 24.14.1、Electron 45.7.0；未改版本要求、未新增依赖。 |
| `python -m pytest runtime -q`（项目解释器） | **398 passed，55.26 秒**。总数含已有 UIA/模型测试；Agent Core 42、工具 41、Agent API 50、Agent Worker 2。 |
| `npm.cmd test` | **6 文件、74 passed，10.99 秒**，包括固定桥接、事件顺序/去重/断线补取、Core 真实状态映射。 |
| `npm.cmd run build` | TypeScript 检查及 Main/Preload/Renderer 构建通过。 |
| `node scripts/smoke-desktop.mjs --frontend` | 真实任务创建/暂停/继续/取消、后端事件和 Core；五页在 470/1000/1536px 均无横向溢出；隔离八态设计预览、减少动画和真实枚举通过。原 Electron 正常/Runtime 故障/无效 Renderer/加载失败四场景通过，检查退出码及自有 PID/端口回收。 |
| `node scripts/smoke-desktop.mjs --native-control` | 标准 Win32 Edit 经 Task 授权 SetValue、独立验证 COMPLETED；只读拒绝 FAILED / executed:false；Button 有 Name 后置条件时工具 VERIFIED、Task 保留 VERIFYING，无条件 Invoke 为 UNKNOWN。仅两次预期 Invoke，自有夹具及 Runtime 已回收。 |
| `node scripts/smoke-desktop.mjs --agent` | 真实 Windows 记事本四步 Task、范围确认、SetValue、独立读回、连续事件和前端完成状态全部通过，退出码 0；随后用另一个准确授权任务恢复原值并关闭自有进程。 |

后端覆盖合法/非法迁移、事务事件与序号、持久命令幂等、授权拒绝/过期/篡改、旧动作入口拦截、UNKNOWN 不重放、暂停/取消并发、迟到证据、重启恢复和真实子进程崩溃提交窗口；同库跨进程所有权、HTTP/WS 补取、非法/二进制帧拒绝、共享存储锁阻塞时健康/WS/UIA 响应及父管道 EOF 退出均有回归。测试使用隔离数据库与自有夹具，不以模拟供应商响应声称真实模型已支持。

### 真实 Windows 记事本证据

北京时间 **2026-12-11 22:19:50**，使用唯一测试文件 `OpenPilot-UIA-0f139188.txt`，已知完整初值为 `OpenPilot owned baseline 2.0`。核对 HWND `14616996`、PID `3204` 和编辑区 Runtime ID `[42,7866766]`；控件树 94 节点，无截断或警告。Task `b5ef7a3b-435a-4391-bc90-de933b403d26` 从首页真实创建，依次执行：

1. `desktop.windows.list`：返回自有记事本窗口。
2. `desktop.inspect`：返回真实控件树。
3. `desktop.control.capabilities`：完整读出已知初值及 ValuePattern。
4. `desktop.control.set-value`：通过界面准确授权，写入 `OpenPilot Phase 2.0 任务验证成功`。

最后一次 execution_id / 原生 request_id 为 `ad9c76af-9a22-44ca-9156-76a295d9a2be`，工具 SUCCEEDED、executed:true、VERIFIED。其后另发起独立 capabilities 读取，Task 的 `result.evidence.fresh:true`，完整 observed 与期望精确相同，最终 COMPLETED。持久事件共 **42 条，sequence 1..42 连续**，末条为 `task.completed`；前端已收到该事件，Core 显示完成。

固定证据为 `out/agent-acceptance/notepad.json`（完整 Task、四步执行和事件）及 `out/agent-acceptance/notepad.png`（已人工检查，保留原视觉风格，显示真实任务状态）。证据采集后另建准确授权的恢复任务，将自有文档恢复到原始完整内容，结果 COMPLETED / VERIFIED。只关闭核对身份后的记事本 PID `3204`；Runtime PID `22764` 与端口 `57705` 在 Electron 退出前释放。没有强杀其它记事本、修改恢复记录或用户设置。

截图右栏的93控件/已截断是较早的一次独立桌面观察；Task的94节点结果来自随后使用明确范围的新读取。JSON与截图在恢复前采集，恢复及进程回收结论来自实际smoke输出。

### 失败与限制记录

首轮夹具不符合完整能力 Schema，已修正夹具；无最终条件 Invoke 曾被 normalization 错误拒绝，已修复并补测；旧凭据桥接测试按禁止 Renderer 明文写入的要求调整预期。窄屏复验曾两次失败，其中复验使用了旧构建；更新布局并重新构建后的完整五页/三宽度及四场景验收通过，没有删除原测试。历史额外 `e` 的 FAILED（根因未定）和 `yon'g` 初始非空保护拒绝保留，本次通过不覆盖原异常。

未调用真实模型服务，未验证所有 Windows 应用或多屏/UAC。当前确认在 Renderer 范围卡片内完成，未新增 Main 原生确认弹窗；因此不把本期授权界面当作已实现的独立可信桌面确认。Task 完成只证明所声明的手动控件条件，不证明自然语言目标已被理解。

所有改动仍未暂存、提交、推送或打包；学习掌握状态不变。

## 未实现与下一阶段

自然语言理解、Planner、自主循环、任意代码/PowerShell、多 Agent、Memory、全应用操作、模型真实服务和凭据设置 UI 未实现。预留 UNDERSTANDING/ANALYZING 状态和事件，生产不会伪造它们。下一阶段先选一个明确应用/目标，评估受限 Planner 输出与执行前确认；保留 Runtime 操作和独立验证边界。

接口见 [API v1](../api/agent-v1.md)，完整状态迁移见[状态机](../architecture/task-state-machine.md)。
