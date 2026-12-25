# Windows 免安装便携包构建说明

本目录提供零第三方依赖、避开 PyInstaller 杀软误报的 Windows 免安装便携包组装脚本 `build_windows_portable.ps1`。

## 组装方式

1. 从 Python 官方站点下载对应的 Windows Embeddable Package ZIP（Python 3.10+）并记录官方 SHA-256。
2. 在仓库根目录执行离线组装：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging/build_windows_portable.ps1 `
  -EmbedZipPath "<官方python-embed-amd64.zip路径>" `
  -ExpectedSha256 "<官方sha256>" `
  -OutDir ".\dist\pinbridge-eda-portable"
```

## 产物结构

- `python\`：官方 Embeddable Python 运行时（已自动在 `python*._pth` 追加 `..\app\src`）
- `app\`：`src/`、`examples/`、`skills/`、`extensions/` 与许可说明（无 `.git`、无 `__pycache__`）
- `PinBridge_Workbench.bat`：启动本地网页工作台（`127.0.0.1:8765`），无自定义参数时优先以系统 Edge `--app` 模式弹出无地址栏独立桌面应用窗（无 Edge 时回退默认浏览器；设置 `PINBRIDGE_NO_BROWSER=1` 可关闭自动弹窗）
- `pinbridge-mcp.bat`：纯净 stdio MCP 入口（`@echo off` 且零横幅输出，严禁污染 JSON-RPC 流）
- `smoke_test_portable.ps1`：离线探测与 MCP 握手烟雾脚本
- `SHA256SUMS.txt`：全包相对路径 SHA-256 校验清单
