# PinBridge-EDA 本地桥接契约

**个人开源参赛作品，非嘉立创 / EasyEDA 官方出品**。扩展只通过本地 HTTP 访问工作台。仓库的独立客户端和 MCP 模板继续供其他工具链使用。

## 1. 通信通道

| 通道 | 默认端点 / 命令 | 适用场景 |
| :--- | :--- | :--- |
| 本地 HTTP 工作台 | `http://127.0.0.1:8765/api/*` | 前端/宿主脚本只读调用分析、Diff、图面初筛与画布高亮 |
| 标准 stdio MCP Server | `python -B -m pinbridge_eda mcp` | 任意支持 MCP JSON-RPC 2.0 的编程宿主或工具链 |

## 2. 宿主能力与优先级

`dist/index.js` 为经典脚本，菜单入口在 `edaEsbuildExportName`。显式 `options.hostAdapter` 优先且不与默认绑定合并。`host: null` 关闭自动适配。其他情况下 `createEasyEdaHostAdapter` 默认对 `options.host ?? globalThis.eda` 按官方公开 API 自动适配，保护属性读取，仅绑定函数并保留调用接收者。`activate` 只报告工程读取能力，不缓存工程。以下方法均可异步返回。

| 可选方法 | 调用时机及返回值 |
| --- | --- |
| `getProjectContext()` / `getCurrentProjectPath()` | 读取 [dmt_Project.getCurrentProjectInfo](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_project.getcurrentprojectinfo.html) 的名称和非空 `path`、`projectPath` 或 `filePath`。不从 UUID 或工程名推算路径。优先使用显式 `options.projectPath` |
| `getCurrentDocumentType()` | 读取 [dmt_SelectControl.getCurrentDocumentInfo](https://prodocs.lceda.cn/en/api/reference/pro-api.dmt_selectcontrol.getcurrentdocumentinfo.html) 的 `documentType`，识别原理图页 1、PCB 3、首页 -1，保留其他值 |
| `notify(message, type)` | 先探测 [sys_Message.showToastMessage](https://prodocs.lceda.cn/en/api/reference/pro-api.sys_message.showtoastmessage.html)，缺失时兼容 `sys_ToastMessage.showMessage` |
| `openPanel(options)` | [sys_IFrame.openIFrame](https://prodocs.lceda.cn/cn/api/guide/inline-frame.html) 加载 `/iframe/index.html` 内置零 CDN 悬浮交互面板，920×680，离线可打开。打开失败返回 `PANEL_OPEN_FAILED` |
| `highlightInHost(targets)` | 工作台未确认高亮时，在明确的图页调用 `sch_SelectControl` 或 `pcb_SelectControl`。自定义适配器须明确返回 `true` 或 `{ok:true}` |
| `runNativeDrc(kind)` | `runNativeDrcCheck` 原生 DRC 辅助复核，仅对 `sch` 或 `pcb` 调用对应的 `check(true, true, true)`，在编辑器显示详细结果 |
| `getConflictComponents(projectPath)` | 未显式指定目标时获取该工程的冲突位号数组 |
| `fetchImpl(url, init)` | 以 Fetch 语义访问本地工作台，必须禁止重定向。优先用 `options.fetchImpl`，两者均未配置时才尝试环境的 `fetch` |
| `openUrl(url)` | `GET /api/status` 确认工作台可用后打开已校验的回环地址 |
| `writeClipboard(markdown)` | 只写脱敏返工单。可用 `options.clipboard` 函数或其 `writeText` 方法覆盖 |
| `showAbout(metadata)` | `sys_Dialog.showInformationMessage` 展示名称、版本、许可、作者声明和使用边界 |

最后三项完成后返回 `true`、`{ok: true}` 或正常完成的 `void`。失败必须抛错、拒绝 Promise 或返回 `false`。未实现的方法应省略，禁止用空函数占位。

## 3. 请求与降级

- `inspectCurrentProject` 和 `copyRepairBrief` 向 `/api/analyze` POST `project_path` 与 `live: false`。分析结果供本地查看，复制只取 `repair_brief.prompt_markdown`。完整分析可能含本机路径，切勿直接分享。
- `highlightConflictComponents` 向 `/api/highlight` POST `project_path` 和至少一组明确的 `components`、`pins`、`nets` 数组，`sessionId` 映射为 `session_id`。工作台可能打开目标工程并将编辑器置前，只在用户选择高亮后调用。不从诊断文字猜测目标。
- 回退时 [doCrossProbeSelect](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_selectcontrol.docrossprobeselect.html) 依次接收位号、形如 `U1_2` 的引脚、网络、两个 `true`。仅有 [doSelectPrimitives](https://prodocs.lceda.cn/en/api/reference/pro-api.sch_selectcontrol.doselectprimitives.html) 时还需显式提供与目标对应的 `options.primitiveIds`。拒绝用位号代替图元 ID。仅已调用控制器且得到肯定结果或正常 void 时报告 `host_select`。
- 原生 DRC 使用当前图页或显式 `kind`。无法判定或两者冲突时返回 `DOCUMENT_TYPE_MISMATCH`，调用失败返回 `NATIVE_DRC_FAILED`。成功返回的 `result` 保留原始结果，`toast` 记录通知是否发出。请查看[原理图](https://prodocs.lceda.cn/cn/api/reference/pro-api.sch_drc.check.html)或 [PCB](https://prodocs.lceda.cn/en/api/reference/pro-api.pcb_drc.check.html) 检查详情，PCB 分组数量不能当作违规总数。
- 面板独立预览时加载不请求工作台，嵌入宿主后自动探测。完整工作台通过 `window.open` 打开，禁止回传来源与窗口引用。若弹窗、跨域或宿主权限受限，请手动在浏览器打开已校验的地址。
- 动作失败返回 `{ok: false, degraded: true, code, messageZh, nextSteps, workbenchUrl}`。HTTP 成功仍须检查业务结果，离线、跳过、缺失结果均不报成功。剪贴板不可用或写入失败时另带 `markdown`，无法展示关于信息时另带 `metadata`。

## 4. 安全边界

- `options.baseUrl` 仅接受 `http:`、字面主机 `127.0.0.1`、`localhost` 或 `[::1]` 及可选端口，非法地址直接抛出中文异常。扩展拒绝 URL 凭据、路径和重定向，且请求不携带浏览器凭据。独立 `pinbridge_local_bridge.mjs` 仍限 HTTP 回环。
- MCP 工具中所有写入操作（`pinbridge_generate_draft`、`pinbridge_pcb_view`、带 `out_dir` 的 `pinbridge_diff`）均强制独立 `out_dir`，硬拦截任何指向、嵌套或经符号链接/目录联接指向原工程目录内的路径。
- 本桥接层不包含任何密钥存储或外部云端模型直连逻辑。

## 5. 离线交付与提审

在仓库根目录预检并构建。`--out` 必须指定仓外路径，严禁将 `.eext` 提交入仓。

```sh
python extensions/easyeda-pro/pack_eext.py --check-only --json
python extensions/easyeda-pro/pack_eext.py --out ../pinbridge-release/pinbridge-eda-bridge.eext --json
```

7 项打包白名单包含 `extension.json`、`dist/index.js`、`iframe/index.html`、`images/logo.png`、`images/logo.svg`、`README.md`、`BRIDGE_CONTRACT.md`。打包器校验面板与 512×512 图标（最低 500×500），将文本统一为 LF，按文件名排序并固定 ZIP 时间戳。校验失败返回非零退出码。可用 `--ext-dir` 和 `--pyproject` 指定提审副本与版本来源。

按 [README](README.md) 的真机导入 3 步操作和扩展广场提审 5 步检查清单复核。先启动本地工作台，在专业版 V3「高级 → 扩展管理器」导入并启用扩展，再用测试工程核对面板、复制与 DRC。提审前回填 32 位 `uuid`，检查清单与图标、权限与实测记录、包内文件与摘要、上架资料。离线预检不证明客户端可用或商店审核通过。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。
