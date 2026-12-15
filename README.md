# OpenPilot · Phase 2.1 模型设置

OpenPilot 的目标是让用户用自然语言交代电脑任务。打开应用即可输入目标，创建任务后仍需手动选择窗口、控件和操作。当前版本支持发现 Windows 窗口和控件、检测真实 UIA Pattern，以及执行并验证 Invoke / SetValue。

Phase 2.0 已加入独立模型渠道基础层：配置与路由持久化到 SQLite，API Key 保存到 Windows Credential Manager，Main/Preload 提供固定管理接口。Phase 2.1 已接入桌面设置页；已在一台 Windows 电脑验证一个真实渠道的列表、文本和严格 JSON；兼容协议适配器标记为 `implemented_unverified`，其他四类供应商为 `planned`。范围见[产品需求](docs/product/prd.md)、[模型架构](docs/architecture/model-providers.md)与 [API v1](docs/api/model-provider-v1.md)。

Phase 2.0 已实现 Task / Event / Tool / Authorization 四份契约、持久化任务和事件、精确单次授权、暂停/继续/取消、UNKNOWN 及重启恢复检查。首页可以创建真实 Task；桌面页手动准备步骤，再批准准确范围、执行、独立读取验证。未实现自然语言理解或自主 Planner。详见[阶段交付与实测](docs/development/phase-2.0-agent-core.md)、[Agent API](docs/api/agent-v1.md)与[状态机](docs/architecture/task-state-machine.md)。

## 开发与学习交接

接手或换电脑时，先读 [AGENTS.md](AGENTS.md)、[当前状态与交接流程](docs/development/current-status.md)、[下一步任务](docs/development/next-tasks.md) 和 [学习路线](docs/learning/learning-roadmap.md)。项目进度通过同一个 GitHub 仓库同步；两台电脑按下文分别安装依赖。`OPENPILOT_PYTHON` 如需覆盖，设为当前 PowerShell 会话中的本机路径，不写入共享配置。

## 在 Windows 上启动

需要 **Node.js 24**（含 npm）与完整的 **CPython 3.12+**（含 `venv`、`pip`）。在项目根目录用 PowerShell 执行：

```powershell
npm.cmd ci
py -3.12 -m venv runtime/.venv
& './runtime/.venv/Scripts/python.exe' -m pip install -e './runtime[dev]'
npm.cmd run dev
```

如果没有 `py`，把第二行换成已安装的完整 Python 命令，例如 `python3.12 -m venv runtime/.venv`。如果 `python` 由其他应用提供且没有 pip，请选用独立的 CPython。默认使用 `runtime/.venv/Scripts/python.exe`；也可将 `OPENPILOT_PYTHON` 设为已安装 Runtime 依赖的 Python **绝对路径**。首次启动时 Electron 可能下载对应版本的运行时。

应用自动启动 Python Runtime。在侧栏打开「设置」，展开底部的「连接详情」，查看「本机服务：已连接」「健康检查：正常」和启动消息 `runtime.ready`。连接失败会直接显示提示，开发终端可查看日志。

打开一个测试用的记事本窗口。在 OpenPilot 的「桌面工具」页面找到「桌面控件操作」，输入标题的一部分或留空，点击「查找窗口」，再选择该窗口查看控件树。具体字段、错误语义和实测编辑区见 [Phase 1.1 接口与验收](docs/development/phase-1.1-uia.md)。已在前一阶段安装过 Python 依赖的电脑，升级后重新执行上面的 `pip install`。

先从首页创建一个任务，再选择树中带 Runtime ID 的控件，点击「检测控件能力」查看六种 Pattern。准备 SetValue/Invoke 步骤后，阅读具体授权范围并确认，再执行；工具成功后另点独立验证。SetValue 的最终条件是完整 Value 精确相等，Invoke 可声明同窗口 Value/Enabled 条件。`UNKNOWN` 表示无法确认结果，操作可能已生效；先只读恢复，不自动重试。原 Phase 1.2 原生能力仍保留，旧直接动作接口现在返回授权错误。请在独立测试窗口内操作。

使用构建产物运行：

