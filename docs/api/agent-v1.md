# Agent API v1

Phase 3.0 在原有手动任务上增加自动规划。两种模式共用 Task、授权、事件和独立验证；创建时确定由用户还是 Runtime 选择并推进步骤。

## 进程与认证

Runtime 仅绑定 `127.0.0.1`；所有 HTTP/WS 使用 Main 持有的会话 Bearer Token。Renderer 只能调用固定 Preload 方法，无端口、Token、原始请求或 WebSocket 权限。旧桌面读取路径保持兼容；旧 `/v1/desktop/control/invoke` 与 `/set-value` 对合法动作请求返回 `403 AUTHORIZATION_REQUIRED`，参数错误仍 `422`，未鉴权仍 `401`。

所有下面的接口都是 POST，前缀 `/v1/agent/`。请求含 Main 新生成的 `request_id`（规范 UUID），mutations 另含调用方为一次用户意图生成并保留的 `command_id`。同 command_id 同规范化参数返回已持久化响应；不同参数返回 `409 COMMAND_CONFLICT`。传输层不会重试动作。

```json
{"request_id":"UUID","status":"ok","data":{},"error":null}
```

错误同样返回四个字段，`status:"error"`、`data:null`、`error:{code,message}`。Main 返回本地化安全错误；不转发底层异常文本。请求最大 64 KiB、HTTP 命令等待 15 秒；超时为 `AGENT_COMMAND_PENDING`，命令可能仍运行，应查询现状，不新建副作用命令。

同参重试读取该命令的历史回执，可能是执行或核验的在途登记，也可能是已提交的结算。查看现在的状态请使用 `tasks/get`。旧完整 JSON 和新版按版本重建的响应保持相同对外结构；回执无法还原时返回 `503 STORAGE_UNAVAILABLE`，不会重新执行。详见[存储与迁移](../architecture/agent-receipts-and-rust.md)。

## 路由

表中省略通用 request_id；★ 还需要 command_id。

| 后缀 | 参数 | data |
| --- | --- | --- |
| tasks/create ★ | goal（1–4096 字符），mode（默认 `manual`）、access（默认 `confirm`）、planner_model、metadata 可选 | TaskDetail |
| tasks/get | task_id | TaskDetail |
| tasks/list | limit 可选（1–100，默认50） | `{tasks:Task[]}` |
| tasks/events | task_id，after_sequence 默认0，limit 默认100/最多100 | `{events:AgentEvent[]}` |
| tasks/pause ★ | task_id | TaskDetail |
| tasks/resume ★ | task_id | TaskDetail |
| tasks/cancel ★ | task_id | TaskDetail |
| steps/prepare ★ | task_id，tool_id，input，verification 可选 | TaskDetail |
| steps/execute ★ | task_id，step_id | TaskDetail |
| tasks/verify ★ | task_id | TaskDetail |
| tasks/recover ★ | task_id | TaskDetail |
| authorizations/list | task_id | `{authorizations:Authorization[]}` |
| authorizations/decide ★ | task_id，authorization_id，decision=`grant\|deny` | TaskDetail |
| tools/list | 无 | `{tools:ToolDefinition[]}` |

`TaskDetail={task,steps,executions,authorizations}`。详情与 task.last_sequence 在一个事务读取。字段定义见 Python `agent/contracts.py` 与 TypeScript `shared/agent-contract.ts`；未知参数拒绝，不接受 Renderer 提交状态、事件、风险等级、授权范围或执行输出。

