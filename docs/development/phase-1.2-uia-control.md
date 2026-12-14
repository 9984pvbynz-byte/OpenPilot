# Phase 1.2：可验证的 UIA 控件操作

本阶段在既有窗口与控件发现之上加入真实 Pattern 检测、Invoke 和 SetValue。保持 Renderer → 固定 Preload → 可信 Main IPC → 带 Bearer 的本地 HTTP → 单个 COM 线程的边界。HTTP 成功只表示获得了结果，必须另看 `verification_status`。

## API 与控件定位

三个接口均为 POST，只监听 Runtime 的本地随机端口，沿用会话 Bearer 鉴权、协议版本 1 和统一响应。新接口请求体上限 16 KiB，原发现接口仍为 4 KiB。未知字段、非法 Unicode/NUL、类型错误、超限参数均拒绝。每个请求需 UUID `request_id`，`timeout_ms` 范围 50–10000，默认 4000。

| 路径 | 专有请求字段 | 成功时 `data` |
| --- | --- | --- |
| `/v1/desktop/control/capabilities` | `target`、`control` | 控件元数据、六种 Pattern、允许操作、当前 Value 及检测错误 |
| `/v1/desktop/control/invoke` | `target`、`control`、可选 `verification` | 统一操作结果 |
| `/v1/desktop/control/set-value` | `target`、`control`、`value` | 统一操作结果 |

新接口的 `target` 必须是已发现窗口的 `{ "hwnd": 123, "pid": 456 }`，不接受标题定位。`control` 必须是 `{ "runtime_id": [42, 123, 1] }`；Runtime ID 来自真实原生 `GetRuntimeId()`，1–32 个有符号 32 位整数，不能编造或按名称猜测。原 `/inspect` 节点增加可选 `runtime_id`；读取不到 ID 时仍显示元数据，但不能选择该节点执行操作。原有发现请求和字段保持可用。

Runtime 每次从当前 HWND 的原始 UIA 树重新搜索该 ID，核对顶层 HWND、当前 PID、元素 PID 及祖先关系，使用有界遍历。失效或无法可靠定位时明确报错；不会按名称、类型、相邻节点或坐标替换目标。Runtime ID 只适合当前存活的 UIA 元素，不能当成跨进程重启的持久 ID。

“来自发现”是客户端使用约定；Runtime 不保存此前发现历史来签发授权凭证，而是在每次调用时核对当前的真实元素和窗口归属。操作查找最多遍历 2000 个节点、深度及祖先检查最多 64 层，超过边界即拒绝。

能力请求示例（ID 为示意，实际必须从本次发现取得）：

```json
{
  "request_id": "937b51e1-55f9-4656-93ee-3f593907b237",
  "timeout_ms": 4000,
  "target": {"hwnd": 123, "pid": 456},
  "control": {"runtime_id": [42, 123, 1]}
}
```

响应外层统一为 `{request_id, status, data, error}`。成功的 `status` 为 `ok`、`error` 为 `null`。能力 `data` 字段如下：

| 字段 | 类型与含义 |
| --- | --- |
| `window`、`control`、`exists` | 当前窗口、控件元数据（`children: []`），以及 `exists: true`；失效时返回错误，不伪造存在 |
| `patterns` | 六个 Pattern 名称到 `true` / `false` / `null` 的映射；分别表示实际支持、不支持、检测失败 |
| `allowed_operations` | 当前检查允许的 `invoke` / `set-value`，仍需在真正执行前复查 |
| `is_enabled`、`is_password`、`is_read_only` | 当前启用、密码标志和只读状态；不支持 ValuePattern、查询失败或不能读取只读属性时，`is_read_only` 为 `null` |
| `current_value`、`value_truncated` | ValuePattern 当前内容，最多 1024 个 Unicode 代码点；不能读取或密码控件时为 `null`，超限明确截断 |
| `pattern_errors` | `{pattern, code}[]`，区分不支持与查询/读取失败 |