```powershell
npm.cmd run build
npm.cmd start
```

## 配置模型（Windows）

1. 运行 `npm.cmd run dev`，等 Runtime 已连接，打开「设置 → 模型渠道」。填写渠道名称、OpenAI Compatible 服务根地址（例如 `https://api.example.com/v1`）和服务商给出的模型 ID。按需调整能力声明，保存渠道。默认使用 HTTPS；本机回环地址可用 HTTP。地址中不能填密钥。
2. 需要鉴权时，在「密钥与连接」点击设置密钥，核对独立 Windows 窗口中的地址后输入 API Key。如需换模型，可点「获取列表」，选好后再保存；不支持列表的服务可直接手填 ID。
3. 点击「测试连接」检查文本生成；支持结构化输出时再点「验证 JSON」。两次测试各发一次固定请求，可能消耗额度。保存设置不会访问模型服务。更改配置后请重新测试。
4. 在「模型分配」选择默认模型；可按角色覆盖，选择即保存。分配仅保存路由，不会启动自动规划或操作桌面。配置和密钥保留在本机，换电脑需要分别配置。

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
4. 关闭窗口时主进程结束子进程 stdin；Runtime 收到 EOF 后退出，包括桌面主进程意外结束的情况。主进程正常等待最多 4 秒；Windows 上回收仍存活的自有启动器进程树最多 2 秒，再用最多 2 秒确认退出。实际 Python 与启动器均已退出才报告 `stopped`；未退出或无法确认时，记录 `stop-timeout` 或 `stop-failed` 及诊断。窗口初始化失败走同一清理流程，然后以退出码 `1` 退出。Runtime 意外退出或 WebSocket 断开时，窗口显示失败；重开应用可建立新会话。
5. 窗口列表、控件检查和三项控件能力由主进程发起固定的 Bearer HTTP 请求。Runtime 校验参数后，把作业交给同一专用 UIA 线程。发现结果是快照，动作前重新核对 HWND、PID、Runtime ID 和控件归属；请求等待超时后原生调用仍可能在运行，动作结果保守标为 UNKNOWN。
6. 模型渠道请求进入独立的有界工作线程，不使用 UIA COM 线程。渠道支持默认模型、四种 Agent 角色和任务类型分配；所有角色可以继承一个默认模型。接口省略能力时默认全为 false；新建表单预选文本和 JSON，保存的是用户声明；模型返回的文字或工具建议不作为桌面任务成功证据。
7. 任务状态、事件、执行记录和授权复用同一 SQLite 数据库，Agent 使用组件 schema 1；OS 执行锁避免多个 Runtime 同时恢复活任务。动作授权绑定具体任务/步骤/全部参数，单次有效。重启不重放，未决任务进入恢复检查。TaskEventClient 独立订阅并按 sequence 补取，保留原 Supervisor 生命周期连接。

## 项目文件

