"""嘉立创EDA专业版（lceda-pro）CLI 环境与 API 元数据探测工具。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from pinbridge_eda.verifier import detect_c_compiler_info

def _default_cli_candidates() -> tuple[Path, ...]:
    """按操作系统构建嘉立创EDA专业版（lceda-pro）及国际版（easyeda-pro）候选安装路径。"""
    if sys.platform == "win32":
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        prog_files = Path(os.environ.get("ProgramFiles", ""))
        prog_x86 = Path(os.environ.get("ProgramFiles(x86)", ""))
        candidates: list[Path] = []
        if str(local_app):
            candidates.extend(
                [
                    local_app / "Programs" / "lceda-pro" / "lceda-pro.exe",
                    local_app / "Programs" / "easyeda-pro" / "easyeda-pro.exe",
                ]
            )
        for root in (prog_files, prog_x86):
            if str(root):
                candidates.extend(
                    [
                        root / "lceda-pro" / "lceda-pro.exe",
                        root / "easyeda-pro" / "easyeda-pro.exe",
                        root / "EasyEDA-Pro" / "easyeda-pro.exe",
                    ]
                )
        return tuple(candidates)

    if sys.platform == "darwin":
        return (
            Path("/Applications/lceda-pro.app/Contents/MacOS/lceda-pro"),
            Path("/Applications/easyeda-pro.app/Contents/MacOS/easyeda-pro"),
        )

    return (
        Path("/usr/bin/lceda-pro"),
        Path("/usr/bin/easyeda-pro"),
        Path("/usr/local/bin/lceda-pro"),
        Path("/usr/local/bin/easyeda-pro"),
        Path("/opt/lceda-pro/lceda-pro"),
        Path("/opt/easyeda-pro/easyeda-pro"),
        Path("/snap/bin/lceda-pro"),
        Path("/snap/bin/easyeda-pro"),
    )


DEFAULT_CLI_CANDIDATES = _default_cli_candidates()


def find_lceda_cli() -> Path | None:
    """按环境变量、PATH 与跨平台安装路径顺序定位嘉立创EDA专业版/国际版 CLI 可执行文件。"""
    for env_key in ("LCEDA_PRO_CLI", "EASYEDA_PRO_CLI", "EASYEDA_PRO_CLIENT"):
        env_path = os.environ.get(env_key)
        if env_path:
            candidate = Path(env_path.strip().strip('"').strip("'"))
            if candidate.is_file():
                return candidate

    for cmd_name in ("lceda-pro", "easyeda-pro"):
        resolved = shutil.which(cmd_name)
        if resolved:
            return Path(resolved)

    for candidate in _default_cli_candidates():
        if str(candidate) and candidate.is_file():
            return candidate

    return None


def _run_cli_raw(cli_path: Path, args: list[str], timeout_sec: int = 15) -> tuple[int, str, str]:
    """执行 CLI 命令并在直接管道捕获为空时回退 cmd /c 捕获。"""
    completed = subprocess.run(
        [str(cli_path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        check=False,
    )
    if completed.stdout.strip() or completed.stderr.strip() or os.name != "nt":
        return completed.returncode, completed.stdout, completed.stderr

    # Windows 下某些 Electron/GUI 包装进程需经 cmd 管道确保标准输出可读
    cmdline = subprocess.list2cmdline([str(cli_path), *args])
    fallback = subprocess.run(
        ["cmd", "/c", cmdline],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        check=False,
    )
    return fallback.returncode, fallback.stdout, fallback.stderr


def run_cli_command(
    cli_path: Path,
    args: list[str],
    expect_json: bool = True,
    timeout_sec: int = 30,
) -> dict[str, Any]:
    """运行单条 CLI 命令并解析标准 JSON 响应。"""
    code, stdout, stderr = _run_cli_raw(cli_path, args, timeout_sec=timeout_sec)
    out_text = stdout.strip()
    err_text = stderr.strip()

    parsed_json: Any = None
    if expect_json and out_text:
        try:
            parsed_json = json.loads(out_text)
        except json.JSONDecodeError:
            parsed_json = None

    return {
        "args": args,
        "returncode": code,
        "ok": code == 0 and (not expect_json or (isinstance(parsed_json, dict) and parsed_json.get("ok") is True)),
        "json": parsed_json,
        "stdout_preview": out_text.splitlines()[:6] if out_text else [],
        "stderr": err_text,
    }


def probe_environment() -> dict[str, Any]:
    """执行本机嘉立创EDA CLI 全链路只读诊断与本机 C 编译器探测。"""
    c_compiler = detect_c_compiler_info()
    cli_path = find_lceda_cli()
    if cli_path is None:
        return {
            "ok": False,
            "offline_ready": True,
            "error": "未找到 lceda-pro 或 easyeda-pro 可执行文件，请检查嘉立创EDA专业版安装或设置 LCEDA_PRO_CLI。",
            "cli_path": None,
            "c_compiler": c_compiler,
        }

    help_res = run_cli_command(cli_path, ["--help"], expect_json=False)
    version_line = help_res["stdout_preview"][0] if help_res["stdout_preview"] else ""

    doctor_res = run_cli_command(cli_path, ["doctor"], expect_json=True)
    netlist_doc_res = run_cli_command(cli_path, ["doc", "api", "SCH_Netlist"], expect_json=True)

    overall_ok = help_res["ok"] and doctor_res["ok"] and netlist_doc_res["ok"]
    return {
        "ok": overall_ok,
        "offline_ready": True,
        "cli_path": str(cli_path),
        "version_header": version_line,
        "doctor": doctor_res["json"] or doctor_res,
        "sch_netlist_api": netlist_doc_res["json"] or netlist_doc_res,
        "c_compiler": c_compiler,
    }


def main() -> int:
    """CLI 入口：输出 UTF-8 JSON 探测结果。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    report = probe_environment()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
