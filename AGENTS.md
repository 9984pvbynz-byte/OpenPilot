# OpenPilot 开发约定

## 每次开始工作

1. 从 OpenPilot 根目录依次阅读 [README.md](README.md)、本文件、[current-status.md](docs/development/current-status.md)、[next-tasks.md](docs/development/next-tasks.md) 和 [learning-roadmap.md](docs/learning/learning-roadmap.md)。遇到子目录内更具体的 `AGENTS.md`，同时遵守。
2. 核对实际代码和本地改动。涉及 Git 同步时，先用 `git rev-parse --show-toplevel` 确认 Git 根目录就是 OpenPilot，再核对远端、分支和 HEAD。若 Git 根目录指向工作区上级，不在那里暂存、提交或推送。换电脑步骤见[交接流程](docs/development/current-status.md#跨电脑交接流程)。
3. 用状态页定位当前阶段，用任务清单确定优先级。任务清单记录建议和验收标准，不自动授权下一阶段。保留用户已有改动，避免覆盖未提交的工作。

## 每次重要任务或阶段结束

- 更新[当前状态](docs/development/current-status.md)：版本、实际分支、记录时的 HEAD、已完成、未完成、已知问题、当前学习进度和下次第一步。分支或提交无法核实时如实标记；交接文档提交前记录当时的 HEAD。
- 更新[开发日志](docs/development/development-log.md)和[下一步任务](docs/development/next-tasks.md)：记录实际改动、架构决策和理由、执行过的检查与结果、未验证项；同步任务状态和验收条件。
- 有实际学习、练习或答疑时，更新[学习日志](docs/learning/learning-log.md)、[知识笔记](docs/learning/knowledge-notes.md)或[问题单](docs/learning/questions.md)。讲解和自动测试不等于用户掌握；问题解决后保留答案和解决日期。路线变更时再更新学习路线。

## 安全与可移植性

- 不提交或记录 API Key、密码、令牌、含凭据的 URL。环境变量和本机解释器路径仅在本地设置；共享文档和配置使用仓库相对路径或公开示例。
- 不提交 `node_modules/`、Python 虚拟环境、缓存、日志或构建产物。保留源码、依赖声明和锁文件；提交前检查暂存差异，`.gitignore` 不会自动保护已跟踪文件。
- 延续 Phase 0 的进程边界：Runtime 只监听 `127.0.0.1`，HTTP 和 WebSocket 均鉴权；渲染进程没有 Node 权限，令牌和进程控制保留在主进程。
