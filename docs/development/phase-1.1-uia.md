# Phase 1.1：Windows 控件发现

从 Electron 查询可见窗口，并读取指定窗口的 Windows UI Automation（UIA）控件树。只读取窗口与控件元数据；不读取编辑框的 `Value` 或文档正文，不执行输入、截图或控件动作。

## 调用路径和职责

```text
React → 固定 Preload API → Electron 主进程 → 本地 Bearer HTTP
      ← 窗口/控件结果     ← 校验 Runtime 响应  ← FastAPI → UIA 专用线程
```

| 模块 | 职责 |
| --- | --- |
| [`app.py`](../../runtime/openpilot_runtime/app.py) | 复用会话鉴权，注册新路由，Runtime 关闭时回收 UIA worker；保留 `/health`、`/ws` 的消息和鉴权行为。 |
| [`desktop_api.py`](../../runtime/openpilot_runtime/desktop_api.py) | 校验 JSON、参数和请求体大小；把结果或错误包装为统一响应。 |
| [`desktop_worker.py`](../../runtime/openpilot_runtime/desktop_worker.py) | 一次接受一个作业，不设排队；在单独的线程运行原生调用。保存最近 128 个已接受的请求 ID 以拒绝重复。 |
| [`windows_uia.py`](../../runtime/openpilot_runtime/windows_uia.py) | 用 Win32 枚举顶层窗口；在拥有 COM 的线程按 HWND 读取并遍历 UIA 原始视图。正常路径在同一线程释放 COM；不把原生对象传回 HTTP 线程。 |
| [`desktop-contract.ts`](../../src/shared/desktop-contract.ts)、[`runtime-contract.ts`](../../src/shared/runtime-contract.ts)、[`preload/index.ts`](../../src/preload/index.ts) | 约定数据和 IPC 名称，只暴露 `listDesktopWindows(options?)` 与 `inspectDesktopWindow(options)` 两个新增方法。 |
| [`main/index.ts`](../../src/main/index.ts)、[`runtime-supervisor.ts`](../../src/main/runtime-supervisor.ts)、[`runtime-transport.ts`](../../src/main/runtime-transport.ts)、[`desktop-validation.ts`](../../src/main/desktop-validation.ts) | 校验 IPC 来源和参数，生成请求 ID，从主进程用固定路径直连 Runtime，校验响应。端口和令牌仍只由主进程持有。 |
| [`desktop-discovery.tsx`](../../src/renderer/desktop-discovery.tsx)、[`src.tsx`](../../src/renderer/src.tsx)、[`styles.css`](../../src/renderer/styles.css) | 渲染窗口搜索、选择、控件树、截断、警告和错误。 |
| [`test_runtime.py`](../../runtime/tests/test_runtime.py)、[`test_desktop_worker.py`](../../runtime/tests/test_desktop_worker.py)、[`test_windows_uia.py`](../../runtime/tests/test_windows_uia.py)、[`blocked_desktop.py`](../../runtime/tests/fixtures/blocked_desktop.py) | 测试真实 Runtime 子进程上的 HTTP 合约和阻塞语义，以及 UIA 线程与树遍历逻辑。 |
| [`runtime-transport.test.ts`](../../tests/runtime-transport.test.ts)、[`smoke-desktop.mjs`](../../scripts/smoke-desktop.mjs)、[`smoke-uia.mjs`](../../scripts/smoke-uia.mjs) | 测试主进程传输校验、Electron 生命周期和真实记事本。 |
| [`pyproject.toml`](../../runtime/pyproject.toml)、[`package.json`](../../package.json)、[README](../../README.md)、[当前状态](current-status.md)、[开发日志](development-log.md)、[下一步任务](next-tasks.md)、[学习路线](../learning/learning-roadmap.md)及本文 | 声明依赖、增加冒烟命令、记录用法和交接。 |

## HTTP 合约

两个接口都只在 Runtime 的随机本地端口上服务，需要 `Authorization: Bearer <session-token>`，请求体为 JSON，最大 4 KiB。下面的令牌是占位符。使用 Electron 时，主进程负责提供令牌和 `request_id`。

