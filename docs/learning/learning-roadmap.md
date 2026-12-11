# OpenPilot 学习路线

当前建议从 **L01：换机启动与定位入口** 开始。Phase 1.1 已有可复现的控件发现练习。每项按「读源码 → 自己复述 → 本地验证 → 写一条记录」推进。

| 顺序 | 主题 | 练习 | 什么算学会 |
| --- | --- | --- | --- |
| L01 | Git 换机和本地启动 | 按[当前状态](../development/current-status.md)核对仓库与分支，再按 [README](../../README.md)配置本机依赖、启动桌面、关闭窗口。观察「健康检查：正常」及 `runtime.ready`。 | 能在已确认的仓库中独立启动，并说明哪些文件由 Git 同步、哪些环境要在本机重建。 |
| L02 | Electron 进程边界和 IPC | 对照[主进程](../../src/main/index.ts)、[预加载](../../src/preload/index.ts)与[渲染端](../../src/renderer/src.tsx)，从窗口状态追到主进程的数据来源。 | 能画出主进程、预加载、渲染进程的关系，并解释渲染端为什么不直接持有令牌或启动 Python。 |
| L03 | React 状态和 TypeScript 协议 | 读[共享协议](../../src/shared/runtime-contract.ts)和渲染端的 `useRuntimeSnapshot`。假设通知先到、较旧的初始查询结果后到，推演 UI 最终显示什么。 | 能解释先订阅再查询的原因，说明 `revision`、Effect 清理及运行时数据校验各解决什么问题。 |
| L04 | Python 子进程和 Windows 清理 | 顺着[监督器](../../src/main/runtime-supervisor.ts)与 [Python 入口](../../runtime/openpilot_runtime/__main__.py)画出三条管道和关闭顺序。用 `npm.cmd run test:desktop` 观察自有测试进程退出。 | 能分辨启动器 PID 和实际解释器 PID、标准输入 EOF 和进程退出；知道验证清理要同时看实际进程和端口。 |
| L05 | FastAPI、HTTP 和 WebSocket | 读 [Runtime 接口](../../runtime/openpilot_runtime/app.py)和 [Electron 传输层](../../src/main/runtime-transport.ts)，运行 README 中的 pytest、Vitest，对照正常连接与错误凭证的断言。 | 能说明两个入口的职责、认证发生在哪一步，以及为什么 HTTP 200 不代表 UI 已连接。 |
| L06 | Windows UI Automation 入门 | 参考 [Phase 1.1 验收](../development/phase-1.1-uia.md)，用 OpenPilot 搜索测试记事本、定位编辑控件；对照 `windows_uia.py` 与 `desktop_worker.py` 理解控件属性、遍历限制和 COM 线程。 | 能从窗口定位到编辑控件，并解释 `truncated`、不可读取警告和等待超时各表示什么；能区分控件树与控件操作。 |

完成练习后，把结果写入[学习日志](learning-log.md)，可复用的解释写入[知识笔记](knowledge-notes.md)，未能回答的问题放进[问题簿](questions.md)。一次能复现即可标为「可复现」；能独立解释和排查时再标为「能独立应用」。
