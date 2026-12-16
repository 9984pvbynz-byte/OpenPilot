# OpenPilot 的历史回执与 Rust 选型

2026-12-16 · AG-13 已接入正式 Runtime，Rust 控件树为可选后端，Tauri 只用于独立对照。保留 React、Electron、Python Agent。全部使用临时库、自建窗口和离线页面，没有迁移用户数据库或调用真实模型。

## AG-13 实现与迁移

- [AgentStore](../../runtime/openpilot_runtime/agent/storage.py) 在步骤、执行、授权有变化时追加版本。新版详情回执只存任务本身、截止版本、格式和校验值。按任务、记录种类和稳定 ID 取当时的最后一版，按首次出现排列。规划仍只保存 Task。执行和复核各自分「在途登记、结果结算」两个事务；每个事务一起提交状态、事件、版本和回执。
- 同 ID、同参数重试还原原响应，改参返回 409。恢复时校验包含命令 ID、截止版本和完整响应的 SHA-256；用于发现损坏，不是鉴权。若最后一版丢失，不能用更早的 RUNNING 顶替，返回 503。结算失败不释放仍可能运行的调用；已结束的调用正常清理。重启后未决任务标为 UNKNOWN，不重放。
- 升级前退出旧 Runtime，备份同一时间点的完整数据库。在首个 Agent 请求初始化时，旧库在事务和执行锁下升级。保留旧 JSON，仅为现存业务记录补初始版本。缺表、旧实例占锁或迁移失败均拒绝继续，修复后再开。全局 schema 仍为 1，Agent schema 为 2。不可将旧二进制直接用于新版库，也不能把恢复旧库当作撤销电脑操作。
- 新写入不再重复保存全部子记录。**旧快照不回收，首次升级反而会增加版本基线。** 仍需构造详情、算校验值、读历史；当前详情容量和模型开销是独立问题。没有增加总步数限制。

### 本次正式路径实测

使用下方两条命令。正式路径写临时磁盘库，旧存法用同一批实际响应离线重建。按 SQLite `dbstat` 统计回执表、版本表和它们的索引占用的活跃页（字节），不含空闲页、业务表和 WAL。未启用 dbstat 时脚本报告 null。P95 是单条同参重试耗时，非整段任务。

| 权限 | 步数 | 命令 | 旧全量 | 正式 v2 | 降幅 | 重试 P95（ms） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 完全访问 | 12 | 40 | 700416 | 155648 | 77.78% | 0.518 |
| 完全访问 | 24 | 79 | 2568192 | 294912 | 88.52% | 1.091 |
| 完全访问 | 48 | 157 | 9895936 | 602112 | 93.92% | 2.256 |
| 完全访问 | 96 | 313 | 38776832 | 1269760 | 96.73% | 5.799 |
| 逐项确认 | 12 | 43 | 786432 | 159744 | 79.69% | 0.514 |
| 逐项确认 | 24 | 85 | 2875392 | 307200 | 89.32% | 1.067 |
| 逐项确认 | 48 | 169 | 11034624 | 614400 | 94.43% | 2.042 |
| 逐项确认 | 96 | 337 | 43151360 | 1310720 | 96.96% | 5.128 |

共 1,223 条同参重试的规范化 JSON 逐字节一致，改参全部拒绝，90 个模拟字段各写一次。完全访问 96 步产生 695 个子记录版本；从 48 步增加到 96 步，新旧活跃页分别约 ×2.11、×3.92。逐项确认 96 步共 719 个版本。单个样本不能保证所有任务线性增长。

另用不保留历史响应的独立进程交替运行三对 96 步任务，固定控制器，旧存储取 `1292a2d` 并适配原结算 SQL。中位整库逻辑页容量（含业务表和空闲页）38.36 → 2.26 MiB；关闭前 WAL 文件 4,437,272 → 4,206,552 字节，不能与逻辑页直接相加。Python 峰值工作集 74.77 → 73.00 MiB。任务耗时 4.68 → 3.74 秒，但第三对新版略慢。样本少，不外推真实模型耗时或整机内存。下方采集脚本保留响应供逐条校验，不能用它测产品峰值。

