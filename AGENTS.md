# OpenPilot 开发约定

## 每次开始工作

1. 从 OpenPilot 根目录依次阅读 [README.md](README.md)、本文件、[current-status.md](docs/development/current-status.md)、[next-tasks.md](docs/development/next-tasks.md) 和 [learning-roadmap.md](docs/learning/learning-roadmap.md)。遇到子目录内更具体的 `AGENTS.md`，同时遵守。
2. 核对实际代码和本地改动。涉及 Git 同步时，先用 `git rev-parse --show-toplevel` 确认 Git 根目录就是 OpenPilot，再核对远端、分支和 HEAD。若 Git 根目录指向工作区上级，不在那里暂存、提交或推送。换电脑步骤见[交接流程](docs/development/current-status.md#跨电脑交接流程)。
3. 用状态页定位当前阶段，用任务清单确定优先级。任务清单记录建议和验收标准，不自动授权下一阶段。保留用户已有改动，避免覆盖未提交的工作。

## 每次重要任务或阶段结束

- 更新[当前状态](docs/development/current-status.md)：版本、实际分支、记录时的 HEAD、已完成、未完成、已知问题、当前学习进度和下次第一步。分支或提交无法核实时如实标记；交接文档提交前记录当时的 HEAD。
- 更新[开发日志](docs/development/development-log.md)和[下一步任务](docs/development/next-tasks.md)：记录实际改动、架构决策和理由、执行过的检查与结果、未验证项；同步任务状态和验收条件。
- 有实际学习、练习或答疑时，更新[学习日志](docs/learning/learning-log.md)、[知识笔记](docs/learning/knowledge-notes.md)或[问题单](docs/learning/questions.md)。讲解和自动测试不等于用户掌握；问题解决后保留答案和解决日期。路线变更时再更新学习路线。

## Agent 执行

- 任务默认在本机当前桌面执行。明确要求不干扰或独立桌面时，子会话不可用就停止，不能回落到当前桌面；完全访问也不例外。强停 Runtime 时不得连带终止用户应用。来源：2026-12-16 用户明确选择及 [AG-21 回归](docs/development/development-log.md#ag-21-当前桌面与输入让路)。
- 优化命令回执时，按当时的版本还原结果，包括执行与核验的在途登记和结算；同 ID 改参拒绝，旧记录、重启与 UNKNOWN 不重放。测长任务时同时计入辅助表和索引，不把响应字节当作内存、整库或模型用量。来源：2026-12-16 [命令回执对照](docs/architecture/agent-receipts-and-rust.md)，48 到 96 步整份复制的容量接近四倍。
- 复用历史不能只看任务版本；核对步骤与执行记录前缀，接受决定前重查当前授权与历史。用同版本修改、回滚和全量回放对照验证，测量相同工作量的前后段。来源：2026-12-16 [AG-16 隔离对照](docs/architecture/agent-incremental-memory.md)。
- 用户只需说明目标。手动与自动任务均不设固定总步数；分别判断进展、资源容量与结果是否可验证。改动循环时，回归长任务完成、重复无进展时停止、暂停及取消后丢弃迟到决策。来源：2026-12-15 用户明确要求取消 8 步上限及[长任务回归](docs/development/development-log.md#长任务取消固定步数上限)。
- 连续填写时，历史证据只用于记录进度。观察后暂停恢复或写后重排时重新定位；待授权写入前和独立读回时核对名称与 AutomationId。用同 Runtime ID、同值但字段已变的模拟控件验证写前拒绝、复核未知；不推断能识别完全相同标识的复用。来源：2026-12-15 [AG-12 隔离回归](docs/development/development-log.md#ag-12-任务工作记忆)。

- 定位单字段替换时，审批后的最后检查和独立读回还须核对窗口标题、控件类型；暂停恢复要核对原执行结算，明确失败不能被随后手改成目标值覆盖。用写前/写后切换身份和暂停后手工补填三类用例验证。来源：2026-12-16 [AG-19 隔离回归](docs/learning/knowledge-notes.md#为什么看到正确的值还不能确认成功)。

## 安全与可移植性

- 不提交或记录 API Key、密码、令牌、含凭据的 URL。环境变量和本机解释器路径仅在本地设置；共享文档和配置使用仓库相对路径或公开示例。
- 不提交 `node_modules/`、Python 虚拟环境、缓存、日志或构建产物。保留源码、依赖声明和锁文件；提交前检查暂存差异，`.gitignore` 不会自动保护已跟踪文件。
- 延续 Phase 0 的进程边界：Runtime 只监听 `127.0.0.1`，HTTP 和 WebSocket 均鉴权；渲染进程没有 Node 权限，令牌和进程控制保留在主进程。
- 验收 UIA 长文本时，用已知原文、相同长前缀和文末差异做对照，包含代理对边界。不要用控件预览或疑似截断的 Value 判定全文相同。来源：2026-12-15 [AG-08 双窗实测](docs/development/development-log.md#ag-08-双窗口只读比对)。
- 记事本写入验收中，工具读回、独立复核或后续采样有一次不符，就保留首次失败和自建现场；后续读值吻合也不得自动恢复、重放或改判成功。来源：2026-12-15 [P1-03 记事本短时读回偏差](docs/development/development-log.md#p1-03-记事本短时读回偏差)。
