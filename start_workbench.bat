@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
set "PY_CMD="
set "PY_FOUND_LOW="

python --version >nul 2>nul
if %errorlevel%==0 (
  set "PY_CMD=python"
)

if not defined PY_CMD (
  py -3 --version >nul 2>nul
  if %errorlevel%==0 (
    set "PY_CMD=py -3"
  )
)

if not defined PY_CMD (
  echo ============================================================
  echo [PinBridge-EDA] 未检测到可用的 Python 3.10+ 运行环境。
  echo.
  echo 请先前往官方页面下载并安装 Python 3.10 或更高版本：
  echo   https://www.python.org/downloads/
  echo.
  echo 安装时请务必勾选页面底部的 [Add python.exe to PATH]，
  echo 安装完成后重新双击本脚本（start_workbench.bat）即可。
  echo ============================================================
  pause
  exit /b 1
)

%PY_CMD% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 set "PY_FOUND_LOW=%PY_CMD%"

if defined PY_FOUND_LOW if /i "%PY_CMD%"=="python" (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 (
    set "PY_CMD=py -3"
    set "PY_FOUND_LOW="
  )
)

if defined PY_FOUND_LOW (
  echo ============================================================
  echo [PinBridge-EDA] 当前 Python 版本过低（需 Python 3.10 或更高版本）：
  %PY_FOUND_LOW% --version
  echo.
  echo 请先前往官方页面下载并安装 Python 3.10+：
  echo   https://www.python.org/downloads/
  echo.
  echo 安装时请务必勾选页面底部的 [Add python.exe to PATH]，
  echo 安装完成后重新双击本脚本（start_workbench.bat）即可。
  echo ============================================================
  pause
  exit /b 1
)

echo [PinBridge-EDA] 正在启动本地网页工作台（仅本机 127.0.0.1 只读解析，零第三方依赖）...
%PY_CMD% -m pinbridge_eda web --host 127.0.0.1 --port 8765
if errorlevel 1 (
  echo.
  echo [PinBridge-EDA] 工作台启动失败，请检查端口占用或 Python 版本（需 3.10+）。
  pause
  exit /b 1
)
