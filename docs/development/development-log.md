# 开发日志

按日期倒序追加重要记录，保留历史实测。每条写明改动、决策及原因、实际检查结果、未验证项和关联任务；未执行的检查明确标注。

## 2026-12-15 · FE-08 简化任务界面

- **用户反馈与设计：**原界面同时展示过多状态和技术信息。参考 Codex，将首页收为目标输入框与可折叠侧栏，支持搜索最近任务、切页保留草稿和键盘提交。取消首页状态面板、八态 Core 和演示入口。任务页保留下一步、授权和实际读回，事件与证据折叠；连接诊断移到设置底部。执行与验证仍走原有任务契约。
- **自动检查：**`npm.cmd run build` 通过，`npm.cmd test` 通过 7 个文件、85 项测试（9.32 秒）。本轮界面调整未改 Python，未重跑 pytest。
- **Windows Electron：**`--frontend` 通过 470 / 1000 / 1536 像素布局、任务创建与检索、草稿、暂停/继续/取消、窗口枚举和四种进程场景。`--agent` 通过独立记事本写入和重新读取，结果 VERIFIED，42 条有序事件，测试文档已恢复。测试进程和端口已回收。
- **模型设置：**`--models` 使用真实 Runtime 和本机模拟服务，通过键盘焦点、悬停、选中和确认操作。修正下拉箭头换行后重新构建并复验，470 像素窄窗向上展开无裁切。未访问真实模型渠道。截图见本地忽略目录 `out/frontend-preview/`、`out/agent-acceptance/` 及 `out/model-settings-narrow-expanded.png`。

## 2026-12-11 · Phase 1.2 可验证 UIA 控件操作

