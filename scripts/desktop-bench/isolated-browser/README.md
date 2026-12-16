# 独立浏览器离线验证

在 Windows 使用项目已有的 Node.js 24 和 Electron，从 OpenPilot 根目录运行：

```powershell
node scripts/desktop-bench/isolated-browser/run.mjs
```

[启动器](run.mjs)为独立的 Electron 进程创建一次性用户目录，只传入必要的系统路径，禁用后台联网与主机名解析。请勿单独启动 [probe.cjs](probe.cjs)。它不启动产品或 Runtime，不接收网址、脚本或凭据。三个 `WebContentsView` 都不挂到窗口，页面由内存协议生成，请求只放行两个固定的本地页面。

退出码 0 和四行 PASS 表示：

1. 临时默认会话和任务 A、B 分别在同一来源写入不同的测试标记，读回自己的 localStorage 和 DOM 订单数 42。三者各自在同一保留测试域上通过 Session API 验证 Cookie 隔离，没有访问该域。页面没有产品桥或 Node 接口。
2. B 的第二次导航已进入模拟阻塞。等待 100 毫秒超时后，单独关闭 B 并确认销毁，A 仍可读。
3. 清理后无剩余 WebContents，各分区测试 Cookie 已清除，过程中未创建 BrowserWindow 或触发 WebContents 焦点事件。
4. 子进程退出，临时用户目录删除。

2026-12-16 本机 Electron 45.7.0 验证：初版只保留 WebContents，关闭时对象已意外销毁。未挂载的视图需在任务期间持有整个 WebContentsView，关闭前核对仍存活、关闭后等待 destroyed；[修正后的同一用例](probe.cjs)通过。

此实验只验证本地 Chromium 页面与会话边界。没有读取 Windows 前台应用、测量其他程序的焦点、登录真实网站或接入 Agent；不能据此承诺真实业务页面绝不打扰用户。