实际检测 `InvokePattern`、`ValuePattern`、`TextPattern`、`SelectionPattern`、`TogglePattern`、`ExpandCollapsePattern`。检测使用原生 `GetCurrentPattern` 和对应 COM 接口查询，不使用会吞掉所有 COMError 的包装方法。Text、Selection、Toggle、ExpandCollapse 本阶段仅检测；ToggleState 和 ExpandCollapseState 可作为 Invoke 的只读后置条件，不提供这些 Pattern 的动作。

## 操作与验证

SetValue 在上述公共请求中加入 `"value": "OpenPilot 验证成功"`。内容限制 0–1024 个 Unicode 代码点，允许清空。执行前核对控件仍在目标窗口内、已启用、不是密码控件、真实支持 ValuePattern、且 `CurrentIsReadOnly` 为假。通过该原生 Pattern 的 `SetValue` 设置，再重新定位并重新获取 ValuePattern，读取当前内容与完整预期值精确比较。显示截断值不参与判定。

Invoke 只通过原生 InvokePattern 的 `Invoke()` 执行。可以增加明确的后置条件，例如观察同窗口另一个已发现控件的 Name：

```json
{
  "request_id": "10c0b401-fdbf-4e63-9a41-92ae295d7c68",
  "target": {"hwnd": 123, "pid": 456},
  "control": {"runtime_id": [42, 123, 2]},
  "verification": {
    "control": {"runtime_id": [42, 123, 3]},
    "property": "name",
    "expected": "Invoked:1"
  }
}
```

允许读取的 `property` 只有 `name`、`value`、`is_enabled`、`toggle_state`、`expand_collapse_state`。`is_enabled` 的预期值必须是布尔，其余为限长字符串。ToggleState 使用 `Off` / `On` / `Indeterminate`；ExpandCollapseState 使用 `Collapsed` / `Expanded` / `PartiallyExpanded` / `LeafNode`。先检查验证目标可读，再重新检查操作目标后执行。没有验证条件时，Invoke 返回也只能为 `UNKNOWN`；原先已经满足的条件不能证明 Invoke 的效果。

统一操作 `data` 示例：

```json
{
  "operation": "set-value",
  "verification_status": "VERIFIED",
  "action_performed": true,
  "work_may_continue": false,
  "observed": {"property": "value", "value": "OpenPilot 验证成功"},
  "diagnostics": [{"code": "STATE_MATCHED", "message": "The freshly read control state matches the expectation."}]
}
```

| 验证状态 | 判定 |
| --- | --- |
| `VERIFIED` | 执行返回后重新读取的目标状态符合预期；Invoke 还需具有可观察的变化证据 |
| `FAILED` | 执行前明确拒绝、Windows 明确拒绝，或读取到的实际结果明确不匹配 |
| `UNKNOWN` | 执行后不能读取、原生异常无法排除副作用、缺少可信验证条件，或等待/传输超时无法确认结果 |

`action_performed` 为 `false` / `true` / `null`，分别表示执行前拒绝或 Windows 明确拒绝、原生调用已正常返回、无法确认；`false` 不保证从未调用 COM，例如访问拒绝可能由原生方法返回。它不替代验证状态。`observed` 是本次重新读取的有限属性，不是推测。运行日志只记录必要的请求 ID、动作及结果，不记录设置内容或令牌；API 的 `diagnostics` 只含 `code/message`，请求 ID 在响应外层。

`work_may_continue` 指原生工作是否可能仍在进行，不等同于验证状态。正常返回后读失败、无验证条件或原已满足的条件均为 `UNKNOWN / false`；原生异常无法排除副作用、等待超时及动作 ID 重复为 `UNKNOWN / true`。`UIA_BUSY` 拒绝的是当前请求，动作返回 `FAILED / false`，先前占用线程的作业仍可能运行。

外层错误使用 `status: error, data: null`，`error` 含 `code`、固定 `message`、`work_may_continue`。动作接口错误另有 `verification_status: FAILED | UNKNOWN`，以免将 HTTP 504 误当成操作失败。主要错误覆盖窗口不存在/PID 不符、控件失效、Pattern 不支持、只读、禁用、密码、非法参数、鉴权失败、忙、超时、重复 ID 和动作记录容量耗尽。

## 超时、重复与权限边界

