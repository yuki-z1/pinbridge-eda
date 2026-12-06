@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

where python >nul 2>nul
if errorlevel 1 (
  echo [PinBridge-EDA] 未检测到 Python，请先安装 Python 3.10+ 并加入 PATH。
  pause
  exit /b 1
)

echo [PinBridge-EDA] 正在启动本地网页工作台（仅本机 127.0.0.1 只读解析）...
python -m pinbridge_eda web --host 127.0.0.1 --port 8765
if errorlevel 1 (
  echo [PinBridge-EDA] 启动失败，请检查端口或 Python 环境。
  pause
)
