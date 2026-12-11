# 知识笔记

长期保留能复用的解释。补充时用「概念 → 代码或官方文档 → 验证方法 → 适用边界」的顺序，实际项目状态请查[当前状态](../development/current-status.md)。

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

## Windows UI Automation：观察元素与操作模式

这是后续学习主题，OpenPilot 当前没有集成。如果开始练习，先读 [Microsoft UI Automation 概览](https://learn.microsoft.com/windows/win32/winauto/entry-uiauto-win32)，在无敏感数据的测试窗口观察元素树及 Name、AutomationId、ControlType 等属性。Control Pattern 描述控件可执行的操作；同一种控件可能支持不同模式。记录实际窗口提供哪些属性和模式，再讨论适合的定位方式。