- **架构审查：**先检查 Phase 1.1 的窗口列表/控件树请求、统一 envelope、单 COM MTA worker、HTTP 超时不取消、UIA_BUSY、Main → Preload → Renderer 以及原测试组织，再实现有限动作。实际项目仍位于现有独立克隆，项目虚拟环境 Python 3.12.10 满足现有 >=3.12 要求，uiautomation/comtypes 可用且 `pip check` 通过；未因环境调整版本或依赖范围。Git `main`、HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`，保留先前 SYNC-01 的三份交接文档改动，本轮源码/文档未暂存、提交或推送。
- **能力与接口：**增加 `/v1/desktop/control/capabilities`、`/invoke`、`/set-value` 三条 POST。目标使用当前 HWND/PID 和真实 Runtime ID；按当前原始树重新查找并核对祖先关系。原生 GetCurrentPattern 检测 Invoke、Value、Text、Selection、Toggle、ExpandCollapse，返回真实支持/不支持/检测失败；只实现前两者动作。详尽字段、示例和修改文件清单见 [Phase 1.2 文档](phase-1.2-uia-control.md)。
- **验证与安全：**SetValue 仅允许可写、启用且非密码的 ValuePattern 控件，0–1024 Unicode 代码点；执行后重新定位、获取 Pattern、读取完整值比较。Invoke 可观察同窗口明确属性变化；未提供后置条件或原先已满足只能 UNKNOWN。统一 VERIFIED / FAILED / UNKNOWN，动作超时/传输不确定不重试，保留 request_id；动作 ID 会话内最多 4096 个且不淘汰。继续使用一个 COM 线程、不排队，超时仍占用忙状态。默认交互桌面守卫不切桌面、不提权；没有坐标、键盘、截图、OCR 或 Agent。
- **Electron：**新增三条固定 Preload/IPC/Main 方法，Main 校验请求/响应和匹配的验证证据，令牌不进入 Renderer。现有树选择 Runtime ID 控件，展示六种 Pattern、执行 Invoke/SetValue 并查看实际读回和状态；每次动作后必须明确重新检测状态。审查修正 Invoke 原状态已满足误判、Pattern 多条诊断容量及状态枚举校验，补足回归断言。
- **自动检查：**check/build 通过；pytest **87 passed，21.11 秒**（原 27 项、新增 60）；Vitest **28 项，11.58 秒**（原 14 项、新增 14），在代理开启、NO_PROXY 为空、NODE_USE_ENV_PROXY=1 下验证本机直连。原有 Electron 四场景及 Phase 1.1 记事本发现回归均通过，没有删除测试或降低原功能断言。
- **真实 Windows：**Windows 11 Pro 25H2，build 26200.9168；Notepad 11.2607.14.0；CPython 3.12.10、Node 24.14.1、Electron 45.7.0。最后记事本 HWND 47580910/PID 18504，DocumentControl `文本编辑器` / `RichEditD2DPT`，ValuePattern、TextPattern 为 true，其余四种为 false，无 Pattern 错误。SetValue 请求 `562b0f72-2534-4768-bd7f-492f50037e3a` 写入并精确读回 `OpenPilot 验证成功`，VERIFIED；独立清空也 VERIFIED。实际 UI 选中并显示能力。补充的自有真实 Win32 窗口验证 UI SetValue、桥接读回、只读拒绝、Button Invoke 后 Name 变化 VERIFIED、独立无后置条件 UNKNOWN，重新读取计数证明恰好两次显式 Invoke。
- **清理：**加强原记事本 PID/HWND/start/title 四项保护后的退出确认，不再用原标题消失代替进程退出；保存恢复会话和其它标签，不修改用户设置，可能保留空测试标签恢复记录。清理失败保留测试目录。最后记事本 PID 18504 和 HWND 消失，Runtime 23612/55906 释放；原生夹具启动器 24708、解释器 1804 均退出 0，Runtime 29448/52061 释放；随后 Phase 1.1 回归的记事本 21312、Runtime 23548/55183 释放。标签清理调查的旧测试进程 25296 已精确核验后正常关闭，无对应测试进程残留。
- **保留异常：**此前一次独立记事本请求 `1e4903d5-d0d9-4d11-8e4c-d4511009429a` 实际读回 `eOpenPilot 验证成功`，系统正确返回 FAILED / STATE_MISMATCH，未重试。根因未知，后续独立验收通过不能消除此证据。日志保留在已忽略的 `.cache/acceptance/phase-1.2-control-mismatch.log`；其余证据文件名见 Phase 1.2 文档。
- **交接与边界：**`P1-02` 完成，无新增依赖；uiautomation 2.0.29 Apache-2.0、comtypes 1.5.0 MIT 沿用，ctypes 为标准库。真实 UAC 桌面切换、提权/自绘应用、多屏、注销/关机、异步长流程未验收。用户未进行练习，不更新掌握状态。下一步建议调查上述读回异常、评估有界只读验证和真实应用覆盖，均需先确定范围，不提前实现完整 Agent。
- **并行前端：**收尾时用户确认另一任务正在制作产品首页与 Mock 状态预览，涉及新增前端/预览文件及入口、样式、smoke-desktop、交接文档的交叠改动。本轮保留，不计入 Phase 1.2 功能清单；真实操作脚本补充导航后可见检查，避免仅操作隐藏 DOM。重新 build/check 后完整 test:control 再次通过，记事本 PID 2988、Runtime 21216/61661，Win32 夹具启动器 29476、实际 PID 27908、Runtime 26420/58030 均退出或释放。该任务的截图/Mock 预览验收不属于本轮。

## 2026-12-11 · SYNC-01 接手机验收

- **范围：**从约定 GitHub 仓库完整克隆，核验独立 Git 根目录、`origin`、`main` 与 HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`。原开发电脑此刻的 HEAD 未现场复核。应用源码未修改，本次仅更新三份交接文档，尚未提交或推送。
- **环境：**Windows，Node.js 24.14.1、npm 11.11.0、CPython 3.12.10、Electron 45.7.0。安装 Python 前验证官方安装包签名为 Python Software Foundation 且有效；按 README 重建项目虚拟环境。`pip check` 通过。Python 依赖按现有范围解析，实测 FastAPI 0.167.0、Pydantic 2.14.4、uvicorn 0.56.0、websockets 17.4、uiautomation 2.0.29、comtypes 1.5.0。
- **本机安装问题：**Git 直连失败，单次命令使用系统已有代理后克隆成功；npm 原缓存目录不可写，改用已忽略的项目 `.cache/npm`，网络中断后复用缓存重试成功。Electron 首次运行下载失败后，通过临时环境代理完成官方运行时安装并使用安装器的校验流程；未修改全局 Git/npm 代理或共享配置。下载、依赖、截图、缓存与构建产物均保留在忽略目录。
- **自动检查：**TypeScript 检查及生产构建通过；pytest 27 项通过（16.54 秒），Vitest 2 文件、14 项通过（15.80 秒）。Vitest 在 HTTP/HTTPS 代理开启、`NO_PROXY` 为空、`NODE_USE_ENV_PROXY=1` 的环境运行，本地直连回归通过。
- **真实 Electron：**`npm.cmd run test:desktop` 四场景通过。正常启动显示「已连接」、健康正常、`runtime.ready`，渲染进程隔离及鉴权断言通过；正常关闭退出码 0，Python PID 19208 与端口 49401 释放；Runtime 意外退出后显示失败；无效渲染配置返回 1；Runtime 连接后的渲染失败返回 1，Python PID 27168 与端口 65207 在退出前释放。已查看连接状态截图，保存在本地 `.cache/acceptance/connected.png`。
- **真实记事本：**`npm.cmd run test:uia` 通过。测试窗口 `OpenPilot-UIA-7a80a0b0.txt - Notepad`，HWND 2032930、PID 24268；OpenPilot 界面实际显示编辑区。控件树 67 节点，`truncated=false`、`warnings=[]`，编辑路径为 `WindowControl → PaneControl (NotepadTextBox) → DocumentControl (文本编辑器 / RichEditD2DPT)`，编辑区矩形为 `(110,179)-(1538,819)`。缺失/错误令牌、窗口不存在、错误 PID、无效参数及深度/节点截断断言均通过。正常关闭退出码 0，Runtime PID 29208 与端口 64564 释放，测试记事本关闭。
- **边界与下次第一步：**本轮为环境与既有能力验收，没有新增功能或用户学习练习，不据此改变学习掌握状态。多屏缩放、提权窗口、注销/关机仍未验收。保留本轮交接文档后再同步；核对原开发电脑当前 HEAD，后续功能按用户确定的范围推进，Phase 1.2 未开始。

