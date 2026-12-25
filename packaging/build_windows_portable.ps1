<#
.SYNOPSIS
  组装零第三方依赖的 PinBridge-EDA Windows 免安装便携包（基于官方 Python Embeddable Package）。
.DESCRIPTION
  不使用 PyInstaller，避免杀毒软件误报。支持传入本地离线 Embeddable ZIP（-EmbedZipPath）
  或显式下载地址与 SHA-256 校验值（-DownloadUrl + -ExpectedSha256）。
#>
[CmdletBinding()]
param(
    [string]$OutDir = ".\dist\pinbridge-eda-portable",
    [string]$EmbedZipPath = "",
    [string]$DownloadUrl = "",
    [string]$ExpectedSha256 = "",
    [string]$Proxy = "",
    [string]$RepoRoot = ""
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($RepoRoot)) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $RepoRoot = (Resolve-Path $RepoRoot).Path
}

if ([string]::IsNullOrWhiteSpace($EmbedZipPath) -and [string]::IsNullOrWhiteSpace($DownloadUrl)) {
    throw "请通过 -EmbedZipPath 指定本地官方 Python Embeddable ZIP，或同时提供 -DownloadUrl 与 -ExpectedSha256。"
}

$outFull = [System.IO.Path]::GetFullPath($OutDir)
$tempZip = ""
try {
    if (-not [string]::IsNullOrWhiteSpace($EmbedZipPath)) {
        $zipToUse = (Resolve-Path $EmbedZipPath).Path
    } else {
        if ([string]::IsNullOrWhiteSpace($ExpectedSha256)) {
            throw "在线下载模式必须显式传入 -ExpectedSha256 进行完整性校验。"
        }
        $tempZip = Join-Path ([System.IO.Path]::GetTempPath()) ("pb-embed-" + [guid]::NewGuid().ToString("N") + ".zip")
        $iwrParams = @{
            Uri = $DownloadUrl
            OutFile = $tempZip
            UseBasicParsing = $true
        }
        if (-not [string]::IsNullOrWhiteSpace($Proxy)) {
            $iwrParams["Proxy"] = $Proxy
        }
        Invoke-WebRequest @iwrParams
        $zipToUse = $tempZip
    }

    if (-not [string]::IsNullOrWhiteSpace($ExpectedSha256)) {
        $actualHash = (Get-FileHash -Path $zipToUse -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $ExpectedSha256.Trim().ToLowerInvariant()) {
            throw "Embeddable ZIP SHA-256 校验失败: actual=$actualHash expected=$ExpectedSha256"
        }
    }

    if (Test-Path $outFull) {
        Remove-Item -LiteralPath $outFull -Recurse -Force
    }
    $pyDir = Join-Path $outFull "python"
    $appDir = Join-Path $outFull "app"
    New-Item -ItemType Directory -Force -Path $pyDir, $appDir | Out-Null

    Expand-Archive -Path $zipToUse -DestinationPath $pyDir -Force

    # 配置 python*._pth 启用 ..\app\src 零依赖导入与标准库路径
    $pthFiles = Get-ChildItem -Path $pyDir -Filter "python*._pth" -File
    if (-not $pthFiles) {
        throw "在 Embeddable ZIP 中未找到 python*._pth 文件。"
    }
    foreach ($pth in $pthFiles) {
        $lines = Get-Content -Path $pth.FullName -Encoding ASCII | Where-Object { $_ -notmatch "^\s*\.\.\\app\\src\s*$" }
        $updated = @($lines) + "..\app\src"
        [System.IO.File]::WriteAllLines($pth.FullName, $updated, [System.Text.Encoding]::ASCII)
    }

    # 复制核心源码与只读文档/样例（排除 .git 与 __pycache__）
    $itemsToCopy = @("src", "examples", "skills", "extensions", "AGENTS.md", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "pyproject.toml")
    foreach ($item in $itemsToCopy) {
        $srcPath = Join-Path $RepoRoot $item
        if (-not (Test-Path $srcPath)) { continue }
        $dstPath = Join-Path $appDir $item
        if ((Get-Item $srcPath).PSIsContainer) {
            Copy-Item -Path $srcPath -Destination $dstPath -Recurse -Force
            Get-ChildItem -Path $dstPath -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force
            Get-ChildItem -Path $dstPath -Recurse -File -Filter "*.pyc" -ErrorAction SilentlyContinue | Remove-Item -Force
        } else {
            Copy-Item -Path $srcPath -Destination $dstPath -Force
        }
    }

    # 生成工作台启动脚本（优先以 Edge --app 弹出无地址栏独立应用窗）与纯净 stdio MCP 启动脚本
    $workbenchBat = @"
@echo off
setlocal
set PYTHONDONTWRITEBYTECODE=1
if not defined PINBRIDGE_NO_BROWSER if "%~1"=="" (
    set "PB_EDGE="
    if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "PB_EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
    if not defined PB_EDGE if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "PB_EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
    if defined PB_EDGE (
        start "" /B powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Milliseconds 1200; Start-Process -FilePath '%PB_EDGE%' -ArgumentList '--app=http://127.0.0.1:8765','--window-size=1440,900'"
    ) else (
        start "" /B powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Milliseconds 1200; Start-Process 'http://127.0.0.1:8765'"
    )
)
"%~dp0python\python.exe" -B -m pinbridge_eda web --host 127.0.0.1 --port 8765 %*
"@
    $mcpBat = @"
@echo off
setlocal
set PYTHONDONTWRITEBYTECODE=1
"%~dp0python\python.exe" -B -m pinbridge_eda mcp %*
"@
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $outFull "PinBridge_Workbench.bat"), ($workbenchBat -replace "`n", "`r`n"), $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $outFull "pinbridge-mcp.bat"), ($mcpBat -replace "`n", "`r`n"), $utf8NoBom)

    # 生成离线烟雾校验脚本（默认纯离线不唤醒外部 EDA GUI，可选 -WithProbe 开启探测）
    $smokePs1 = @"
