# 模型供应商基础层架构

本文对应 2026-12-14 的模型基础层与桌面设置。它管理渠道配置、凭据、确定性路由和有限协议适配；已在 Windows 上验证一个真实兼容渠道，未对其他服务作出兼容承诺。产品范围见[产品需求](../product/prd.md)，实际测试证据见[开发日志](../development/development-log.md)。

## 进程与模块边界

```mermaid
flowchart LR
  Renderer[Renderer] --> Preload[固定 Preload 方法]
  Preload --> Main[Electron Main：来源与参数校验]
  Main <-->|一次性私有管道| Prompt[Windows 原生密码框]
  Main -->|本地 Bearer HTTP| API[Runtime Model API]
  API --> Worker[ModelWorker：最多 4 个活动线程]
  Worker --> Service[ModelProviderService]
  Service --> Store[SQLite：渠道与路由]
  Service --> Credentials[Windows Credential Manager]
  Service --> Router[ModelRouter]
  Router --> Registry[ProviderRegistry]
  Registry --> Adapter[ModelAdapter Protocol]
  Adapter --> Endpoint[配置的供应商端点]
```

模型服务沿用 Runtime 仅监听 `127.0.0.1` 和会话 Bearer 鉴权的边界。Electron Main 管理端口和会话令牌，校验可信主框架 IPC 来源并生成请求 UUID。Preload 只暴露固定渠道、路由和凭据方法，没有读取密钥、任意 HTTP、任意 Python 函数或通用生成入口。

| 模块 | 职责 |
| --- | --- |
| [`model-settings.tsx`](../../src/renderer/model-settings.tsx) | 渠道表单、凭据状态、有限测试和路由选择 |
| [`model-credential-prompt.ts`](../../src/main/model-credential-prompt.ts)、[`model_credential_prompt.py`](../../runtime/model_credential_prompt.py) | Main 启动固定助手与有时限的原生密码框，密钥不经过 Renderer |
| [`model-contract.ts`](../../src/shared/model-contract.ts) | TypeScript 请求、响应、五类供应商、能力与四种角色 |
| [`model-validation.ts`](../../src/main/model-validation.ts) | 严格参数与响应校验，拒绝未知字段及密钥回传，替换不可信错误文本 |
| [`model-transport.ts`](../../src/main/model-transport.ts) | 固定模型路径、本地直连、请求期限和体积限制 |
| [`model_api.py`](../../runtime/openpilot_runtime/model_api.py) | 版本化 HTTP 模型、鉴权后的处理、固定错误与资源关闭 |
| [`model_worker.py`](../../runtime/openpilot_runtime/model_worker.py) | 独立模型 I/O 活动作业限制及关闭通知 |
| [`contracts.py`](../../runtime/openpilot_runtime/model_provider/contracts.py) | 无供应商 SDK 的配置、生成结果及 `ModelAdapter` Protocol |
| [`registry.py`](../../runtime/openpilot_runtime/model_provider/registry.py) | 供应商定义、状态和适配器注册绑定 |
| [`router.py`](../../runtime/openpilot_runtime/model_provider/router.py) | 确定性选择渠道及能力检查 |
| [`service.py`](../../runtime/openpilot_runtime/model_provider/service.py) | 渠道、路由、凭据与补偿协调 |
| [`storage.py`](../../runtime/openpilot_runtime/model_provider/storage.py) | 带版本的 SQLite 配置和引用约束 |
| [`credentials.py`](../../runtime/openpilot_runtime/model_provider/credentials.py) | Windows 原生凭据存取与安全引用命名空间 |
| [`openai_compatible.py`](../../runtime/openpilot_runtime/model_provider/openai_compatible.py) | 有界 Chat Completions 与模型列表兼容协议 |

## 适配器与能力

`ModelAdapter` 是独立 Protocol，定义 `generate(channel, request, api_key)` 和 `list_models(channel, api_key, timeout_ms)`。协议使用供应商无关的数据类型；具体 HTTP 实现位于兼容适配器。Registry 将供应商定义和实现对象分开，支持注册定义和绑定适配器，拒绝重复注册、重复绑定及给 `planned` 供应商挂接实现。HTTP 与 Renderer 不能借此加载任意适配器代码。

目前定义 `openai`、`anthropic`、`gemini`、`openai-compatible`、`ollama`。只有 `openai-compatible` 为 `implemented_unverified`，由 Runtime 绑定已有适配器；其余为 `planned`，不会自动改走兼容实现。兼容适配器的实现能力是 `text_generation`、`tool_calling`、`structured_output`，未实现 `vision` 或 `streaming`。

渠道能力另存于 `model_capabilities`。API 省略时五个布尔默认全为 `false`，新建表单预选文本与 JSON，`source: user` 表示用户声明。Router 同时检查适配器实现能力与渠道声明；两者都满足才允许相应请求。实现状态、用户声明、本次调用结果三者分别表达，互不替代。

