# 模型提供方 API v1

本文描述当前源码中的模型渠道、凭据和路由接口。接口定义以 [`model_api.py`](../../runtime/openpilot_runtime/model_api.py) 和 [`model-contract.ts`](../../src/shared/model-contract.ts) 为准；进程边界与存储设计见[模型供应商基础层架构](../architecture/model-providers.md)，产品范围见[产品需求](../product/prd.md)。当前只有 OpenAI Compatible 协议实现，已验证一个真实渠道的模型列表、文本和 JSON。

## 传输与调用边界

- 全部使用 `POST /v1/models/<操作路径>`，请求与响应为 JSON。成功返回 HTTP `200`。
- Runtime 只监听 `127.0.0.1`，端口由系统分配；请求要求 `Authorization: Bearer <当前 Runtime 会话令牌>`。这个令牌与供应商 API Key 是两种凭据。
- Renderer 通过 `window.openPilot` 的固定方法调用。Main 校验可信 IPC 来源和参数，生成 `request_id`，再发送本地 HTTP 请求；Renderer 不选择 Runtime 端口、令牌或任意 URL。
- HTTP 请求对象必须包含 `request_id`；桥接方法的参数不包含它。未知字段被拒绝，不能依赖字符串到数字或布尔值的隐式转换。空参数方法传 `{}`。
- 本地请求上限为 **64 KiB**，Main 接收响应上限为 **1 MiB**。Main 使用直接连接，不读取系统或环境代理，不跟随重定向，不自动重试。

## 统一响应与请求 ID

成功示例：

```json
{
  "request_id": "11111111-1111-4111-8111-111111111111",
  "status": "ok",
  "data": { "channels": [] },
  "error": null
}
```

失败示例：

```json
{
  "request_id": "11111111-1111-4111-8111-111111111111",
  "status": "error",
  "data": null,
  "error": {
    "code": "PROVIDER_RATE_LIMITED",
    "message": "The model service rate limit was reached. No retry was sent.",
    "retry_after_seconds": 12.5
  }
}
```

`request_id` 必须是规范小写 UUID。请求体中已有合法 ID 时，Runtime 在后续参数校验失败的响应中仍回传它；未鉴权、无法解析、体积超限或没有合法 ID 时，Runtime 使用新生成的 UUID。Main 要求返回 ID 与发出的 ID 一致，否则产生 `INVALID_RUNTIME_RESPONSE`。

请求 ID 用于关联调用。当前没有模型请求去重、幂等键或重复提交保护；重复使用 ID 也可能再次执行操作。`retry_after_seconds` 为可选有限数值，范围为 `0–86400` 秒，仅供调用方展示等待建议，不会触发自动重试。

Runtime 的 `message` 来自固定安全文案，不回传上游原始错误。Main 会将所有远端失败的文案替换为：

> 模型请求未能完成，请检查渠道配置、凭据状态或稍后重试。

Main 保留合法错误码与有界的 `retry_after_seconds`。桥接返回没有独立 HTTP 状态字段；调用方检查 `status` 和 `error.code`。

## 14 条接口

下表的路径均位于 `/v1/models/` 下；“参数”列省略 HTTP 必填的 `request_id`，除凭据写入由 Main 构造外，与桥接方法参数一致。`Channel`、`Routing`、`ConnectionTest` 的字段见后文。

| POST 路径后缀 | `window.openPilot` 方法 | 参数 | 成功 `data` |
| --- | --- | --- | --- |
| `providers/list` | `listModelProviders` | `{}` | `{providers: Provider[]}` |
| `channels/list` | `listModelChannels` | `{}` | `{channels: Channel[]}` |
| `channels/create` | `createModelChannel` | `ChannelConfig` | `Channel` |
| `channels/update` | `updateModelChannel` | `{channel_id, changes}` | 更新后的 `Channel` |
| `channels/delete` | `deleteModelChannel` | `{channel_id}` | `{channel_id}` |
| `channels/test` | `testModelChannel` | `{channel_id, timeout_ms?, probe?: "text" \| "json"}` | `ConnectionTest` |
| `models/list` | `listChannelModels` | `{channel_id, timeout_ms?}` | `{models: [{id, display_name?}]}` |
| `routing/get` | `getModelRouting` | `{}` | `Routing` |
| `routing/default` | `setDefaultModel` | `{channel_id: UUID或null}` | 更新后的 `Routing` |
| `routing/role` | `assignAgentModel` | `{role, channel_id: UUID或null}` | 更新后的 `Routing` |
| `routing/task` | `assignTaskModel` | `{task_type, channel_id: UUID或null}` | 更新后的 `Routing` |
| `credentials/set` | `promptModelCredential({channel_id})`（仅 Main 可提交明文） | HTTP：`{channel_id, api_key, expected_provider_id?, expected_base_url?}` | `{channel_id}` |
| `credentials/delete` | `deleteModelCredential` | `{channel_id}` | `{channel_id}` |
| `credentials/status` | `getModelCredentialStatus` | `{channel_id}` | `{configured: boolean, storage: "windows-credential-manager"}` |