[CmdletBinding()]
param(
    [switch]`$WithProbe
)
`$ErrorActionPreference = "Stop"
`$OutputEncoding = [System.Text.UTF8Encoding]::new(`$false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(`$false)
`$root = `$PSScriptRoot
`$py = Join-Path `$root "python\python.exe"
if (-not (Test-Path `$py)) { throw "缺少 python\python.exe" }
`$env:PYTHONDONTWRITEBYTECODE = "1"
if (`$WithProbe) {
    & `$py -B -m pinbridge_eda probe --json | Out-Null
    Write-Output "PORTABLE_PROBE_RC=`$LASTEXITCODE"
}
`$sample = Join-Path `$root "app\examples\01_normal_stm32_board"
`$analyzeOut = (& `$py -B -m pinbridge_eda analyze `$sample --compact --json) -join "`n"
if (`$LASTEXITCODE -ne 0) { throw "Analyze smoke failed" }
if (`$analyzeOut -notmatch '"project_name"' -or `$analyzeOut -notmatch '"connected_pins"') { throw "Analyze output missing expected keys" }
Write-Output "PORTABLE_ANALYZE_OK=TRUE"
`$init = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}'
`$out = `$init | & `$py -B -m pinbridge_eda mcp
if (`$LASTEXITCODE -ne 0) { throw "MCP smoke failed" }
if (`$out -notmatch '"pinbridge-eda"') { throw "MCP handshake mismatch: `$out" }
Write-Output "PORTABLE_MCP_OK=TRUE"
"@
    [System.IO.File]::WriteAllText((Join-Path $outFull "smoke_test_portable.ps1"), ($smokePs1 -replace "`n", "`r`n"), $utf8NoBom)

    # 生成全目录 SHA256SUMS.txt（相对路径，正斜杠）
    $sumLines = New-Object System.Collections.Generic.List[string]
    $allFiles = Get-ChildItem -Path $outFull -Recurse -File | Sort-Object FullName
    foreach ($f in $allFiles) {
        if ($f.Name -eq "SHA256SUMS.txt") { continue }
        $rel = $f.FullName.Substring($outFull.Length + 1).Replace("\", "/")
        $h = (Get-FileHash -Path $f.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $sumLines.Add("$h  $rel")
    }
    [System.IO.File]::WriteAllLines((Join-Path $outFull "SHA256SUMS.txt"), $sumLines, $utf8NoBom)

    Write-Output "PORTABLE_BUILD_OK=$outFull"
    Write-Output "PORTABLE_FILE_COUNT=$($sumLines.Count)"
} finally {
    if ($tempZip -and (Test-Path $tempZip)) {
        Remove-Item -LiteralPath $tempZip -Force -ErrorAction SilentlyContinue
    }
}