- 延用单个 UIA COM MTA 线程与单活动作业，不增加队列或替代线程。HTTP 超时只停止等待，不取消底层作业、不释放忙状态；后续请求会收到 `UIA_BUSY`。Runtime 关闭仍沿用既有退出回收。
- 超时动作返回 `UNKNOWN` 和 `work_may_continue: true`。客户端不重试、不推定失败；等 UIA 空闲后先重新检测并读取当前状态。长期阻塞时需结束当前 Runtime 会话，不能靠重新点动作解决。
- 副作用动作 ID 在本 Runtime 会话内不淘汰；最多接受 4096 个不同动作 ID，容量满后拒绝新动作。只读请求不会挤出动作记录。重复 ID 拒绝执行并保守提示原动作可能生效。重启会话不是重试授权，也不会保留跨会话去重记录。
- Main 生成请求 ID，只转发三条固定路径，拒绝重定向，严格校验响应 ID、类型、限额和验证证据；传输失败或异常响应一律保守处理为 `UNKNOWN`。Renderer 没有令牌、Runtime 端口、Node 或任意函数调用入口。
- 操作限定当前默认交互桌面，无法确认桌面时拒绝。不访问 UAC 安全桌面，不提权，不绕过 Windows 权限边界。UIA 失败后不会退化成坐标或键盘操作。

## 桌面界面与测试入口

沿用窗口搜索与控件树。选择带 Runtime ID 的控件后，点击检测按钮查看六种 Pattern 和当前 Value；仅启用当前允许的 Invoke / SetValue。界面显示请求 ID、诊断、实际读取结果和验证状态；每次操作后都需要显式重新读取状态，`UNKNOWN` 明示可能已生效且不会自动重试。

```powershell
& './runtime/.venv/Scripts/python.exe' -m pytest runtime
npm.cmd test
npm.cmd run test:desktop
npm.cmd run test:uia
npm.cmd run test:control
```

`test:control` 先使用独立测试记事本检测真实编辑区 Pattern；只有真实支持且可写时才执行 SetValue/读取验证。不支持时保留真实结果并断言拒绝操作，不调用键盘或其他后备输入。随后启动自有标准 Win32 Edit、只读 Edit、Button、Static 测试窗口，通过 Windows 自带 UIA provider 验证 SetValue、Invoke 与后置条件；这是独立补充验收，不能替代或冒充记事本的能力。

测试需要可用的 Windows 交互桌面，并沿用已有脚本对记事本窗口的隔离要求。只修改唯一测试文件，完成后通过独立请求还原空值；关闭窗口前保留 PID、HWND、启动时间、测试标题四项检查，只请求关闭一次，再独立确认原进程实例及 HWND 消失。清理失败保留测试目录。新版记事本可能恢复其它标签，也可能保留空测试标签的恢复记录；本阶段不修改恢复记录、其它标签或用户设置，这与活动测试进程残留不同。没有引入截图、OCR、SendInput、鼠标/键盘模拟、Agent、Planner、Workflow 或 MCP 工具系统。

## 文件与依赖

| 范围 | 主要文件 |
| --- | --- |
| Runtime 模型、路由、鉴权 | `runtime/openpilot_runtime/desktop_api.py`、`app.py` |
| 专用线程与原生 UIA | `runtime/openpilot_runtime/desktop_worker.py`、`windows_uia.py` |
| 类型、IPC、传输与校验 | `src/shared/*-contract.ts`、`src/main/{index,runtime-supervisor,runtime-transport,desktop-validation}.ts`、`src/preload/index.ts` |
| 最小测试界面 | `src/renderer/{desktop-discovery,desktop-control,src}.tsx`、`styles.css` |
| 自动化及真实桌面测试 | `runtime/tests/`、`tests/`、`scripts/smoke-*.mjs`、`scripts/fixtures/native-controls.py`、`package.json` |
| 开发记录 | 本文、`current-status.md`、`development-log.md`、`next-tasks.md`、README |

新增文件：

- `runtime/tests/fixtures/control_desktop.py`
- `runtime/tests/test_control_api.py`
- `runtime/tests/test_uia_control.py`
- `src/renderer/desktop-control.tsx`
- `tests/desktop-control.test.ts`
- `scripts/smoke-control.mjs`
- `scripts/fixtures/native-controls.py`
- `docs/development/phase-1.2-uia-control.md`

