# 当前状态与交接

这是最新状态快照。历史改动见[开发日志](development-log.md)，具体行动和验收条件见[下一步任务](next-tasks.md)。

| 交接字段 | 当前值 |
| --- | --- |
| 更新日期（北京时间） | 2026-12-11 |
| 项目版本 | `0.1.0`（[桌面端](../../package.json)与 [Python Runtime](../../runtime/pyproject.toml)）；通信协议版本 `1` |
| 当前阶段 | Phase 1.1 只读控件发现已通过本机 Windows 验收；Phase 1.2 尚未开始 |
| GitHub 仓库 | [9984pvbynz-byte/OpenPilot](https://github.com/9984pvbynz-byte/OpenPilot)（公开） |
| 项目 Git 分支 | `main`；OpenPilot 已初始化为独立仓库 |
| 交接提交的基准 | `f9f78a68dc6213a9bbdea06c1439c90b6a96108c`（Phase 0.1）；拉取后用 `git log -1 --oneline` 查看实际 HEAD |
| 当前学习进度 | 已有 Phase 0 源码讲解、Phase 1.1 调用路径和记事本练习；用户动手练习及掌握程度待自测。见[学习路线](../learning/learning-roadmap.md) |

## 已完成

- Electron 主进程启动 Python Runtime；健康检查成功并收到 `runtime.ready` 后显示已连接。运行端点仅绑定 `127.0.0.1`，系统分配端口，HTTP 与 WebSocket 都要求会话令牌。
- 首次 Windows 验收：pytest 8 项、Vitest 5 项、真实 Electron 冒烟 2 个场景通过。错误及缺失令牌被拒绝；正常关窗后 Python 进程和监听端口消失；强制结束测试 Runtime 后窗口显示失败。详细证据见[开发日志](development-log.md#phase-0-首次架构审查与-windows-验收)。
- Phase 0.1 修复 Electron 初始化失败的退出码，以及误报 Runtime `stopped` 的问题。pytest 8 项、Vitest 8 项、真实 Electron 冒烟 4 个场景通过。见[本轮测试记录](development-log.md#phase-01-启动退出码与-runtime-停止确认)。
- Phase 1.1 新增两条带鉴权的只读接口，在真实 Electron 界面定位到记事本的 `DocumentControl` 编辑区。原有健康检查、WebSocket 和进程回收通过回归。见 [Phase 1.1 接口与验收](phase-1.1-uia.md)。
- 已建立开发、学习和换机交接文档。公司电脑与家里电脑通过 GitHub 的实际搬运尚未验证。

## 未完成与当前问题

- **回收边界：**启动器已退而解释器仍活着时，应用不会用单独的自报 PID 强杀进程；等待到期报告 `stop-timeout`，日志保留 PID 和尝试结果。若解释器未能报告 PID 或无法检查，无法确认退出时报告 `stop-failed`。独立解释器的退出码无法从启动器直接得知。
- **未验收：**Windows 注销、关机和权限受限时的回收行为。当前回归未发现测试进程或监听残留。
- **已知限制：**WebSocket 断开与 Python 退出可能竞争同一次失败提示；健康检查只在启动时执行。无自动重启、安装包或跨系统验收。
- **控件发现：**超时只结束等待。原生调用若持续阻塞，新的发现请求会收到 `UIA_BUSY`，可关闭并重开应用恢复新的会话。提权窗口、自绘或受保护窗口可能不给出可访问树；尚未在另一台电脑和多屏缩放场景验收。
- **留待后续：**SQLite 持久化、Agent、Planner、Workflow 未实现。开始下一阶段前先确认范围和权限边界。

## 下次打开项目先做什么

从 GitHub 克隆 OpenPilot，或在已有 checkout 核对远端、分支和本地改动后执行 `git pull --ff-only`。确认已同步包含本页的 Phase 1.1 提交，按 [README](../../README.md#在-windows-上启动) 安装依赖，然后执行 `SYNC-01` 的连通与记事本验收。若已有同名目录，先核对它属于哪个仓库，并保留本机未提交的改动。

## 跨电脑交接流程

**接手时**（在项目根目录操作）：

1. `git rev-parse --show-toplevel`：确认返回的就是当前 OpenPilot 根目录。检查失败，或返回上级综合工作区时，先定位正确仓库，再执行后续 Git 操作。
2. `git status --short --branch` 和 `git log -1 --oneline` 用于确认当前分支、HEAD 和未提交改动；`git branch -vv` 可查看本地分支正在跟踪的远端分支。在本机确认 `origin` 指向双方约定的 GitHub 仓库。游离 HEAD、分支不符或有未提交改动时，先保留并理清本地变更。
3. 工作区干净且分支跟踪正确远端时，执行 `git pull --ff-only`。若无法快进，先比较双方提交，勿强推或覆盖本地改动。换机后以 Git 检出的实际 HEAD 为准，再读本页和任务清单。

**结束时**：

1. 更新本页及相关日志和任务，写清步骤、结果和留给下一台电脑的第一件事。用 `git branch --show-current` 与 `git rev-parse --verify HEAD` 记录更新本页时可核验的分支和完整提交哈希；如果还没有提交，注明。这个哈希是交接文档提交前的基准，不需要让提交记录自己的哈希。
2. 在已确认的项目仓库内，只暂存本次审查过的路径。用 `git diff --cached --name-only` 和 `git diff --cached` 检查范围和内容，确认没有凭据、本机绝对路径、依赖、缓存或构建产物；按团队约定提交并推送，另一台电脑才能拉取。只有本机未提交改动或 stash 时，另一台电脑收不到。
3. 若想核对交接是否到达，用 `git rev-parse --verify HEAD` 对照两台电脑拉取后的提交。在干净 checkout 上从 README 重建依赖；不跨机器复制 `node_modules` 或 `.venv`。
