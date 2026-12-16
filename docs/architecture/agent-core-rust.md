# AG-14 / Rust-04 · Agent 长任务与决策内核

2026-12-16，Windows 本机，版本 0.1.0，协议 1。**默认启用同一轮内的详情复用，Rust 决策内核可选。** 前者每个 96 步任务少构建 215 次完整详情。单独计时下一步判断时，Rust 调用路径比 Python 慢，暂不切换默认值。

## 哪些代码在运行

1. [自动执行循环](../../runtime/openpilot_runtime/agent/loop.py)每次唤醒都从 SQLite 读取最新详情。同一次推进中，准备、执行、核验刚返回的详情可以直接用于下一次判断。规划时替换外层的任务对象，不改写命令回执。
2. [决策接口](../../runtime/openpilot_runtime/agent/decisions.py)回答三个问题：下一步是规划、等待、执行、核验还是失败；暂停、继续、取消时如何转移；独立核验后应继续、暂停还是结束。选择具体工具与参数仍由规划器负责。
3. [Runtime 入口](../../runtime/openpilot_runtime/agent_api.py)首次创建控制器时按本机环境变量选引擎。选 Rust 时，[桥接](../../runtime/openpilot_runtime/agent/native_core.py)仅从固定 release 路径加载 [Rust 库](../../native/agent-core/src/lib.rs)，向 `openpilot_decide_v1` 传入状态枚举和布尔值。输入最多 1,024 字节，不传目标原文、字段值、模型密钥或整份历史。输出为固定状态码，逐次与 Python 对照，不一致就拒绝。HTTP 和 Renderer 不能指定引擎或库路径。
4. [控制器](../../runtime/openpilot_runtime/agent/controller.py)仍负责事务、单次授权、桌面操作和证据。即使上一步返回了已授权状态，执行前仍须核对当前版本、范围和授权有效期。用户暂停、取消或授权过期时，旧判断不能触发写入。保留原有历史容量检查，不设置固定任务总步数。

若核验已经登记，此时决策内核抛错或误报成功，控制器仍要结算原命令并清除在途标记。明确不匹配保留 `FAILED`，其余不能确认的情况转为 `UNKNOWN` 并要求恢复检查。Rust 库与 Python 同进程，捕获可展开的 panic 不等于隔离崩溃或卡死；与[只读 UIA 子进程](agent-receipts-and-rust.md)的隔离能力不同。

## 96 步对照

[测量脚本](../../scripts/benchmark-agent-core.py)使用新进程、临时 SQLite、模拟模型和会重排的模拟表单。24 个字段，每项按窗口列表、控件树、能力检查、写入推进，并逐项独立读回、最终整组复核。每种权限下三种配置轮换顺序，各跑三轮，取各指标中位数。基线是同版控制器关闭复用；三组均使用[版本化回执](agent-receipts-and-rust.md)。总耗时从发起任务到收到终态，不含进程启动、事后重试与重启验证。

| 权限 | 配置 | 完整详情次数 | 任务 ms | 其中详情 ms | 下一步判断累计 ms | 峰值工作集 MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 完全访问 | Python 关闭复用 | 769 | 3426.291 | 1940.354 | 1.154 | 74.27 |
| 完全访问 | Python 默认 | 554 | 2770.572 | 1313.000 | 1.264 | 74.63 |
| 完全访问 | 复用 + Rust 对照 | 554 | 2524.407 | 1260.937 | 6.728 | 74.74 |
| 逐次确认 | Python 关闭复用 | 841 | 3584.411 | 2134.171 | 1.408 | 75.45 |
| 逐次确认 | Python 默认 | 626 | 2881.184 | 1529.721 | 1.454 | 75.28 |
| 逐次确认 | 复用 + Rust 对照 | 626 | 2869.199 | 1525.607 | 8.818 | 75.15 |

默认路径总耗时分别下降 **19.14% / 19.62%**。详情时间包括查询和拼装，次数不是磁盘物理读取次数。Rust 组总耗时较默认路径低 8.88% / 0.42%，但 216 / 240 次下一步判断含参数准备、Python 对照和跨语言调用，累计反而多 5.46 / 7.36 ms。每组仅三轮，不能将总耗时差归因于 Rust，更不能推算真实模型与用户等待耗时。工作集只计测试进程，不含 Electron。

以上是 AG-14 当时的测量。后续 [AG-15 按需展开历史](agent-history-reads.md)拆解了余下 554 / 626 次详情构建，当前脚本已改为分别统计原文读取、校验及展开行数。

## 可靠性证据

- 18 轮共 1,728 步、432 次模拟写入、216 次模拟批准、16,686 条事件。每个字段恰好写一次。每轮按事件顺序、关联关系及内容计算指纹，忽略时间和随机 ID 差异。两种模式分别与改动前留样一致，每轮 915 / 939 条事件、289 / 313 次状态转移。共检查同参重试与改参冲突各 5,850 次。
- 另用[历史回执测试](../../scripts/benchmark-agent-commands.py)跑两种权限各 12、24、48、96 步，共 1,223 个命令 ID。默认路径重试与当时记录的结果编码逐条相同，改参全部拒绝。与上面的计时分开。
- [双引擎测试](../../runtime/tests/test_native_agent_core.py)对照 51,120 组状态输入，包含不可达组合，验证规则一致性。另让子进程在模拟写入已发生、结果尚未结算时以 47 强制退出。Python→Python、Python→Rust、Rust→Python、Rust→Rust 均先报 `UNKNOWN`，保留已消费授权，显式恢复仅复核一次，未重新规划或写入。
- [故障注入](../../runtime/tests/test_agent_decision_failures.py)覆盖核验报错、错误完成、授权过期、取消及暂停。[HTTP 测试](../../runtime/tests/test_agent_api.py)启动本地 Runtime，使用模拟渠道和桌面，验证两种引擎执行、选项不可由请求覆盖及日志标识。未进行真实桌面写入，未访问用户数据库或真实模型。

## 复现

先按 [README](../../README.md) 安装开发依赖。Rust 直接依赖为 serde 1.0.230 和 serde_json 1.0.157（均为 MIT 或 Apache-2.0），版本见[锁文件](../../native/agent-core/Cargo.lock)。下列命令在仓库根目录运行，基准脚本自行切换引擎，无须设置环境变量。

```powershell
cargo build --release --locked --manifest-path native/agent-core/Cargo.toml
cargo test --locked --manifest-path native/agent-core/Cargo.toml
.\runtime\.venv\Scripts\python.exe -B -m pytest runtime -q -p no:cacheprovider --tb=short
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-agent-core.py
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-agent-commands.py
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-agent-commands.py --confirm
npm.cmd run check
npm.cmd test
```

无 Rust 构建时可单跑 `benchmark-agent-core.py --engine python` 或 `--engine baseline`。没有 release 库时依赖它的 pytest 用例会跳过，不能据此报告双引擎通过。只切换决策内核不改变数据库格式；旧安装首次使用 Agent 仍须遵守 [schema 2 备份要求](agent-receipts-and-rust.md)。