| 接口 | 参数（除 `request_id` 外） |
| --- | --- |
| `POST /v1/desktop/windows/list` | `title` 可选，大小写无关的字面子串，去除首尾空白后 1–256 字符；`max_windows` 1–200，默认 100。 |
| `POST /v1/desktop/inspect` | `target` 只能是 `{ "title": "完整窗口标题" }` 或 `{ "hwnd": 123, "pid": 456 }`。标题大小写无关，同名歧义时改用 HWND 和 PID。`max_depth` 0–12（根为 0），默认 6；`max_nodes` 1–500，默认 200。 |

每个请求必须包含小写、带连字符的 UUID `request_id`。两条路由均接受 `timeout_ms`（50–10000，默认 4000）。窗口列表未匹配时返回空列表；检查指定窗口未匹配时返回 404。矩形使用桌面的物理像素坐标，多屏时可以出现负值。无法读取的子控件会留下警告，仍然返回能读取的部分；根不可读会返回错误。`node_count` 是实际返回的节点数；无法读取的节点也占用读取预算。

列表请求和成功示例（窗口字段取自实测）：

```http
POST /v1/desktop/windows/list
Authorization: Bearer <session-token>
Content-Type: application/json

{"request_id":"41ecdca1-e5d9-482d-8380-404ff45f49cd","title":"OpenPilot-UIA-4483f273"}
```

```json
{
  "request_id": "41ecdca1-e5d9-482d-8380-404ff45f49cd",
  "status": "ok",
  "data": {
    "windows": [{"title":"OpenPilot-UIA-4483f273.txt - Notepad","hwnd":33964924,"pid":95252,"bounds":{"left":836,"top":227,"right":1452,"bottom":795,"width":616,"height":568}}],
    "truncated": false
  },
  "error": null
}
```

检查请求对应下文的实测树。成功响应同样使用 `status: "ok"`，`data` 含 `window`、`root`、`node_count`、`truncated`、`warnings`，`error: null`。根节点和每个子节点都有 `control_type`、`name`、`automation_id`、`class_name`、`bounds`、`children`。

```http
POST /v1/desktop/inspect
Authorization: Bearer <session-token>
Content-Type: application/json

{"request_id":"07d6ccda-0074-460e-b734-5535660d1f9f","target":{"title":"OpenPilot-UIA-4483f273.txt - Notepad"},"max_depth":12,"max_nodes":300}
```

以同一窗口为例，如果请求改用 `max_depth: 0`，响应形状如下；示例 ID 与该次请求配对，每次独立调用应使用新 ID。

```json
{
  "request_id": "3e484593-46bf-41b2-a4a9-d1691fd4c924",
  "status": "ok",
  "data": {
    "window": {"title":"OpenPilot-UIA-4483f273.txt - Notepad","hwnd":33964924,"pid":95252,"bounds":{"left":836,"top":227,"right":1452,"bottom":795,"width":616,"height":568}},
    "root": {"control_type":"WindowControl","name":"OpenPilot-UIA-4483f273.txt - Notepad","automation_id":"","class_name":"Notepad","bounds":{"left":836,"top":227,"right":1452,"bottom":795,"width":616,"height":568},"children":[]},
    "node_count": 1,
    "truncated": true,
    "warnings": []
  },
  "error": null
}
```

等待超时示例（HTTP 504）：

```json
{
  "request_id": "5c977d92-ac5d-4fa9-aa58-57b4401e6207",
  "status": "error",
  "data": null,
  "error": {
    "code": "UIA_TIMEOUT",
    "message": "Waiting for desktop discovery timed out; the native call may still be running.",
    "work_may_continue": true
  }
}
```

| HTTP | 常见错误 | 含义 |
| --- | --- | --- |
| 401 | `UNAUTHORIZED` | 无令牌或令牌不匹配；在读取请求体之前拒绝。 |
| 404 | `WINDOW_NOT_FOUND` | 无符合条件的窗口，或 HWND 与 PID 已不匹配。 |
| 409 | `AMBIGUOUS_WINDOW`、`DUPLICATE_REQUEST` | 完整标题有歧义，或请求 ID 已在最近接受记录里。 |
| 413 | `PAYLOAD_TOO_LARGE` | 请求体超过 4 KiB。 |
| 422 | `INVALID_REQUEST`、`CONTROL_UNAVAILABLE` | JSON 或参数非法，或目标的 UIA 根无法读取。 |
| 502 | `UIA_FAILED` | 后端遇到意外异常，对客户端只返回固定错误。 |
| 503 | `UIA_BUSY`、`UIA_UNAVAILABLE`、`UIA_STOPPING`、`WINDOW_ENUMERATION_FAILED` | 线程仍在处理、后端不可用、正在关闭或系统枚举失败。 |
| 504 | `UIA_TIMEOUT` | HTTP 停止等待，底层调用没有被取消。 |