`GenerationRequest.tools` 按序列化大小管理容量，工具定义数量随请求变化。工具定义与 `output_schema` 共用 128 KiB 的 ASCII JSON 预算。兼容适配器逐项校验函数定义与名称唯一性。

兼容适配器提交工具定义，校验并规范化返回的工具调用建议，但不执行工具。指定结构化输出时会发送 `json_schema` 请求格式，并对返回文本检查 JSON 对象解析；当前没有完整的本地 JSON Schema 验证，不能把可解析对象当成所有业务约束均已满足。

## 渠道模型与路由

渠道输出字段为 `id`、`provider_id`、`model_id`、`display_name`、`base_url`、`api_key_reference`、`model_capabilities`、`context_window`、`enabled`、`created_at`、`updated_at`。ID 是规范小写 UUID，模型 ID 和显示名称最多 200 字符，上下文窗口可为空或 1–20,000,000。上下文窗口属于配置值，当前不会自动测量模型真实窗口或据此实现完整 token 预算。

地址最长 2048 字符，默认要求 HTTPS，或 loopback 主机上的 HTTP。禁止 URL 用户名、密码、查询、片段、空白和反斜线；规范化后用于构造固定协议端点。地址不负责携带密钥。

Windows 允许当前用户单独信任一个局域网 HTTP 根地址。`%LOCALAPPDATA%\OpenPilot\trusted-model-http.txt` 必须是本机普通文件（1–2048 字节），只含一个 ASCII 地址，不含密钥。使用小写 `http://`、规范 RFC 1918 私网 IPv4、显式十进制端口（1–65535，无前导零），路径可为空或由 `/` 分隔的字母、数字、下划线、短横线组成。文件内不带末尾斜线；渠道输入可多一个末尾斜线。不接受通配符、域名或路径前缀匹配。此通道的密钥和请求内容在局域网内明文传输。

Main 在提交地址和绑定凭据时检查；Runtime 在创建、改址、写入凭据、解析渠道及适配器发请求前重新检查。删除文件后禁止后续访问；不追溯取消在途请求。已保存的地址仍可读取，便于解除路由、移除凭据和删除渠道。该授权不会改变 Runtime 的回环监听或会话认证。

Router 依次考虑显式 `channel_id`、角色分配、任务类型分配、默认渠道。角色限于 `main`、`planning`、`execution`、`verification`；任务类型采用 1–64 字符的短标识。角色未配置时继续查找任务类型；无适用任务类型时继承默认。内部省略未设置的角色，HTTP 输出补齐四键并使用 `null`。

选择后再检查渠道是否存在和启用、供应商是否实现、所需能力是否可用。检查失败不尝试第二候选，不进行故障后的隐式切换。路由引用通过 SQLite 外键保护，被引用渠道不能直接删除；禁用渠道不会自动重写路由。

## 持久化与凭据

SQLite 当前 schema 版本为 `1`，默认路径在 Windows 用户的 `%LOCALAPPDATA%/OpenPilot/model-providers.sqlite3`。最多 256 个渠道及 256 个任务类型路由。存储惰性创建，使用事务、外键和进程内锁；数据库只写配置与凭据引用，不写明文 API Key。

对外引用固定为 `openpilot:model-channel:<UUID>`；内部转换成 `OpenPilot/ModelProvider/<UUID>` 的 Windows Credential Manager target。外部创建或修改渠道不能提供自己的引用。写入接口单独接收密钥，返回渠道 ID；状态接口只返回是否存在及存储类型，不提供读取明文接口。

原生凭据使用 `CRED_TYPE_GENERIC`、`CRED_PERSIST_LOCAL_MACHINE`，blob 编码是 UTF-8，最多 2048 字节。持久化范围是当前 Windows 用户在本机后续登录的凭据集，不是所有用户共享。非 Windows 系统没有文件、数据库或环境变量凭据后备方案；原生存储不可用时明确报错。兼容适配器在发请求时还校验 Bearer token 字符，能保存的 Unicode 凭据不保证能用于该认证协议。

`promptModelCredential` 仅接受渠道 ID。Main 从 Runtime 读取端点后，用固定解释器和脚本打开带所属窗口的原生密码框，最多同时一个，等待上限 180 秒。原生框展示供应商和地址，只接受可见 ASCII（不含空格）；取消、父管道断开或窗口销毁时关闭。密钥经私有管道送回 Main，再经本地鉴权 HTTP 提交给 Runtime，既不进入命令行，也不经 Renderer。写入同时传递原先显示的绑定，服务在持锁期间复核，拒绝将凭据关联到已更改的地址。旧的 Renderer 明文入口仍明确拒绝。

