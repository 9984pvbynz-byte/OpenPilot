# 当前状态与交接

这是最新状态快照。历史改动见[开发日志](development-log.md)，具体行动和验收条件见[下一步任务](next-tasks.md)。

| 交接字段 | 当前值 |
| --- | --- |
| 更新日期（北京时间） | 2026-12-15 |
| 项目版本 | `0.1.0`（[桌面端](../../package.json)与 [Python Runtime](../../runtime/pyproject.toml)）；通信协议版本 `1` |
| 当前阶段 | Phase 2.1 模型设置和 FE-08 简洁任务界面已在 Windows 验收。任务支持人工准备步骤、授权和独立验证，尚无自主 Planner |
| GitHub 仓库 | [9984pvbynz-byte/OpenPilot](https://github.com/9984pvbynz-byte/OpenPilot)（公开） |
| 项目 Git 分支 | `main`；OpenPilot 已初始化为独立仓库 |
| 交接提交的基准 | `7bf91f6e51432d39e753fa6bfc2d402ba42098c5`（`main`）；Phase 2.1 和 FE-08 源码与文档为本地未提交改动 |
| 当前学习进度 | 已讲解启动、控件发现、模型路由与任务执行的区别；个人练习及掌握程度待自测。见[学习日志](../learning/learning-log.md) |

## 已完成

- Electron 主进程启动 Python Runtime；健康检查成功并收到 `runtime.ready` 后，「设置 → 连接详情」显示已连接。运行端点仅绑定 `127.0.0.1`，系统分配端口，HTTP 与 WebSocket 都要求会话令牌。
- 首次 Windows 验收：pytest 8 项、Vitest 5 项、真实 Electron 冒烟 2 个场景通过。错误及缺失令牌被拒绝；正常关窗后 Python 进程和监听端口消失；强制结束测试 Runtime 后窗口显示失败。详细证据见[开发日志](development-log.md#phase-0-首次架构审查与-windows-验收)。
- Phase 0.1 修复 Electron 初始化失败的退出码，以及误报 Runtime `stopped` 的问题。pytest 8 项、Vitest 8 项、真实 Electron 冒烟 4 个场景通过。见[本轮测试记录](development-log.md#phase-01-启动退出码与-runtime-停止确认)。
- Phase 1.1 新增两条带鉴权的只读接口，在真实 Electron 界面定位到记事本的 `DocumentControl` 编辑区。原有健康检查、WebSocket 和进程回收通过回归。见 [Phase 1.1 接口与验收](phase-1.1-uia.md)。
- 已建立开发、学习和换机交接文档。接手机已从约定 GitHub 仓库完整克隆 `main`，重建依赖，通过 pytest 27 项、Vitest 14 项、Electron 四场景和真实记事本控件发现验收。详见[换机验收记录](development-log.md#2026-12-11--sync-01-接手机验收)。原开发电脑此刻的 HEAD 未现场复核。
- Phase 1.2 新增三条鉴权控件 API，真实检测六种 UIA Pattern，仅通过 InvokePattern / ValuePattern 执行，重新定位并读取状态后给出 VERIFIED / FAILED / UNKNOWN。保留 COM 专用线程、超时占用及 UIA_BUSY；动作 ID 会话去重，UNKNOWN 不自动重试。Main/Preload 暴露固定接口，界面支持选择控件、检测、操作和查看验证结果。
- 本轮 pytest **87** 项、Vitest **28** 项、原 Electron 四场景及 Phase 1.1 发现回归通过；Windows 11 Pro 25H2 的真实记事本写入 `OpenPilot 验证成功`、精确读回及清空均 VERIFIED，原生 Win32 Button Invoke 后置条件 VERIFIED，无验证条件 UNKNOWN，测试进程及监听已释放。未新增依赖。详见 [Phase 1.2 契约与实测](phase-1.2-uia-control.md)。
- Phase 2.0 模型基础层完成独立 Provider Registry / Adapter Protocol / Router、SQLite 模型配置及 WinCred；凭据只写不回读，端点变更先移除凭据。Agent 阶段保留 Runtime 凭据接口，旧 Renderer setModelCredential 在 Main 拒绝，Phase 2.1 已补齐独立密码框。
- 模型基础层最终全量 pytest **263** 项、Vitest **51** 项、类型检查/构建及真实 Electron 四场景通过；真实随机假凭据 WinCred 写入/读回/删除通过。模型及凭据阻塞情况下，HTTP/WS/UIA 隔离和父进程 EOF 退出通过独立进程回归。真实 Win32 控件回归通过；本轮记事本初始内容非空被保护性拒绝，未执行测试写入。详见[模型阶段日志](development-log.md#2026-12-11--phase-20-model-provider-基础层)。
- Agent 阶段实现 Task/Event/Tool/Authorization、状态机、共享数据库组件迁移、持久事件/幂等命令、五工具封装、精确单次授权、进程所有权与执行控制。暂停/取消不假称原生终止；UNKNOWN 与重启都不重放。首页创建真实 Task，在「桌面工具」准备步骤，回到任务页授权、执行和独立验证。
- Phase 2.0 Agent 阶段全量 pytest **398** 项、Vitest **74** 项通过，构建通过。真实记事本已从 UI 创建 Task，完成列表/树/能力/授权 SetValue 四步，独立 Value 读回后 COMPLETED，持久事件 **42 条、sequence 1..42 连续**；恢复原值、仅关闭自有进程和 Runtime 端口均通过。真实 Win32 控件回归、五页/三宽度布局和 Electron 四场景通过。固定证据位于 `out/agent-acceptance/`；完整记录见[Agent 阶段交付](phase-2.0-agent-core.md)。
- Phase 2.1：「设置 → 模型渠道」已接入增删改、启停、模型列表、独立文本/严格 JSON 测试、默认与四角色分配。密钥由主进程启动的 Windows 密码框录入，提交时核对供应商与地址，保存在当前用户本机。未把模型调用接到任务执行。
- 2026-12-14：pytest **407** 项、Vitest **83** 项、类型检查和构建通过。真实 Electron 通过渠道和路由、键盘与窄屏、五页三种宽度、任务控制及四个生命周期场景。随机测试凭据经原生框写入、发送给受控本机服务、删除并核对通过。该轮为隔离验证，未重复记事本写入。
- 同日真实联调：按本机单地址授权接入兼容渠道，返回 **18** 个模型且包含所配模型，文本与严格 JSON 均通过；重启后读回 Windows 凭据状态、默认模型与四个角色继承。全量 pytest **429** 项、Vitest **85** 项、构建与模型桌面冒烟通过。

- 2026-12-15 · FE-08：改为可收起的任务侧栏、单输入框首页和单列任务页。授权与结果直接可见，事件与诊断默认折叠。构建、Vitest **85** 项、Electron 前端及生命周期、记事本独立读回和本地模拟模型设置验收通过。

## 未完成与当前问题

- **回收边界：**启动器已退而解释器仍活着时，应用不会用单独的自报 PID 强杀进程；等待到期报告 `stop-timeout`，日志保留 PID 和尝试结果。若解释器未能报告 PID 或无法检查，无法确认退出时报告 `stop-failed`。独立解释器的退出码无法从启动器直接得知。
- **未验收：**Windows 注销、关机和权限受限时的回收行为。当前回归未发现测试进程或监听残留。
- **已知限制：**WebSocket 断开与 Python 退出可能竞争同一次失败提示；健康检查只在启动时执行。无自动重启、安装包或跨系统验收。
- **控件发现：**超时只结束等待。原生调用若持续阻塞，新的发现请求会收到 `UIA_BUSY`，可关闭并重开应用恢复新的会话。提权窗口、自绘或受保护窗口可能不给出可访问树；已通过接手机记事本验收，多屏缩放尚未验收。
- **控件操作：**Runtime ID 可能失效，异步业务结果只读取一次，不持续等待；一个会话最多接受 4096 个动作 ID。超时 UNKNOWN 可能已生效，不能自动重试；先读取状态，重启 Runtime 也不构成重试授权。UAC 安全桌面拒绝逻辑仅有单元测试，真实切换未验收。
- **真实异常：**一次记事本写入后读回 `eOpenPilot 验证成功`，系统正确报告 FAILED / STATE_MISMATCH，无自动重试；后续独立验收通过，首次异常根因仍未确定。新版记事本可能保留空测试标签的恢复记录，本轮未修改其它恢复标签或用户设置；没有对应活进程残留。
- **Phase 2.0 模型基础层 UIA 回归：**独立记事本编辑区初始读到非空 `yon'g`，触发测试前置保护，未执行 SetValue、未清空或自动重试；自有记事本进程已关闭。此结果不计为记事本写入通过，原 Phase 1.2 通过及异常历史均保留。
- **前端范围：**侧栏按目标搜索已加载的最近任务（列表请求上限 100 条），未发送草稿仅在当前窗口保留。创建任务后仍需手动指定步骤。
- **模型服务：**只有 OpenAI Compatible 协议候选实现，标记 `implemented_unverified`；OpenAI 官方、Anthropic、Gemini、Ollama 均为 `planned`。只验证了一个真实渠道的列表、文本与 JSON，未验证远端工具调用；自然语言理解、自主 Planner、Workflow 未实现。每台电脑需单独配置渠道、密钥和必要的单地址授权。模型工具建议不执行，也不作任务成功证据。
- **模型存储：**SQLite 与 WinCred 不共享原子事务，已处理可捕获失败的补偿及绑定变更检测；崩溃可能留下孤立凭据，未实现自动对账。DNS 或原生系统调用超时后可能继续运行，最多四个活动模型作业，无自动重试；关闭不等待被阻塞作业持有的存储锁。
- **Agent 边界：**仅手动明确步骤，最终验证限定完整 Value/Enabled；Name/Toggle 等可作工具内验证但不能独立完成 Task。每任务最多8步，历史/结果有1 MiB预算；重启后无执行/无验收条件的未完成任务只能取消新建。高风险通过准确 scope 卡片确认，未新增 Main 原生确认弹窗。

## 下次打开项目先做什么

先核对仓库、分支、HEAD 和本地改动；跨电脑开发前确认已同步本轮源码。按 [README](../../README.md) 启动，展开「设置 → 连接详情」确认 Runtime 联通，再从首页新建任务并从侧栏找回。查看「设置 → 模型渠道」的默认分配和密钥状态；其他电脑需单独配置、获取列表并测试文本与 JSON。测试状态只反映当次请求，重启后显示“未测试”符合预期。原开发电脑的现场对照仍待完成。

## 跨电脑交接流程

**接手时**（在项目根目录操作）：

1. `git rev-parse --show-toplevel`：确认返回的就是当前 OpenPilot 根目录。检查失败，或返回上级综合工作区时，先定位正确仓库，再执行后续 Git 操作。
2. `git status --short --branch` 和 `git log -1 --oneline` 用于确认当前分支、HEAD 和未提交改动；`git branch -vv` 可查看本地分支正在跟踪的远端分支。在本机确认 `origin` 指向双方约定的 GitHub 仓库。游离 HEAD、分支不符或有未提交改动时，先保留并理清本地变更。
3. 工作区干净且分支跟踪正确远端时，执行 `git pull --ff-only`。若无法快进，先比较双方提交，勿强推或覆盖本地改动。换机后以 Git 检出的实际 HEAD 为准，再读本页和任务清单。

**结束时**：

1. 更新本页及相关日志和任务，写清步骤、结果和留给下一台电脑的第一件事。用 `git branch --show-current` 与 `git rev-parse --verify HEAD` 记录更新本页时可核验的分支和完整提交哈希；如果还没有提交，注明。这个哈希是交接文档提交前的基准，不需要让提交记录自己的哈希。
2. 在已确认的项目仓库内，只暂存本次审查过的路径。用 `git diff --cached --name-only` 和 `git diff --cached` 检查范围和内容，确认没有凭据、本机绝对路径、依赖、缓存或构建产物；按团队约定提交并推送，另一台电脑才能拉取。只有本机未提交改动或 stash 时，另一台电脑收不到。
3. 若想核对交接是否到达，用 `git rev-parse --verify HEAD` 对照两台电脑拉取后的提交。在干净 checkout 上从 README 重建依赖；不跨机器复制 `node_modules` 或 `.venv`。

## 2026-12-11 · 前端产品体验首版（历史，界面已由 FE-08 取代）

以下两节是 Agent 接入前的历史快照；当前能力以本页“已完成”与 Agent 阶段交付为准。

- 基于现有项目完成 AI 产品 Shell、自然语言目标首页、任务工作台与桌面环境页，详见[前端实施与验收](frontend-product.md)。本节补充前端进度，不覆盖独立后端任务的 Phase 1.2 记录。
- Agent / Planner / Workflow 尚未接入；目标仅存于前端当前会话。七种执行阶段均为明确标注的手动 Mock 预览。桌面页调用现有真实 IPC，未变更协议。
- 构建通过；Vitest 28 项通过；真实 Electron 前端交互与原有四场景冒烟通过。固定截图位于忽略目录 `out/frontend-preview/`。
- 当前分支 `main`，记录时 HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`；前后端工作区均有未提交改动，本轮没有提交或推送。
- 下次第一步：对照用户参考图片细化视觉并确认产品体验，再与后端约定真实任务事件契约；不要把 Mock 阶段接到 UIA 动作上假装 Agent。
- 学习进度未变；本轮为实现和自动验收，没有记录用户已掌握任何学习项。

## 2026-12-11 · 参考图产品 UI 第二轮（Agent 接入前历史）

- 已按用户参考图完成深空玻璃 Shell、原创飞翼 SVG、可复用八态 AI Core、首页右侧状态区、会话目标记录与拆分后的完整任务工作台。详见[实施、设计系统与双轨验收](frontend-premium.md)。本节取代上一版“未收到参考图”和工作台 Mock 描述。
- 正式页面不显示 Mock 进度；设置提供明确隔离的手动设计预览。Core 的生产映射只表示真实 Runtime 空闲/连接故障，没有捏造 Agent 事件。真实窗口/控件摘要经 Renderer 内部回调回到首页，协议版本仍为 1。
- 构建通过；当前 Vitest 51 项、pytest 201 项通过（包含独立模型任务，不能全计为前端新增）。真实 Electron 前端和原四场景、记事本控件发现、SetValue/读回/恢复 VERIFIED、原生 Invoke VERIFIED/UNKNOWN、只读拒绝 FAILED 均通过，测试进程/端口清理通过。
- 未实现自然语言执行、任务暂停/停止/接管、持久历史或截图。并行任务正在扩展模型相关接口，本轮保留其源码，不接管其业务。下一步先约定任务事件/授权契约，再接一个真实目标闭环。
- 分支 `main`；记录时 HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`，本轮未提交推送。版本 0.1.0、协议 1；学习进度未变。