有合法请求 ID 的已鉴权请求会带回该 ID；未鉴权、请求体过大、JSON 无法解析或没有合法 ID 时使用服务端生成的 UUID。传输层无法确认 Runtime 是否接收了请求时，也会明确标记操作可能仍在运行。

## 真实 Windows 验收

2026-12-11，Windows 11 Pro（build 26200），记事本 `11.2609.11.0`、Node.js `24.19.0`、Electron `45.7.0`、CPython `3.12.14`。最后一次 `npm.cmd run test:uia` 退出 `0`，含类型检查和构建，用时 7.89 秒。脚本创建唯一命名的空文件，用真实记事本打开，经 Electron 界面搜索、选择并验证编辑控件已渲染。下列为同一窗口按完整标题读取后输出的实际树分支；仅分享测试文件的编辑区分支。

```text
OpenPilot-UIA-4483f273.txt - Notepad  HWND=33964924  PID=95252
114 个节点 · truncated=false · warnings=[]

WindowControl "OpenPilot-UIA-4483f273.txt - Notepad"  ClassName=Notepad
  bounds=(836,227)-(1452,795)  AutomationId=""
└─ PaneControl  ClassName=NotepadTextBox
   bounds=(842,302)-(1446,757)  AutomationId=""
   └─ DocumentControl "文本编辑器"  ClassName=RichEditD2DPT
      bounds=(842,302)-(1446,757)  AutomationId=""
```

两条路由缺少令牌或使用错误令牌时均返回 `401`。错误标题的列表是空的，检查不存在的标题或错误 PID 为 `404`；通过 Preload 传入 `max_nodes=0` 被拒绝。真实树分别用 `max_depth=0` 和 `max_nodes=1` 检查，均只返回根节点并标记截断。正常关窗后 Electron 退出码为 `0`，实际 Python PID `90972` 和端口 `58707` 已释放，测试记事本进程也已退出。

UIA 异常和永久阻塞使用专门的假后端，在真实 Runtime 子进程中验证。异常返回 `502`，后续请求仍可成功；同 ID 返回 `409`；等待超时为 `504` 且 `work_may_continue: true`，阻塞期间另一请求得到 `503`，`/health` 仍返回 `200`；关闭 stdin 后 Runtime 退出 `0`，监听端口关闭。树遍历另有不可读取根、跳过不可读取子控件和同名窗口单元测试。

## 依赖与边界

- `uiautomation`（实测 `2.0.29`，[Apache-2.0](https://pypi.org/project/uiautomation/2.0.29/)）：封装控件属性；仅 Windows 安装。
- `comtypes`（实测 `1.5.0`，[MIT](https://pypi.org/project/comtypes/1.5.0/)）：`uiautomation` 本来就依赖它，本项目也直接使用它创建和拥有线程内的 COM 对象，因此显式声明；没有新增 npm 依赖。
- 窗口来自当前交互桌面，只包括有标题、非最小化、非 DWM cloaked、尺寸为正的可见顶层窗口。遮挡不影响枚举，列表中的 HWND 和 PID 可能随窗口关闭或重建而变化；只用当前结果定位。
- 控件树由目标应用提供。自绘、提权、受保护或没有 UIA provider 的界面可能不完整或不可读。其他 Windows 版本、多屏缩放、非交互会话尚未单独验收。
- 原生调用无法安全地在线程内强制取消。长期阻塞时，健康检查继续服务，但新的发现请求会得到 `UIA_BUSY`；关闭 Runtime 时只在 worker 上等待最多 250 毫秒，之后仍由现有进程生命周期机制处理。