| 文件 | 职责 |
| --- | --- |
| `src/main/index.ts` | Electron 窗口、可信 IPC 来源和应用退出流程 |
| `src/main/runtime-supervisor.ts` | 启动 Python、生成令牌、管理连接状态和进程回收 |
| `src/main/runtime-transport.ts`、`src/main/desktop-validation.ts` | 直连 HTTP、WebSocket 和校验控件发现的参数与结果 |
| `src/shared/*-contract.ts`、`src/preload/index.ts` | 状态协议、控件发现协议和固定 IPC 桥接 |
| `src/renderer/` | React 连接状态、窗口搜索和控件树 |
| `runtime/openpilot_runtime/__main__.py`、`app.py` | Python 进程入口、鉴权及 HTTP/WebSocket 协议 |
| `runtime/openpilot_runtime/desktop_api.py`、`desktop_worker.py`、`windows_uia.py` | 请求校验、线程和等待管理、Win32 与 Windows UIA 读取 |
| `runtime/openpilot_runtime/model_provider/`、`model_api.py`、`model_worker.py` | 独立模型契约、注册、路由、SQLite、系统凭据、协议适配和有界请求 |
| `src/main/model-*.ts`、`src/shared/model-contract.ts` | 模型管理固定传输、校验及桌面桥接契约 |
| `src/renderer/model-settings.tsx`、`runtime/model_credential_prompt.py` | 模型设置界面、由主进程启动的独立 Windows 密码框 |
| `runtime/openpilot_runtime/agent/`、`agent_api.py`、`agent_worker.py` | 契约、状态机、事件/存储、授权、工具、执行控制和有界命令 |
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
npm.cmd run test:models
```

Vitest 的进程回归需要先按本文步骤安装 Python Runtime 依赖。`test:desktop` 构建并启动 Electron，覆盖连通、渲染进程隔离、鉴权和退出行为。`test:uia` 还会打开一个空白记事本文件，检查 OpenPilot 界面能呈现它的编辑控件。两条冒烟命令需要可用的 Windows 桌面会话；运行 `test:uia` 前，请先保存并关闭已有记事本窗口。

`test:control` 同样要求可用桌面且没有已有记事本窗口。它检测独立记事本的真实 Pattern；支持 ValuePattern 时设置测试文字并读取验证，不支持则记录并断言明确拒绝。另用自有标准 Win32 窗口检查 Edit/Value、只读拒绝、Button/Invoke 后置条件、UNKNOWN 和实际进程清理，不增加第三方 GUI 依赖。

已构建后可用 `node scripts/smoke-desktop.mjs --native-control` 单独回归自有 Win32 控件。记事本测试要求编辑区最初为空；非空时保护性停止，不清空或自动重试。模型基础层测试使用隔离数据库、测试凭据和本地 HTTP 夹具，不需要真实模型账号。

`test:models` 使用隔离的 Electron 配置、真实本地 Runtime 和回环模拟服务，覆盖渠道管理、模型列表、文本与 JSON 探测、路由及窄屏确认。不会访问真实供应商或写入你的密钥。

`test:agent` 使用全新唯一文件及已知初始文本，真实从首页创建 Task，通过原桌面选择界面准备 SetValue、授权、执行、独立验证和事件显示；结束恢复原值，仅关闭身份核对通过的自有记事本。遇到初值不匹配就停止。JSON/截图写入固定忽略目录 `out/agent-acceptance/`；历史异常不因新测试通过而删除。

维护约定：内网代理配置会影响 Node 的默认 HTTP 客户端。Runtime 的 HTTP 与 WebSocket 应继续使用显式直连，改动后用启用代理、且 `NO_PROXY` 为空的环境运行 `npm test`。修改退出逻辑时，使用真实 Electron 进程断言操作系统退出码，并检查实际 Python PID 和端口；Electron 的 `app.quit()` 不保留 Node 的 `process.exitCode`，Windows 虚拟环境启动器的退出也不能证明解释器已退出。证据见 [Phase 0.1 测试记录](docs/development/development-log.md#phase-01-启动退出码与-runtime-停止确认)。

## 当前边界

控件发现与操作需要 Windows 交互桌面和目标应用提供的 UIA 能力。操作仅在默认交互桌面执行，不提权、不访问 UAC 安全桌面、不回退到坐标或键盘。Runtime ID 不能跨控件重建持久使用；超时不会取消原生调用。尚未制作安装包，运行仍依赖本地 Python 环境；macOS 和 Linux 暂未验收。每任务最多8步，历史/输出有明确大小限额。Agent 执行底座已实现；自然语言理解、Planner、Workflow、Memory 尚未实现，模型测试尚未接入任务执行，没有任意命令接口或模型直接驱动桌面操作。

## 使用任务界面

首页输入目标，按 `Enter` 创建任务，`Shift+Enter` 换行，`Ctrl+N` 回到新建页。切换页面会保留未发送的草稿，关闭窗口后草稿不保存。侧栏可收起，可按目标搜索最近加载的 100 条任务。

任务页显示当前状态、下一步操作及验证结果。需要排查时，展开「任务详情」查看步骤、事件和验证证据。界面约定见[产品需求](docs/product/prd.md)。构建后运行 `node scripts/smoke-desktop.mjs --frontend` 可复验页面交互、真实窗口枚举和启动退出场景。
