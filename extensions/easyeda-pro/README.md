# PinBridge-EDA 轻量本地桥接骨架

本目录提供与核心引擎零耦合的轻量接入骨架，方便后续对接支持本地 HTTP 或 MCP stdio 的桌面宿主与工具链：

- `pinbridge_local_bridge.mjs`：零依赖 ES Module 回环 HTTP 客户端（对接 `http://127.0.0.1:8765/api/*`）。
- `mcp_config.template.json`：标准 stdio MCP 配置模板（替换占位符 `<PYTHON_EXECUTABLE>` 与 `<PINBRIDGE_REPO_ROOT>` 即可使用）。
- `BRIDGE_CONTRACT.md`：通信通道与原工程只读隔离契约。

## 边界说明

- 本骨架仅基于已验证的本地回环服务与标准 MCP JSON-RPC 2.0 协议实现，不猜测任何未发布的第三方 Agent 私有接口；
- 产出的硬件检查与代码草稿均不替代原厂数据手册人工核对与原生 ERC/DRC。
