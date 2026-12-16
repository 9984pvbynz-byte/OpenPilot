# OpenPilot 工具清单与开发顺序

2026-12-16 · Phase 3.0 · 基于 `main@5f13958` 开发

本机目录共 107 项，含 9 项原生工具和 98 项扩展。共 103 项有手动入口，25 项有自动入口，其中 21 项同时支持两种入口。自动入口涵盖原有规划和应用启动，以及 16 个精确匹配的本地目标。通用模型规划目前仍使用原先的动作集合。实际可用状态由 Runtime 的 `tools/list` 按本机依赖返回。[扩展定义](../../runtime/openpilot_runtime/agent/catalog.json) · [Agent API](../api/agent-v1.md)

## 从界面调用

1. 按 [README](../../README.md#在-windows-上启动) 安装基础和 tools 依赖。打开「桌面工具 → 工具目录」，搜索名称、类别或 ID。展开查看权限、输入、输出和验证策略。缺少依赖时显示原因。
2. 选择扩展并填参数，准备一个新的手动任务，或追加到当前可接受步骤的手动任务。确认精确范围后执行。在任务页检查输出，继续添加步骤或核验最后一步。核验仅覆盖该步给出的判据。
3. 自动模式可直接输入「查看系统信息」「列出支持的应用」或「文本按行去重：甲」后接多行内容。数据处理工具按表中完整中文名称及冒号后原文匹配。自动模式首页需要已配置规划渠道，精确匹配时由本地处理。

## 执行与复核

- 所有扩展通过固定 Preload、IPC、鉴权 HTTP、现有任务与单次授权执行。手动扩展中 HIGH 需逐次授权。输入和输出保存在本地任务库。涉及桌面环境的操作遵循任务的隔离要求。应用列表返回支持的启动标识，运行列表按可见窗口列出 PID。
- `repeat` 重新读取或计算并与第一次结果对照。返回不完整或变化时为 UNKNOWN。条件明确不成立为 FAILED。`artifact` 重新打开产物核对路径、字节长度与 SHA-256，`move` 另查源路径，`directory` 查目录类型，`clipboard` 核对文本指纹和版本。窗口三种操作分别复核前台、状态和实际矩形。独立复核只读。
- `observe` 仅返回本次操作记录，需追加观察工具核对结果。键鼠仅支持手动任务，绑定标题、HWND、PID，鼠标使用物理屏幕坐标，键盘要求指定有焦点的非密码标准 Edit 子窗口。手动切换焦点可能影响前台窗口复核。
- 文件位于 OpenPilot 数据目录下的 `workspace`，默认 `%LOCALAPPDATA%\OpenPilot\workspace`。只接受相对路径，输出须使用新名称。文件上限 16 MiB，目录扫描最多 4096 项，分页 128 项。文本偏移、表格索引从 0 开始，PDF 页码从 1 开始。Excel 以 CSV 读写区域，新建工作簿按文本写入。Word 读段落和表格。Office 导出 PDF 需要本机 LibreOffice。OCR 使用 Windows 已装语言，默认 auto。
- 浏览器由 Playwright 启动系统 Edge，无头运行。每个任务独享上下文，先新建标签页，再用返回的 tab 编号导航、查找和操作。导航接受 HTTPS，结果网址移除查询和片段。元素使用 CSS 选择器。浏览器空闲十分钟后回收，Runtime 重启后需重建。
- 控件树查询复用原 UIA 专用线程。扩展操作使用独立执行通道，一次接收一个请求，繁忙时拒绝排队。扩展默认等待 10 秒，Office 导出 14 秒。超时后查看已有记录，避免重复提交。

## 原生工具 · 9 项

| 工具 ID | 可用入口 | 能力与证据 |
| --- | --- | --- |
| `desktop.windows.list` | 手动、自动 | 列出可见窗口，返回标题、位置、句柄和进程 |
| `desktop.inspect` | 手动、自动 | 读取控件树，标明截断与警告 |
| `desktop.control.capabilities` | 手动、自动 | 检测控件支持的操作及当前可读属性 |
| `desktop.control.invoke` | 手动、自动 | 触发一次控件操作，按可读后置条件核验 |
| `desktop.control.set-value` | 手动、自动 | 替换控件全文，独立读回目标值 |
| `desktop.control.compare-values` | 自动 | 比对两窗原文，重新读取双方核对差异与引文 |
| `desktop.control.read-text` | 自动 | 分段读取，绑定原文指纹和位置 |
| `desktop.control.quote-text` | 自动 | 核对已读来源、原文及引文位置 |
| `desktop.app.open` | 自动，本地识别 | 启动或复用钉钉、记事本、计算器，独立核对应用、窗口和进程 |

## 扩展工具 · 98 项

### 桌面感知 · 扩展 4 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `desktop.control.find` | 按名称筛选控件 | 手动 | repeat |
| `desktop.control.at-point` | 查找坐标下的控件 | 手动 | repeat |
| `desktop.control.ancestors` | 读取控件父级路径 | 手动 | repeat |
| `desktop.control.summary` | 统计窗口控件类型 | 手动 | repeat |

### 屏幕与视觉 · 扩展 6 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `desktop.screen.capture` | 截取屏幕区域到 PNG | 手动 | artifact |
| `vision.ocr` | 识别图片中的文字 | 手动 | repeat |
| `vision.locate` | 按模板精确定位图像 | 手动 | repeat |
| `vision.pixel` | 读取图片像素颜色 | 手动 | repeat |
| `vision.compare` | 比对两张图片像素 | 手动 | repeat |
| `vision.crop` | 裁剪图片到 PNG | 手动 | artifact |

### 鼠标与键盘 · 扩展 8 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `desktop.mouse.position` | 查看鼠标位置 | 手动、自动 | repeat |
| `desktop.keyboard.locks` | 查看键盘锁定状态 | 手动、自动 | repeat |
| `desktop.mouse.move` | 移动鼠标到屏幕坐标 | 手动 | observe |
| `desktop.mouse.click` | 点击窗口内目标 | 手动 | observe |
| `desktop.mouse.scroll` | 滚动窗口内容 | 手动 | observe |
| `desktop.mouse.drag` | 在窗口内拖放 | 手动 | observe |
| `desktop.keyboard.type-text` | 向焦点控件输入文字 | 手动 | observe |
| `desktop.keyboard.press` | 发送编辑框导航按键或全选 | 手动 | observe |

### 窗口管理 · 扩展 8 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `desktop.window.state` | 读取窗口状态 | 手动 | repeat |
| `desktop.window.foreground` | 查看前台窗口 | 手动、自动 | repeat |
| `desktop.window.at-point` | 查找坐标所在窗口 | 手动 | repeat |
| `desktop.window.by-process` | 按进程查找窗口 | 手动 | repeat |
| `desktop.window.overlap` | 列出遮挡目标的可见窗口 | 手动 | repeat |
| `desktop.window.activate` | 激活窗口 | 手动 | foreground |
| `desktop.window.set-state` | 更改窗口显示状态 | 手动 | window_state |
| `desktop.window.set-bounds` | 移动或缩放窗口 | 手动 | window_bounds |

### 应用管理 · 扩展 5 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `desktop.apps.list` | 列出支持的应用 | 手动、自动 | repeat |
| `desktop.app.windows` | 查看应用可见窗口 | 手动 | repeat |
| `desktop.apps.running` | 列出有窗口的进程 | 手动、自动 | repeat |
| `desktop.app.identify` | 识别窗口所属程序 | 手动 | repeat |
| `desktop.app.version` | 查看程序文件版本 | 手动 | repeat |

### 文件系统 · 扩展 12 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `fs.list` | 列出工作区目录 | 手动 | repeat |
| `fs.search` | 按名称搜索工作区 | 手动 | repeat |
| `fs.stat` | 查看文件或目录属性 | 手动 | repeat |
| `fs.read-text` | 分段读取 UTF-8 文本 | 手动 | repeat |
| `fs.hash` | 计算文件 SHA-256 | 手动 | repeat |
| `fs.compare` | 比较两个文件内容 | 手动 | repeat |
| `fs.find-text` | 查找文本所在行 | 手动 | repeat |
| `fs.archive-list` | 列出 ZIP 内的文件 | 手动 | repeat |
| `fs.create-directory` | 新建工作区目录 | 手动 | directory |
| `fs.write-text` | 新建 UTF-8 文本文件 | 手动 | artifact |
| `fs.copy` | 复制文件到新路径 | 手动 | artifact |
| `fs.move` | 移动文件到新路径 | 手动 | move |

### 浏览器 · 扩展 15 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `browser.tabs.open` | 新建隔离浏览器标签页 | 手动 | observe |
| `browser.tabs.list` | 列出任务标签页 | 手动 | repeat |
| `browser.tabs.select` | 切换任务标签页 | 手动 | observe |
| `browser.tabs.close` | 关闭任务标签页 | 手动 | observe |
| `browser.navigate` | 访问 HTTPS 网页 | 手动 | observe |
| `browser.inspect` | 列出页面交互元素 | 手动 | repeat |
| `browser.click` | 点击页面唯一匹配元素 | 手动 | observe |
| `browser.fill` | 填写网页文本字段 | 手动 | observe |
| `browser.select` | 选择网页下拉项 | 手动 | observe |
| `browser.scroll` | 按像素滚动页面 | 手动 | observe |
| `browser.extract` | 提取页面可见文本 | 手动 | repeat |
| `browser.links` | 提取页面链接 | 手动 | repeat |
| `browser.wait` | 等待网页元素可见 | 手动 | repeat |
| `browser.download` | 下载网页文件到工作区 | 手动 | artifact |
| `browser.screenshot` | 保存页面可视区到 PNG | 手动 | artifact |

### 办公文档 · 扩展 15 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `excel.list-sheets` | 列出 XLSX 工作表 | 手动 | repeat |
| `excel.read-range` | 读取 XLSX 区域为 CSV | 手动 | repeat |
| `excel.find` | 搜索工作表内容 | 手动 | repeat |
| `word.read` | 分段读取 DOCX 段落 | 手动 | repeat |
| `word.tables` | 读取 DOCX 指定表格为 CSV | 手动 | repeat |
| `pdf.read` | 分段读取 PDF 页文本 | 手动 | repeat |
| `pdf.info` | 查看 PDF 页数和首页尺寸 | 手动 | repeat |
| `pdf.find` | 按文字查找 PDF 页码 | 手动 | repeat |
| `excel.write-range` | 用 CSV 新建 XLSX 工作簿 | 手动 | artifact |
| `excel.add-sheet` | 添加工作表并另存 XLSX | 手动 | artifact |
| `word.write` | 按段落新建 DOCX | 手动 | artifact |
| `word.append` | 追加段落并另存 DOCX | 手动 | artifact |
| `pdf.render-page` | 将 PDF 指定页渲染为 PNG | 手动 | artifact |
| `pdf.extract-pages` | 提取 PDF 连续页面 | 手动 | artifact |
| `office.export-pdf` | 将 Office 文件导出 PDF | 手动 | artifact |

### 系统与剪贴板 · 扩展 6 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `system.info` | 查看系统信息 | 手动、自动 | repeat |
| `system.displays` | 查看显示器布局 | 手动、自动 | repeat |
| `system.time` | 查看本地时间 | 手动 | observe |
| `system.locale` | 查看系统语言 | 手动、自动 | repeat |
| `clipboard.read-text` | 读取剪贴板纯文本 | 手动 | repeat |
| `clipboard.write-text` | 写入剪贴板纯文本 | 手动 | clipboard |

### 等待与监测 · 扩展 5 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `wait.window` | 等待标题匹配的窗口 | 手动 | repeat |
| `wait.foreground` | 等待窗口切到前台 | 手动 | repeat |
| `wait.window-closed` | 等待窗口句柄失效 | 手动 | repeat |
| `wait.file` | 等待文件出现 | 手动 | repeat |
| `wait.file-stable` | 等待文件内容稳定 | 手动 | repeat |

### 结果验证 · 扩展 6 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `verify.text` | 核对两段文本 | 手动 | repeat |
| `verify.contains` | 核对文本包含指定内容 | 手动 | repeat |
| `verify.json` | 核对 JSON 语义相等 | 手动 | repeat |
| `verify.csv-headers` | 核对 CSV 表头 | 手动 | repeat |
| `verify.file-hash` | 核对文件 SHA-256 | 手动 | repeat |
| `verify.file-text` | 核对文件全文 | 手动 | repeat |

### 数据处理 · 扩展 8 项

| 工具 ID | 用途 | 入口 | 核验 |
| --- | --- | --- | --- |
| `data.json.format` | 格式化JSON | 手动、自动 | repeat |
| `data.json.minify` | 压缩JSON | 手动、自动 | repeat |
| `data.csv.to-json` | CSV转JSON | 手动、自动 | repeat |
| `data.json.to-csv` | JSON转CSV | 手动、自动 | repeat |
| `data.text.deduplicate` | 文本按行去重 | 手动、自动 | repeat |
| `data.text.stats` | 统计文本字数 | 手动、自动 | repeat |
| `data.text.sha256` | 计算文本SHA256 | 手动、自动 | repeat |
| `data.text.sort` | 文本按行排序 | 手动、自动 | repeat |

## 集中验收顺序

1. **目录与契约回归。** 逐项核对 9 个原有与 98 个新增 ID 的输入、输出、权限、适用环境和验证方式。覆盖超过 20 项、未知工具、重复 ID、旧任务、超时及不可用环境。运行构建、Vitest、pytest 和 Electron 集成回归，记录跳过项。
2. **Windows 单项实测。** 每项分别记录正常结果和至少一个失败或不确定场景。使用自建窗口、目录、网页和文档核对操作前后状态。涉及写入的工具覆盖确认、拒绝、完全访问及重复提交。区分本机模拟规划、真实模型和真实执行环境。
3. **从首页运行组合任务。** 首批场景如下，按交付物验收。

| 用户目标 | 需要组合的能力 | 通过依据 |
| --- | --- | --- |
| 从两个同名窗口找到指定订单，把编号填入测试表单 | 窗口、UIA、视觉、键鼠、剪贴板 | 引文和编号对应，正确字段只写一次，另一窗口内容完整 |
| 从分页网页下载月报，整理成 Excel 汇总表 | 浏览器、文件、Excel | 页数、记录数、去重键和合计与样本一致，重开文件仍一致 |
| 从扫描 PDF 中找出交付日期，写入 Word 并导出 PDF | 文件、PDF 渲染、OCR、Word、导出 | 日期可追溯到原页，输出文档及 PDF 均可读且日期正确 |
| 填写途中用户接手，恢复后目标窗口发生变化 | 输入让路、暂停恢复、独立复核 | 暂停及时，能说明已提交的动作，失效目标停止，未重复写入 |

4. **异常与恢复。** 对照焦点切换、中文组词、多屏缩放、文件被占用、页面重载、Runtime 重启和迟到结果。核验失败标为 FAILED，证据不足标为 UNKNOWN，只有独立证据支持原始目标时才标为 VERIFIED。UNKNOWN 只进行显式只读核查。记录模型耗时、工具耗时和人工等待时间。