## 为什么保存命令的历史结果

假设用户点了“允许填写”，Runtime 已接受授权，但回复还没送到，连接就断了。客户端带着同一条命令的 ID 重试时，需要得到当时的授权结果。此时授权可能已经被执行器用掉了，拿现在的状态代替当时的回执会把 `GRANTED` 变成 `CONSUMED`。也不能因为没收到回复就再填一次。

- [命令处理](../../runtime/openpilot_runtime/agent/storage.py)按命令 ID 和参数指纹去重。同 ID、同参数返回已有响应，不再调用原动作；改参则拒绝。事件用于追溯发生了什么，当前任务表用于展示现在的状态，命令回执用于回答重试。这里的快照是 JSON，不是屏幕截图，也不是模型记忆。
- [执行控制器](../../runtime/openpilot_runtime/agent/controller.py)的规划命令只返回任务本身。旧版 v1 的准备、授权、执行和核验等却会保存截至当时的全部步骤、执行与授权。执行和核验先登记在途响应，再更新**同一行**。如果每一步的新增内容相近，累计复制量接近 1 + 2 + … + n。直接把相同逻辑翻译成 Rust，写入内容不会变。
- 24 个字段全自动填写：1 条创建 + 96 条规划 + 96 条准备 + 96 条执行 + 24 条核验 = 313 条命令，含在途登记和结算共 433 次响应写入。最终详情 355,129 字节，历史响应列合计 38,485,122 字节；模拟模型请求体累计 881,791 字节。三者都不是内存用量、实际磁盘文件大小或模型计费 token。

## 复现命令与早期离线原型

在项目根目录用已装开发依赖的虚拟环境运行：

```powershell
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-agent-commands.py
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-agent-commands.py --confirm
```

[采集脚本](../../scripts/benchmark-agent-commands.py)现在使用实际控制器、工具线程、临时磁盘 SQLite 和模拟模型、重排表单。输出中 `live` 为正式路径，`comparison` 为原型。下表保留更改正式存法之前的原型实验，不能与上方正式结果混用。[对照脚本](../../scripts/benchmark_receipts.py)按原顺序在三个空的内存库中分别写入全量 JSON、每条单独 zlib 压缩、按版本保存变化。以下为单次实验的 SQLite 页容量（`page_count × page_size`，字节），计入命令 ID、指纹、索引、空闲页和版本表。不含业务表、事件表、WAL 或程序自身占用。随机 ID、压缩结果和分页可能导致小幅差异。

| 权限 | 步数 | 命令数 | 全量 JSON | 逐条压缩 | 按版本记录变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 完全访问 | 12 | 40 | 745,472 | 114,688 | 208,896 |
| 完全访问 | 24 | 79 | 2,658,304 | 299,008 | 397,312 |
| 完全访问 | 48 | 157 | 10,072,064 | 987,136 | 786,432 |
| 完全访问 | 96 | 313 | 39,129,088 | 3,461,120 | 1,589,248 |
| 逐项确认 | 12 | 43 | 831,488 | 122,880 | 217,088 |
| 逐项确认 | 24 | 85 | 2,961,408 | 335,872 | 401,408 |
| 逐项确认 | 48 | 169 | 11,210,752 | 1,093,632 | 823,296 |
| 逐项确认 | 96 | 337 | 43,503,616 | 3,854,336 | 1,650,688 |

8 组共 1,223 条命令，原库同参重试全部返回原响应，改参均为 `COMMAND_CONFLICT`。三种方案分别还原全部命令的最终回执，规范 JSON 逐字节相同。90 个模拟字段每项只写一次。96 步的版本方案页容量分别减少 95.94% 和 96.21%。12 步时简单压缩更小，但 48 到 96 步时，全量、压缩、版本方案的页容量分别约为原先的 3.88、3.51、2.02 倍（完全访问）。脚本中的耗时只计原控制器跑任务；未测 Rust 或新版 Runtime 的速度。