`tools/list` 返回 Runtime 注册的完整工具目录。主进程按响应字节预算和每项工具的 ID、结构及权限字段校验，拒绝重复 ID。保留五种[可手动准备的桌面工具](#手动步骤与共用验证条件)，以及仅供自动任务使用的比对、分段阅读、引文核验和[单应用启动](#单应用启动)。

扩展目录在 ToolDefinition 上增加 `category`（中文分组）、`entry`（`manual` 手动步骤、`both` 手动及本地目标匹配、`registered` 仅登记）和 `unavailable_reason`（可用时为 null，否则为原因）。旧九项缺省时按原入口解释。目录与步骤共用固定 ID，登记项和依赖缺失项在准备授权之前返回 `TOOL_UNAVAILABLE`。不提供动态加载、脚本或任意函数调用接口。

扩展步骤沿用 `steps/prepare`、单次授权、`steps/execute`，由 Runtime 根据定义校验输入。调用方省略 verification，支持独立重复读取或计算的步骤由 Runtime 绑定 `{property:"tool_output",tool_id}`，复核比较原始输出与独立结果，变化或证据不全返回 UNKNOWN。写入只可核查产物，不能重做。手动核验仅覆盖当前步骤。扩展步骤的输入和返回值保存在本机任务记录，模型不接收这些内容。路径相对本机 OpenPilot 数据目录下的 `workspace`，拒绝绝对路径、上级目录和链接。限制见[目录](../development/agent-tool-roadmap.md)。

窗口修改与键鼠仅供手动任务，参数包含 `hwnd`、`pid`、`title` 完整窗口身份。鼠标使用物理屏幕坐标，键盘还须提供当前焦点标准 Edit 的 `edit_hwnd`。授权包含激活该窗口，执行前复核输入空闲、目标窗口、控件或落点。仅返回输入事件数的操作使用 `observe`，没有可直接完成任务的验证条件。窗口状态与位置可以重新读取。OCR 依赖 Windows 语言包及可选 WinRT 绑定。Office 转 PDF 仅使用固定安装位置的 LibreOffice 和临时独立配置。

## 桌面选择

默认在本机当前 Windows 桌面执行。明确要求隔离时需使用 Windows 子会话，当前尚未接入。创建任务时，Runtime 先从原始目标识别隔离要求，例如「在独立桌面打开钉钉」「后台帮我打开记事本」「不要影响我本机这个桌面的操作」。命中时，`tasks/create` 仍返回任务记录，但 `task.status="FAILED"`、`task.error.code="DESKTOP_ISOLATION_UNAVAILABLE"`；没有模型规划、步骤、授权或桌面操作，不会回落到当前桌面。手动、自动及完全访问均适用。识别依赖固定措辞，不能覆盖所有自然语言表达。

## 自动任务

API 省略 `mode` 时仍为手动。首页读取到规划角色或默认渠道时预选「自动」，可切换为「手动」；没有分配时使用手动。自动创建示例（`POST /v1/agent/tasks/create`）：

```json
{
  "request_id": "fed76f46-4ad5-41da-8d01-6b8251299829",
  "command_id": "39ea66b5-de77-4dad-9eb1-639aaefb011a",
  "goal": "把记事本 OpenPilot-test.txt 的正文替换为「测试完成」",
  "mode": "auto",
  "access": "confirm",
  "planner_model": {
    "channel_id": "0a1b7cd4-8ae6-4a9a-b975-f4246876d2c1",
    "model_id": "example-model",
    "channel_updated_at": "2026-12-15T02:00:00.123456Z"
  }
}
```

仅 `mode:"auto"` 可选 `access:"full"` 或指定 `planner_model`。示例渠道、型号和版本需换成实际值：原样使用渠道的 `id` 和 `updated_at`，型号须为已配置的 ID 或该版本渠道最近成功列出的 ID。创建阶段选择失效返回 `409 PLANNER_SELECTION_INVALID`，需重新读取并选择。不能指定服务地址、凭据或额外属性。

`metadata` 中的 `agent_mode`、`agent_access` 和 `planner_model` 由 Runtime 保留。自动任务存储 `agent_mode:"auto"`，完全访问另存 `agent_access:"full"`，显式型号存入 `planner_model`。通过桌面选择检查后，自动创建返回 `PLANNING` 快照；通过 `tasks/get` 或任务事件跟进，创建或授权请求成功都不表示操作已完成。

1. 单应用指令精确命中时由本地处理。需要模型规划时，每轮检查显式选择的渠道版本及能力，失效即停止规划，不回落到其他渠道。省略时按规划角色 → 默认渠道选择。要求文本和严格 JSON 能力。每轮规划只准备一个固定工具；有观察计划或连续填写清单时，Runtime 可在本地决定下一步。典型路径为 `desktop.windows.list` → `desktop.inspect` → `desktop.control.capabilities` → 一次 SetValue 或 Invoke。只读工具按 LOW 自动授权。没有固定总步数；规划器按已有观察决定下一步，重复查询或重复读取同一片段会触发 `PLANNER_NO_PROGRESS`。
2. 模型看到的窗口和控件引用如 `w1`、`c3`，由 Runtime 在本地映射到 HWND、PID 和 Runtime ID。**操作确认前**，所选模型服务（包括远程渠道）可能多次收到目标、历史标题查询、窗口标题（含非目标窗口）、控件名称、类型、AutomationId、ClassName、启用状态、可用操作和当前值。密码或截断值的 `current_value` 为 `null`；单独读取的原文片段会存入本地任务记录并随之后的规划请求发送。手动任务不发规划请求。
3. 打开应用、SetValue 和 Invoke 默认进入 `AWAITING_CONFIRMATION`。「确认并执行」提交 `authorizations/decide` 的 `grant`。完全访问由 Runtime 为本任务可验证的操作发放单次授权。两种权限均消费精确授权并独立回读。自动任务不接受外部 `steps/prepare`、`steps/execute`、`tasks/verify`，仍可暂停、继续、取消和显式只读恢复。
4. 在实际操作控件前，UIA 线程重新读取验证属性，与最近一次匹配的能力查询比对。原值变化或已经达到目标时报告 `PRECONDITION_CHANGED`，无法核对时报告 `PRECONDITION_UNAVAILABLE`；两者均为 `executed: false`。该检查与后续操作不是原子事务。
5. 规划失败查看 `agent.planning.failed` 和 `task.error.code`，如 `PLANNER_UNAVAILABLE`、`PLANNER_INVALID_RESPONSE`、`PLANNER_NO_PROGRESS`、`PLANNER_STOPPED` 或 `TASK_HISTORY_LIMIT`。若规划期间版本未变，但任务内容、步骤、执行或授权记录已改变，准备步骤时拒绝旧决定，报 `PLANNER_HISTORY_CHANGED`。暂停或取消导致版本变化时仍丢弃迟到决定，不覆盖新状态。规划器会按空间省略部分窗口和控件；必要观察和目标仍超出 65,536 个字符的 JSON 容量时，在调用模型前返回 `PLANNER_CONTEXT_LIMIT`。模型选择停止、重复读取或工具返回成功均不能作为任务完成证据。

两种模式的 `COMPLETED` 都要求 `task.result.verification_status="VERIFIED"` 且 `task.result.evidence.fresh=true`。实际回读值见 `task.result.evidence.observed`，验证条件见 `task.result.acceptance_condition`。单步动作的 `task.result.mode` 为 `auto_step_condition` 或 `manual_step_condition`。验证只覆盖声明的条件，不证明文件已保存或任意自然语言目标全部达成。

### 单应用启动

用原有 `tasks/create` 提交 `{"mode":"auto","goal":"打开钉钉","access":"confirm"}`（省略两个通用 UUID）。Runtime 仅在整句匹配打开或启动一个支持的应用时将 `desktop.app.open` 作为首步，不请求规划模型。每次尝试都单独授权，只有[启动前被拦截并暂停](#桌面输入让路)后显式继续才可能生成新步骤。首页使用自动模式仍需选择可用模型；API 可省略 `planner_model`，显式选择时仍校验渠道。手动准备此工具返回 `403 TOOL_BLOCKED`。没有通用启动接口，不接受路径、命令、文件或附加参数。

- 步骤输入为 `{"app_id":"dingtalk","timeout_ms":4000}`。仅支持钉钉 `dingtalk`、记事本 `notepad` 和计算器 `calculator`。风险为 `HIGH`，独立验证条件为 `{"property":"app_window","app_id":"dingtalk"}`。
- 先按可执行文件或应用包身份查找可见窗口；钉钉还校验安装位置及签名。已有窗口就复用，否则只尝试启动一次。找不到可信安装返回 `APP_NOT_AVAILABLE`。创建进程前复核任务、授权、桌面输入及本次 4 秒时限，过时拒绝启动。已进入系统调用后超时只结束等待。
- 启动后在 2.8 秒观察期内未确认窗口，执行结果为 `UNKNOWN / APP_OPEN_UNKNOWN`。成功观测后再独立读取，应用、窗口句柄和 PID 必须一致。例如 `task.result.evidence` 为 `{"fresh":true,"property":"app_window","observed":{"app_id":"dingtalk","hwnd":8,"pid":9}}`。只证明该应用窗口可见，不保证新开进程、置顶、已登录或业务就绪。
- `app_window` 的 `hwnd` 和 `pid` 属于同一个应用窗口。Windows 计算器由系统 `ApplicationFrameHost.exe` 托管时，每次观察均检查可见宿主、直接子窗口及计算器进程的包身份，记录计算器子窗口的句柄和所属进程。该证据仅用于应用启动核验，控件发现仍通过窗口列表取得顶层窗口。
- 窗口身份变化时返回 `UNKNOWN / APP_WINDOW_CHANGED`。「重新核查」只读原执行所记录的窗口身份，不重复启动。没有成功观测记录时无法自动复核（`APP_WINDOW_UNCONFIRMED`），请手动查看桌面。

### 本地观察计划

仍只提交自动任务目标。首个列窗步骤可带 `observation_plan`，旧记录允许缺省。以下为模型首轮输出示例，不能作为外部步骤或授权提交：

```json
{"tool":"desktop.windows.list","title":"分拣单","field_plan":null,"observation_plan":{"kind":"read","titles":["分拣单（1）","分拣单（2）"],"control":null,"start":0}}
```

- 两种计划互斥。标题按目标顺序列出，不能重复；标题和非空控件标签须逐字出现在目标中，1–256 码点，无首尾空白或控制字符。列窗条件为所有标题共有的子串或 `null`。实际选窗要求完整标题精确且唯一。无标签时只接受唯一 EditControl 或 DocumentControl，否则按名称或 AutomationId 唯一匹配。
- `compare` 绑定两个窗口，`start:null`。本地按计划顺序取两份来源、比对、独立复核。`read` 绑定一到两个窗口，`start:0` 读末尾，1–65,536 从指定位置开始。模型收到目标、来源标题和片段，可补读或提出引文。两种计划即使完全访问也不允许写入。
- `locate` 要求一个窗口及非空控件标签，`start:null`。第二轮只允许 `{"tool":"replace","value":"成都"}` 这样的字面替换，或 `{"tool":"stop","value":null}`。值须非空且出自目标；Runtime 固定控件并生成普通 SetValue，沿用精确授权与独立核验。不能追加 Invoke 或继续写。
- 成功观察后暂停再恢复，最近观察标记 `view_expired:true`，重新列窗、读控件及文稿。已绑定的身份和已读文稿摘要仍须一致。中途换计划或跨范围操作会被拒绝；未选计划的任务仍可逐步规划。

### 多字段连续写入

沿用 `tasks/create`，例如 `mode:"auto"`、`goal:"把表单的城市改为成都，区域改为青羊区"`。只适用于同一张表中多个不同控件的无条件替换，各项必须能读回完整 Value。每次替换独立授权、核验并产生步骤事件，默认每次等待确认；拒绝后续操作不会撤销已写内容。

- 首次列窗时，模型返回 `field_plan:[{"field":"城市","value":"成都"},{"field":"区域","value":"青羊区"}]`，后续不可重提。清单仅保存在首个 `TaskStep`；至少两项、字段名非空白且不重复，字段名及非空值均须逐字出现在目标中，单值最多 1,024 个码点。
- 当整个目标符合 `城市=成都；区域=青羊区` 格式（字段满足 Python `str.isidentifier()`，中英文分号分隔，等号后保留原文，整条目标首尾空白由创建入口去除），Runtime 要求顺序、数量、字段和值逐项一致。其他自然语言目标依赖模型首次提取，无法保证完整或配对正确。清单一经接受，跳项、改值、提前结束写入或追加项目会触发 `PLANNER_PLAN_MISMATCH`；重复写入同一控件触发 `PLANNER_NO_PROGRESS`。
- 本地推进要求初次列窗结果完整且只有一个窗口，并满足以下任一条件：标题与查询精确匹配（忽略大小写）；目标为纯键值清单且未按标题过滤。正常路径全程只请求一次模型。未找到、仅部分匹配或有多个候选时可再请模型筛选。绑定后按 HWND、PID、标题复核；身份变化、同名无法区分、控件树不完整或字段冲突时停止，不自动换窗。
- 中间写入的 `continue_after_verify=true`。独立读回通过后，证据存入该步 `verified_evidence`。本地推进无需发送工作记忆。若再次请求模型，请求仍含完整 `goal` 和 `working_memory`，例如 `{"mode":"fields","verified":[{"field":"城市","evidence":"e1"}],"pending":[{"field":"区域","value":"青羊区"}]}`。`e1` 只在本任务内映射到已核验步骤，不能定位控件。无清单时工作记忆仅标明 `unplanned` 或 `reading`。
- 清单任务在成功观察后暂停再继续，最近观察步骤带 `view_expired:true`，保留历史但重新列窗。待授权写入继续绑定原操作，执行前复查字段身份和原值。上述字段由 Runtime 维护，不能通过 `tasks/create` 或 `steps/prepare` 注入。旧记录可缺省 `field_plan` 和 `view_expired`。
- 完成时 `task.result.mode="auto_value_sequence"`，`checks` 按写入顺序列出每项 `{step_id,evidence}`。各项 `evidence` 含 `target`、`control`、`property:"value"`、`expected`、`observed` 和 `fresh:true`。顶层 `evidence` 对应最后一次写入。整组复核不符时，`acceptance_condition` 和可用证据对应实际失败字段。
- 以 `task.status` 判断任务是否完成。中间步骤单项通过、暂停或只读恢复均可能返回 `auto_step_condition`；此时没有整组完成证据。详见[工具与复核规则](../architecture/agent-tools.md#多字段写入)。

### 双窗口只读比对

自动任务示例目标：「比较文稿 A 和文稿 B 的正文，指出第一处差异并引用原文」。模型逐个检查窗口及文字控件能力，获得跨窗口保留的 `sources`（引用、标题、类型、名称）。选择 `desktop.control.compare-values` 时 `control` 和 `verify_control` 分别为两个不同窗口的来源引用，如 `s1` 和 `s2`，其余决策字段为 null。引用仅限本次比对，不能用于写入。没有新增 HTTP 入口；手动准备此步骤返回 `403 TOOL_BLOCKED`。

Runtime 从任务记录绑定 `left`、`right`（各含 `target:{hwnd,pid}`、`control:{runtime_id}`、`title`）和 `timeout_ms`。验收条件为 `{property:"compare_values",left,right}`。第二次独立读取确认结果及两份原文指纹一致后，`result.mode` 为 `auto_value_comparison`。以下为简短示例的 `result.evidence`：

```json
{"fresh":true,"property":"compare_values","observed":{
  "equal":false,"first_difference":4,"single_change":true,
  "left":{"title":"文稿 A","length":5,"quote_start":1,"quote":"杭州市东区"},
  "right":{"title":"文稿 B","length":5,"quote_start":1,"quote":"杭州市西区"}
}}
```

位置从 1 起按 Unicode 码点计，不转换换行或空白。相同时 `first_difference=null`；`single_change` 只表示一次单字符替换、插入或删除。首次读取不完整、超过上限、标题变化对应 `COMPARISON_UNAVAILABLE`、`COMPARISON_TOO_LONG`、`COMPARISON_TARGET_CHANGED`。复核时内容变更为 `UNKNOWN / COMPARISON_CHANGED`，重新核查仍对照原基线，如需比较新内容请新建任务。

Windows 交互桌面中先保存并关闭已有记事本，再执行 `npm.cmd run test:loop`。它使用真实 Electron、Runtime、记事本和本机模拟规划渠道，检查自动任务的确认、执行、回读和事件，见 [README 测试说明](../../README.md#自动化测试)。

### 分段阅读与引文核验

通过现有 `tasks/create` 提交 `mode:"auto"` 与目标，例如「请根据两份分拣单的末尾回答东区分拣码，并引用原文」。以下工具只允许自动任务使用已观察到的来源。手动 `steps/prepare` 返回 `403 TOOL_BLOCKED`。无新增 HTTP 路由，模型不能直接提交窗口句柄、摘要或断言任务完成。

1. 模型检测非密码文本控件的能力，获得来源引用 `s1` 等。选择 `desktop.control.read-text`，用 `control:"s1"` 和 `start:0` 读末尾，或从指定的第 1 个及之后的码点开始。每段最多 1,024 个 Unicode 码点，保留原始换行。每份全文最多 65,536 个码点；只有 ValuePattern 时，4,095 个 UTF-16 码元起拒绝。最多两份来源。按需读取新片段，证据足够时引用；不向模型提示剩余步数。首次分段读取后不能转入写入或固定比对。
2. Runtime 绑定 `{source,start,digest,timeout_ms}`。`source` 含目标、控件和标题；首次 `digest:null`，后续绑定首次全文 UTF-8 的 SHA-256。工具返回 `{length,start,text,digest}`。模型只从 `segments` 获得 `{ref,source,start,length,text}`，如 `r1` 对应 `s1` 的一个片段。`length` 是全文长度，返回的位置从 1 起。规划观察 JSON 上限 65,536 个字符，优先保留完整片段，窗口或控件行不足时标明截断。
3. 模型选择 `desktop.control.quote-text`，用 `control:"r1"` 指向已读片段，`quote` 必须在该片段中恰好出现一次（最多 256 码点），`answer` 最多 512 码点，两者均不能为空白。所有决策字段必填，不使用的字段填 `null`。Runtime 计算绝对位置，绑定 `{sources,source_index,quote_start,quote,answer,timeout_ms}`；`sources` 按首次阅读顺序记录 `{source,digest}`，`source_index` 从 0 起。验证条件只含 `property:"quote_text"`、来源列表、索引、位置和引文。
4. 执行和独立复核各重读所有已分段读取的原文，包括未被引用的一份。正文变化为 `TEXT_CHANGED`，首次执行失败为 `FAILED`，复核失败为 `UNKNOWN`；越界或原文不符可返回 `TEXT_RANGE_INVALID`、`TEXT_QUOTE_INVALID`。超时仅停止等待，晚到结果不自动完成。跨窗口读取不具备原子性。模型草拟的回答可存在步骤输入中，只有通过独立复核并完成后才发布到 `task.result.answer`；验证针对引文，不保证回答的语义正确。

以下是隔离样例的 `task.result` 节选（省略 `acceptance_condition`）：

```json
{"mode":"auto_text_answer","verification_status":"VERIFIED","answer":"E-36",
 "evidence":{"fresh":true,"property":"quote_text","observed":{
   "title":"分拣单（2）","length":6157,"quote_start":6148,"quote":"东区分拣码：E-36"
 }}}
```

## 手动步骤与共用验证条件

`steps/prepare` 输入复用现有 UIA Schema，移除外部 request_id；timeout_ms 50–10000，默认4000。工具 ID：`desktop.windows.list`、`desktop.inspect`、`desktop.control.capabilities`、`desktop.control.invoke`、`desktop.control.set-value`。后者沿用既有路径命名。准备不执行。

SetValue 自动声明独立的完整 Value 等值条件；Invoke 可显式提供如下最终条件：

```json
{"target":{"hwnd":123,"pid":456},"control":{"runtime_id":[42,1]},"property":"value","expected":"指定文本"}
```

仅支持 `value`（字符串）或 `is_enabled`（布尔），必须是同一窗口。独立验证会再次调用 capabilities，拒绝截断值、密码控件及不确定结果。原生 Invoke 的 Name/Toggle 等工具内置验证仍可保留，但不能作为本阶段独立最终验收条件。没有最终条件的动作不会完成 Task。

所有副作用按 HIGH 请求五分钟、绑定 task/step/tool/全部规范参数/验证条件的单次授权。LOW 只读步骤由后端生成同样准确的单次策略授权。execute 在后端事务中重新校验并消费授权；决定接口只能对已有授权 grant/deny，不能扩大范围。工具成功进入 VERIFYING；独立 verify 通过才完成声明的手动条件，并不表示理解了任意自然语言目标。

## WebSocket

仍为鉴权 `/ws`，第一条仍是 `runtime.ready` 协议1。原 Supervisor 连接保持原生命周期；另一个 Main TaskEventClient 管理任务流。

客户端仅支持：

```json
{"type":"task.subscribe","task_id":"UUID","after_sequence":0}
{"type":"task.unsubscribe","task_id":"UUID"}
```

每连接最多8个任务，cursor 不得超出当前持久化序号；不认识的命令/伪造事件以1008关闭。服务端发送：

```json
{"type":"task.event","event":{"event_id":"UUID","task_id":"UUID","sequence":1,"type":"task.created","timestamp":"ISO UTC","source":"runtime","data":{"status":"CREATED"},"correlation_id":"UUID或null"}}
```

发送端每约100 ms 检查已提交记录，按 task/sequence 补取，每批100；没有无界内存事件队列。慢连接发送等待最多5秒，失败关闭并由 Main 有界退避重连。Main 校验形状、任务范围、重复和连续 sequence；出现缺口从最后已交付序号重新订阅。仅订阅可重连，执行命令不会重发。HTTP events 与 WS 共享持久化来源，推送失败不改动事件记录。

## 桌面输入让路

Windows 下的确认模式和完全访问均适用。Runtime 仅在内存中比较当前会话的最后输入时间标记，不记录按键内容、鼠标坐标或该标记。键盘、鼠标和滚轮等输入都可能触发暂停。

1. **自动规划中**：创建、批准或继续时记录本轮输入标记。模型规划前后以及等待期间（约每 100 毫秒）检查变化，命中则暂停并丢弃迟到的规划结果，已发出的模型请求可能仍在运行。已确定的只读比对、阅读计划及分段阅读后的规划不轮询；只读工具不等待桌面空闲。
2. **提交前**：打开应用、SetValue、Invoke 若在最近 750 毫秒内有输入，只等一次剩余时间加 20 毫秒，给批准或继续的点击留出时间。之后复核任务版本和授权；若输入变化或仍不空闲，进入 `PAUSED`，`task.error.code` 为 `DESKTOP_IN_USE`；无法采样为 `DESKTOP_INPUT_UNAVAILABLE`。此时步骤仍为 `PREPARED`，未创建执行记录，未消耗或延长授权。
3. **继续**：输入停止后，自动模式点「继续执行」，手动模式点「继续任务」并核对目标，再点「执行已授权步骤」。原授权过期须重新发起；重复相同命令 ID 只取回原回执。
4. **已提交、尚未发出系统调用**：紧邻调用再查当前桌面和输入。输入变化为 `DESKTOP_INPUT_CHANGED`，采样失败为 `DESKTOP_INPUT_UNAVAILABLE`，UIA 操作无法确认已关闭自动聚焦为 `UIA_FOCUS_UNAVAILABLE`。这些拒绝有失败记录（`executed: false`），授权已消耗，不自动重试。已调用但结果不明仍按 `UNKNOWN` 处理。

单应用启动在检查安装位置等阶段也能收到暂停或取消请求。只有本次执行明确为 `FAILED`、`executed: false` 且 `work_may_continue: false` 时，才有未启动的证据。因暂停或输入检查被拦截后，任务进入 `PAUSED`；显式继续会为同一应用创建新步骤和新授权，确认模式须再次批准，完全访问按策略重新授权。若请求的是取消，确认未启动后转 `CANCELLED`。若已观测到应用窗口，暂停后继续只独立核验窗口；结果不明时保留 `UNKNOWN`，不重放启动。

静默时间不能判断输入法是否在组词。最后一次采样与调用之间仍有间隙，目标应用也能主动打开窗口；这套检查不能提供桌面隔离。

## 恢复和限制

进程级数据库伴随锁的持有者才能执行和进行启动恢复；观察 Runtime 可读历史。进程重启后所有非终态明确标记 UNKNOWN/recovery_required、旧未用授权撤销，未决执行标记 UNKNOWN；没有自动调用。recover 必须有原执行及已声明可独立读取的条件；无步骤或无执行证据的历史需取消并新建任务。

一个任务同时只允许一个未结束步骤。自动规划前及准备步骤前，已存详情达到 1 MiB 返回 `TASK_HISTORY_LIMIT`。单工具结果上限 1 MiB。超大结果转 UNKNOWN 并明确错误，不保存截断正文作为证据。UIA 仍全 Runtime 单 COM 作业且不排队。暂停/取消不能停止已提交原生调用，可能进入 UNKNOWN 并保留意图。迟到结果仅补证据；继续需明确只读恢复。数据库记录可能包含用户输入及 UIA 文本，它不是凭据库；不要把密钥作为目标、metadata 或控件测试文本输入。

完整语义见[状态机](../architecture/task-state-machine.md)、[事件](../architecture/agent-events.md)、[工具](../architecture/agent-tools.md)、[授权](../architecture/agent-authorization.md)。