修改文件：

- `runtime/openpilot_runtime/app.py`、`desktop_api.py`、`desktop_worker.py`、`windows_uia.py`
- `runtime/tests/test_desktop_worker.py`
- `src/shared/desktop-contract.ts`、`runtime-contract.ts`
- `src/main/desktop-validation.ts`、`index.ts`、`runtime-supervisor.ts`、`runtime-transport.ts`
- `src/preload/index.ts`
- `src/renderer/desktop-discovery.tsx`、`src.tsx`、`styles.css`
- `scripts/smoke-desktop.mjs`、`smoke-uia.mjs`、`package.json`
- `README.md`、`docs/development/current-status.md`、`development-log.md`、`next-tasks.md`

收尾期间，同一仓库的另一个任务增加了 `product-app.tsx`、`product.css`、`task-preview.ts`、`scripts/smoke-frontend.mjs`、`docs/development/frontend-product.md`，并改动 `src.tsx`、`styles.css`、`smoke-desktop.mjs` 及交接文档。用户确认是并行工作，以上新增文件及首页/Mock 展示改版不属于本阶段功能，不把它们计入 Phase 1.2 文件清单或测试数。保留其内容；本阶段只补充通过「桌面环境」导航进入真实可见操作面板的兼容性验收，不运行截图预览测试。

本阶段没有新增依赖。继续使用既有 `uiautomation 2.0.29`（Apache-2.0）和 `comtypes 1.5.0`（MIT）；标准 Win32 测试窗口使用 Python 标准库 ctypes。

## 实测结果与限制

验收日期为 2026-12-11，Windows 11 Pro 25H2，build **26200.9168**；Notepad **11.2607.14.0**。项目实际使用 `runtime/.venv/Scripts/python.exe`，CPython **3.12.10**；项目要求仍为 Python >=3.12，未降低版本或调整依赖范围。Node.js 24.14.1、npm 11.11.0、Electron 45.7.0，`pip check` 通过。自动测试使用的假原生对象和真实 Runtime 测试后端仅用于故障验证，不算真实 Windows 控件操作证据。

| 检查 | 本轮实际结果 |
| --- | --- |
| TypeScript / 生产构建 | `npm.cmd run test:control` 内的 check 与 build 通过 |
| pytest | **87 passed，21.11 秒**；保留原 27 项，新增 60 项 |
| Vitest | **3 文件、28 项通过，11.58 秒**；保留原 14 项，新增 14 项，在代理开启、NO_PROXY 为空、NODE_USE_ENV_PROXY=1 时回归本地直连 |
| Electron 原有四场景 | 正常启动关闭、Runtime 异常退出、启动前无效渲染配置、连接后渲染失败均通过；原断言保留 |
| Phase 1.1 真实记事本 | 最后重新执行原发现脚本通过，含界面树、鉴权、窗口/PID 错误、非法参数及截断 |
| Phase 1.2 真实记事本 | 原生 ValuePattern.SetValue，重新获取 Pattern 精确读回，**VERIFIED**；独立清空请求也 VERIFIED |
| 真实 Win32 自有窗口 | UI 按钮路径及桥接 SetValue VERIFIED；只读拒绝 FAILED 且原值不变；Button Invoke 后 Name `Invoked:0 → Invoked:1` VERIFIED；另一次无后置条件 Invoke UNKNOWN，读取计数恰为 2 |

并行前端改版前的最终记事本窗口 HWND **47580910**、PID **18504**，编辑控件是 **DocumentControl**，Name `文本编辑器`、ClassName `RichEditD2DPT`，Runtime ID `[42,2689532]`。实际支持 **ValuePattern=true、TextPattern=true**；Invoke、Selection、Toggle、ExpandCollapse 均为 false，`pattern_errors=[]`。SetValue 请求 ID `562b0f72-2534-4768-bd7f-492f50037e3a`，预期和实际完整内容均为 `OpenPilot 验证成功`，`value_truncated=false`；清空请求 ID `7fb4fdd8-cdc9-4a91-9a74-550d83c72b78`。没有键盘或坐标输入。

