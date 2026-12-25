# PinBridge-EDA 本地桥接契约说明（`BRIDGE_CONTRACT.md`）

> 本模块仅对接已落地的本地 HTTP 工作台（`127.0.0.1:8765`）与零依赖 stdio MCP Server（`python -B -m pinbridge_eda mcp`）。**不提前猜测任何未发布的官方扩展 Agent 私有接口，也不提供旧版插件打包形态。**

## 1. 通信通道

| 通道 | 默认端点 / 命令 | 适用场景 |
| :--- | :--- | :--- |
| 本地 HTTP 工作台 | `http://127.0.0.1:8765/api/*` | 前端/宿主脚本只读调用分析、Diff、图面初筛与画布高亮 |
| 标准 stdio MCP Server | `python -B -m pinbridge_eda mcp` | 任意支持 MCP JSON-RPC 2.0 的编程宿主或工具链 |

## 2. 安全边界

- `pinbridge_local_bridge.mjs` 强制校验证书协议与回环主机名（仅允许 `127.0.0.1`、`localhost`、`[::1]`），拒绝一切非回环远程地址；
- MCP 工具中所有写入操作（`pinbridge_generate_draft`、`pinbridge_pcb_view`、带 `out_dir` 的 `pinbridge_diff`）均强制独立 `out_dir`，硬拦截任何指向、嵌套或经符号链接/目录联接指向原工程目录内的路径。
- 本桥接层不包含任何密钥存储或外部云端模型直连逻辑。