## 2026-12-11 · Phase 1.1 只读 Windows 控件发现

- **改动：**增加带 Bearer Token 的窗口列表与控件检查 API、专用 COM 线程及 Electron 界面。详细契约、依赖许可与真实控件树见 [Phase 1.1 验收](phase-1.1-uia.md)。
- **决策：**Win32 先限定顶层窗口，UIA 只读取选定窗口的元数据；选中窗口后校验 HWND 和 PID。有并发时返回忙，不排队。底层阻塞时单独结束 HTTP 等待，显式说明尚未取消原生操作。
- **测试：**pytest 27 项通过（8.90 秒）；Vitest 2 个文件、14 项通过（8.17 秒）；`npm.cmd run test:desktop` 四个真实 Electron 场景通过（9.89 秒）；`npm.cmd run test:uia` 通过（7.89 秒），在 Electron 中显示了真实记事本的编辑控件。记录的测试进程和监听端口均无残留。
- **交接：**`P1-01` 在本机验收完成。换机时从 GitHub 同步本阶段代码，按 `SYNC-01` 重新安装依赖并验证；另一台 Windows 电脑和其他应用的 UIA 支持仍待验收。Phase 1.2 待单独授权。

## 2026-12-11 · 准备 GitHub 首次提交

- **改动：**在 OpenPilot 根目录初始化 `main`，将项目历史与上级工作区分开。本次只更新交接文档和 Git 设置，没有改应用功能。
- **发布检查：**核对 31 个提交候选，未发现凭据或个人机器路径；`.gitignore` 能排除依赖、虚拟环境、`.env`、缓存和构建产物。
- **测试：**pytest 8 项通过，6.60 秒；Vitest 2 个文件、8 项通过，8.25 秒。本次没有重跑 Electron 桌面冒烟。
- **待验收：**在另一台 Windows 电脑上克隆、重建依赖并启动，见 `SYNC-01`。

## Phase 0.1 启动退出码与 Runtime 停止确认

2026-12-11，完成 `P0-01` 和 `P0-02`。应用版本仍为 `0.1.0`，未改 HTTP、WebSocket、令牌生成、鉴权和 preload 暴露接口。新增的 PID 消息只走 Electron 与 Python 的私有启动管道。

- **退出码：**Electron 的 `app.quit()` 没有传递 Node 的 `process.exitCode`。正常与异常路径共享清理；初始化失败等待清理后调用 `app.exit(1)`，普通关窗仍返回 `0`。以后用独立 Electron 进程读操作系统退出码验证。
- **进程状态：**Windows 虚拟环境启动器可以先于实际解释器退出。用 Python 自报 PID 做存活检查，保留启动器退出码与回收结果；仅对仍由本进程持有的启动器树升级回收。状态通知失败不能打断清理。修改此路径时，同时核对实际 Python PID 与监听端口。

| 检查 | 实际结果 |
| --- | --- |
| `& './runtime/.venv/Scripts/python.exe' -m pytest runtime -vv --color=no` | 8 passed，6.13 秒；错误令牌、有效 WebSocket 与 stdin EOF 回归通过。 |
| `npm.cmd test -- --reporter=verbose --no-color` | 2 个文件、8 项通过，8.35 秒。真实子进程正常启动后停止、启动即停止、启动器先退的超时均符合预期；超时场景耗时 6.379 秒，启动器退出码 `23`，解释器仍在监听，最终的状态是 `stop-timeout`。 |
| `npm.cmd run test:desktop` | 类型检查、构建和 4 个真实 Electron 场景通过：正常关窗退出 `0`、Python 意外退出提示失败、无效渲染配置退出 `1`、Runtime 已连接后渲染失败先清理再退出 `1`。 |
| Windows 进程和端口复查 | 记录的 8 个进程 PID、4 个监听端口均无残留，未发现对应测试命令行的残留进程。 |

边界：超时测试的解释器由夹具主动释放；启动器已退且无安全归属的解释器仍可能需要人工处理。未验证 Windows 注销、关机或 OS 权限受限的强制回收。未提交或推送。

