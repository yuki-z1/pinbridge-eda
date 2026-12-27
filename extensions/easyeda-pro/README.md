# PinBridge-EDA 嵌入式硬件验收与代码桥接

**个人开源参赛作品，非嘉立创 / EasyEDA 官方出品**。当前交付嘉立创 EDA 专业版扩展骨架和离线打包工具，尚未在客户端联调或上架。

首页、原理图和 PCB 编辑器的 PinBridge-EDA 菜单均提供打开本地工作台、体检当前工程、复制上游返工单和关于信息。原理图和 PCB 另有冲突器件高亮。需要代码草稿时，请在工作台「代码与报告」页操作。体检和草稿均不能代替原厂手册核对及原生 ERC/DRC。

## 本地接入

工作台默认地址为 `http://127.0.0.1:8765`，需单独启动。12/28 新版 API 的对接位置是菜单函数的 `options.hostAdapter`，详见 [桥接契约](BRIDGE_CONTRACT.md)。尚未绑定时，请按返回的中文提示手动打开工作台并选择工程。没有剪贴板权限时可手动复制返回的 Markdown。

仓库另附独立的 ES Module 客户端 `pinbridge_local_bridge.mjs` 和标准 stdio MCP 配置模板 `mcp_config.template.json`。使用模板时替换 `<PYTHON_EXECUTABLE>` 与 `<PINBRIDGE_REPO_ROOT>`。这两个文件及 Python 脚本均不进入商店包。

## 从源码离线预检和打包

在仓库根目录使用 Python 3.10+。第一条命令可按需重绘原创图标。打包时 `--out` 必须指定仓外路径，示例使用仓库的同级目录。严禁将 `.eext` 提交入仓。

```sh
python extensions/easyeda-pro/images/generate_logo.py
python extensions/easyeda-pro/pack_eext.py --check-only --json
python extensions/easyeda-pro/pack_eext.py --out ../pinbridge-release/pinbridge-eda-bridge.eext --json
```

## 扩展广场提审前核对

- [ ] 申请并回填平台分配的 32 位 `uuid`，核对发布者、版本、MIT 许可证、仓库与问题反馈链接。空值仅用于开发预检。
- [ ] 依照[扩展配置文件说明](https://prodocs.lceda.cn/cn/api/guide/extension-json.html)复查清单，提审副本用 `generate_logo.py --size 512` 将默认 128×128 图标升级到 500×500 以上。
- [ ] 按[官方开发指南](https://prodocs.lceda.cn/cn/api/guide/how-to-start.html)核对新版 API 和外部交互权限，完成适配器绑定，在目标版本逐项验证菜单、回环访问、工程选择、复制和高亮，复测拒绝授权及离线提示。
- [ ] 在提审副本重新预检、打包并核对文件清单与 SHA256。按[扩展广场指南](https://prodocs.lceda.cn/cn/api/guide/extensions-marketplace.html)复查上架资料和客户端导入结果。