## Rust 究竟换了哪层

以下是各团队公开描述的实现范围，不代表市场占比或所有版本的内部技术栈。

| 例子 | 实际改动或设计 | 对 OpenPilot 的意义 |
| --- | --- | --- |
| [Discord 的已读状态服务](https://discord.com/blog/why-discord-is-switching-from-go-to-rust) | 团队定位特定服务的延迟尖峰后，将这个服务从 Go 迁到 Rust。 | 先定位哪部分慢，再决定是否值得迁移。 |
| [1Password 8](https://1password.com/blog/1password-8-the-story-so-far) | 用 Rust 开发共享后端库，桌面端采用 Electron。 | Rust 核心可以与 Electron 共存。 |
| [Codex App Server](https://openai.com/index/unlocking-the-codex-harness/) | 桌面和 IDE 等客户端经协议使用共享的 Agent 核心。文中介绍了 Rust 协议类型和客户端集成。 | 保留客户端接口，单独验证执行核心；不能由此推断桌面 UI 全用 Rust。 |
| [Tauri 进程模型](https://v2.tauri.app/concept/process-model/) | Rust 管窗口和进程通信，Windows 用 WebView2 显示网页。支持 [React/Vite](https://v2.tauri.app/start/frontend/) 和[独立的 Python 服务](https://v2.tauri.app/develop/sidecar/)。 | 换桌面壳不必重写 React，也不会自动替换 Python。 |
| [Zed 和 GPUI](https://zed.dev/blog/videogame) | 为高刷新率编辑器自行构建 Rust 与 GPU 界面框架。 | 连界面都写 Rust 是另一条路线，已有 React 组件及 CSS 难以直接复用。 |

## Rust-01 · 可选的只读控件树

[Python](../../runtime/openpilot_runtime/windows_uia.py) 仍然负责按标题或句柄筛选窗口，核实可见性和进程。默认走原 Python 读取路径。仅当启动时显式设置 `OPENPILOT_UIA_ENGINE=rust`，由 [桥接层](../../runtime/openpilot_runtime/native_uia.py) 通过私有管道请求 [Rust 子进程](../../native/uia/src/main.rs)。子进程只接受 inspect、HWND、PID、最大深度（0–12）和节点预算（1–500），复核窗口及根控件的 PID。没有新开放网络入口、可执行路径或任意调用接口。写入、独立核验、授权、Agent 与模型仍由 Python 负责。

- 同一个 [DesktopWorker](../../runtime/openpilot_runtime/desktop_worker.py) 串行执行；Rust 在同一线程维护 MTA、DPI 上下文和 RawViewWalker，先释放接口再释放 COM。Python 按原契约校验返回值。
- HTTP 等待超时并不等于底层结束。忙时拒绝第二个请求；另设 15 秒看门狗终止阻塞的读取子进程。关闭时可中断读取，Job Object 负责 Runtime 异常退出后的回收。无法确认退出则不再启动新的读取进程。不会自动重试或在同一请求里切回 Python；不能据此保证第三方应用内部处理已结束。
- Windows x64，MSVC 和 Windows SDK。Rust 的直接依赖为 windows 0.62.2、serde 1.0.230、serde_json 1.0.157（MIT 或 Apache-2.0）。传递依赖另有 memchr（Unlicense 或 MIT）、unicode-ident（MIT 或 Apache-2.0，另加 Unicode-3.0）、zmij（MIT）。[锁文件](../../native/uia/Cargo.lock)。不增加默认开发所需的 Python 或 npm 依赖。

```powershell
cargo build --locked --release --manifest-path native/uia/Cargo.toml
cargo test --locked --manifest-path native/uia/Cargo.toml
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-uia.py
.\runtime\.venv\Scripts\python.exe -B scripts/benchmark-uia.py --rust-first
```

在应用中选用或恢复默认引擎，见 [README](../../README.md#可选rust-只读控件树windows-x64)。控件树使用开关与数据库升级相互独立。

## Rust-02 / 03 · 真实控件对照和迁移决定

[复现脚本](../../scripts/benchmark-uia.py) 在 Windows 10.0.26200、CPython 3.12.14 上创建不可见的独立 Win32 桌面和带 36 个子控件的测试窗口。两种引擎在各自进程中经过 DesktopWorker，使用同一 HWND/PID，不枚举用户窗口、不切换桌面、不发送输入。为绕开不可见窗口筛选，脚本只允许测试窗口；不计窗口查找、HTTP 或模型时间。

常规运行的 43 节点全树、仅根、限 4 节点、恰好 43 节点均逐字段一致，错误 PID 都得到 CONTROL_UNAVAILABLE。移除标题栏（`--plain`）时 37 节点一致。负对照 `--no-menu-right --warm-menu` 刻意不给测试桌面 DESKTOP_CREATEMENU 权限：Python 先读时可复现 41 对 43（差两个系统菜单节点），脚本按不一致退出；逆序可为 43 对 43。正常夹具允许创建系统菜单，没有额外授予正式程序权限。

三版交错对照，每版 4 轮，每轮首次调用另计，热调用 30 次。下表对各轮中位数和 P95 分别取中位数；内存是读取后的进程私有提交量，Rust 列包含 Python 宿主。另做 8 轮双版本交错复测，整帧写入也未稳定提速。

| 实现 | Rust 中位 / P95（ms） | 对应 Python 中位（ms） | Rust 路径 / Python（MiB） |
| --- | ---: | ---: | ---: |
| 原始读取，保留 | 33.112 / 44.594 | 14.819 | 36.69 / 41.86 |
| 预编码后整帧写入 | 31.688 / 41.927 | 13.347 | 36.96 / 41.84 |
| 单个元素批量取五个属性 | 32.824 / 43.095 | 18.470 | 36.32 / 41.55 |

保留原始 Rust 读取实现作为进程隔离选项，不切换默认值，另外两版试验不进入产品。只读时内存较少不代表随后加载 Python COM 或长期运行仍然如此。未测真实第三方应用、可见窗口发现、写入和跨机稳定性。后续若扩大迁移，先在多种应用验证控件标识与截断、阻塞恢复、延迟和整进程占用，不能仅凭语言或单个窗口决定。

## Desktop-02 · 同页面换壳对照

在同一台 Windows 机器上，使用同一份 `out/renderer`、1100 × 760 隐藏窗口、每轮独立临时配置。两个壳都没有生产 Preload、IPC、模型或 Python Runtime。以离线首页目标输入框出现、Runtime 明确处于未连接状态为就绪标记；1 秒后从 Job Object 读取整棵进程树私有提交量，排除测试驱动。各预热 1 次，再交替顺序各跑 6 次取中位数。

| 测试壳 | 就绪 | 私有提交量 | 进程 |
| --- | ---: | ---: | --- |
| Electron 45.7.0 | 407.5 ms | 193.90 MiB | 4 |
| Tauri 2.13.1 release + WebView2 159.0.4402.55 | 433.5 ms | 240.86 MiB | 7（壳 1、WebView2 6） |

[对照脚本](../../scripts/desktop-bench/compare.ps1)需 PowerShell 7.2+。实验专用 tauri 2.13.1、tauri-build 2.8.1 均为 Apache-2.0 或 MIT，依赖版本见[锁文件](../../scripts/desktop-bench/Cargo.lock)。

```powershell
npm.cmd run build
cargo build --manifest-path scripts/desktop-bench/Cargo.toml --locked --release
pwsh -NoProfile -File scripts/desktop-bench/compare.ps1
```

本次 Tauri 多 26 ms 和 46.96 MiB，未显示换壳收益。该口径不代表可见首帧、峰值物理内存、安装体积或正式应用启动耗时。保留 React + [Electron 主进程](../../src/main/index.ts)。若未来有分发或资源目标，再验 [Preload](../../src/preload/index.ts) 固定接口、鉴权、[Runtime 生命周期](../../src/main/runtime-supervisor.ts)、凭据弹框、事件补发、偏好迁移和键盘动效。