补充的真实 Win32 窗口 HWND **2951700**、实际 Python PID **1804**；Edit 真实支持 ValuePattern，Button 真实支持 InvokePattern，其余五种均为 false。Invoke 请求 ID `621e9703-567f-4660-935d-74196f9e0840` 的新 Name 为 `Invoked:1`。无后置条件的独立请求 `2ea44a25-24bf-4263-ac95-045602faf718` 返回 `UNKNOWN`；不重试，重新读取确认只有两次显式调用。

清理证据：记事本 PID **18504** 和 HWND 已消失；对应 Runtime PID **23612**、端口 **55906** 释放。Win32 夹具启动器 PID **24708**、实际 PID **1804** 均退出码 0；Runtime PID **29448**、端口 **52061** 释放。最后 Phase 1.1 回归的记事本 PID **21312**、HWND **1772286** 已退出，Runtime PID **23548**、端口 **55183** 释放。标签清理调查留下的测试记事本 PID **25296** 已经四项核验后正常关闭；保留原有会话恢复记录。

**并行产品外壳兼容验收：**重新 build/check 后执行完整 `test:control`，先点击「桌面环境」，断言真实控件表单可见，再执行原有全部发现及操作断言，结果通过。新记事本 HWND **7473272**、PID **2988**、Runtime ID `[42,38733388]`，类型/类名及六种 Pattern 与上表一致，SetValue 请求 `a7bdb3af-1459-4678-92f1-b7374e987085` 精确读回 `OpenPilot 验证成功` 为 VERIFIED，清空请求 `ba4cdad3-836b-487c-86d9-f0c2a04e3161` 也 VERIFIED。记事本 PID **2988**、Runtime **21216**/端口 **61661** 均已释放。自有 Win32 HWND **3148276**、PID **27908** 同样通过 UI SetValue、只读拒绝、Invoke 后置条件和无条件 UNKNOWN；启动器 **29476**、实际 PID **27908** 退出码 0，Runtime **26420**/端口 **58030** 释放。这只是本阶段入口和真实动作的兼容性验收，不代表另一个任务的 Mock 页面或视觉设计验收。

随后基于同一构建再次运行原四个 Electron 场景，全部通过；正常关窗 Runtime PID **15024**/端口 **52626**、渲染失败 Runtime PID **18028**/端口 **58580** 均释放。最终独立复查上述 7 个兼容性验收进程 PID 和 4 个端口，没有残留；检查结果保存在 `.cache/acceptance/phase-1.2-process-final.log`。`git diff --check` 通过，未暂存任何文件。

**保留的异常证据：**此前一次独立记事本验收，请求 `1e4903d5-d0d9-4d11-8e4c-d4511009429a` 读回 `eOpenPilot 验证成功`，与预期不符，系统正确返回 **FAILED / STATE_MISMATCH**，未重试该请求。根因尚未确定，不能宣称真实环境每次必定成功。后续独立夹具完整通过不会抹去该异常；设置后重新读取验证正是为了识别这种情况。

本机证据保留于已忽略的 `.cache/acceptance/`：`phase-1.2-pytest.log`、`phase-1.2-vitest.log`、`phase-1.2-desktop-final.log`、`phase-1.2-uia-final.log`、`phase-1.2-control.log`、`phase-1.2-control-product-shell.log`、`phase-1.2-desktop-product-shell.log` 与 `phase-1.2-control-mismatch.log`。日志不提交；关键结果、环境和请求 ID 已写入本记录以便跨电脑交接。

结论：**Phase 1.2 实现完成，自动化与真实 Windows 目标场景验收通过。**无已知阻断性实现问题；上述一次记事本读回异常根因待后续调查。安全桌面守卫只有单元测试证据，未实际触发 UAC 安全桌面验收；不能把安全检查实现当作真实 UAC 测试通过。

UIA provider 决定控件能力。Runtime ID 可能在控件重建后失效；跨进程控件树、提权窗口、自绘应用、异步结果、多屏缩放、Windows 注销/关机不在本轮保证范围。当前验证读取发生在原生动作返回之后，不持续等待长时间业务流程。下一阶段可基于真实应用证据讨论 TextPattern 范围与只读状态检查的扩展，不自动引入键盘、视觉或完整 Agent。
