# PinBridge-EDA 嵌入式硬件验收与代码桥接

**个人开源参赛作品，非嘉立创 / EasyEDA 官方出品**。MIT 许可。当前版本供嘉立创 EDA 专业版 V3 客户端导入验证，尚未完成真机联调或上架。

首页、原理图和 PCB 菜单都提供打开本地工作台、体检、复制返工单和关于信息。原理图和 PCB 另有冲突器件高亮与 `runNativeDrcCheck` 原生 DRC 辅助复核。生成代码草稿请到完整工作台「代码与报告」页。工具 0 报错 ≠ 可直接打样通电，打样与通电前请核对原厂数据手册并运行原生 ERC/DRC。

## 真机导入 `.eext` 3 步操作

1. 准备下方命令生成的仓外包，运行 `pinbridge web` 或双击 Windows 便携包的 `PinBridge_Workbench.bat`。确认浏览器可打开 `http://127.0.0.1:8765`。
2. 进入专业版 V3「高级 → 扩展管理器 → 导入」，选择 `.eext`。在「已安装」中启用扩展，按需开启外部交互权限。未勾选「显示在顶部菜单」时，在「高级」中查找入口。参见[官方安装说明](https://prodocs.lceda.cn/cn/api/user-guide/using-extension.html)。
3. 打开并保存测试工程，选择「PinBridge-EDA → 打开本地工作台」。在 `/iframe/index.html` 内置零 CDN 悬浮交互面板里探测工作台。若宿主未提供本地路径，手填完整工程目录或导出文件路径。体检后核对 P0/P1、7+2 概要和主控引脚，试复制脱敏返工单，再分别激活原理图与 PCB 运行原生 DRC，查看编辑器结果。

`createEasyEdaHostAdapter` 默认按官方公开 API 自动适配，显式传入的 `options.hostAdapter` 优先。菜单缺少工程路径或高亮目标时，请在面板填写路径或在完整工作台指定目标。剪贴板受限时可手动复制选中的返工单。若外部交互权限或浏览器跨域策略阻止连接，请在本机浏览器直接打开上述回环地址。详见[桥接契约](BRIDGE_CONTRACT.md)。

仓库另附独立的 ES Module 客户端 `pinbridge_local_bridge.mjs` 和标准 stdio MCP 配置模板 `mcp_config.template.json`。使用模板时替换 `<PYTHON_EXECUTABLE>` 与 `<PINBRIDGE_REPO_ROOT>`。这两个文件及 Python 脚本均不进入商店包。

## 从源码离线预检和打包

在仓库根目录使用 Python 3.10+。第一条命令可按需重绘原创图标。打包时 `--out` 必须指定仓外路径，示例使用仓库的同级目录。严禁将 `.eext` 提交入仓。

```sh
python extensions/easyeda-pro/images/generate_logo.py
python extensions/easyeda-pro/pack_eext.py --check-only --json
python extensions/easyeda-pro/pack_eext.py --out ../pinbridge-release/pinbridge-eda-bridge.eext --json
```

## 扩展广场提审 5 步检查清单

- [ ] 申请并回填平台分配的 32 位 `uuid`，核对发布者、版本、MIT 许可证、仓库与问题反馈链接。空值仅用于开发预检。
- [ ] 按[扩展配置文件说明](https://prodocs.lceda.cn/cn/api/guide/extension-json.html)复查入口、菜单和 512×512 RGBA PNG 图标。重绘脚本默认输出该尺寸。
- [ ] 在目标版本按上方 3 步真机导入，记录客户端版本和菜单实测结果，复测拒绝授权、断开工作台、路径缺失与切换图页。
- [ ] 在提审副本运行预检和打包，核对 SHA-256 及 7 项打包白名单。只分发 `extension.json`、`dist/index.js`、`iframe/index.html`、`images/logo.png`、`images/logo.svg`、`README.md`、`BRIDGE_CONTRACT.md`。
- [ ] 按[扩展广场指南](https://prodocs.lceda.cn/cn/api/guide/extensions-marketplace.html)核对描述、权限说明与截图脱敏情况，确认实测记录和待上传文件一致。


## chunked 离线回归与真机边界

工作台支持 HTTP/1.1 chunked 请求体，优先于 Content-Length，校验分块格式和 2MB 上限。面板对在线服务的 400/422 业务错误保持已连接并展示原因。离线用例覆盖多块中文、扩展、trailer、超限及损坏报文。当前为本地测试 UUID；新版 chunked 真机闭环待用户重启工作台后手工复测，离线回归不等于真机验收。
