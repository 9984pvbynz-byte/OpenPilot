# OpenPilot · Phase 3.0 桌面任务自动规划

OpenPilot 让用户用自然语言交代电脑任务。自动模式下，「打开钉钉」这样的单应用指令由 Runtime 在本机直接识别；双窗文本比对、带引文的问答、控件操作和连续填表由模型规划，Runtime 逐步执行并独立核验。也可切换到手动模式，自己选择窗口、控件和操作。

Phase 2.0 已加入独立模型渠道基础层：配置与路由持久化到 SQLite，API Key 保存到 Windows Credential Manager，Main/Preload 提供固定管理接口。Phase 2.1 已接入桌面设置页；已在一台 Windows 电脑验证一个真实渠道的列表、文本和严格 JSON；兼容协议适配器标记为 `implemented_unverified`，其他四类供应商为 `planned`。范围见[产品需求](docs/product/prd.md)、[模型架构](docs/architecture/model-providers.md)与 [API v1](docs/api/model-provider-v1.md)。

两种模式共用 Phase 2.0 的任务、事件、工具和授权机制，支持暂停、继续、取消及重启恢复检查。详见[阶段交付与实测](docs/development/phase-2.0-agent-core.md)、[Agent API](docs/api/agent-v1.md)与[状态机](docs/architecture/task-state-machine.md)。

**桌面工具 → 工具目录** 可查看 12 类共 107 项注册工具，按本机环境显示可用性。98 项扩展支持手动准备步骤，其中 16 项还可在自动模式按完整目标本地调用，例如「查看系统信息」「统计文本字数：OpenPilot」。其余扩展由用户选择。文件工具使用 `%LOCALAPPDATA%\OpenPilot\workspace`，写入产物后可独立核对。[工具清单与调用范围](docs/development/agent-tool-roadmap.md)

