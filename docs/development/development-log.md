# 开发日志

按日期倒序追加重要记录，保留历史实测。每条写明改动、决策及原因、实际检查结果、未验证项和关联任务；未执行的检查明确标注。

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