没有通用文本生成 HTTP/桥接接口，也没有凭据明文读取接口。`assignAgentModel` 的名称表示角色配置，不会创建或执行 Agent。

## 供应商与渠道

`Provider` 字段为 `id`、`display_name`、`status`、`adapter_capabilities`。内置定义如下：

| `provider_id` | 当前 `status` | 适配器实现能力 |
| --- | --- | --- |
| `openai-compatible` | `implemented_unverified` | `text_generation`、`tool_calling`、`structured_output` |
| `openai` | `planned` | 空列表 |
| `anthropic` | `planned` | 空列表 |
| `gemini` | `planned` | 空列表 |
| `ollama` | `planned` | 空列表 |

`implemented_unverified` 表示已有协议实现，不表示任何真实账号、服务或模型通过验收。`planned` 渠道可以保存配置，但调用时返回 `PROVIDER_NOT_IMPLEMENTED`，不会隐式改用兼容适配器。当前不支持视觉或流式请求。

`ChannelConfig` 的字段：

| 字段 | 创建时要求 | 约束与默认值 |
| --- | --- | --- |
| `provider_id` | 必填 | 上表五种 ID 之一 |
| `model_id` | 必填 | 1–200 字符；Runtime 去除首尾空白；拒绝控制字符、DEL、NUL 和无效 Unicode |
| `display_name` | 必填 | 与 `model_id` 相同的文本限制 |
| `base_url` | 必填 | 最长 2048 字符；HTTPS、回环 HTTP，或 Windows 本机明确授权的单个私网 HTTP 根地址 |
| `model_capabilities` | 可选 | 五项布尔及 `source: "user"`；可以只提供部分项，省略的布尔为 `false` |
| `context_window` | 可选 | `null` 或 `1–20000000` 的整数，默认 `null`；属于用户配置值，不是实测窗口 |
| `enabled` | 可选 | 布尔值，默认 `true` |

`base_url` 禁止用户名、密码、查询、片段、空白和反斜线。HTTP 默认只允许 `localhost`、loopback IP 等本地回环主机；例如 `http://127.0.0.1:8080/v1`。Runtime 会规范化主机大小写、国际化域名和结尾斜线；不要把凭据放入 URL。

本机可通过[单地址授权文件](../architecture/model-providers.md)明确放行一个局域网 HTTP 根地址。Renderer 不能写入授权。未获授权的私网地址可在 Main 请求校验时返回 `INVALID_REQUEST`；Runtime 校验授权失败时返回 `422 INVALID_BASE_URL`。撤销后可查看和清理旧渠道，不能继续请求服务或写入凭据。

完整 `Channel` 在配置字段之外还有：

- `id`：Runtime 生成的规范小写 UUID。
- `api_key_reference`：`null` 或 Runtime 生成的 `openpilot:model-channel:<UUID>`，不包含密钥。
- `created_at`、`updated_at`：带时区的 ISO 时间字符串。

最多保存 **256** 个渠道。创建和更新接口都禁止 `api_key`、`api_key_reference`、自定义 `id` 或时间戳；凭据必须通过专用接口设置。

HTTP 创建示例，以下域名与模型 ID 仅是占位值：

```json
{
  "request_id": "11111111-1111-4111-8111-111111111111",
  "provider_id": "openai-compatible",
  "model_id": "example-model",
  "display_name": "测试渠道",
  "base_url": "https://provider.example/v1",
  "model_capabilities": { "text_generation": true },
  "context_window": null,
  "enabled": true
}
```

成功 `data` 的示意：

```json
{
  "id": "22222222-2222-4222-8222-222222222222",
  "provider_id": "openai-compatible",
  "model_id": "example-model",
  "display_name": "测试渠道",
  "base_url": "https://provider.example/v1",
  "api_key_reference": null,
  "model_capabilities": {
    "text_generation": true,
    "tool_calling": false,
    "structured_output": false,
    "vision": false,
    "streaming": false,
    "source": "user"
  },
  "context_window": null,
  "enabled": true,
  "created_at": "2026-12-11T00:00:00Z",
  "updated_at": "2026-12-11T00:00:00Z"
}
```

