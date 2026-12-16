# 知识笔记

长期保留能复用的解释。补充时用「概念 → 代码或官方文档 → 验证方法 → 适用边界」的顺序，实际项目状态请查[当前状态](../development/current-status.md)。

## 输入让路和桌面隔离有什么区别

2026-12-16：「打开钉钉」默认用当前桌面。Runtime 只比较最近输入的时间标记，不读取键入内容。若用户在等待模型或即将操作时接手，任务可暂停；系统已接收的启动请求仍可能弹窗。所以「打开钉钉，不要影响我」要求另一个 Windows 子会话，不能靠等待用户空闲满足。当前仅识别部分明确说法，命中但无法隔离就停止。

「继续」也取决于证据。若上次已消耗授权，但在发起启动前明确被拦截且没有工作仍在继续，需要新步骤和新授权；已发出并有窗口记录就只核验同一个窗口；无法确认就不重试。退出 OpenPilot 时也要区分 Runtime 和它帮用户打开的应用，强停整棵进程树可能误关用户窗口。见[路由与恢复用例](../../runtime/tests/test_agent_foreground.py)、[进程回收用例](../../tests/runtime-supervisor.test.ts)及 [AG-21 记录](../development/development-log.md#ag-21-当前桌面与输入让路)。

## 为什么看到正确的值还不能确认成功

2026-12-16：目标是「在配送表单把城市改为成都」。模型先明确窗口和字段，Runtime 根据实际观察逐步找到唯一目标，模型再只决定是否替换及新值。等待批准时用户可能切了记录。即使 Runtime ID、原值和字段名相同，标题或控件类型变化也应阻止写入；写后再发现变化只能说结果未知。

另一种情况是写入被明确拒绝，用户随后手工填了「成都」。读回只能证明现在的值，无法证明这次写入成功。恢复要核对原执行记录，不能把已失败的写入改判成功。可运行[隔离用例](../../runtime/tests/test_agent_observation_plan.py)，分别在写前、写后更换标题或控件类型，以及在失败后手改目标值。全部标识相同时仍可能无法识别换记录。证据见 [AG-19](../development/development-log.md#ag-19-本地观察计划)。

## 命令重试为什么需要当时的结果

2026-12-16：同一份授权，批准时是 `GRANTED`，执行后是 `CONSUMED`。重试批准命令应得到前者，刷新任务应看到后者。保留历史版本可以兼顾两种读取，不必每次复制整套历史。换语言不会消除重复数据。参见[实验、代码和 Rust 选型](../architecture/agent-receipts-and-rust.md)。

### 怎么判断“占用太大”

2026-12-16：先分清压的是哪种资源。SQLite 活跃页含表和索引；整库逻辑页还包括其他表和可复用的空闲页。WAL 可能包含同一页的多个版本。进程的私有提交量和实际驻留的工作集又是两个口径。用[长任务脚本](../../scripts/benchmark-agent-commands.py)看回执写入，用[同页对照](../../scripts/desktop-bench/compare.ps1)看整棵进程树。96 步回执页减少约 97%，不能说程序少用 97% 内存。

### Rust 读取如何隔离卡死

调用者不再等、子进程退出、第三方应用停止处理是三个不同事实。用[阻塞进程测试](../../runtime/tests/test_native_uia.py)验证等待超时后仍拒绝重入、看门狗和 Runtime 崩溃后的进程回收。隔离来自子进程和 Windows Job Object，换编程语言本身不会带来这种保证。

### 少读一次历史，会不会误用旧授权

2026-12-16：准备好一步时，控制器已经返回当时的任务详情。循环可以直接拿它判断下一步，但不能凭它执行。例如准备完成后用户点了暂停，旧决定携带的版本号就过期了。执行前在事务里核对当前版本、授权范围和有效期；再次唤醒时重新读取。这样能少做整份历史的拼装，又能拒绝过期操作。

看[决策内核对照](../architecture/agent-core-rust.md)时区分两件事：减少重复做的工作，以及加快某一小段代码。Rust 只判断状态，跨语言还要编码并核对结果。若主要耗时在拼装历史，换掉几条条件判断对整项任务帮助很小。

### 缓存如何避免读到旧状态

2026-12-16：任务版本相同，子记录不一定相同。事务可能回滚，另一连接也可能改过记录。[AG-15](../architecture/agent-history-reads.md)仍取数据库里的原文，只在表和原文都一致时复用上次校验后的字符串。需要对象时解码一份新的，调用方改了嵌套字段也不会污染下次读取。试着看[回滚和同版本修改测试](../../runtime/tests/test_agent_history_reads.py)：最新详情跟着数据库走，旧命令重试跟着当时的回执走。

按需展开也有代价：如果每个字段都倒着遍历同一份延迟解析的历史，就会反复解码。整组核验时把共同的执行记录展开一次，再分别检查各字段的证据。测量要分别看原文读取、未命中校验和业务展开，单看完整详情函数被调用几次会漏算。

### 为什么越做越慢

2026-12-16：假设第 1 步前没有历史，第 96 步前有 95 步历史。每次规划和接受决定都从头回放，累计就是 `2 × (0 + 1 + … + 95) = 9,120` 步。最后一次写入直接核验，所以只要历史连续、未被修改，[增量工作记忆](../architecture/agent-incremental-memory.md)只需处理 95 步。拿等长的前后两段比较，才能看出同样的工作有没有越做越慢。

试着看[同版本修改测试](../../runtime/tests/test_agent_incremental_memory.py)：规划前已有的变化应进入新提示；规划期间发生变化则要丢弃旧决定。已核验的字段可以记住，窗口、控件和授权必须按当前状态检查。复用一棵已读树的解析结果，不等于可以少做一次应有的桌面观察。

### 为什么已有清单，填三个字段还要问模型 12 次

2026-12-16：[AG-17](../development/development-log.md#ag-17-真实模型与合成桌面)的自然语言填表用时 61.328 秒，12 次模型请求合计 61.201 秒，包含传输和服务等待。合成桌面没有真实 UIA 和人工等待成本。这里要区分「请求次数多」和「单次请求慢」，也要与历史回放成本分开。

[规划器](../../runtime/openpilot_runtime/agent/planner.py)以前首次已列好三个字段，但[循环](../../runtime/openpilot_runtime/agent/loop.py)仍逐个询问用什么工具。每项都要找窗口、读控件树、查能否写入、写入。三个字段就是 12 个工具步骤。独立读回在本地完成。

[AG-18 对照](../development/development-log.md#ag-18-连续填写一次规划)：模型先列出「城市、区域、备注」。写完城市后，哪怕区域输入框换了位置，Runtime 也能重读控件树，按名称或 AutomationId 找到它。每步都有本地反馈，只有初次选窗不确定时才可能再问模型。窗口身份改变或字段重名时停止，写入结果未知时不重复写。这个例子仍执行 12 步，只请求 1 次模型，真实模型报告的总 token 从 20,796 降到 1,635。桌面为合成表单，其他类型任务仍逐步规划。

### Codex 的 Computer Use 是每点一下都要问模型吗

2026-12-16：区分用户任务、模型推理、工具调用和桌面动作。[Codex 的 Agent 循环](https://openai.com/index/unrolling-the-codex-agent-loop/)会把工具结果带入下一轮推理。Windows 插件可以读控件树或看截图；依赖当下界面的操作要及时重新观察，例如选择城市后再看区县列表。[公开 API](https://developers.openai.com/api/docs/guides/tools-computer-use)支持一次返回多个有序动作，但不能据此推断桌面插件每次推理执行几个动作。

在 OpenPilot 里，分别统计模型请求、控件观察、写入和独立读回。用「换城市后区县列表重排」验证：是否重新定位了区县？若仍唯一匹配，是否需要再次询问模型？实时向界面报告进度和请模型做决定是两件事。

## Electron：把系统能力留在主进程

[主进程](../../src/main/index.ts)创建 `BrowserWindow`，负责 Python 生命周期和 IPC 校验。[预加载](../../src/preload/index.ts)用 `contextBridge` 暴露两项固定操作：查询快照、订阅更新。窗口开启隔离与沙箱，关闭 Node 集成，因此 React 只得到状态和经过封装的调用能力。验证时可读桌面验收脚本的[隔离与连接断言](../../scripts/smoke-desktop.mjs)。

## React：查询快照补历史，订阅收更新

[渲染端](../../src/renderer/src.tsx)先订阅，再查询当前状态。若较新的通知先到，后到的旧快照会被 `revision` 比较挡住；Effect 清理会退订，并阻止尚未返回的旧请求继续更新状态。这是本项目处理 IPC 顺序不确定的具体例子。

## TypeScript：内部类型不能验证外部 JSON

[`RuntimeSnapshot`](../../src/shared/runtime-contract.ts)约束进程内部约定，编译后不会自动检查外部数据。[传输层](../../src/main/runtime-transport.ts)先把 JSON 当作 `unknown`，核对消息类型、协议版本、端口、PID 或时间戳后才用。练习时对照 Vitest 中合法与不合法消息的断言。

## Python：管道也承载生命周期

[Python 入口](../../runtime/openpilot_runtime/__main__.py)用 stdin 收启动资料，用 stdout 回报 `runtime.listening`，日志写 stderr。正常关闭时桌面关闭 stdin，Runtime 监视到 EOF 后请求 Uvicorn 停机。Windows 上 venv 启动器和实际解释器可能是两个进程，判断清理成功需核对实际 PID 和监听端口。

## FastAPI：HTTP 探活与 WebSocket 就绪信号

[`SessionAuth` 和接口](../../runtime/openpilot_runtime/app.py)统一校验请求和 WebSocket 握手；HTTP 认证失败是 401，WebSocket 在升级前被拒绝。认证成功后，HTTP 给出一次健康结果，WebSocket 发送 `runtime.ready`。主进程收到兼容的就绪消息才标记已连接。127.0.0.1 限制网络范围，仍需认证以区分本机上的其他进程。

## Agent：为什么不按步数判断进展

每次读到一段新文本，可能离答案更近；反复要求读取同一段，即使只做两次也可能已经卡住。[顺序阅读对照](../development/development-log.md#长任务取消固定步数上限)中，第 11 次决策既可以引用证据结束任务，也可能是一次无效重读。分开判断三件事：有没有新信息、资源是否够用、结果能否独立核实。

## Windows UI Automation：观察元素与操作模式

OpenPilot 已接入 [Windows UI Automation](../../runtime/openpilot_runtime/windows_uia.py)。Runtime 按窗口和控件身份寻找目标，不要求窗口在最前面，但会排除隐藏或最小化的窗口。读取、比对文稿时通常可以切换到其他应用工作。

**为什么鼠标没动，打字仍可能受影响？** 填写用 `SetValue` 设置整个字段，触发按钮用 `Invoke`，都无需模拟键鼠。但 [微软的 AutoSetFocus 文档](https://learn.microsoft.com/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomation2-get_autosetfocus)说明，UIA 默认会在这两类调用前尝试设置焦点。[新客户端](../../runtime/openpilot_runtime/uia_client.py)显式关闭自动聚焦并读回确认，做不到时只读。应用仍可能自己弹窗或切换焦点。「完全访问」决定是否逐次询问，不提供桌面隔离。

2026-12-16 [AG-20](../development/development-log.md#ag-20-桌面输入让路)：本机无窗探针确认新客户端设置从 1 变为 0，未验证应用实际焦点。短暂停手不代表已经结束拼音输入；最后一次采样后仍可能有新输入。因此不要同时编辑目标字段，也不能据此推断[记事本读回偏差](../development/development-log.md#p1-03-记事本短时读回偏差)的原因。

### 子会话检测为何不能只看一个数字

2026-12-16 [ISO-01/02 本机实测](../development/development-log.md#iso-01-与-iso-02-独立桌面探测)：[WTSGetChildSessionId](https://learn.microsoft.com/windows/win32/api/wtsapi32/nf-wtsapi32-wtsgetchildsessionid) 返回 FALSE，错误 1168，同时把输出改为 `0xFFFFFFFF`。只看输出会误判为已确认没有子会话。先看函数是否成功；失败保留错误，只有本机已启用、1168 且确实写回该值时才独立枚举。未见其他会话只说明当前可见范围，不能证明没有其他拥有者。其他机器需重测。见[分类和反例](../../native/session-host/src/environment.rs)。

验证要分层：[子会话模式](https://learn.microsoft.com/windows/win32/termserv/child-sessions)读回成功，只证明控件接受设置；客户端连接且观察到新的子会话 ID，仍要看预览是否正常。之后要由子会话内的 Worker 证明自己的会话身份，最后才测键盘焦点与并行操作。断开客户端和注销会话也要分开验证。

[ISO-03 实测](../development/development-log.md#iso-03-本机子会话试连)中，`IDispatch::Invoke` 的 `0x80020009` 只是外层异常，`EXCEPINFO.scode` 才给出控件的 `0x80070057`。即使 `Connect` 返回成功，也可能只读到连接中（2），用户取消后直接回到断开（0）。轮询超时只有在线程重新获得控制权时才能检查；独立进程的看门狗能限制宿主存活时间，不能证明子会话已回收。

对照本次进程和时间查看[断开原因](https://learn.microsoft.com/windows/win32/termserv/imstscaxevents-ondisconnected)：1 表示本地断开，2055 表示登录失败，均不能单独判断用户做了什么。排查交互提示时先核对子会话启用时间是否晚于父会话登录、登录方式和已有策略。[微软画中画说明](https://learn.microsoft.com/power-automate/desktop-flows/run-desktop-flows-pip)列出的限制仅供排查，不能据此断定本机根因。

[静默与交互登录对照](../development/development-log.md#iso-03-静默与交互登录对照)：[AllowPromptingForCredentials](https://learn.microsoft.com/windows/win32/termserv/imsrdpclientnonscriptable5-allowpromptingforcredentials) 设为假只限制控件请求凭据，不提供登录身份。设置完成后读回，未写回、类型值异常或调用失败都要停止。静默试连时前台没变化，但 Windows 仍报 2055。查事件用同一次的时间和宿主 PID；时间接近、进程不同的记录只能作线索。区分登录报错时刻、宿主退出时刻和事后 WTS 状态。

[GetLastInputInfo](https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-getlastinputinfo) 的范围是调用者所在会话。后续若仅迁移 UIA，仍在主桌面做[输入预检](../../runtime/openpilot_runtime/agent/controller.py)，会拿主桌面的输入时间跟子会话的[临调用检查](../../runtime/openpilot_runtime/windows_uia.py)比较。应让同一个 Worker 负责两次采样和读回。这是接入要求，尚未在子会话运行。

### 为什么暂停后还不能马上继续

暂停阻止下一步，不能撤回已经交给控件的读取。2026-12-16 [窗口替换测试](../../runtime/tests/test_agent_sequence.py)在列窗和检查控件时只等 `PAUSED` 就换窗口并恢复，遇到 `RECOVERY_REQUIRED`。测试若要模拟原观察完成后才更换窗口，应先有界等待 `active_execution_id` 和 `active_verification_id` 都清空，再断言原步骤成功及任务仍暂停，最后替换并验证没有写入。三个读取阶段的用例均已通过。实际结果未知时还需执行恢复核查，不能仅凭这两个字段为空就重试。