**运行任务时能继续用电脑吗？** 默认使用本机当前桌面。自动规划期间或打开应用、填表、触发按钮前，检测到你操作键鼠（包括滚轮）时可能暂停。停下输入后点「继续执行」；手动模式点「继续任务」，核对目标后再执行。完全访问也会让路。已发出的操作无法撤回，应用仍可能弹窗或切换焦点。只读比对和阅读计划确定后通常可以继续用电脑，请保持目标窗口可见。详见[桌面输入让路](docs/api/agent-v1.md#桌面输入让路)。

**独立桌面暂缓。** 识别到「在独立桌面打开钉钉」「不要影响我操作」等隔离要求时，任务直接停止，不会改用当前桌面。识别依赖固定措辞，不能保证理解所有说法。[子会话试验](#独立桌面试验windows-x64)尚未通过 Windows 登录。浏览器工具单独使用任务级无头 Edge 会话。

## 开发与学习交接

接手或换电脑时，先读 [AGENTS.md](AGENTS.md)、[当前状态与交接流程](docs/development/current-status.md)、[下一步任务](docs/development/next-tasks.md) 和 [学习路线](docs/learning/learning-roadmap.md)。项目进度通过同一个 GitHub 仓库同步；两台电脑按下文分别安装依赖。`OPENPILOT_PYTHON` 如需覆盖，设为当前 PowerShell 会话中的本机路径，不写入共享配置。

## 在 Windows 上启动

**升级已有安装**：先关闭所有旧版 OpenPilot 和 Runtime，备份完整的本机 SQLite 数据（含同名 WAL 等文件）。第一次初始化 Agent 时会把 Agent 组件从 schema 1 升级到 2，原有回执可读，旧程序不能打开新版 Agent 数据。回退代码时另行保留新库，只在隔离环境用对应备份检查旧版；不得据此重放已经执行过的操作。见[迁移说明与数据](docs/architecture/agent-receipts-and-rust.md)。

需要 **Node.js 24**（含 npm）与完整的 **CPython 3.12+**（含 `venv`、`pip`）。在项目根目录用 PowerShell 执行：

```powershell
npm.cmd ci
py -3.12 -m venv runtime/.venv
& './runtime/.venv/Scripts/python.exe' -m pip install -e './runtime[dev,tools]'
npm.cmd run dev
```

如果没有 `py`，把第二行换成已安装的完整 Python 命令，例如 `python3.12 -m venv runtime/.venv`。如果 `python` 由其他应用提供且没有 pip，请选用独立的 CPython。默认使用 `runtime/.venv/Scripts/python.exe`；也可将 `OPENPILOT_PYTHON` 设为已安装 Runtime 依赖的 Python **绝对路径**。首次启动时 Electron 可能下载对应版本的运行时。

`tools` 安装文档、图像、WinRT OCR 和浏览器适配依赖。浏览器使用系统 Microsoft Edge，OCR 需要 Windows OCR 语言包，Office 转 PDF 需要标准位置安装的 LibreOffice。只安装 `[dev]` 也能启动，目录会标注缺失项。

应用自动启动 Python Runtime。在侧栏打开「设置 → 常规」，展开底部的「连接详情」，查看「本机服务：已连接」「健康检查：正常」和启动消息 `runtime.ready`。连接失败会直接显示提示，开发终端可查看日志。

打开一个测试用的记事本窗口。在 OpenPilot 的「桌面工具」页面找到「桌面控件操作」，输入标题的一部分或留空，点击「查找窗口」，再选择该窗口查看控件树。具体字段、错误语义和实测编辑区见 [Phase 1.1 接口与验收](docs/development/phase-1.1-uia.md)。已在前一阶段安装过 Python 依赖的电脑，升级后重新执行上面的 `pip install`。

手动模式下，先从首页创建一个任务，再选择树中带 Runtime ID 的控件，点击「检测控件能力」查看六种 Pattern。准备 SetValue/Invoke 步骤后，阅读具体授权范围并确认，再执行；工具成功后另点独立验证。`UNKNOWN` 表示无法确认结果，操作可能已生效；先只读恢复，不自动重试。请在独立测试窗口内操作。

使用构建产物运行：

```powershell
npm.cmd run build
npm.cmd start
```

## 本机设置

点击侧栏底部的「设置」，按分类浏览或搜索，点左上角箭头返回原页面。偏好修改后自动保存。

| 分类 | 可调整内容 |
| --- | --- |
| 常规 | 发送快捷键（Enter 或 Ctrl+Enter）、下次启动时收起侧栏、显示最近任务。隐藏后仍能搜索。 |
| 任务与权限 | 新建任务时默认自动或手动；自动任务默认操作前确认，可改为完全访问。修改默认值不会升级当前草稿的权限。 |
| 模型渠道 | 管理服务地址、型号、凭据、连接测试和角色分配。渠道表单需明确保存或撤销。 |
| 桌面工具 | 手动查看控件树的深度和节点上限，以及查窗口、读树的等待时间。默认 6 层、200 个节点、4 秒。超时只结束等待，不改变自动任务的观察范围。 |

八项偏好仅保存在当前 Electron 用户配置和页面来源中，开发服务器和构建版本可能各有一份，不随 Git 同步。「常规 → 恢复默认」保留模型渠道、系统凭据和任务记录。

## 可选：Rust 只读控件树（Windows x64）

常规开发无需 Rust。安装稳定版 Rust（MSVC）、Visual Studio C++ 构建工具和 Windows SDK 后，在同一 PowerShell 会话执行：

```powershell
cargo build --release --locked --manifest-path native/uia/Cargo.toml
$env:OPENPILOT_UIA_ENGINE = 'rust'
npm.cmd run dev
```

仅将控件树读取交给本机 Rust 子进程。窗口匹配、控件操作、独立复核和模型仍由 Python 处理。指定 Rust 后启动失败会显式报错，不在同一请求中换引擎重试。退出应用后执行 `Remove-Item Env:OPENPILOT_UIA_ENGINE` 再启动即可恢复默认 Python 路径。两台电脑分别构建，编译产物不随 Git 同步。

## 可选：Rust Agent 决策内核（Windows x64）

默认用 Python。要对照测试 Rust，使用上节的构建环境，退出已有实例，在仓库根目录执行：

```powershell
cargo build --release --locked --manifest-path native/agent-core/Cargo.toml
$env:OPENPILOT_AGENT_CORE = 'rust'
npm.cmd run dev
```

首次使用 Agent 前先按上文备份已有数据库。首次访问 Agent 时检查 Runtime 日志中的 `Agent decision engine=rust`。未构建、加载失败或选项无效时，Agent 返回 503 `AGENT_CORE_UNAVAILABLE`，不会自动换引擎。退出应用后执行 `Remove-Item Env:OPENPILOT_AGENT_CORE` 再启动即可恢复默认。

该选项与 `OPENPILOT_UIA_ENGINE` 相互独立。Rust 判断下一步、暂停/恢复/取消及核验后的状态，Python 逐次核对，继续负责模型、授权、桌面操作和存储。两台电脑分别构建，详见[长任务实测与恢复验证](docs/architecture/agent-core-rust.md)。

## 独立桌面试验（Windows x64）

这是单独的开发工具。用上文的 Rust MSVC 构建环境，在仓库根目录执行：

```powershell
cargo test --locked --manifest-path native/session-host/Cargo.toml
cargo run --locked --manifest-path native/session-host/Cargo.toml -- --probe
cargo run --locked --manifest-path native/session-host/Cargo.toml -- --probe-silent
```

无参数也只探测。它查询本地控制台和 Windows 子会话，在隐藏窗口加载系统 RDP 控件，读回配置后退出。检查输出中的 `error`、`environment`、`control` 和 `eligible_for_manual_trial`；退出码 0 只表示控件检测通过。若显示 `not_found` / 1168 和 `no_other_visible_unconfirmed`，含义是独立枚举未见其他可见用户会话，原查询仍然失败。仅在你能确认没有其他子会话工具运行时考虑手动试连。

两个探测都不连接。`--probe-silent` 还会禁止 RDP 控件请求登录凭据并读回 `control.allow_credential_prompts=false`；普通模式的 `null` 表示未设置、未检查。静默模式不能保证 Windows 自动登录成功，也不屏蔽其他系统提示。

**以下命令会实际尝试登录本机子会话。** 只在桌面空闲、已保存工作、对应探测资格为 true 时单独执行一次。不要和豆包等类似工具同时启动。静默模式读回失败就停止，不自动转交互模式。程序不更改系统开关。

```powershell
.\native\session-host\target\debug\openpilot-session-host.exe --trial-silent
```

只有需要单独测试交互登录时，才将上面的参数改为 `--trial`。系统框可能打断前台。测取消路径时直接取消；测真实登录时本人只在确认属于本次连接的 Windows 系统框中操作一次，重复提示或来源不明就取消。不要把凭据传给 OpenPilot。

控件的 `Connect` 返回后开始计时，轮询预算 25 秒。看到新子会话 ID 且客户端已连接才请求显示预览。观察是否真实显示另一桌面、主桌面是否仍可用；关闭预览或经过 30 秒后程序尝试断开，轮询预算 5 秒。系统登录或 COM 调用可能阻塞轮询。探测 / 试连另有 15 / 75 秒进程超时保护。退出码 1 表示未通过（包括取消），2 为参数错误，124 为超时，可能没有 JSON；查看标准错误的最后阶段，并独立复查会话。

核对 `trial.observed_child`、`trial.preview_shown`、`trial.disconnected` 和 `after.child`。窗口可见不证明画面正常；`disconnected=true` 只表示客户端读回 0，取消登录时也可出现，不证明登录过或已注销。若仍有子会话或结果不明，先核对 Windows 会话状态，不要循环重试或按 ID 强制注销。程序不操作业务窗口，每次试验至多调用一次 `Connect`。可用标准错误中的 `trial host pid` 和试连时间核对 Windows RDP 客户端事件 1026。详见[实测记录](docs/development/development-log.md#iso-03-静默与交互登录对照)和[下一步验收](docs/development/next-tasks.md#phase-31-独立桌面)。

## 配置模型（Windows）

1. 运行 `npm.cmd run dev`，等 Runtime 已连接，打开「设置 → 模型渠道」。填写渠道名称、OpenAI Compatible 服务根地址（例如 `https://api.example.com/v1`）和服务商给出的模型 ID。按需调整能力声明，保存渠道。默认使用 HTTPS；本机回环地址可用 HTTP。地址中不能填密钥。
2. 需要鉴权时，在「密钥与连接」点击设置密钥，核对独立 Windows 窗口中的地址后输入 API Key。如需换模型，可点「获取列表」，选好后再保存；不支持列表的服务可直接手填 ID。
3. 点击「测试连接」检查文本生成；支持结构化输出时再点「验证 JSON」。两次测试各发一次固定请求，可能消耗额度。保存设置不会访问模型服务。更改配置后请重新测试。
4. 在「模型分配」选择默认模型；可按角色覆盖，选择即保存。首页优先预选规划角色的渠道，未指定时继承默认模型。输入框右下角可仅为本次任务改选型号。分配不等于验证成功，需确认渠道支持文本和严格 JSON。配置和密钥保留在本机，换电脑需要分别配置。

**自动模式的数据流向**：提交目标后，Runtime 可能多次请求所选模型渠道，产生费用。渠道可能在你确认操作前收到任务目标、窗口标题（含非目标窗口）、控件名称、类型、标识及可读的当前值。连续填写时，首次规划发送完整目标，本地推进不再请求模型；若需要模型筛选窗口，会再次发送目标、观察结果和任务工作记忆。分段阅读时，已读原文片段会保留在本机任务历史中，后续规划请求也会携带这些片段，包括发往远程渠道的请求。手动任务不会调用规划模型。

仅当你确认接受局域网明文传输时，可将一个完整的 HTTP 根地址单独写入当前 Windows 用户的 `%LOCALAPPDATA%\OpenPilot\trusted-model-http.txt`。只写一行 ASCII，使用私网 IPv4、显式端口和固定路径，不带末尾斜线或密钥。只有匹配的地址能使用例外；删除文件即可阻止后续调用，不会取消在途请求。规则见[模型架构](docs/architecture/model-providers.md)。

## 进程与协议

```text
React ── 固定的状态、控件发现和操作 IPC / preload ── Electron 主进程
                                         │
                                         ├── 私有管道：启动令牌、端口和 PID 回报、关闭信号
                                         └── Bearer HTTP / WebSocket ── Python FastAPI
                                                                  127.0.0.1:系统分配端口
```

1. 主进程生成 32 字节随机令牌，经子进程 stdin 交付。Python 验证后先通过私有 stdout 管道回报实际解释器 PID，再绑定 `127.0.0.1:0`，监听后回报 `runtime.listening`、协议版本、端口和同一 PID。Python 日志走 stderr。
2. 主进程先调用 `GET /health`，再连接 `WS /ws`。两个入口都要求 `Authorization: Bearer <session token>`；HTTP 缺少或带错令牌时返回 `401`，WebSocket 在升级前拒绝。收到兼容版本的 `runtime.ready` 后才算连通。
3. Electron 启用 `contextIsolation`、沙箱和 Web 安全，关闭 Node 集成。preload 只暴露固定状态/桌面/模型/任务方法；没有明文密钥读取、任意 URL 或通用生成入口，令牌与 Runtime 端口不进入渲染进程。旧 setModelCredential 在 Main 拒绝，`promptModelCredential` 仅接受渠道 ID，由 Main 打开独立 Windows 密码框。生产渲染页的 CSP 禁止网络连接；开发版由本地 Vite 提供页面和热更新。
4. 关闭窗口时主进程结束子进程 stdin，Runtime 收到 EOF 后退出。等待 4 秒仍未退出时，只尝试终止自有启动器，再用最多 2 秒确认。不按进程树清理，以免关闭用户打开的应用；解释器回报的 PID 只用于观察。实际 Python 与启动器均已退出才报告 `stopped`；未退出或无法确认时，记录 `stop-timeout` 或 `stop-failed` 及诊断。窗口初始化失败走同一清理流程，然后以退出码 `1` 退出。Runtime 意外退出或 WebSocket 断开时，窗口显示失败；重开应用可建立新会话。
5. 主进程通过固定的 Bearer HTTP 请求访问桌面读取和 Agent 接口。Runtime 将九种桌面工具交给同一专用线程；有副作用的操作必须经过任务授权。控件操作前重新核对 HWND、PID、Runtime ID 和控件归属。请求等待超时后原生调用仍可能在运行，动作结果保守标为 UNKNOWN。
6. 模型渠道请求进入独立的有界工作线程，不使用 UIA COM 线程。渠道支持默认模型、四种 Agent 角色和任务类型分配；所有角色可以继承一个默认模型。接口省略能力时默认全为 false；新建表单预选文本和 JSON，保存的是用户声明；模型返回的文字或工具建议不作为桌面任务成功证据。
7. 任务状态、事件、执行记录和授权复用同一 SQLite 数据库，Agent 组件 schema 2 按版本保存回执；OS 执行锁避免多个 Runtime 同时恢复活任务。动作授权绑定具体任务/步骤/全部参数，单次有效。重启不重放，未决任务进入恢复检查。TaskEventClient 独立订阅并按 sequence 补取，保留原 Supervisor 生命周期连接。

## 项目文件

| 文件 | 职责 |
| --- | --- |
| `src/main/index.ts` | Electron 窗口、可信 IPC 来源和应用退出流程 |
| `native/session-host/` | 独立 Rust 实验程序：WTS 状态查询、隐藏 RDP 控件及静默或交互子会话试连 |
| `src/main/runtime-supervisor.ts` | 启动 Python、生成令牌、管理连接状态和进程回收 |
| `src/main/runtime-transport.ts`、`src/main/desktop-validation.ts` | 直连 HTTP、WebSocket 和校验控件发现的参数与结果 |
| `src/shared/*-contract.ts`、`src/preload/index.ts` | 状态协议、控件发现协议和固定 IPC 桥接 |
| `src/renderer/` | React 连接状态、窗口搜索和控件树 |
| `runtime/openpilot_runtime/__main__.py`、`app.py` | Python 进程入口、鉴权及 HTTP/WebSocket 协议 |
| `runtime/openpilot_runtime/desktop_api.py`、`desktop_worker.py`、`windows_uia.py` | 请求校验、线程和等待管理、Win32 与 Windows UIA 读取 |
| `runtime/openpilot_runtime/desktop_apps.py`、`desktop_activity.py`、`agent/desktop_route.py` | 识别并核验单应用启动、检测桌面输入、拦截隔离要求 |
| `runtime/openpilot_runtime/model_provider/`、`model_api.py`、`model_worker.py` | 独立模型契约、注册、路由、SQLite、系统凭据、协议适配和有界请求 |
| `src/main/model-*.ts`、`src/shared/model-contract.ts` | 模型管理固定传输、校验及桌面桥接契约 |
| `src/renderer/model-settings.tsx`、`runtime/model_credential_prompt.py` | 模型设置界面、由主进程启动的独立 Windows 密码框 |
| `src/renderer/settings-page.tsx`、`preferences.ts` | 设置导航、搜索和本机偏好校验、读写 |
| `runtime/openpilot_runtime/agent/`、`agent_api.py`、`agent_worker.py` | 契约、状态机、事件/存储、授权、工具、执行控制和有界命令；`planner.py` 解析单步决策，`loop.py` 推进自动任务 |
| `src/shared/agent-contract.ts`、`src/main/agent-*.ts`、`src/renderer/agent-session.tsx` | 任务固定传输、事件重连及真实前端任务会话 |
| `runtime/tests/`、`tests/`、`scripts/smoke-*.mjs` | Python、TypeScript 与真实 Electron/记事本的验收 |

## 自动化测试

```powershell
& './runtime/.venv/Scripts/python.exe' -m pytest runtime
npm.cmd test
npm.cmd run test:desktop
npm.cmd run test:uia
npm.cmd run test:control
npm.cmd run test:agent
npm.cmd run test:loop
npm.cmd run test:compare
npm.cmd run test:models
```

Vitest 的进程回归需要先按本文步骤安装 Python Runtime 依赖。`test:desktop` 构建并启动 Electron，覆盖连通、渲染进程隔离、鉴权和退出行为。`test:uia` 还会打开一个空白记事本文件，检查 OpenPilot 界面能呈现它的编辑控件。两条冒烟命令需要可用的 Windows 桌面会话；运行 `test:uia` 前，请先保存并关闭已有记事本窗口。

`test:control` 同样要求可用桌面且没有已有记事本窗口。它先检查独立记事本的编辑区；如果不支持可写的 ValuePattern、无法完整读取或初值非空，直接报错并停止，不尝试写入。另用自有标准 Win32 窗口检查 Edit/Value、只读拒绝、Button/Invoke 后置条件、UNKNOWN 和实际进程清理，不增加第三方 GUI 依赖。

已构建后可用 `node scripts/smoke-desktop.mjs --native-control` 单独回归自有 Win32 控件。模型基础层测试使用隔离数据库、测试凭据和本地 HTTP 夹具，不需要真实模型账号。

三种记事本写入验收都只操作各自新建的临时文稿。工具即时读回、Agent 独立复核都通过后，脚本再按约 0、150、500 毫秒分别读取一次。恢复前重新核对进程、窗口、控件、磁盘原文和编辑区全文；恢复也是一次独立验证的写入，并做同样的分时检查。任一读值不符或身份不明即停止，保留测试窗口和临时目录，不自动重试。排查完毕请人工确认并关闭测试窗口，再开始新的记事本验收。

验收脚本在 `out/notepad-readback/<运行 UUID>.jsonl` 记录阶段、目标标识、时间、长度（UTF-16 码元）和匹配结果，不写入文稿正文。该目录不入 Git。运行时的任务数据库、成功报告和截图可能含测试内容，仅在本地查看。分时检查只用于验收，不能证明文字永远不再变化或文件已保存。见 [P1-03 排查记录](docs/development/development-log.md#p1-03-记事本短时读回偏差)。

`test:models` 使用隔离的 Electron 配置、真实本地 Runtime 和回环模拟服务，覆盖渠道管理、模型列表、文本与 JSON 探测、路由及窄屏确认。不会访问真实供应商或写入你的密钥。

`test:agent` 使用全新唯一文件及已知初始文本，真实从首页创建 Task，通过原桌面选择界面准备 SetValue、授权、执行、独立验证和事件显示；结束恢复原值，仅关闭身份核对通过的自有记事本。遇到初值不匹配就停止。JSON/截图写入固定忽略目录 `out/agent-acceptance/`；历史异常不因新测试通过而删除。

`test:loop` 需要 Windows 交互桌面，运行前请保存并关闭已有记事本窗口。隔离的 Electron 和 Runtime 使用**本机模拟规划渠道**和真实记事本、UIA。先验证默认确认，再从列表选择另一型号并启用完全访问；两次都核对实际模型请求、三次读取、一次 SetValue、独立回读、事件顺序和原文恢复。截图与记录保存在 `out/loop-acceptance/`（含 `composer-full-access-470.png` 和 `notepad.json`）。无需真实模型密钥，测试不验证真实模型的决策质量。

维护约定：内网代理配置会影响 Node 的默认 HTTP 客户端。Runtime 的 HTTP 与 WebSocket 应继续使用显式直连，改动后用启用代理、且 `NO_PROXY` 为空的环境运行 `npm test`。修改退出逻辑时，使用真实 Electron 进程断言操作系统退出码，并检查实际 Python PID 和端口；Electron 的 `app.quit()` 不保留 Node 的 `process.exitCode`，Windows 虚拟环境启动器的退出也不能证明解释器已退出。证据见 [Phase 0.1 测试记录](docs/development/development-log.md#phase-01-启动退出码与-runtime-停止确认)。

`test:compare` 在 Windows 交互桌面创建两个自有只读 RichEdit 窗口，以独立用户目录和本机模拟模型运行 Electron。测试检查唯一差异、两侧引文、零写入、关窗前原文及 Runtime 退出。结果截图在 `out/compare-acceptance/completed.png`。不需要密钥，不证明真实模型的选窗能力。

**可选真实模型验收**：需要在 Windows 上安装 Runtime 开发依赖，并配置支持结构化输出的规划渠道（未指定时用默认渠道）。以下命令会向该渠道发送测试目标和观察结果，可能产生费用，不包含在离线测试中。

```powershell
npm.cmd run test:agent:live                 # 东区问答 + 键值填表，脚本逐项核对后批准
npm.cmd run test:agent:live -- west natural # 西区问答 + 自然语言填表，完全访问
npm.cmd run test:agent:live -- natural      # 自然语言填表：首次规划，随后本地推进
npm.cmd run test:agent:live -- --per-step natural # 同一场景对照：每步请求模型
npm.cmd run test:agent:live -- compare east west locate # 比对、两组问答、单字段写入
npm.cmd run test:agent:live -- --per-step compare east west locate # 逐步请求对照
```

`test:agent:live` 使用真实模型、正式 Agent 循环、内存任务库和合成桌面，不启动 Electron、不读取你的窗口。比对（`compare`）按与枚举相反的顺序检查两侧原文；问答（`east`、`west`）检查两份文末、答案和引文位置；单字段（`locate`）只批准一次并核对其他字段未变；填表（`form`、`natural`）每次写入后重排控件，核对清单、写入次数、读回及最终值。`--per-step` 仅用于验收对照。退出码为 0 才代表所选场景全部通过。

每个场景分别输出工具步骤数、批准数、写入数、模型调用次数（`model_calls`）、模型耗时和任务总耗时。`usage_requests` 是返回完整用量的请求数；有任一请求缺失用量时，汇总 `usage` 为 `null`，不能当作零消耗。见[真实模型记录](docs/development/development-log.md#ag-17-真实模型与合成桌面)和[两种填表策略对照](docs/development/development-log.md#ag-18-连续填写一次规划)。

**真实只读窗口**：另在空闲桌面运行 `npm.cmd run test:compare:live`。

该命令启动真实 Electron 和 Runtime，使用临时用户目录和内存任务库，只读使用本机渠道配置和凭据。测试入口只允许发现三个自建 RichEdit 窗口，禁止写入；先核对可见范围，再让模型从相似标题中选出指定两份。检查逐步授权、两次全文比对、任务页引文、原文及进程回收。任务计数与截图在 `out/compare-live-acceptance/`；任务完成后仍须检查命令退出码。这个窗口范围仅用于验收，日常自动任务没有该过滤。详见[实测记录](docs/development/development-log.md#ag-09-真实模型与只读桌面联合验收)。

## 当前边界

控件发现与操作需要 Windows 交互桌面和目标应用提供的 UIA 能力。操作仅在默认交互桌面执行，不提权、不访问 UAC 安全桌面、不回退到坐标或键盘。Runtime ID 不能跨控件重建持久使用；超时不会取消原生调用。尚未制作安装包，运行仍依赖本地 Python 环境；macOS 和 Linux 暂未验收。

手动、自动任务都不设固定总步数，无需提前估算。自动规划发现重复查询、重读同一片段等无进展操作会停止。任务记录、单次工具结果和模型上下文仍有[容量限制](docs/api/agent-v1.md#自动任务)。自动任务支持以下方式：

- **打开一个应用**：在首页选「自动」，输入「打开钉钉」「启动记事本」或「打开计算器」。只支持这三个应用，精确命中时不请求规划模型。已有可见窗口就复用，否则尝试启动一次。成功仅表示两次核对到同一应用窗口可见，不保证置顶、登录或可操作。结果不明时先查看桌面，避免重复打开。详见[单应用启动](docs/api/agent-v1.md#单应用启动)。
- **只读比对**：例如「比较文稿 1 和文稿 2 的正文，指出第一处差异并引用原文」。需两个不同窗口，各选一个可读控件。单份最多 65,536 个 Unicode 码点；仅支持 ValuePattern 时，从 4,095 个 UTF-16 码元起拒绝比对。两轮读取一致后显示相同或首处差异，只有单字符替换、插入或删除会标为唯一一处。详见[比对契约](docs/api/agent-v1.md#双窗口只读比对)。
- **分段问答**：例如「请看两份分拣单的末尾，东区的分拣码是什么？请引用原文」。一次最多读两份来源，每步读取最多 1,024 个码点，全文读取限制与比对相同。界面分开展示模型回答和已核对的引文；核对能证明原文及位置匹配，不能保证模型理解正确。真实模型已通过合成文稿测试，真实窗口待验。详见[分段问答契约](docs/api/agent-v1.md#分段阅读与引文核验)。
- **一次操作**：SetValue 要求重新读到完整且精确匹配的 Value，Invoke 要求同窗口 Value 或启用状态符合预期。例如，正文匹配只能证明编辑区内容正确，不能证明文件已经保存。
- **连续填写**：仅支持同一张表的无条件替换，例如「在测试表单中把城市填为成都，区域填为青羊区，备注填为到货后通知」。模型首次列出清单；标题精确且唯一，或纯键值目标未过滤且只有一个窗口时，正常路径只请求模型一次。初次找不到窗口、仅部分匹配或有多个候选时，可能再次请求模型筛选。

给出完整窗口标题和准确字段名，例如「在『配送表单』窗口将『城市』替换为『成都』」，更容易使用[本地观察计划](docs/api/agent-v1.md#本地观察计划)。命中时比对通常只请求一次模型；问答及单字段替换通常两次，补读会增加请求。计划内遇到歧义或身份变化会停止。未生成计划的控件任务仍逐步请求模型。见[真实模型与合成桌面对照](docs/development/development-log.md#ag-19-本地观察计划)。

[连续填写](docs/api/agent-v1.md#多字段连续写入)时，Runtime 逐项重新定位、授权、写入、独立读回并记录事件，最后再读前面的字段，检查联动修改。观察时暂停后继续会重新查找控件，保留已核对的进度。窗口身份变化、重名无法区分、控件树不完整或字段匹配冲突时停止。默认逐项确认；完全访问会自动处理每项授权。拒绝、取消或失败时，已写内容不会自动撤销。

若要核对清单是否完整，使用 `城市=成都；区域=青羊区；备注=到货后通知` 这样的完整格式。自然语言提取仍可能漏项。真实模型填表验收使用合成桌面，真实表单待验。暂不支持同一任务混合填写与点击提交、任意长文问答、长期记忆或任意命令。

## 使用任务界面

首页输入目标，默认按 `Enter` 创建任务，`Shift+Enter` 换行；也可以改为 `Ctrl+Enter` 发送、`Enter` 换行。`Ctrl+N` 回到新建页。切换页面会保留未发送的草稿，关闭窗口后草稿不保存。侧栏可收起，可按目标搜索最近加载的 100 条任务。

首页有可用规划或默认渠道时预选「自动」，点模式按钮可换为「手动」。没有分配时先进入手动模式。可先打开测试文件，再输入「把记事本 OpenPilot-test.txt 的正文替换为『测试完成』」。

- **左下角权限**：自动任务默认「操作前确认」，核对目标和内容后点「确认并执行」。选择「完全访问」后，本任务可以直接打开支持的应用或执行可验证的控件操作，仍会独立核验结果。它不提升 Windows 权限。切换手动会恢复确认；新建任务使用[本机设置](#本机设置)，不会继承上次临时选择。
- **右下角模型**：菜单按渠道列出已配置型号，展开时向当前渠道获取更多型号。切换渠道后重新展开可看该渠道的其他型号。选中即切到自动模式；本次任务全程使用所选型号，不改全局分配。若渠道已变更，请重新新建任务并选择模型。没有合适的渠道可从菜单进入「模型设置」。

任务页显示当前状态、下一步操作及验证结果。需要排查时，展开「任务详情」查看步骤、事件和验证证据。界面约定见[产品需求](docs/product/prd.md)。构建后运行 `node scripts/smoke-desktop.mjs --frontend` 可复验页面交互、真实窗口枚举和启动退出场景。
