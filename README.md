# OpenPilot · Phase 1.1

OpenPilot 的目标是让用户用自然语言交代电脑任务。当前版本已连接桌面应用与本地 Python Runtime，并支持只读发现 Windows 窗口和控件。打开窗口后，应用自动启动 Python，检查健康状态，收到 WebSocket 的 `runtime.ready` 后显示「已连接」。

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

窗口显示「已连接」「健康检查：正常」，且最近消息为 `runtime.ready` 即联通。开发终端会显示 Runtime 的启动、连接和退出日志。遇到失败先看窗口提示和终端日志。

打开一个测试用的记事本窗口。在 OpenPilot 的「桌面控件发现」区输入标题的一部分或留空，点击「查找窗口」，再选择该窗口查看控件树。具体字段、错误语义和实测编辑区见 [Phase 1.1 接口与验收](docs/development/phase-1.1-uia.md)。已在前一阶段安装过 Python 依赖的电脑，升级后重新执行上面的 `pip install`。

使用构建产物运行：

```powershell
npm.cmd run build
npm.cmd start
```

## 进程与协议

```text
React ── 固定的状态和控件发现 IPC / preload ── Electron 主进程
                                         │
                                         ├── 私有管道：启动令牌、端口和 PID 回报、关闭信号
                                         └── Bearer HTTP / WebSocket ── Python FastAPI
                                                                  127.0.0.1:系统分配端口
```

1. 主进程生成 32 字节随机令牌，经子进程 stdin 交付。Python 验证后先通过私有 stdout 管道回报实际解释器 PID，再绑定 `127.0.0.1:0`，监听后回报 `runtime.listening`、协议版本、端口和同一 PID。Python 日志走 stderr。
2. 主进程先调用 `GET /health`，再连接 `WS /ws`。两个入口都要求 `Authorization: Bearer <session token>`；HTTP 缺少或带错令牌时返回 `401`，WebSocket 在升级前拒绝。收到兼容版本的 `runtime.ready` 后才算连通。
3. Electron 启用 `contextIsolation`、沙箱和 Web 安全，关闭 Node 集成。preload 只暴露读取状态、订阅状态、列出窗口和检查控件四项能力；令牌与 Runtime 端口不进入渲染进程。生产渲染页的 CSP 禁止网络连接；开发版由本地 Vite 提供页面和热更新。
4. 关闭窗口时主进程结束子进程 stdin；Runtime 收到 EOF 后退出，包括桌面主进程意外结束的情况。主进程正常等待最多 4 秒；Windows 上回收仍存活的自有启动器进程树最多 2 秒，再用最多 2 秒确认退出。实际 Python 与启动器均已退出才报告 `stopped`；未退出或无法确认时，记录 `stop-timeout` 或 `stop-failed` 及诊断。窗口初始化失败走同一清理流程，然后以退出码 `1` 退出。Runtime 意外退出或 WebSocket 断开时，窗口显示失败；重开应用可建立新会话。
5. 窗口列表和控件检查由主进程发起固定的 Bearer HTTP 请求。Runtime 校验参数后，把作业交给专用 UIA 线程。返回的只是当前快照；请求等待超时后，原生调用仍可能在运行。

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
| `runtime/tests/`、`tests/`、`scripts/smoke-*.mjs` | Python、TypeScript 与真实 Electron/记事本的验收 |

## 自动化测试

```powershell
& './runtime/.venv/Scripts/python.exe' -m pytest runtime
npm.cmd test
npm.cmd run test:desktop
npm.cmd run test:uia
```

Vitest 的进程回归需要先按本文步骤安装 Python Runtime 依赖。`test:desktop` 构建并启动 Electron，覆盖连通、渲染进程隔离、鉴权和退出行为。`test:uia` 还会打开一个空白记事本文件，检查 OpenPilot 界面能呈现它的编辑控件。两条冒烟命令需要可用的 Windows 桌面会话；运行 `test:uia` 前，请先保存并关闭已有记事本窗口。

维护约定：内网代理配置会影响 Node 的默认 HTTP 客户端。Runtime 的 HTTP 与 WebSocket 应继续使用显式直连，改动后用启用代理、且 `NO_PROXY` 为空的环境运行 `npm test`。修改退出逻辑时，使用真实 Electron 进程断言操作系统退出码，并检查实际 Python PID 和端口；Electron 的 `app.quit()` 不保留 Node 的 `process.exitCode`，Windows 虚拟环境启动器的退出也不能证明解释器已退出。证据见 [Phase 0.1 测试记录](docs/development/development-log.md#phase-01-启动退出码与-runtime-停止确认)。

## 当前边界

控件发现需要 Windows 交互桌面和目标应用提供的 UIA 元数据。尚未制作安装包，运行仍依赖本地 Python 环境；macOS 和 Linux 暂未验收。健康检查在每次应用启动时执行，连接失败后需要重开应用。本阶段没有鼠标、键盘或截图能力，也未加入 SQLite、Agent、Planner、Workflow 或任意命令接口。Phase 1.2 的范围待单独确认。