## 2026-12-11 · 跨电脑学习与开发交接

- **改动：**增加两组交接和学习文档，增加项目 `AGENTS.md`，在 README 加入口，并补齐常见依赖、缓存和构建产物的忽略规则。
- **决策：**用 [当前状态](current-status.md) 保存交接快照，[下一步任务](next-tasks.md) 保存执行与验收标准；Git 分支与 HEAD 以正确仓库的现场读数为准。使用普通 Markdown，换机只需同步仓库并重建本机依赖。
- **检查：**57 处本地链接有效（含 3 处章节锚点）；`git check-ignore` 验证 20 个应忽略路径和 13 个应保留路径；29 个项目候选文件未命中常见凭据格式。19 个已有项目文件（文档与忽略规则之外）的 SHA-256 不变，本批未重跑 Runtime 回归。
- **Git 现场：**本机 OpenPilot 目录位于无提交、无远端的上级 Git 仓库，正确项目仓库待核验。
- **未验证：**未提交、未推送，未在另一台电脑执行同步。接续 `SYNC-01`。

## Phase 0 首次架构审查与 Windows 验收

2026-12-11，Windows 11；Node 24.19.0、Python 3.12.14、Electron 45.7.0。`npm.cmd ci`、Python editable 安装、`pip check` 均成功。

| 检查 | 当时结果 |
| --- | --- |
| `& './runtime/.venv/Scripts/python.exe' -m pytest runtime -vv --color=no` | 8 passed，6.13 秒 |
| `npm.cmd test -- --reporter=verbose --no-color` | 5 passed，277 毫秒 |
| `npm.cmd run test:desktop` | 类型检查与构建成功，真实 Electron 冒烟 2 个场景通过。正常关闭移除实际 Python PID 与监听，异常退出让窗口显示失败 |
| 独立 Runtime 探测 | 只监听 `127.0.0.1`；正确令牌：HTTP `200`、WebSocket `101` 后收到 `runtime.ready`；错误或缺令牌：HTTP `401`、WebSocket 升级前 `403`；关闭 stdin 后进程退出码 `0` 且端口释放 |

- **架构决策：**保留 Electron 主进程管理子进程和通信、preload 只做有限状态桥接的分工。启动管道只传会话引导信息；HTTP 与 WebSocket 显式直连本机，避免系统代理影响。Windows 的虚拟环境启动器和实际 Python PID 可能不同，进程验收需检查实际 PID 与端口。
- **审查结论：**复现窗口初始化失败却退出 `0`；回收超时被标记为 `stopped` 属静态风险，未复现泄漏。健康检查持续性、错误来源竞争及 Windows 注销/关机未作为本轮通过项。关联 `P0-01`、`P0-02`、`P0-03`。

## 2026-12-11 · 前端产品体验首版

原有单页调试界面扩展为深空黑/紫蓝光效的产品 Shell、目标首页、任务工作台和桌面环境页。保留 Runtime revision 订阅与原有 DesktopDiscovery / DesktopControlPanel；未修改 Python、Preload 或共享协议。删除被替代的浅色页面样式，不增加依赖。目标只在会话内保存，未接入 Agent 的所有阶段用手动 Mock 预览明确标识，避免伪造执行。

新增真实 Electron 前端冒烟模块，通过原有启动/清理测试入口的 `--frontend` 参数运行。构建通过，Vitest 3 文件 28 项通过；目标输入与导航、七状态预览、真实窗口枚举、减少动态效果和 470px 无横向溢出通过，原有四种连接/退出场景通过。截图在固定 `out/frontend-preview/`；人工检查首页和工作台，并收紧默认窗口下的首页高度。详见[实施说明](frontend-product.md)。未重测所有真实 UIA 操作、未验证 Agent 或硬件，未制作交付包、未提交推送。

## 2026-12-11 · 参考图驱动的高品质产品 UI

复核 Phase 0/1.1/1.2 与现有契约；发现没有独立 PRD、没有任务事件，且模型相关接口正在由并行任务新增。按用户参考图重做空间光照/玻璃层次、统一 SVG 图标与原创飞翼标记；拆分 Shell、Core、首页、状态区、工作台、设置。旧 Mock 进度退出正式工作台，八态手动预览隔离到设置。Renderer 通过既有真实列表/控件树响应派生观察摘要；没有扩展系统权限或将 UIA 操作当作 Agent 任务。