更新时在 `changes` 中提供配置字段的子集，Main 要求至少一个字段；只有 `context_window` 可以显式置 `null`。省略顶层配置字段表示保留原值。若提供 `model_capabilities`，它会替换原能力对象，未写出的布尔恢复为 `false`，不会与原对象逐项合并。

五项渠道能力均为**用户声明**，`source` 只接受 `"user"`。执行相应请求时还要求适配器实现能力匹配；手动声明 `vision: true` 不会让当前适配器获得视觉能力。

## 路由与清除分配

四个角色固定为 `main`、`planning`、`execution`、`verification`。HTTP 与桥接输出始终包含这四个键，未分配时为 `null`：

```json
{
  "default_channel_id": null,
  "roles": {
    "main": null,
    "planning": null,
    "execution": null,
    "verification": null
  },
  "task_types": {}
}
```

`task_type` 满足 `^[a-z][a-z0-9_-]{0,63}$`，最多 256 项任务类型分配。设置路由时，渠道必须存在且启用。禁用已有渠道不会自动重写其路由。

核心 Router 的选择顺序为：**显式渠道 → 已配置角色 → 已配置任务类型 → 默认渠道**。未分配的角色继续查任务类型；没有适用任务类型时继承默认渠道。渠道选中后，若缺失、禁用、供应商尚未实现或能力不足，会直接失败，不再寻找候选渠道。

桥接清除示例：

```ts
await window.openPilot.assignAgentModel({ role: 'planning', channel_id: null })
await window.openPilot.assignTaskModel({ task_type: 'summarize', channel_id: null })
await window.openPilot.setDefaultModel({ channel_id: null })
```

`null` 清除默认渠道或对应分配；角色输出仍保留该键及 `null`，清除的任务类型从 `task_types` 消失。删除被默认、角色或任务类型路由引用的渠道会返回 `CHANNEL_IN_USE`；先读取路由并明确清除所有对应引用，再删除。

## 凭据的安全工作流

`credentials/set` 单独接收 `api_key`，成功只返回 `{channel_id}`。密钥必须非空、UTF-8 编码不超过 **2048 字节**，不能包含控制字符、DEL、NUL 或无效 Unicode。当前兼容适配器在发送 Bearer 认证时另要求每个字符位于 `0x21–0x7e`；保存成功不保证该凭据可用于此协议。

密钥存入当前 Windows 用户的 Windows Credential Manager，使用 Generic 类型及本机持久化；它不是跨用户共享的凭据。SQLite 只保存配置与安全引用。`credentials/status` 检查原生存储中的实际存在状态，只返回 `configured` 和存储类型；`configured: true` 不表示认证成功或模型可用。当前没有非 Windows 的明文后备存储。

调用流程：

1. 创建不含密钥的渠道，保存返回的 `id`。
2. Renderer 仅传 `{channel_id}` 给 `promptModelCredential`，Main 查询已保存的供应商和地址，展示独立 Windows 密码框。录入仅接受 1–2048 个可见 ASCII 字符（不含空格）。旧 `setModelCredential` 调用返回 `CREDENTIAL_INPUT_REQUIRES_MAIN`。Main 提交时附带两个 `expected_*`；Runtime 在写入锁内核对所见端点，不匹配返回 `CREDENTIAL_REBIND_BLOCKED`。兼容旧的受鉴权 Runtime 调用时可同时省略这两个字段，不能只传一个。
3. 调用 `getModelCredentialStatus` 确认存在；需要实际连通证据时，再明确发起一次 `testModelChannel`。
4. 修改供应商或地址前，调用 `deleteModelCredential`，确认状态为 `false`，再更新 `provider_id` / `base_url`；随后显式设置新凭据并按需测试。

存在凭据引用时直接修改供应商或地址会返回 `CREDENTIAL_REBIND_BLOCKED`，防止旧密钥被发送到新端点。并发凭据写入也会核对绑定；绑定改变时拒绝关联并尝试补偿，不会静默迁移旧密钥。

