@echo off
chcp 65001 >nul
setlocal

echo ============================================================
echo   PinBridge-EDA · 可选组件安装：C 编译器（SDCC）
echo ============================================================
echo.
echo [说明] 本项目本体零第三方依赖，不安装 C 编译器也能使用全部核心功能。
echo [作用] 安装 SDCC 后，可解锁 board_pins.h 与 bringup_test.c 的真机编译验证。
echo.

where sdcc >nul 2>nul
if %errorlevel%==0 (
  echo [检测结果] 本机已安装 SDCC，无需重复安装：
  sdcc --version
  echo.
  pause
  exit /b 0
)

if exist "C:\Program Files\SDCC\bin\sdcc.exe" (
  echo [检测结果] 本机已安装 SDCC（位于 C:\Program Files\SDCC\bin\sdcc.exe）。
  echo            如命令行未识别，请重启终端或重新打开网页工作台即可生效。
  echo.
  pause
  exit /b 0
)

where winget >nul 2>nul
if %errorlevel%==0 (
  echo [正在执行] 正在通过 Windows 官方 winget 安装正版 SDCC（SDCC.SDCC）...
  echo            若弹出系统权限确认窗口，请点击“是”。
  echo.
  winget install --id SDCC.SDCC -e --accept-source-agreements --accept-package-agreements
  if %errorlevel%==0 (
    echo.
    echo [安装完成] SDCC 安装成功！
    echo            请关闭并重新打开终端 / 网页工作台（start_workbench.bat）即可生效。
    echo.
    pause
    exit /b 0
  ) else (
    echo.
    echo [提示] winget 安装未能自动完成（可能因网络或镜像源受限）。
    echo        即将为你打开 SDCC 官方安全下载页，请下载 Windows 64位安装包手动安装。
  )
) else (
  echo [提示] 当前系统未检测到 winget 包管理器。
  echo        即将为你打开 SDCC 官方安全下载页，请下载 Windows 64位安装包手动安装。
)

echo.
echo 官方下载地址：https://sourceforge.net/projects/sdcc/files/sdcc-win64/
echo 安装提示：保持默认安装路径并勾选加入系统 PATH，装完重开工作台即可自动识别。
start "" "https://sourceforge.net/projects/sdcc/files/sdcc-win64/"
echo.
pause
exit /b 0
