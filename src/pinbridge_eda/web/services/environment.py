"""工程路径、公开样例、本机状态探测与系统对话框。"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from pinbridge_eda.cli_probe import find_lceda_cli, run_cli_command
from pinbridge_eda.eda_bridge import LcedaBridgeError, find_matching_session, list_sessions
from pinbridge_eda.epro2_loader import (
    Epro2FormatError,
    MAX_EPRO2_ARCHIVE_BYTES,
    is_epro2_path,
    raise_if_legacy_project_path,
)
from pinbridge_eda.firmware.storage_and_gate import _path_is_link_or_junction
from pinbridge_eda.llm_client import MULTIMODAL_NOT_EXECUTED_NOTICE_ZH, NON_MULTIMODAL_NOTICE_ZH
from pinbridge_eda.verifier import _detect_c_compiler
from pinbridge_eda.web.storage import load_models_store, load_recent_projects

from ._facade_deps import default_repo_root, resolve_service_attr, service_function
from .models_store import _public_models

MAX_PROJECT_FILES = 2000
MAX_PROJECT_BYTES = 100 * 1024 * 1024
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_VER_RE = re.compile(r"(\d+\.\d+\.\d+(?:\.[A-Za-z0-9]+)?)")


def _repo_root() -> Path:
    return default_repo_root()


def _slugify(name: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", (name or "project").strip()).strip("_")
    return cleaned or "project"


def validate_project_path(path_str: str) -> Path:
    """校验用户显式传入的工程目录、.eprj3 文件或 .epro2 工程压缩包，防误选超大目录。"""
    clean = (path_str or "").strip().strip('"').strip("'")
    if "\x00" in clean:
        raise ValueError("工程路径包含非法空字符")
    if not clean:
        raise ValueError("请先提供有效的工程目录、.eprj3 索引文件或 .epro2 工程文件路径")

    target = Path(clean)
    if _path_is_link_or_junction(target):
        raise ValueError("工程路径不能是符号链接或目录联接")
    if not target.exists():
        raise FileNotFoundError(f"工程路径不存在: {target}")

    if target.is_file():
        raise_if_legacy_project_path(target)

    if target.is_file() and service_function(is_epro2_path)(target):
        file_size = target.stat().st_size
        if file_size > MAX_EPRO2_ARCHIVE_BYTES:
            limit_mb = MAX_EPRO2_ARCHIVE_BYTES // (1024 * 1024)
            raise Epro2FormatError(
                f"工程文件 {target.name} 体积超过安全上限（>{limit_mb} MB），已拒绝读取。",
                code="EPRO2_TOO_LARGE",
            )
        return target

    if target.is_file() and target.suffix.lower() not in {".eprj3", ".eprj2", ".eprj", ".elib"}:
        raise ValueError(f"不支持的工程文件类型: {target.suffix}")

    scan_dir = target.parent if target.is_file() else target
    if _path_is_link_or_junction(scan_dir):
        raise ValueError("工程目录不能是符号链接或目录联接")
    if not scan_dir.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {scan_dir}")

    file_count = 0
    total_bytes = 0
    for root, dirs, files in os.walk(scan_dir, followlinks=False):
        current = Path(root)
        dirs[:] = [name for name in dirs if not _path_is_link_or_junction(current / name)]
        for name in files:
            try:
                info = (current / name).lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            file_count += 1
            total_bytes += info.st_size
            if file_count > MAX_PROJECT_FILES:
                raise ValueError(f"所选目录文件数超过安全上限（>{MAX_PROJECT_FILES}），请确认未误选磁盘根目录或大仓库")
            if total_bytes > MAX_PROJECT_BYTES:
                raise ValueError("所选目录总体积超过 100MB 上限，请确认选择了正确的 .eprj3 工程文件夹")
    return target


def _example_catalog() -> list[tuple[str, str, str, Path]]:
    ex_root = resolve_service_attr("_repo_root", _repo_root)() / "examples"
    return [
        (
            "01_normal_stm32_board",
            "示例1 · 正常开发板（STM32）",
            "健康电路板 · 验证引脚网表核对代码生成与编译通过",
            ex_root / "01_normal_stm32_board",
        ),
        (
            "02_faulty_diagnostics_board",
            "示例2 · 故障排错板（故意带错）",
            "含假连接/重名/损坏行 · 验证安全拦截与人话诊断",
            ex_root / "02_faulty_diagnostics_board",
        ),
        (
            "03_revision_v1",
            "示例3 · 改版对比（V1 旧版）",
            "改版前基准工程 · 与 V2 一起测硬件改版 Diff",
            ex_root / "03_revision_v1_v2" / "v1",
        ),
        (
            "03_revision_v2",
            "示例3 · 改版对比（V2 新版）",
            "改版后新工程（换脚/改封装/新增电阻/挪坐标噪音）",
            ex_root / "03_revision_v1_v2" / "v2",
        ),
        (
            "04_pcb_layout_demo",
            "示例4 · 2D PCB 实图与排版体检（演示板）",
            "含完整 .epcb2 2D 板图 · 刻意植入 1 处同面器件重叠与 1 处丝印压焊盘",
            ex_root / "04_pcb_layout_demo",
        ),
    ]


def _friendly_display_name(project_root: str, fallback: str) -> str:
    """将内置公开测试样例的路径映射为通俗易懂的中文展示名称。"""
    norm_target = os.path.normcase(os.path.normpath(str(project_root or "")))
    for _key, friendly_name, _desc, path in service_function(_example_catalog)():
        if os.path.normcase(os.path.normpath(str(path))) == norm_target:
            return friendly_name
    return fallback


def _read_recent_projects() -> list[dict[str, Any]]:
    try:
        items = service_function(load_recent_projects)()
    except OSError:
        return []
    return service_function(_normalize_recent_projects)(items)


def _normalize_recent_projects(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        copied = dict(item)
        copied["name"] = service_function(_friendly_display_name)(
            str(copied.get("path") or ""),
            str(copied.get("name") or ""),
        )
        normalized.append(copied)
    return normalized


def list_public_examples() -> list[dict[str, Any]]:
    """列出仓库 examples/ 中的公开可复现样例工程（绝不扫描用户个人工程目录）。"""
    out: list[dict[str, Any]] = []
    for key, name, desc, path in service_function(_example_catalog)():
        if path.is_dir():
            out.append(
                {
                    "key": key,
                    "name": name,
                    "desc": desc,
                    "path": str(path),
                    "diff_only": key.startswith("03_revision_"),
                }
            )
    return out


_EDA_PROBE_LOCK = threading.Lock()
_EDA_PROBE_CACHE: tuple[float, tuple[Any, ...], dict[str, Any]] | None = None
_EDA_PROBE_TTL_SEC = 3.0


def _copy_eda_status(status: dict[str, Any]) -> dict[str, Any]:
    copied = dict(status)
    sessions = status.get("sessions")
    copied["sessions"] = [dict(s) if isinstance(s, dict) else s for s in sessions] if isinstance(sessions, list) else []
    return copied


def probe_eda_status(probe: bool = False) -> dict[str, Any]:
    """轻量探测本机嘉立创EDA专业版/国际版 CLI 与当前活跃会话（默认静态免弹窗，显式 probe=True 才执行子进程）。"""
    global _EDA_PROBE_CACHE
    cli = resolve_service_attr("find_lceda_cli", find_lceda_cli)()
    if cli is None:
        return {
            "cli_found": False,
            "connected": False,
            "client_running": False,
            "home_only": False,
            "version": None,
            "sessions": [],
            "active_session_id": None,
            "probed": False,
            "message": "未在本机检测到嘉立创EDA专业版/国际版 CLI（可离线使用工作台）",
        }

    run_cli = resolve_service_attr("run_cli_command", run_cli_command)
    sessions_fn = resolve_service_attr("list_sessions", list_sessions)
    cache_key = (str(cli), id(run_cli), id(sessions_fn))
    if not probe:
        cached = _EDA_PROBE_CACHE
        if cached is not None and (time.monotonic() - cached[0]) < _EDA_PROBE_TTL_SEC and cached[1] == cache_key:
            # 保留最近的连接详情，但本次静态读取没有执行探测。
            status = service_function(_copy_eda_status)(cached[2])
            status["probed"] = False
            return status
        return {
            "cli_found": True,
            "connected": False,
            "client_running": False,
            "home_only": False,
            "version": None,
            "sessions": [],
            "active_session_id": None,
            "probed": False,
            "message": "已检测到本地嘉立创客户端（默认离线免弹窗，点击顶部状态可检测连接）",
        }

    with _EDA_PROBE_LOCK:
        cached = _EDA_PROBE_CACHE
        if cached is not None and (time.monotonic() - cached[0]) < _EDA_PROBE_TTL_SEC and cached[1] == cache_key:
            return service_function(_copy_eda_status)(cached[2])

        version_str: str | None = None
        try:
            help_res = run_cli(cli, ["--help"], expect_json=False, timeout_sec=6)
            first_line = (help_res.get("stdout_preview") or [""])[0]
            m = _VER_RE.search(first_line)
            version_str = m.group(1) if m else (first_line[:32] or None)
        except Exception:  # noqa: BLE001
            version_str = None

        sessions: list[dict[str, Any]] = []
        active_sid: str | None = None
        connected = False
        client_running = False
        home_only = False
        msg = "嘉立创客户端未启动（点定位可自动拉起，离线解析照常可用）"
        try:
            sessions = sessions_fn()
            alive_sessions = [
                sess
                for sess in sessions
                if isinstance(sess, dict) and sess.get("sessionId") and sess.get("status") != "closed"
            ]
            client_running = bool(alive_sessions)
            project_session = service_function(find_matching_session)(alive_sessions, None)
            if project_session is not None:
                active_sid = str(project_session["sessionId"])
                connected = True
                msg = f"嘉立创 {version_str or ''} 已连接（工程就绪）".strip()
            elif client_running:
                home_only = True
                msg = f"嘉立创 {version_str or ''} 在主页面（点定位可自动打开工程）".strip()
        except (LcedaBridgeError, OSError, Exception):  # noqa: BLE001
            connected = False
            client_running = False
            home_only = False
            msg = "嘉立创客户端未启动（点定位可自动拉起，离线解析照常可用）"

        result = {
            "cli_found": True,
            "connected": connected,
            "client_running": client_running,
            "home_only": home_only,
            "version": version_str,
            "sessions": sessions,
            "active_session_id": active_sid,
            "probed": True,
            "message": msg,
        }
        _EDA_PROBE_CACHE = (time.monotonic(), cache_key, service_function(_copy_eda_status)(result))
        return result


def get_status(probe: bool = False) -> dict[str, Any]:
    """返回工作台全局就绪状态、EDA 连接、公开样例、最近工程与当前生效模型。"""
    store = resolve_service_attr("load_models_store", load_models_store)()
    models_pub = service_function(_public_models)(store)
    compiler = resolve_service_attr("_detect_c_compiler", _detect_c_compiler)()
    eda_status = service_function(probe_eda_status)(probe=probe)
    active_model = models_pub.get("active")
    return {
        "ok": True,
        "service_ready": True,
        "offline_ready": True,
        "readonly_notice": "本地只读 · 不上传工程文件",
        "app_dir": str(resolve_service_attr("_repo_root", _repo_root)().resolve()),
        "eda": eda_status,
        "compiler": {"name": compiler[0], "path": compiler[1]} if compiler else None,
        "c_compiler_available": bool(compiler is not None),
        "lceda_available": bool(eda_status.get("cli_found")),
        "llm_configured": bool(active_model and active_model.get("id")),
        "examples": service_function(list_public_examples)(),
        "recent_projects": service_function(_read_recent_projects)(),
        "active_model": active_model,
        "configured": models_pub["configured"],
        "active_vision": models_pub["active_vision"],
        "non_multimodal_notice_zh": NON_MULTIMODAL_NOTICE_ZH,
        "multimodal_not_executed_notice_zh": MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
        "configured_model_count": len(models_pub.get("configured") or []),
    }


def _bring_explorer_window_to_front(parent_folder_name: str, wait_sec: float = 1.6) -> bool:
    """在 Windows 下轮询匹配刚打开的上一级文件资源管理器窗口并瞬间置顶带到前台。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hint = (parent_folder_name or "").strip().lower()
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        deadline = time.monotonic() + max(0.3, wait_sec)

        def _find_explorer(allow_fallback: bool) -> int | None:
            exact_hwnds: list[int] = []
            fallback_hwnds: list[int] = []

            def _callback(hwnd: int, _lparam: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                cls_buf = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(hwnd, cls_buf, 64)
                if cls_buf.value != "CabinetWClass":
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                title = ""
                if length > 0:
                    t_buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, t_buf, length + 1)
                    title = t_buf.value
                if hint and hint in title.lower():
                    exact_hwnds.append(hwnd)
                else:
                    fallback_hwnds.append(hwnd)
                return True

            user32.EnumWindows(enum_proc_type(_callback), 0)
            if exact_hwnds:
                return exact_hwnds[0]
            if allow_fallback and fallback_hwnds:
                return fallback_hwnds[0]
            return None

        target_hwnd: int | None = None
        while time.monotonic() < deadline:
            target_hwnd = _find_explorer(allow_fallback=False)
            if target_hwnd:
                break
            time.sleep(0.15)
        if not target_hwnd:
            target_hwnd = _find_explorer(allow_fallback=True)
        if not target_hwnd:
            return False

        if user32.IsIconic(target_hwnd):
            user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
        # 先瞬间置顶再取消常驻置顶，使其稳稳弹出到浏览器前方且不粘着桌面
        user32.SetWindowPos(target_hwnd, -1, 0, 0, 0, 0, 0x0003)  # HWND_TOPMOST
        user32.SetWindowPos(target_hwnd, -2, 0, 0, 0, 0, 0x0003)  # HWND_NOTOPMOST
        user32.BringWindowToTop(target_hwnd)
        user32.SetForegroundWindow(target_hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


def open_app_dir() -> dict[str, Any]:
    """在系统文件管理器中打开 PinBridge-EDA 上一级目录并高亮选中程序文件夹。"""
    app_dir = resolve_service_attr("_repo_root", _repo_root)().resolve()
    if not app_dir.is_dir():
        raise FileNotFoundError(f"程序目录不存在: {app_dir}")
    parent_dir = app_dir.parent
    focused = False

    if sys.platform == "win32":
        resolve_service_attr("subprocess", subprocess).Popen(["explorer.exe", f"/select,{app_dir}"])  # noqa: S603,S607
        focus = resolve_service_attr("_bring_explorer_window_to_front", _bring_explorer_window_to_front)
        focused = focus(parent_dir.name)
    elif sys.platform == "darwin":
        resolve_service_attr("subprocess", subprocess).Popen(["open", "-R", str(app_dir)])  # noqa: S603,S607
    else:
        resolve_service_attr("subprocess", subprocess).Popen(["xdg-open", str(parent_dir)])  # noqa: S603,S607

    return {
        "ok": True,
        "path": str(app_dir),
        "parent_dir": str(parent_dir),
        "focused": focused,
        "message": f"已打开上一级目录并选中 {app_dir.name} 文件夹",
    }


def pick_project_dialog(mode: str = "dir") -> dict[str, Any]:
    """调用标准库 tkinter 打开原生文件/目录选择弹窗。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "cancelled": False,
            "dialog_unavailable": True,
            "message": f"当前环境无法打开系统文件选择框（{exc}），请直接输入工程路径。",
        }

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass
        if mode == "file":
            selected = filedialog.askopenfilename(
                title="选择嘉立创 .eprj3 索引或网页导出的 .epro2 工程文件",
                filetypes=[
                    ("嘉立创工程文件", "*.eprj3 *.epro2 *.epru"),
                    ("嘉立创工程索引", "*.eprj3"),
                    ("嘉立创工程压缩包", "*.epro2 *.epru"),
                    ("所有文件", "*.*"),
                ],
            )
        else:
            selected = filedialog.askdirectory(title="选择包含 .eprj3 的完整工程文件夹")
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "cancelled": False,
            "dialog_unavailable": True,
            "message": f"无法弹出系统文件框（{exc}），请直接粘贴工程路径。",
        }
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass

    if not selected:
        return {"ok": True, "cancelled": True, "path": None}

    validated = service_function(validate_project_path)(selected)
    return {"ok": True, "cancelled": False, "path": str(validated)}