构建通过；当前 Vitest 51 项、pytest 201 项通过，总数含并行后端新增测试。本轮新增 8 项 Runtime 到 Core 保守映射测试。真实 Electron 验证五页/三宽度布局、草稿、Mock 隔离、真实枚举、动效偏好；原有四场景通过。真实记事本 85 节点无截断/警告，首页摘要同步通过；另一个隔离记事本 ValuePattern 写入/精确读回/恢复 VERIFIED，原生按钮 Invoke 后置条件 VERIFIED、无条件 UNKNOWN、只读拒绝 FAILED。自有进程与端口清理通过。短时空闲帧间隔约 8.3ms，仅代表本机观测。完整实现、命令、限制、后续任务见[第二轮前端说明](frontend-premium.md)。没有 Git 提交推送或版本包。

## 2026-12-11 · Phase 2.0 Model Provider 基础层

用户要求把模型渠道管理纳入长期核心架构，并明确本轮「先完成基础层，真实服务验收另行配置」。本轮完成基础层和安全接口，不声称完整 Phase 2.0 Agent 已实现。新增[产品需求](../product/prd.md)、[架构](../architecture/model-providers.md)、[API v1](../api/model-provider-v1.md)，同步 README、状态及任务；保留全部未提交的 Phase 1.2 和并行前端改动。

- **独立模块：**Provider Registry 提供定义注册和 Adapter 绑定；统一 ModelAdapter Protocol 屏蔽供应商差异。配置包含渠道 UUID、provider/model ID、显示名称、Base URL、安全引用、五项能力、上下文窗口、启用状态与时间戳。Router 按显式渠道、角色、任务类型、默认渠道选择，四个角色可以共用默认模型，选择失败不隐式切换。
- **凭据与配置：**SQLite schema 1 惰性持久化，密钥只存当前 Windows 用户的原生 WinCred；没有明文或环境变量后备。端点/供应商变更前要求删除凭据，写入关联用绑定比较防止跨连接竞态。可捕获失败尝试补偿，补偿失败明确报错；跨系统原子提交、崩溃恢复和孤立凭据自动对账尚未实现。
- **对外边界：**十四项固定鉴权 POST / Main / Preload 方法；无密钥读取、通用生成或任意 URL/命令接口。参数和响应拒绝未知字段；配置与密钥分开写入，日志和错误不回传请求值或上游正文。独立最多四个活动 daemon 作业，不排队、不自动重试，不占 UIA COM 线程；HTTP 超时不等于原生操作取消。退出清理不等待活跃作业持有的存储锁。
- **协议状态：**仅 OpenAI Compatible 为 implemented_unverified，其他 OpenAI 官方、Anthropic、Gemini、Ollama 均为 planned。候选实现直接 HTTP/TLS、拒绝重定向/代理/重试，处理限流提示、总期限和 1 MiB 响应边界。工具调用仅返回建议；结构化结果检查有限 JSON 对象，未做完整本地 JSON Schema 校验。用户声明能力默认全 false，不假设任意模型支持工具或视觉。

| 最终检查 | 实际结果 |
| --- | --- |
| 项目解释器与依赖 | 项目 `.venv` 为 CPython 3.12.10；满足原 `>=3.12` 要求，UIA/comtypes 可用，pip check 无损坏依赖；未改 Python 版本要求或新增依赖。Node 24.14.1，Electron 45.7.0。 |
| `python -m pytest runtime -q`（项目解释器） | **263 passed，36.40 秒**；包括原 UIA、真实 HTTP/WS 鉴权、配置/路由/补偿/跨连接绑定、适配器本地 HTTP、凭据/网络阻塞和父管道 EOF 退出。测试夹具持续排空 stderr，避免 Windows 管道填满影响日志与退出。 |
| `npm.cmd test` | **5 文件、51 passed，11.72 秒**，其中包含并行前端新增 8 项状态映射测试；新增模型设置契约、固定传输、私有 Bearer、超时与清洗回归。 |
| `npm.cmd run build` | TypeScript 检查及 Main/Preload/Renderer 构建通过，继续使用固定 out 目录。 |
| `npm.cmd run test:desktop` | 原四个真实 Electron 场景通过；隔离检查包含全部 21 个固定桥接键，并实际通过 Main/Runtime 查询五类供应商状态。正常关窗与渲染失败场景确认自有 Python PID 和端口释放。 |
| `node scripts/smoke-desktop.mjs --native-control` | 真实自有 Win32 Edit SetValue/读回 VERIFIED、只读拒绝 FAILED、Button Invoke 后置条件 VERIFIED、无后置条件 UNKNOWN；自有测试进程和 Runtime/监听已释放。 |
| `node scripts/smoke-desktop.mjs --control` | 发现及控件树通过（88 节点，无截断/警告），但独立记事本初始值为非空 `yon'g`，保护逻辑停止，**未执行测试写入**；未自动重试。自有记事本安全退出，未修改恢复记录。此项不计为写入验收通过。 |
| 真实 Windows Credential Manager | 仅创建自有命名空间的随机假凭据：写入、exists/get 一致、finally 删除、exists false/get None 全部成功；未读取既有凭据或输出秘密。这不是模型服务验收。 |