渠道存在凭据引用时，修改 `provider_id` 或 `base_url` 会被拒绝。应先删除凭据，再改变端点，随后单独设置新凭据，避免将旧密钥带到新地址。删除渠道前也检查路由引用，并协调删除其凭据。

SQLite 与 Windows Credential Manager 不共享原子事务。服务会保存先前凭据状态，在可捕获的写入或删除失败时尝试补偿；补偿失败报告明确错误，不能声称状态已恢复。进程在两个系统操作之间崩溃仍可能留下孤立凭据或引用不一致；当前没有恢复日志、启动对账或自动孤立凭据清理。同一进程的锁也不构成跨进程凭据事务。

调用适配器时 Runtime 内部需要短暂取得明文密钥。原生写入缓冲区使用后清零，但没有承诺 Python/JavaScript 字符串的所有内存副本均已擦除。日志和公开错误不记录密钥、Bearer 头或原始供应商错误正文；兼容适配器拒绝包含当前密钥的返回内容，Main 也拒绝未知密钥字段并使用固定错误文案。

## 并发、超时与退出

模型 I/O 由独立 `ModelWorker` 运行，最多四个活动 daemon 线程，不设排队，也不自动重试。容量耗尽返回 `MODEL_BUSY`。它不使用 UIA COM 线程，网络阻塞不会取得 UIA 的忙状态或阻塞 HTTP 事件循环。

Runtime 有界等待模型作业，等待超时不等同于底层工作取消；原作业仍占活动名额，直到它返回。关闭时拒绝新作业并唤醒等待者；有活动作业时，在 daemon 清理线程关闭存储，避免原生凭据调用持有存储锁而拖住退出。无活动作业时同步关闭存储。仍由现有 Electron 生命周期逻辑确认实际进程回收。

兼容适配器使用标准库直接 HTTP/HTTPS，不读取系统或环境代理，不跟随重定向，不进行自动重连或重试。请求有总期限、socket 超时及可中断已建立连接的守卫；响应限制 1 MiB，检查 JSON、状态和必要字段，不反射错误响应正文。

原生 DNS 解析及连接建立的某些阶段不能可靠地从线程外强制取消。即使 HTTP 等待已返回超时，相关 daemon 线程也可能仍在解析；不能声称所有原生网络工作均已取消。模型并发限额和 Runtime 的 HTTP 等待、关闭路径保持受控。超时后供应商可能已经接受请求，客户端不得自动补发。

Electron 到 Runtime 的独立传输同样直连本地、拒绝重定向及重试，请求上限 64 KiB、响应上限 1 MiB。连接测试和模型列表按请求期限加 1 秒宽限等待；其他调用使用本地默认期限。返回必须匹配请求 ID 和严格模型；写入凭据成功仅表示设置完成，「测试连接」和「验证 JSON」分别发送一次固定的生成请求。前者检查非空文本，后者附带严格 Schema 并核对单字段对象 `{"ok":true}` 和结束原因。界面在配置或凭据变动后清除旧结果，探测不改写能力声明。当前没有把通用 `generate` 暴露给 Renderer。

## 验收边界与后续

隔离测试覆盖协议、错误处理、权限撤销、持久化与凭据隔离。真实渠道另测模型列表、文本、严格 JSON 和重新启动后的配置读取。结果只适用于该次测试，未验证工具调用、通用 Schema 或上游模型身份。

设置页可管理 OpenAI Compatible 渠道、本机密钥、默认渠道、四个角色和已有任务类型的分配。Phase 3.0 [自动任务](../api/agent-v1.md#自动任务)通过 `ModelApi.planner()` 复用当前服务、凭据和 ModelWorker。每轮最多等待 30 秒，要求文本与结构化输出，返回结果再经本地严格校验。模型只建议下一步，无权授予权限或写入任务完成状态。手动任务不发规划请求。Workflow 及视觉/流式协议尚未实现。

首页按 planning → 默认渠道预选，创建任务时将渠道 ID、`updated_at` 和具体型号一起固定。若 API 调用者省略 `planner_model`，保留按角色动态解析的行为。展开菜单时才向当前渠道获取更多型号，失败仍可选择配置的 ID。Runtime 内存中最多保留 16 个渠道各自最近成功获取的型号集合；其他型号必须在同版本的集合内。创建时在同一数据库事务中核对选项，不读取密钥。每一轮重新检查渠道版本、启用状态、端点信任与能力，只在本轮渠道副本上替换型号。版本变化时停止，不改全局设置，也不切换到别的渠道。

**渠道版本约束（2026-12-15）**：同一时钟刻度内修改端点时，直接使用系统时间曾使旧选择仍有效。更新必须在事务内让版本严格递增，包括系统时钟回拨时。改动存储或路由后运行 `test_changed_selection_never_sends_observations_to_a_different_model`，用固定时钟确认旧选择不会触发模型请求。