Windows Credential Manager 与 SQLite 没有跨系统原子事务。可捕获失败会尝试恢复先前凭据；出现 `CREDENTIAL_COMPENSATION_FAILED` 时，恢复未获确认，应先检查渠道和凭据状态，不能假定回滚成功。进程在两次写入之间崩溃仍可能留下孤立凭据；当前没有启动自动对账。详细边界见[架构中的持久化与凭据](../architecture/model-providers.md#持久化与凭据)。

## 连接测试与模型列表的含义

`channels/test` 和 `models/list` 的 `timeout_ms` 是 **1000–120000** 的整数，默认 **30000**。两者都使用显式 `channel_id`，不根据角色或默认路由选择渠道。

文本测试（`probe: "text"` 或省略）要求渠道启用、适配器可用，且渠道声明 `text_generation: true`。Runtime 读取该渠道凭据，发送一次用户消息 `Reply with OK.`，输出上限为 16 token。成功只要求返回非空文本，不要求精确返回 `OK`。成功 `ConnectionTest` 示意：

```json
{
  "channel_id": "22222222-2222-4222-8222-222222222222",
  "verified": true,
  "adapter_status": "implemented_unverified",
  "model_id": "example-model",
  "usage": {
    "prompt_tokens": 12,
    "completion_tokens": 1,
    "total_tokens": 13
  }
}
```

显式指定 `probe` 时，成功结果回传相同的 `probe`，省略时维持旧响应。`probe: "json"` 还要求 `structured_output`，发送固定严格 JSON Schema，最多 64 个输出 token。只有返回唯一字段 `ok` 且值为布尔 `true` 的对象、结束原因缺省或为 `stop` 才通过。数值 `1`、重复键、多余字段或截断均不通过。不能自定义消息、工具或 Schema。

`usage` 在上游未提供时可为 `null`；TypeScript 契约还允许省略。测试可能消耗额度。`verified: true` 只证明本次指定探测通过，不持久化验证状态、不升级供应商状态，也不证明工具调用、任意 Schema、视觉、流式或完整上下文窗口可用。

模型列表使用兼容适配器的 `GET <base_url>/models`，最多接收 2048 个不重复 ID，每个最长 200 字符。当前实现返回 `{id}`；共享契约保留可选 `display_name`。该操作不要求渠道声明文本生成能力，但仍要求渠道启用且适配器可用。列出模型不证明某个模型可以生成，也不证明生成权限、额度或计费正常。

## 错误与调用方处理

下表是当前 Runtime 的具体映射，HTTP 状态指本地接口返回状态。供应商原始 HTTP 状态不直接透传。

| 本地 HTTP 状态 | 典型 `error.code` | 含义 |
| --- | --- | --- |
| `401` | `UNAUTHORIZED` | Runtime 会话令牌缺失或错误 |
| `404` | `CHANNEL_NOT_FOUND`、`CREDENTIAL_NOT_FOUND`、`PROVIDER_NOT_FOUND` | 渠道、引用凭据或供应商不存在 |
| `409` | `CHANNEL_IN_USE`、`CREDENTIAL_REBIND_BLOCKED`、`ROUTING_CONFLICT` | 引用、绑定或路由冲突 |
| `413` | `PAYLOAD_TOO_LARGE` | 本地请求超过 64 KiB |
| `422` | `INVALID_REQUEST`、`INVALID_CONFIGURATION`、`INVALID_CREDENTIAL` | 参数或配置无效 |
| `422` | `CHANNEL_DISABLED`、`MODEL_CAPABILITY_UNAVAILABLE`、`ADAPTER_CAPABILITY_UNSUPPORTED`、`ROUTE_NOT_CONFIGURED` | 所选渠道、声明、适配器或路由不满足要求 |
| `422` | `INVALID_PROVIDER_RESPONSE` | 供应商返回的数据不符合当前协议校验 |
| `422` | `CREDENTIAL_READ_FAILED`、`CREDENTIAL_WRITE_FAILED`、`CREDENTIAL_DELETE_FAILED`、`CREDENTIAL_COMPENSATION_FAILED` | 原生凭据操作或补偿未完成 |
| `429` | `PROVIDER_RATE_LIMITED` | 供应商限流；可带安全的等待秒数 |
| `500` | `MODEL_INTERNAL_ERROR` | API 处理中的未预期错误 |
| `501` | `PROVIDER_NOT_IMPLEMENTED` | 供应商尚无实现 |
| `502` | `MODEL_JSON_INVALID` | JSON 探测的字段、值或结束原因不符 |
| `502` | `PROVIDER_AUTH_FAILED`、`PROVIDER_ACCESS_DENIED` | 供应商拒绝凭据或模型权限；分别对应上游 401 / 403 |
| `502` | `PROVIDER_REDIRECT_REFUSED`、`PROVIDER_TLS_FAILED`、`PROVIDER_NETWORK_ERROR`、`PROVIDER_HTTP_ERROR` | 供应商传输或状态错误；重定向不会被跟随 |
| `502` | `PROVIDER_RESPONSE_TOO_LARGE`、`EMPTY_PROVIDER_RESPONSE`、`PROVIDER_REFUSAL`、`SENSITIVE_PROVIDER_RESPONSE` | 响应超限、为空、被拒绝或包含当前密钥而被拦截 |
| `503` | `MODEL_BUSY`、`MODEL_STOPPING`、`MODEL_UNAVAILABLE` | 活动作业已满、正在关闭或无法启动工作线程 |
| `503` | `CREDENTIAL_STORE_UNAVAILABLE`、`STORAGE_UNAVAILABLE` | 原生凭据或配置存储不可用 |
| `504` | `MODEL_TIMEOUT`、`PROVIDER_TIMEOUT` | 本地等待或供应商请求超时；后台工作可能仍在运行 |

通用映射由 `model_api._error_status` 决定：除表中的特殊情况外，`INVALID_`、`CAPABILITY_`、`CHANNEL_`、`MODEL_NOT_`、`NO_DEFAULT`、`CREDENTIAL_` 前缀通常为 `422`，其余为 `502`。例如 `CHANNEL_LIMIT_REACHED` 为 `422`，`ROUTING_LIMIT_REACHED` 当前为 `502`。不要仅凭错误码文字推断 HTTP 状态。

Main 还可能在未取得有效 Runtime 响应时生成下列桥接错误，它们没有对应的 Runtime HTTP 状态：

| `error.code` | 含义 |
| --- | --- |
| `INVALID_REQUEST` | Main 参数或请求体积校验失败 |
| `CREDENTIAL_INPUT_REQUIRES_MAIN` | 拒绝旧的 Renderer 明文入口 |
| `CREDENTIAL_INPUT_BUSY`、`CREDENTIAL_INPUT_CANCELLED`、`CREDENTIAL_INPUT_TIMEOUT`、`CREDENTIAL_INPUT_FAILED` | 已有输入窗口、已取消、等待输入超过 180 秒或原生录入失败 |
| `RUNTIME_UNAVAILABLE` | 尚未连接或 Runtime 生命周期已经结束 |
| `INVALID_RUNTIME_RESPONSE` | ID、响应字段、对象身份、状态或体积不符合严格契约 |
| `TRANSPORT_TIMEOUT` | Main 等待本地 HTTP 到期 |
| `TRANSPORT_ERROR` | 本地 HTTP 无法完成 |

供应商 429 的 `Retry-After` 可以是秒数或有效 HTTP 日期；适配器转换为 `0–86400` 秒的有限数值，无效值省略。所有层都不自动重试，包括 429、连接失败、超时和配置写入失败。重新提交前应先核对状态及可能产生的费用或副作用。

## 并发、超时与安全限制

所有模型 API 作业进入独立 `ModelWorker`，最多 **4 个活动 daemon 线程**，没有等待队列；满额立即返回 `MODEL_BUSY`。模型工作不使用 UIA COM 线程。

Runtime 对测试和列表等待 `timeout_ms + 100ms`，其他操作等待约 `10.1 秒`。Main 对测试和列表使用 `timeout_ms + 1000ms`，其他操作使用默认 `30000 + 1000ms` 的传输期限。两层期限分别约束各自等待过程。

等待超时不取消后台操作，原作业在返回前仍占用名额，配置写入可能稍后完成，供应商请求可能已被接受和计费。底层 DNS 或连接建立不能保证由其他线程立即取消。适配器对已建立连接使用期限、socket 超时与关闭守卫；关闭 Runtime 时拒绝新作业并唤醒等待者，daemon 线程不会单独阻止进程退出。不能据此宣称所有底层工作已经取消。

兼容适配器直接访问固定 `/chat/completions` 和 `/models` 协议路径，不使用代理、不跟随重定向、不自动重试；供应商响应上限 1 MiB，内部生成请求上限 2 MiB。生成接口仅供 Runtime 内部契约使用，未开放给 Renderer。

公开响应不包含密钥。日志不记录 API Key、Bearer 头或原始供应商错误正文；兼容适配器检查成功结果并拒绝含当前密钥的内容，Main 拒绝未知字段并清洗错误文案。用户输入的密钥在写入路径上会短暂经过调用进程，Runtime 调用供应商时也需要明文；当前不承诺所有语言运行时的字符串副本都可被擦除。

设置界面已接入渠道、凭据、探测与路由。独立任务/工具/授权基础见 [Agent 阶段](../development/phase-2.0-agent-core.md)，尚未调用模型，没有自主 Planner 或 Workflow。模拟回归与单渠道真实验收分开记录；具体结果见[开发日志](../development/development-log.md)。