协议依据实际读取的 [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) 和 [Models](https://developers.openai.com/api/reference/resources/models/methods/list) 文档；不同兼容服务仍须逐项真实验收，不能把协议候选视为通用兼容保证。没有调用真实模型服务，没有模型设置 UI、Agent、Planner、Workflow、视觉/流式支持或工具执行器。

一次只读审查留下仅含模拟配置的系统临时 SQLite 文件；删除被自动审核以 `rejected: blocked by policy` 拒绝，未继续尝试。它不位于源码目录，也不含真实密钥；后续集成夹具改为由父进程在子进程退出后清理数据库，最终回归通过。

记录时分支 `main`、HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`，无暂存、提交、推送或交付包。用户没有新增学习练习，掌握状态不变。下一步由用户配置真实服务后完成独立渠道验收，再确定模型设置界面或 Agent 的开发范围。

收尾检查：126 个本地文档链接有效；`git diff --check` 通过；模型新增源码未命中常见真实凭据格式；未发现源码目录中的待跟踪数据库、日志或可执行构建产物。未发现对应本轮 Runtime、模型测试夹具或 Electron 冒烟命令行的活跃进程。

## 2026-12-11 · Phase 2.0 Agent 基础契约与执行底座

在既有 Phase 1.2、模型基础层和第二轮产品 UI 上迭代，先审查调用链、COM 工作者、请求/错误信封、SQLite、测试及本机解释器，再扩展任务层；保留所有此前未提交改动。没有重写原生 `windows_uia.py` 或 `DesktopWorker`，没有把理解/规划视觉当作已实现的模型能力。完整交付见[阶段说明](phase-2.0-agent-core.md)。

### 实现与架构决定

- **四份契约与状态机：**新增 `agent/contracts.py`、`state_machine.py`、`storage.py`、`ownership.py`、`authorization.py`、`controller.py`、`tools.py`、`tool_executor.py`，分别承担 Task/Event/Tool/Authorization、合法迁移、事务存储、跨进程所有权、精确授权、执行控制和 UIA 适配。Controller 不依赖 HTTP/Electron/厂商 SDK。手动步骤允许 CREATED→PLANNING；UNDERSTANDING/ANALYZING 只预留，不产生虚假理解事件。
- **同库迁移与幂等：**复用 ModelStore 同一 SQLite 文件、连接、锁及事务。保留全局 schema_version=1，新增组件 agent_schema_version=1；新增 tasks、task_steps、agent_events、tool_executions、authorizations、agent_commands 六表。状态/事件同事务，task/sequence 唯一，command_id 持久化参数指纹及响应；相同命令不重复执行，参数变化返回409。未保存明文 API Key。
- **并发与恢复：**OS 伴随文件锁保护执行所有权；同任务占位和部分唯一索引防重复执行。短 dispatch 锁覆盖授权消费/落盘至真正提交，等待原生结果前释放。Agent API 使用最多8个无队列 daemon 命令作业；模型/UIA 工作者独立。暂停/取消不假称终止原生调用，在途结果不明进入 UNKNOWN；迟到只补证据，不自动推进。重启首次初始化将非终态转 UNKNOWN 并撤旧授权，显式 recover 只读检查，绝不自动重放。
- **五工具与授权：**复用既有 Pydantic UIA 输入和同一 COM Worker；工具名保留 `desktop.control.set-value`。三个只读工具 LOW，由后端生成准确单次授权；Invoke/SetValue 无法判断业务后果，保守分为 HIGH。授权绑定 task/step/tool/全部规范参数/验证条件，300秒、单次消费，执行前重新检查。旧动作 URL 对合法请求返回403 AUTHORIZATION_REQUIRED，堵住旧旁路；没有免授权调试入口。
- **执行不等于完成：**工具 SUCCEEDED/VERIFIED 后仍进入 VERIFYING；只有新的完整 Value/Enabled 读取满足声明条件才 COMPLETED。无条件 Invoke 进入 UNKNOWN，Name/Toggle 等原生验证不冒充独立最终验证。每task最多8步、准备时已存详情预算1 MiB、单结果1 MiB；超大结果明确 UNKNOWN，不以截断正文证明完成。
- **桌面接线：**新增 `src/shared/agent-contract.ts`、Main `agent-client.ts` / `agent-validation.ts`、Renderer `agent-session.tsx` / `task-authorization.tsx`，必要扩展 Main/Preload/Supervisor 和原产品组件。首页创建真实任务，原桌面页准备步骤，工作台展示历史、授权、执行、验证和事件；Core由真实状态驱动，保留深空玻璃/飞翼/八态视觉和隔离设计预览。高风险确认仍在准确范围卡片内，未新增 Main 原生确认弹窗。
- **固定 API 和持久事件：**14个鉴权 Agent POST，沿用 request_id/响应信封，变更另含 command_id。原 /ws ready 握手保留，Main 使用独立 TaskEventClient，按 task/sequence 订阅、去重和缺口重连；服务端每批最多100、最多8订阅，从已提交记录补取。重连不重发命令；非法/伪造/二进制帧1008拒绝。详见 [API](../api/agent-v1.md)、[状态机](../architecture/task-state-machine.md)、[事件](../architecture/agent-events.md)、[工具](../architecture/agent-tools.md)、[授权](../architecture/agent-authorization.md)。
- **模型边界收紧：**独立 Provider/Adapter/Router/WinCred 保留，不耦入本期手动流程。旧 Renderer setModelCredential 签名保留，但 Main立即拒绝 CREDENTIAL_INPUT_REQUIRES_MAIN，不转发明文。未来需受控 Main 凭据输入；本期无设置页面。OpenAI Compatible 仍 implemented_unverified，其余四类 planned，按用户决定另行配置真实服务。

### 自动测试与真实 Windows 验收

| 检查 | 最终结果 |
| --- | --- |
| 环境 | CPython 3.12.10（项目虚拟环境），uiautomation/comtypes 可用，pip check 通过；Node 24.14.1 / Electron 45.7.0。未改Python要求、未新增依赖。 |
| 项目解释器 `python -m pytest runtime -q` | **398 passed，55.26秒**；含 Agent Core42、Tools41、API50、Worker2及已有测试。覆盖事务/幂等/授权拒绝过期篡改/UNKNOWN/迟到/并发控制，真实子进程崩溃提交窗口、跨进程执行权、事件补取、存储锁阻塞时HTTP/WS/UIA及EOF退出。 |
| `npm.cmd test` | **6文件、74 passed，10.99秒**；固定桥接、Main事件去重/序号/断线补取、Core状态映射等通过。 |
| `npm.cmd run build` | 类型检查及完整构建通过。 |
| `node scripts/smoke-desktop.mjs --frontend` | UI真实任务创建、详情/事件、暂停/继续/取消与Core通过；五页×470/1000/1536px无横向溢出，八态隔离预览、减少动画、真实枚举通过；原Electron四场景、退出码及自有PID/端口回收通过。 |
| `node scripts/smoke-desktop.mjs --native-control` | 真实Win32 Edit经Task授权SetValue、独立读回COMPLETED；只读拒绝FAILED且executed:false；有Name条件Invoke工具VERIFIED而Task仍VERIFYING，无条件Invoke UNKNOWN。仅两次预期Invoke，夹具与Runtime回收通过。 |
| `node scripts/smoke-desktop.mjs --agent` | 真实记事本四步Task及完整授权/执行/独立验证/前端事件闭环通过，退出码0；另建准确授权恢复任务后原值恢复，核对身份后正常关闭自有记事本，Runtime/PID/端口回收通过。 |

最终真实记事本验收在北京时间22:19:50采证。唯一文件 `OpenPilot-UIA-0f139188.txt` 的完整初值为 `OpenPilot owned baseline 2.0`；目标 HWND14616996/PID3204、编辑区Runtime ID `[42,7866766]`。Task `b5ef7a3b-435a-4391-bc90-de933b403d26` 从首页创建，依次真实执行 windows.list、inspect、capabilities、set-value，四步均SUCCEEDED；前三步LOW准确策略授权，最后一步HIGH在UI明确批准，四份授权均单次消费。

写入 `OpenPilot Phase 2.0 任务验证成功`；最后execution_id/原生request_id `ad9c76af-9a22-44ca-9156-76a295d9a2be`。工具executed:true/VERIFIED后另发起新读取，result.evidence.fresh:true、observed完整精确相等，Task最终COMPLETED。**42条持久事件sequence1..42连续**，末条task.completed；UI收到真实事件，Core完成。Task inspect为94节点、无截断/警告；截图右栏的93控件/已截断属于较早独立桌面快照，不等同于此次Task读取。

证据位于固定忽略目录 `out/agent-acceptance/notepad.json`、`notepad.png`，已核对JSON关联/授权/序号及截图视觉。文件采集在恢复前；后续恢复和清理由实际smoke输出证明：单独授权恢复Task为COMPLETED/VERIFIED，只关闭自有记事本PID3204；Runtime PID22764/端口57705在Electron退出前释放。未修改其它记事本标签、恢复记录或用户设置。所有smoke数据库使用独立临时LOCALAPPDATA。

### 失败记录、未实现及交接

首轮能力夹具与真实Schema不一致，修正夹具后通过；无最终条件Invoke曾被normalization错误拒绝，已修复并补回归。旧Renderer凭据写入测试更新为Main立即拒绝。窄屏验收曾失败，包含两次使用旧构建的复验；布局更新且fresh build后完整五页/三宽度及四场景通过。没有删除旧测试或掩盖失败。历史读回多出 `e` 的FAILED（根因未定）和初值 `yon'g` 的保护性拒绝保持原记录，本次通过不替代它们。

本期未实现自然语言理解、Planner、自主循环、任意代码/PowerShell、多Agent、Memory、全应用操作、模型真实服务、模型设置UI或Main原生确认弹窗。最终验证仅覆盖声明的Value/Enabled条件；原生超时不会安全取消，UNKNOWN需明确只读恢复。下一阶段建议选一个应用及明确目标，设计有界Planner输出、能力检查与执行前确认，同时保持Runtime实际操作和独立验证边界。先完成受控Main凭据输入后再配置真实服务。

记录时main、HEAD `165680e1b84788b9d453ad5666e9186dc54251d8`；未暂存、提交、推送或打包，保留此前全部未提交改动。本轮无用户学习练习，掌握状态不变。文档收尾后只做链接、差异与残留核对，不因文档变更重复实机写入。

最终收尾：**154个本地Markdown链接有效**，`git diff --check`通过（仅Git行尾转换提示），暂存区为空。再次读取原始JSON核对4步/4执行/4份已消费授权及42条连续事件通过；未发现匹配本轮Runtime/冒烟夹具的活跃进程，验收端口57705无监听。没有因文档改动重复全套测试或实机写入。

## 2026-12-14 · Phase 2.1 模型设置

- 接入设置中心的渠道、模型列表、能力与上下文、启停、密钥状态、默认模型、四角色覆盖/继承和已有任务类型分配。沿用 SQLite、WinCred 与固定 IPC；不新增依赖。首次需手填模型 ID。模型分配不创建任务，也未接入自主规划。
- Renderer 仅传渠道 ID，主进程查询已保存端点并启动独立 Windows 密码框。支持取消、单例、等待上限与退出回收；Runtime 写入时在锁内核对供应商和服务地址，拒绝弹窗期间变更的绑定。旧 Renderer 明文入口继续拒绝。
- 现有测试接口默认仍测文本；另可单次请求严格 JSON，固定校验唯一布尔字段 `{"ok":true}`，拒绝重复字段、数字替代布尔值和截断。单次测试不会改变能力声明或自动重试。渠道和凭据变化后清除旧测试状态。
- 全量 pytest **407 passed，40.79s**；Vitest **7 文件、83 passed，8.28s**。类型检查和构建通过。`npm.cmd run test:models` 使用隔离数据库和本机模拟模型服务，验证匿名请求 401、旧入口拒绝、渠道管理、模型列表、文本和 JSON 正反例、角色覆盖与继承、引用保护、禁用与删除，确认未新建任务。首次自动化无法稳定操作系统选择器，改用支持的原生可样式化下拉、显式焦点和真实鼠标/键盘事件后通过；核对了展开对齐、焦点及 470px 窄屏确认框。
- 另在隔离 Electron 窗口用随机测试凭据实测原生框：取消不写入、保存后本机服务收到预期认证头一次、Renderer 返回值/DOM/Web Storage 未观察到明文，确认移除后 WinCred 与渠道引用均已清除。只涉及自有测试数据。此专项由本机临时驱动执行，不计入常规 `test:models`。
- `node scripts/smoke-desktop.mjs --frontend` 通过真实任务创建/暂停/继续/取消与事件、五页三宽度、正常退出/Runtime 故障/两种初始化失败；进程及端口按脚本断言回收。模型与原生框两次独立冒烟也均退出 0。未连接真实供应商，未重做记事本写入；此前任务执行证据见[Phase 2.0 验收](phase-2.0-agent-core.md)。

## 2026-12-14 · Phase 2.1 本机单渠道联调

- 经用户确认，仅允许本机授权文件指定的一个私网 HTTP 根地址。Main 和 Runtime 都核验地址；撤销后拒绝新的密钥写入、模型列表和生成请求，保留读取、解绑和删除。界面提示明文传输。授权文件和凭据均留在当前 Windows 用户环境中，仓库不保存实际地址和密钥。
- 真实 Electron 使用原生密码框保存凭据，获取 **18** 个模型（包含所配模型），固定文本探测及严格 `{"ok":true}` 探测均通过。设为默认后正常退出，另起 Electron 并重启 Runtime，读回一个启用渠道、Windows 凭据已设置、默认模型匹配、四个角色均未覆盖。两次健康检查与 WebSocket 均成功，退出码均为 0。没有请求 Agent 执行任务，未验收远端工具调用。
- 全量 pytest **429 passed，41.63s**，Vitest **7 文件、85 passed，8.67s**。`npm.cmd run test:models` 类型检查、构建及隔离桌面冒烟通过。地址不匹配、无效授权文件和运行中撤销使用临时配置测试；未向其他局域网地址发送凭据。
