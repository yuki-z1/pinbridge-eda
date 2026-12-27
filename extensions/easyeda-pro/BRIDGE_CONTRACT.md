# PinBridge-EDA 本地桥接契约

**个人开源参赛作品，非嘉立创 / EasyEDA 官方出品**。扩展只通过本地 HTTP 访问工作台。仓库的独立客户端和 MCP 模板继续供其他工具链使用。

## 1. 通信通道

| 通道 | 默认端点 / 命令 | 适用场景 |
| :--- | :--- | :--- |
| 本地 HTTP 工作台 | `http://127.0.0.1:8765/api/*` | 前端/宿主脚本只读调用分析、Diff、图面初筛与画布高亮 |
| 标准 stdio MCP Server | `python -B -m pinbridge_eda mcp` | 任意支持 MCP JSON-RPC 2.0 的编程宿主或工具链 |

## 2. 12/28 新版 API 适配器插槽

`dist/index.js` 是经典脚本，菜单入口在 `edaEsbuildExportName`。探测只判断传入对象或 `globalThis.eda` 是否存在，不调用其子方法。`activate(context)` 只报告绑定状态，不缓存工程或适配器。每次操作按需传入 `options.hostAdapter`。以下方法由本项目定义，需在核实新版公开 API 后由集成方实现，均可异步返回。

| 可选方法 | 调用时机及返回值 |
| --- | --- |
| `getCurrentProjectPath()` | 未传 `options.projectPath` 时获取当前工程路径字符串 |
| `getConflictComponents(projectPath)` | 未显式指定目标时获取该工程的冲突位号数组 |
| `fetchImpl(url, init)` | 以 Fetch 语义访问本地工作台，必须禁止重定向。优先用 `options.fetchImpl`，两者均未配置时才尝试环境的 `fetch` |
| `openUrl(url)` | `GET /api/status` 确认工作台可用后打开已校验的回环地址 |
| `writeClipboard(markdown)` | 只写脱敏返工单。可用 `options.clipboard` 函数或其 `writeText` 方法覆盖 |
| `showAbout(metadata)` | 展示扩展名称、版本、许可和作者声明 |

最后三项完成后返回 `true`、`{ok: true}` 或正常完成的 `void`。失败必须抛错、拒绝 Promise 或返回 `false`。未实现的方法应省略，禁止用空函数占位。

## 3. 请求与降级

- `inspectCurrentProject` 和 `copyRepairBrief` 向 `/api/analyze` POST `project_path` 与 `live: false`。分析结果供本地查看，复制只取 `repair_brief.prompt_markdown`。完整分析可能含本机路径，切勿直接分享。
- `highlightConflictComponents` 向 `/api/highlight` POST `project_path` 和至少一组明确的 `components`、`pins`、`nets` 数组，`sessionId` 映射为 `session_id`。工作台可能打开目标工程并将编辑器置前，只在用户选择高亮后调用。不从诊断文字猜测目标。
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

包内仅有 `extension.json`、`dist/index.js`、`images/logo.png`、`images/logo.svg`、`README.md`、`BRIDGE_CONTRACT.md`。打包器将文本统一为 LF，按文件名排序并固定 ZIP 时间戳。校验失败返回非零退出码。可用 `--ext-dir` 和 `--pyproject` 指定提审副本与版本来源。

提审前按[核对清单](README.md)回填扩展商店分配的 32 位 `uuid`，升级商店图标至 500×500 以上，核对官方新版 API、权限和宿主实测结果。离线预检不证明客户端可用或商店审核通过。
