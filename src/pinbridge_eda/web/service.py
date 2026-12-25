"""PinBridge-EDA 本地网页工作台纯 JSON 业务聚合层（严禁拼接任何 HTML/CSS）。"""

from __future__ import annotations

import atexit
import difflib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from pinbridge_eda.cli_probe import find_lceda_cli, run_cli_command
from pinbridge_eda.diff_engine import diff_projects, render_diff_markdown
from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    bring_lceda_window_to_front,
    close_session,
    ensure_schematic_open,
    fetch_netlist_and_drc,
    find_matching_session,
    has_client_project_profile,
    highlight_targets,
    list_sessions,
    open_project,
    resolve_project_file,
)
from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.epro2_loader import Epro2FormatError, MAX_EPRO2_ARCHIVE_BYTES, is_epro2_path
from pinbridge_eda.firmware_gen import (
    _classify_blocking_gate,
    generate_firmware_bundle,
    prepend_llm_source_banner,
    render_board_pins_h,
    translate_drc_violations,
)
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.llm_client import (
    MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
    NON_MULTIMODAL_NOTICE_ZH,
    resolve_model_vision_capability,
    ADVANCED_FEATURES,
    LlmClientError,
    PROVIDER_PRESETS,
    SUBSCRIPTION_ENDPOINTS,
    _extract_code_block,
    _unwrap_markdown_fence,
    build_advanced_feature_prompt,
    check_subscription_endpoint_mismatch,
    dedupe_model_ids,
    discover_models,
    make_openai_client,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.pin_overrides import (
    apply_pin_overrides_to_analysis,
    build_pin_review_rows,
    normalize_project_key,
    sanitize_override_entries,
)
from pinbridge_eda.verifier import _detect_c_compiler
from pinbridge_eda.web.storage import (
    clear_pin_overrides,
    get_data_dir,
    load_models_store,
    load_pin_overrides,
    load_recent_projects,
    record_recent_project,
    save_models_store,
    save_pin_overrides,
    to_public_models_view,
)

MAX_PROJECT_FILES = 2000
MAX_PROJECT_BYTES = 100 * 1024 * 1024
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_VER_RE = re.compile(r"(\d+\.\d+\.\d+(?:\.[A-Za-z0-9]+)?)")


def _repo_root() -> Path:
    package = Path(__file__).resolve().parent.parent
    root = package.parent.parent
    return root if (root / "examples").is_dir() else package


def _slugify(name: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", (name or "project").strip()).strip("_")
    return cleaned or "project"


def validate_project_path(path_str: str) -> Path:
    """校验用户显式传入的工程目录、.eprj3 文件或 .epro2 工程压缩包，防误选超大目录。"""
    clean = (path_str or "").strip().strip('"').strip("'")
    if not clean:
        raise ValueError("请先提供有效的工程目录、.eprj3 索引文件或 .epro2 工程文件路径")

    target = Path(clean)
    if not target.exists():
        raise FileNotFoundError(f"工程路径不存在: {target}")

    if target.is_file() and is_epro2_path(target):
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
    if not scan_dir.is_dir():
        raise FileNotFoundError(f"工程目录不存在: {scan_dir}")

    file_count = 0
    total_bytes = 0
    for item in scan_dir.rglob("*"):
        if item.is_file():
            file_count += 1
            try:
                total_bytes += item.stat().st_size
            except OSError:
                pass
            if file_count > MAX_PROJECT_FILES:
                raise ValueError(f"所选目录文件数超过安全上限（>{MAX_PROJECT_FILES}），请确认未误选磁盘根目录或大仓库")
            if total_bytes > MAX_PROJECT_BYTES:
                raise ValueError("所选目录总体积超过 100MB 上限，请确认选择了正确的 .eprj3 工程文件夹")
    return target


def _example_catalog() -> list[tuple[str, str, str, Path]]:
    ex_root = _repo_root() / "examples"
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
    for _key, friendly_name, _desc, path in _example_catalog():
        if os.path.normcase(os.path.normpath(str(path))) == norm_target:
            return friendly_name
    return fallback


def _read_recent_projects() -> list[dict[str, Any]]:
    try:
        items = load_recent_projects()
    except OSError:
        return []
    return _normalize_recent_projects(items)


def _normalize_recent_projects(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        copied = dict(item)
        copied["name"] = _friendly_display_name(
            str(copied.get("path") or ""),
            str(copied.get("name") or ""),
        )
        normalized.append(copied)
    return normalized


def list_public_examples() -> list[dict[str, Any]]:
    """列出仓库 examples/ 中的公开可复现样例工程（绝不扫描用户个人工程目录）。"""
    out: list[dict[str, Any]] = []
    for key, name, desc, path in _example_catalog():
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
    cli = find_lceda_cli()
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

    cache_key = (str(cli), id(run_cli_command), id(list_sessions))
    if not probe:
        cached = _EDA_PROBE_CACHE
        if cached is not None and (time.monotonic() - cached[0]) < _EDA_PROBE_TTL_SEC and cached[1] == cache_key:
            return _copy_eda_status(cached[2])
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
            return _copy_eda_status(cached[2])

        version_str: str | None = None
        try:
            help_res = run_cli_command(cli, ["--help"], expect_json=False, timeout_sec=6)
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
            sessions = list_sessions()
            alive_sessions = [
                sess
                for sess in sessions
                if isinstance(sess, dict) and sess.get("sessionId") and sess.get("status") != "closed"
            ]
            client_running = bool(alive_sessions)
            project_session = find_matching_session(alive_sessions, None)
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
        _EDA_PROBE_CACHE = (time.monotonic(), cache_key, _copy_eda_status(result))
        return result


def get_status(probe: bool = False) -> dict[str, Any]:
    """返回工作台全局就绪状态、EDA 连接、公开样例、最近工程与当前生效模型。"""
    models_pub = _public_models(load_models_store())
    compiler = _detect_c_compiler()
    eda_status = probe_eda_status(probe=probe)
    active_model = models_pub.get("active")
    return {
        "ok": True,
        "service_ready": True,
        "offline_ready": True,
        "readonly_notice": "本地只读 · 不上传工程文件",
        "app_dir": str(_repo_root().resolve()),
        "eda": eda_status,
        "compiler": {"name": compiler[0], "path": compiler[1]} if compiler else None,
        "c_compiler_available": bool(compiler is not None),
        "lceda_available": bool(eda_status.get("cli_found")),
        "llm_configured": bool(active_model and active_model.get("id")),
        "examples": list_public_examples(),
        "recent_projects": _read_recent_projects(),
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
    app_dir = _repo_root().resolve()
    if not app_dir.is_dir():
        raise FileNotFoundError(f"程序目录不存在: {app_dir}")
    parent_dir = app_dir.parent
    focused = False

    if sys.platform == "win32":
        subprocess.Popen(["explorer.exe", f"/select,{app_dir}"])  # noqa: S603,S607
        focused = _bring_explorer_window_to_front(parent_dir.name)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(app_dir)])  # noqa: S603,S607
    else:
        subprocess.Popen(["xdg-open", str(parent_dir)])  # noqa: S603,S607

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

    validated = validate_project_path(selected)
    return {"ok": True, "cancelled": False, "path": str(validated)}


def _build_smt_summary(analysis: dict[str, Any]) -> dict[str, Any]:
    """根据真实器件属性统计立创基础库/扩展库占比与可优化清单。"""
    diag = analysis.get("diagnostics") or {}
    part_summary = diag.get("part_class_summary") or {}
    basic = int(part_summary.get("Basic Part", 0))
    extend = int(part_summary.get("Extended Part", 0))
    other = max(0, int(analysis.get("component_count", 0)) - basic - extend)

    comps = (analysis.get("layout_preview") or {}).get("components") or []
    ext_rows: list[dict[str, str]] = []
    for comp in comps:
        if comp.get("part_class") == "Extended Part":
            ext_rows.append(
                {
                    "designator": str(comp.get("designator") or ""),
                    "name": str(comp.get("name") or ""),
                    "footprint": str(comp.get("footprint") or "-"),
                    "current_class": "扩展库",
                    "suggestion": "建议核对立创商城同规格基础库替换，减少换料费",
                }
            )
        if len(ext_rows) >= 12:
            break

    return {
        "basic_count": basic,
        "extended_count": extend,
        "other_count": other,
        "total_count": int(analysis.get("component_count", 0)),
        "extended_items": ext_rows,
    }


def _split_diag_title_and_why(
    code: str,
    summary_zh: str,
    targets: list[str],
) -> tuple[str, str]:
    """将诊断条目拆分为简洁短标题与通俗危害原因，彻底消除标题与正文复读。"""
    joined = ", ".join(targets[:3])
    if code == "NET_CASE_MISMATCH":
        title = f"网络名大小写不一致：{joined}" if joined else "网络名大小写不一致（高危假连接）"
        why = (
            "嘉立创EDA 严格区分网络名大小写，原理图里看起来名字一样，电脑实际会按两条断开的线处理；"
            "打板回来后芯片供电或通信线直接不通。"
        )
        return title, why
    if code == "NET_TYPO_SUSPECT":
        pair = " ↔ ".join(targets[:2]) if len(targets) >= 2 else joined
        title = f"疑似网络名拼写手抖：{pair}" if pair else "检测到疑似拼写手抖的网络名"
        why = (
            "这两个网络名字高度相似（极可能少写或写反了字母），导致信号线没连到对端引脚却没有报错。"
        )
        return title, why
    if code == "SINGLE_PIN_NET":
        title = f"单端悬空网络：{joined}" if joined else "存在仅连 1 个引脚的悬空网络"
        why = (
            f"整张原理图里只有 1 个引脚挂在 {joined or '该'} 网络上，信号发出后没有接收端，通常是标签写错或忘记接对端器件。"
        )
        return title, why
    if code == "DUPLICATE_DESIGNATOR":
        title = f"存在重复器件位号：{joined}" if joined else "检测到重复器件位号"
        why = (
            "多颗不同零件用了同一个位号（如都叫 R1），合并网表和导出 BOM 贴片时会产生冲突，也无法对应生成固件引脚。"
        )
        return title, why
    if code == "MISSING_FOOTPRINT":
        title = f"器件未绑定 PCB 封装：{joined}" if joined else "部分器件缺少 PCB 封装"
        why = (
            f"当前共有 {len(targets) or '多'} 颗器件（如 {targets[0] if targets else '部分器件'}）还没指定封装，原理图转 PCB 时会直接漏件或报错。"
        )
        return title, why
    if code == "MISSING_LCSC_ID":
        title = f"未标注立创商城 C 码：{joined}" if joined else "部分器件缺少立创商城元件编号"
        why = (
            "不影响本地画图和生成测试代码，但如果后续要走嘉立创在线 SMT 贴片下单，缺少 C 码无法自动匹配贴片物料。"
        )
        return title, why
    if code.startswith("EDA_DRC_"):
        title = summary_zh.split("（")[0] if summary_zh else "编辑器 DRC 电气检查提醒"
        why = summary_zh or "嘉立创编辑器自带电气规则检查发现潜在连接风险，建议到原理图上核实。"
        return title, why

    clean_summary = (summary_zh or "").strip()
    if "：" in clean_summary:
        head, tail = clean_summary.split("：", 1)
        if head.strip() and tail.strip():
            return head.strip(), tail.strip()
    return clean_summary or code, "请按下方修改建议在原理图中核查对应器件与连线。"


def _enrich_diagnostics(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """为前端体检诊断卡片补充可点击定位的目标器件位号与清晰不重复的原因说明。"""
    comp_set = {
        str(c.get("designator") or "")
        for c in ((analysis.get("layout_preview") or {}).get("components") or [])
        if c.get("designator")
    }
    mcu_des = str((analysis.get("mcu") or {}).get("designator") or "")
    items: list[dict[str, Any]] = []

    for idx, pw in enumerate(analysis.get("parse_warnings") or [], start=1):
        code = pw.get("code") or "PARSE_WARNING"
        if code in {"ORPHAN_INDEX_FILE", "MISSING_SCHEMATIC_FILES", "EMPTY_SCHEMATIC"}:
            continue
        raw_msg = str(pw.get("message") or "").strip()
        items.append(
            {
                "id": f"pw_{idx}",
                "code": code,
                "severity": "bad",
                "title": f"工程源文件第 {pw.get('line', 0)} 行格式异常",
                "why": f"解析该行时发现不完整或截断记录，直接跳过可能导致漏读器件或网络（底层信息：{raw_msg}）。",
                "fix": "在嘉立创EDA中重新保存工程，或用 --live 模式直接拉取客户端实时网表。",
                "meta": f"{Path(str(pw.get('file') or '')).name}:{pw.get('line', 0)}",
                "target_part": mcu_des or None,
                "targets": [mcu_des] if mcu_des else [],
            }
        )

    for idx, item in enumerate(drc_zh, start=1):
        sev = str(item.get("severity") or "warning").lower()
        sev_norm = "bad" if sev == "error" else ("info" if sev == "info" else "warn")
        targets = [str(t) for t in (item.get("highlight_targets") or []) if t]
        part = next((t for t in targets if t in comp_set), None) or (targets[0] if targets else (mcu_des or None))
        code_str = str(item.get("code") or "DIAG")
        summary_zh = str(item.get("summary_zh") or "")
        title, why = _split_diag_title_and_why(code_str, summary_zh, targets)
        items.append(
            {
                "id": f"diag_{idx}",
                "code": code_str,
                "severity": sev_norm,
                "title": title,
                "why": why,
                "fix": str(item.get("fix_hint_zh") or ""),
                "meta": f"{code_str} · {', '.join(targets[:3])}" if targets else code_str,
                "target_part": part,
                "targets": targets,
            }
        )
    return items


def _resolve_client_sync_capability(validated: Path, analysis: dict[str, Any]) -> dict[str, Any]:
    """判断当前加载工程是否具备嘉立创客户端跨探针同步能力。"""
    if validated.is_file() and is_epro2_path(validated):
        return {
            "supported": False,
            "reason": "当前为离线 .epro2 工程归档，仅支持工作台画布预览定位",
        }
    try:
        proj_file = resolve_project_file(validated)
    except LcedaBridgeError:
        return {
            "supported": False,
            "reason": "当前工程缺少 .eprj3 客户端索引配置，仅支持工作台画布预览定位",
        }
    if not has_client_project_profile(proj_file):
        return {
            "supported": False,
            "reason": "当前为内置轻量离线样例，仅支持工作台画布预览定位；加载真实 .eprj3 工程时可同步客户端高亮",
        }
    return {"supported": True, "reason": ""}


_PCB_VIEW_SESSIONS: dict[str, dict[str, Any]] = {}
_PCB_VIEW_LOCK = threading.Lock()
_PCB_FILENAME = re.compile(r"(?:pcb_overview|crop_\d+_[a-z]+)\.svg", re.ASCII)


def cleanup_pcb_view_sessions() -> None:
    with _PCB_VIEW_LOCK:
        sessions = list(_PCB_VIEW_SESSIONS.values())
        _PCB_VIEW_SESSIONS.clear()
    for session in sessions:
        shutil.rmtree(session["session_dir"], ignore_errors=True)


atexit.register(cleanup_pcb_view_sessions)


def _checked_svg(directory: Path, filename: str) -> Path:
    target = directory / filename
    if (not _PCB_FILENAME.fullmatch(filename) or directory.is_symlink()
            or target.is_symlink() or target.resolve().parent != directory.resolve()):
        raise PermissionError
    if not target.is_file():
        raise FileNotFoundError
    return target


def resolve_pcb_svg_file(token: str, filename: str) -> tuple[Path, str]:
    with _PCB_VIEW_LOCK:
        session = _PCB_VIEW_SESSIONS.get(token)
        if not session or not re.fullmatch(r"[A-Za-z0-9_-]{24}", token):
            raise FileNotFoundError
        if filename not in session["allowed_files"]:
            raise PermissionError
        return _checked_svg(session["session_dir"], filename), filename


def _active_vision(store: dict[str, Any]) -> dict[str, Any]:
    active = store.get("active") or {}
    preset = next((c.get("preset") for c in store.get("configured") or []
                   if active.get("id") and c.get("id") == active["id"]), None)
    return resolve_model_vision_capability(preset, active.get("model"))


def _empty_layout(vision=None, warnings=None) -> dict[str, Any]:
    return dict(has_pcb=False, pcb_skipped=True, session_token=None, overview_url=None,
                board_bbox=None, stats={}, issue_counts=dict(total=0, overlap=0, silkscreen_on_pad=0),
                issues=[], crops=[], cropped_count=0, total_issue_count=0,
                warnings=list(warnings or []), visual_review_executed=False, visual_review_status="skipped",
                visual_review=dict(vision or resolve_model_vision_capability(),
                                   visual_review_executed=False, visual_review_status="skipped"))


def _web_layout_result(validated: Path, has_pcb: bool) -> dict[str, Any]:
    try:
        layout = _run_pcb_layout_for_web(validated)
    except Exception:
        layout = _empty_layout(_active_vision(load_models_store()))
    else:
        if layout.get("overview_url") or (not has_pcb and not layout.get("has_pcb")):
            return layout

    message = "PCB 图面生成失败，已降级跳过渲染（原工程含 PCB，请人工复核）。"
    failed = _empty_layout(layout.get("visual_review"), layout.get("warnings") or [message])
    failed.update(has_pcb=True, pcb_skipped=False, render_failed=True, error_message=message,
                  visual_review_status="not_executed")
    failed["visual_review"]["visual_review_status"] = "not_executed"
    return failed


def _run_pcb_layout_for_web(validated: Path) -> dict[str, Any]:
    vision = _active_vision(load_models_store())
    session_dir = Path(tempfile.mkdtemp(prefix="pinbridge_pcb_"))
    registered = False
    try:
        res = inspect_and_render_pcb_layout(validated, session_dir, max_crops=8,
                                            provider_id=vision["provider_id"], model=vision["model"])
        review = dict(res.get("visual_review") or vision, notice_zh=NON_MULTIMODAL_NOTICE_ZH,
                      visual_review_executed=False, visual_review_status="not_executed")
        if not res.get("has_pcb") or res.get("pcb_skipped"):
            return _empty_layout(review, res.get("warnings"))

        token = secrets.token_urlsafe(18)
        prefix = f"/api/pcb-svg/{token}/"
        allowed_files = set()

        def register_file(path: str) -> str:
            name = Path(path).name
            if Path(path) != _checked_svg(session_dir, name):
                raise PermissionError
            allowed_files.add(name)
            return name

        overview = register_file(res["overview_svg"])
        crops = []
        for raw in res["crops"]:
            name = register_file(raw["path"])
            crop = {k: raw[k] for k in ("index", "tag", "code", "side", "bbox", "view_bbox", "summary")}
            crops.append(dict(crop, filename=name, url=prefix + name))
        by_index = {crop["index"]: crop for crop in crops}
        issues = []
        for index, issue in enumerate(res["issues"], 1):
            crop = by_index.get(index, {})
            issues.append(dict(issue, index=index, crop_url=crop.get("url"), crop_filename=crop.get("filename")))
        result = {k: res[k] for k in ("board_bbox", "stats", "issue_counts", "cropped_count",
                                      "total_issue_count", "warnings")}
        result.update(has_pcb=True, pcb_skipped=False, session_token=token, overview_url=prefix + overview,
                      visual_review_executed=False, visual_review_status="not_executed",
                      crops=crops, issues=issues, visual_review=review)
        with _PCB_VIEW_LOCK:
            _PCB_VIEW_SESSIONS[token] = dict(session_dir=session_dir, allowed_files=allowed_files)
            registered = True
            if len(_PCB_VIEW_SESSIONS) > 8:
                oldest = _PCB_VIEW_SESSIONS.pop(next(iter(_PCB_VIEW_SESSIONS)))
                shutil.rmtree(oldest["session_dir"], ignore_errors=True)
        return result
    finally:
        if not registered:
            shutil.rmtree(session_dir, ignore_errors=True)


def run_analyze(
    project_path: str,
    mcu_designator: str | None = None,
    live: bool = False,
    session_id: str | None = None,
) -> dict[str, Any]:
    """执行工程解析、拓扑恢复、电气体检与 SMT 成本摘要，并更新最近工程缓存。"""
    validated = validate_project_path(project_path)
    analysis = analyze_project(validated, mcu_designator=mcu_designator or None)

    drc_items: list[Any] | None = None
    live_data: dict[str, Any] | None = None
    if live:
        sessions = list_sessions()
        if session_id:
            candidates = [s for s in sessions if str(s.get("sessionId")) == str(session_id)]
            matched = find_matching_session(candidates, None)
        else:
            matched = find_matching_session(sessions, validated) or find_matching_session(sessions, None)
        if not matched:
            raise LcedaBridgeError("未发现有效的工程会话，请先在嘉立创EDA中打开工程")
        sid = str(matched["sessionId"])
        page_info = ensure_schematic_open(sid)
        live_data = {"session_id": sid, "schematic_page": page_info}
        if page_info.get("alreadyOpen") or page_info.get("opened"):
            fetched = fetch_netlist_and_drc(sid)
            errors = fetched.get("errors") or []
            if isinstance(errors, str):
                errors = [errors]
            fetched_errors = [item for item in errors if isinstance(item, str)]
            drc_available = not any("drc" in item.lower() for item in fetched_errors)
            drc_items = fetched.get("drcViolations") if isinstance(fetched.get("drcViolations"), list) else []
            live_data.update({
                "component_count": len(fetched.get("components") or []),
                "has_netlist": bool(fetched.get("netlist")),
                "errors": fetched_errors,
                "drc_available": drc_available,
                "drc_violation_count": len(drc_items) if drc_available else None,
            })
        else:
            live_data["errors"] = ["未打开原理图图页，无法读取实时网表与 DRC，请打开图页后重试"]

    drc_zh = translate_drc_violations(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    diagnostics_cards = _enrich_diagnostics(analysis, drc_zh)
    smt_summary = _build_smt_summary(analysis)

    display_name = _friendly_display_name(
        str(analysis.get("project_root") or ""),
        str(analysis.get("project_name") or Path(analysis["project_root"]).name),
    )
    analysis["project_name"] = display_name

    health = analysis.get("project_health") or {}
    layout_check = _empty_layout()
    recent_warning = {}
    if not health.get("is_orphan_index") and health.get("has_schematics"):
        layout_check = _web_layout_result(validated, bool(analysis.get("has_pcb")))
        recent = {
            "name": display_name,
            "path": analysis["project_root"],
            "mcu": (analysis.get("mcu") or {}).get("name") or "",
            "components": analysis.get("component_count", 0),
            "nets": analysis.get("net_count", 0),
        }
        try:
            record_recent_project(recent)
        except OSError:
            recent_warning["recent_projects_warning"] = "无法写入最近工程记录（目录只读或权限受限）"

    live_hint = None
    if not live and len(analysis.get("parse_warnings") or []) >= 3:
        live_hint = "离线解析告警较多，建议启用实时会话模式从嘉立创客户端获取在线网表。"

    return {
        "ok": True,
        "analysis": analysis,
        "diagnostics_cards": diagnostics_cards,
        "smt_summary": smt_summary,
        "pin_review": build_pin_review_rows(
            analysis,
            load_pin_overrides(normalize_project_key(analysis.get("project_root") or validated)),
        ),
        "client_sync_capability": _resolve_client_sync_capability(validated, analysis),
        "live": live_data,
        "live_fallback_hint": live_hint,
        "layout_check": layout_check,
        "recent_projects": _read_recent_projects(),
        **recent_warning,
    }


def _resolve_override_key(validated: Path) -> str:
    """根据用户传入路径解析与 analysis['project_root'] 一致的工程外持久化键。"""
    if validated.is_file() and not is_epro2_path(validated):
        return normalize_project_key(validated.parent)
    return normalize_project_key(validated)


class StaleAiArtifactError(ValueError):
    """导出的 AI 生成产物已因引脚确认、HAL 切换或二次生成失败而失效。"""

    def __init__(self, message: str, *, code: str = "STALE_AI_ARTIFACTS"):
        super().__init__(message)
        self.code = code
        self.ai_cache_invalidated = True


_PROJECT_AI_CACHE_LOCK = threading.RLock()
_PROJECT_AI_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _cache_bucket_key(proj_key: str) -> tuple[str, str]:
    return (str(get_data_dir().resolve()), str(proj_key or ""))


def _overrides_fingerprint(proj_key: str) -> str:
    record = load_pin_overrides(proj_key)
    raw = json.dumps(record or {}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _compute_config_version(
    proj_key: str,
    *,
    hal_target: str = "generic",
    mcu_designator: str | None = None,
    rev: int = 0,
) -> str:
    hal_norm = (hal_target or "generic").strip().lower()
    mcu_norm = str(mcu_designator or "").strip().upper()
    ov_fp = _overrides_fingerprint(proj_key)
    payload = f"{proj_key}|{hal_norm}|{mcu_norm}|{ov_fp}|{rev}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _get_or_init_ai_cache_locked(proj_key: str) -> dict[str, Any]:
    bkey = _cache_bucket_key(proj_key)
    entry = _PROJECT_AI_CACHE.get(bkey)
    if entry is None:
        entry = {
            "revision": 0,
            "last_hal_target": None,
            "last_mcu_designator": None,
            "last_overrides_fp": None,
            "ai_config_version": "",
            "last_invalidation_reason": "",
            "llm_artifacts": {},
            "llm_verify_trace": None,
            "advanced_features": {},
        }
        _PROJECT_AI_CACHE[bkey] = entry
    return entry


def _entry_has_cached_ai(entry: dict[str, Any]) -> bool:
    return bool(
        entry.get("llm_artifacts")
        or entry.get("llm_verify_trace")
        or entry.get("advanced_features")
        or entry.get("ai_config_version")
    )


def invalidate_project_ai_cache(
    proj_key: str,
    *,
    reason: str = "",
    hal_target: str | None = None,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """彻底作废指定工程在服务端的过期 AI 生成源码、校验日志与高级功能缓存。"""
    with _PROJECT_AI_CACHE_LOCK:
        entry = _get_or_init_ai_cache_locked(proj_key)
        had_ai = _entry_has_cached_ai(entry)
        entry["revision"] = int(entry.get("revision") or 0) + 1
        entry["llm_artifacts"] = {}
        entry["llm_verify_trace"] = None
        entry["advanced_features"] = {}
        entry["ai_config_version"] = ""
        entry["last_invalidation_reason"] = reason
        if hal_target is not None:
            entry["last_hal_target"] = (hal_target or "generic").strip().lower()
        if mcu_designator is not None:
            entry["last_mcu_designator"] = str(mcu_designator or "").strip().upper()
        entry["last_overrides_fp"] = _overrides_fingerprint(proj_key)
        cfg_ver = _compute_config_version(
            proj_key,
            hal_target=str(entry.get("last_hal_target") or "generic"),
            mcu_designator=entry.get("last_mcu_designator"),
            rev=entry["revision"],
        )
    return {
        "ai_cache_invalidated": True,
        "had_cached_ai": had_ai,
        "reason": reason,
        "config_version": cfg_ver,
    }


def clear_project_ai_cache() -> None:
    with _PROJECT_AI_CACHE_LOCK:
        _PROJECT_AI_CACHE.clear()


def _resolve_cache_project_key(project_path: str, mcu_designator: str | None = None) -> str:
    validated = validate_project_path(project_path)
    try:
        analysis = analyze_project(validated, mcu_designator=mcu_designator or None)
        return normalize_project_key(analysis.get("project_root") or validated)
    except Exception:  # noqa: BLE001
        return _resolve_override_key(validated)


def save_project_pin_overrides(
    project_path: str,
    entries: list[dict[str, Any]] | None = None,
    *,
    reset: bool = False,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """保存或重置指定工程的工程外引脚人工确认记录，作废过期 AI 缓存并返回最新确认表视图。"""
    validated = validate_project_path(project_path)
    analysis = analyze_project(validated, mcu_designator=mcu_designator or None)
    proj_key = normalize_project_key(analysis.get("project_root") or validated)
    if reset:
        clear_pin_overrides(proj_key)
        saved = None
    else:
        record = sanitize_override_entries(analysis, entries)
        if record.get("entries"):
            saved = save_pin_overrides(proj_key, record)
        else:
            clear_pin_overrides(proj_key)
            saved = None
    invalidation = invalidate_project_ai_cache(
        proj_key,
        reason="pin_overrides_reset" if reset else "pin_overrides_saved",
        mcu_designator=mcu_designator,
    )
    return {
        "ok": True,
        "reset": bool(reset),
        "pin_review": build_pin_review_rows(analysis, saved),
        "ai_cache_invalidated": True,
        "ai_invalidation_reason": invalidation["reason"],
        "config_version": invalidation["config_version"],
    }


def _build_verify_trace(
    analysis: dict[str, Any],
    bundle: dict[str, Any],
    llm_trace_data: dict[str, Any] | None,
    *,
    active_model: dict[str, Any] | None = None,
    duration_sec: float | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """将门禁拦截、网表一致性核对、C 编译结果与 LLM 自修复轨迹统一整理为结构化步骤列表与文本日志。"""
    steps: list[dict[str, Any]] = [
        {
            "t": "Step 1",
            "kind": "read",
            "title": f"读取工程网表 · {analysis.get('component_count', 0)} 器件 / {analysis.get('net_count', 0)} 网络",
        }
    ]
    mcu = analysis.get("mcu")
    if mcu:
        steps.append(
            {
                "t": "Step 2",
                "kind": "read",
                "title": f"主控引脚映射 · {mcu['designator']} ({mcu['name']})，已连 {mcu['connected_pins']}/{mcu['total_pins']} 脚",
            }
        )

    if bundle.get("blocked"):
        reasons = bundle.get("blocking_reasons") or []
        steps.append(
            {
                "t": "Gate",
                "kind": "intercept",
                "title": f"安全门禁拦截（{bundle.get('block_category') or 'BLOCKED'}）",
                "reason": "；".join(reasons),
                "fix": bundle.get("guidance_zh") or "请按体检诊断修正问题后重试",
                "result": "已阻止写出误导性头文件，仅产出诊断报告",
                "resultOk": False,
                "jump": "check",
            }
        )
    else:
        if llm_trace_data and llm_trace_data.get("rounds"):
            for r in llm_trace_data["rounds"]:
                ver = r.get("verification") or {}
                att = r.get("attempt", 1)
                lat_ms = r.get("latency_ms")
                lat_suffix = f" · {round(float(lat_ms) / 1000.0, 2)}s" if isinstance(lat_ms, (int, float)) else ""
                if ver.get("ok"):
                    steps.append(
                        {
                            "t": f"LLM #{att}",
                            "kind": "done",
                            "title": f"头文件模型输出已通过引脚网表核对（覆盖 {ver.get('checked_pins', 0)}/{ver.get('expected_signal_pins', 0)} 信号脚{lat_suffix}）",
                        }
                    )
                else:
                    steps.append(
                        {
                            "t": f"LLM #{att}",
                            "kind": "intercept",
                            "title": f"头文件模型第 {att} 轮输出未通过引脚网表核对（已拦截{lat_suffix}）",
                            "reason": "；".join((ver.get("errors") or [])[:3]) or "存在网表不一致宏定义",
                            "fix": "已将精准错误回传模型触发自修复重试" if r.get("feedback_sent") else "已达到最大重试次数",
                            "result": "等待下一轮修正" if r.get("feedback_sent") else "未通过门禁",
                            "resultOk": False,
                        }
                    )

        if llm_trace_data and llm_trace_data.get("source_rounds"):
            for sr in llm_trace_data["source_rounds"]:
                s_att = sr.get("attempt", 1)
                s_lat_ms = sr.get("latency_ms")
                s_lat_suffix = f" · {round(float(s_lat_ms) / 1000.0, 2)}s" if isinstance(s_lat_ms, (int, float)) else ""
                if sr.get("ok"):
                    steps.append(
                        {
                            "t": f"C Code #{s_att}",
                            "kind": "done",
                            "title": f"自检代码模型输出已通过语法/编译检查（{sr.get('compiler') or '静态语法'}{s_lat_suffix}）",
                        }
                    )
                else:
                    s_errs = sr.get("errors") or ([sr["error"]] if sr.get("error") else [])
                    steps.append(
                        {
                            "t": f"C Code #{s_att}",
                            "kind": "intercept",
                            "title": f"自检代码模型第 {s_att} 轮检查未通过{s_lat_suffix}",
                            "reason": "；".join(str(x) for x in s_errs[:3]) or "存在语法或编译器错误",
                            "fix": "已回退本机确定性自检模板" if sr.get("fallback") else "已将报错回传模型重试修正",
                            "result": "已回退安全模板" if sr.get("fallback") else "等待下一轮修正",
                            "resultOk": False,
                        }
                    )

        if llm_trace_data and llm_trace_data.get("report_rounds"):
            for rr in llm_trace_data["report_rounds"]:
                r_att = rr.get("attempt", 1)
                r_lat_ms = rr.get("latency_ms")
                r_lat_suffix = f" · {round(float(r_lat_ms) / 1000.0, 2)}s" if isinstance(r_lat_ms, (int, float)) else ""
                if rr.get("ok"):
                    steps.append(
                        {
                            "t": f"Report #{r_att}",
                            "kind": "done",
                            "title": f"诊断报告模型输出完成（基于真实网表与实测校验数据{r_lat_suffix}）",
                        }
                    )
                else:
                    steps.append(
                        {
                            "t": f"Report #{r_att}",
                            "kind": "intercept",
                            "title": f"诊断报告模型生成异常：{rr.get('error') or '返回为空'}{r_lat_suffix}",
                            "reason": str(rr.get("error") or "请求或内容异常"),
                            "fix": "已回退本机结构化诊断报告模板",
                            "result": "已回退标准报告",
                            "resultOk": False,
                        }
                    )

        ver = bundle.get("verification") or {}
        syn = bundle.get("syntax_check") or {}
        if ver.get("ok"):
            cov_disp = str(
                ver.get("coverage_display")
                or f"{ver.get('checked_pins', 0)}/{ver.get('expected_signal_pins', 0)} 信号脚"
            )
            steps.append(
                {
                    "t": "Verify",
                    "kind": "done",
                    "title": f"引脚与网表逐一核对一致 · {cov_disp}",
                }
            )
        else:
            steps.append(
                {
                    "t": "Verify",
                    "kind": "intercept",
                    "title": "头文件 @pinbridge 一致性校验未通过",
                    "reason": "；".join((ver.get("errors") or [])[:3]),
                    "fix": "请检查手动修改或模型输出是否偏离原理图真值",
                    "result": "校验失败",
                    "resultOk": False,
                }
            )

        comp_label = f"{syn.get('compiler')} 实测" if syn.get("compiler_checked") else "静态语法检查"
        if syn.get("ok"):
            steps.append(
                {
                    "t": "Compile",
                    "kind": "done",
                    "title": f"C 语法核验通过（{comp_label}）",
                }
            )
        else:
            steps.append(
                {
                    "t": "Compile",
                    "kind": "intercept",
                    "title": f"C 编译检查失败（{comp_label}）",
                    "reason": "；".join((syn.get("errors") or [])[:2]),
                    "fix": "请排查头文件宏定义或引脚名称冲突",
                    "result": "编译未通过",
                    "resultOk": False,
                }
            )

    llm_meta = bundle.get("llm") or {}
    model_label = str(
        (active_model or {}).get("model")
        or llm_meta.get("model")
        or ""
    ).strip()
    is_llm_run = bool(model_label or llm_meta.get("used"))
    dur_suffix = f" · 总耗时 {duration_sec:.1f}s" if duration_sec is not None else ""
    if is_llm_run:
        source_line = f"生成来源：大模型辅助生成（模型：{model_label or '已配置大模型'}）{dur_suffix}"
    else:
        source_line = f"生成来源：本机按原理图网表提取（非大模型生成）{dur_suffix}"

    raw_lines = [
        f"校验轨迹 · {analysis.get('project_name') or '未命名工程'} · {(mcu or {}).get('name', '未识别主控')}",
        source_line,
        "-" * 60,
    ]
    for st in steps:
        raw_lines.append(f"[{st['t']}] {st['title']}")
        if st.get("kind") == "intercept":
            raw_lines.append(f"  -> 原因：{st.get('reason', '')}")
            raw_lines.append(f"  -> 处理：{st.get('fix', '')}")
            raw_lines.append(f"  -> 结果：{st.get('result', '')}")
    return steps, "\n".join(raw_lines)


def run_generate(
    project_path: str,
    mcu_designator: str | None = None,
    allow_warnings: bool = False,
    use_llm: bool = False,
    llm_targets: list[str] | None = None,
    hal_target: str = "generic",
) -> dict[str, Any]:
    """执行真实代码生成与校验门禁，返回生成的全部文件内容与轨迹。"""
    t0 = time.monotonic()
    validated = validate_project_path(project_path)
    base_slug = _slugify(validated.stem if validated.is_file() else validated.name)
    run_id = secrets.token_hex(4)
    out_dir = get_data_dir() / "runs" / (f"{base_slug}_llm_{run_id}" if use_llm else f"{base_slug}_{run_id}")

    llm_client_fn = None
    active_model_used: dict[str, Any] | None = None
    model_name = ""
    if use_llm:
        store = load_models_store()
        active = store.get("active") or {}
        active_id = active.get("id")
        chosen = next((m for m in store.get("configured") or [] if m.get("id") == active_id), None)
        if chosen is None:
            raise ValueError("尚未配置或选择生效模型，请先到「模型设置」填入密钥")
        models = chosen.get("models") or []
        model_name = str(active.get("model") or (models[0] if models else "") or chosen.get("name") or "")
        proto_raw = chosen.get("protocol")
        resolved_proto = None if proto_raw in {None, "", "auto"} else str(proto_raw)
        llm_client_fn = make_openai_client(
            provider_id=chosen.get("preset") or "custom",
            api_key=chosen.get("api_key") or "",
            model=model_name,
            base_url=chosen.get("base_url") or None,
            protocol=resolved_proto,
            retry_policy=str(chosen.get("retry") or "default"),
        )
        active_model_used = {"id": chosen.get("id"), "name": chosen.get("name"), "model": model_name}

    bundle = generate_firmware_bundle(
        validated,
        out_dir,
        allow_warnings=allow_warnings,
        llm_client_fn=llm_client_fn,
        mcu_designator=mcu_designator or None,
        llm_model_name=model_name or None,
        llm_full_suite=use_llm,
        llm_targets=llm_targets,
        pin_overrides=lambda root: load_pin_overrides(normalize_project_key(root)),
        hal_target=hal_target,
    )
    analysis = bundle["analysis"]
    files_map = bundle.get("files") or {}

    def _read_opt(key: str) -> str:
        fp = files_map.get(key)
        if fp and Path(fp).is_file():
            return Path(fp).read_text(encoding="utf-8")
        return ""

    llm_trace_raw = _read_opt("llm_trace")
    llm_trace_data = None
    if llm_trace_raw:
        try:
            llm_trace_data = json.loads(llm_trace_raw)
        except json.JSONDecodeError:
            llm_trace_data = None

    duration_sec = round(time.monotonic() - t0, 1)
    trace_steps, trace_raw = _build_verify_trace(
        analysis,
        bundle,
        llm_trace_data,
        active_model=active_model_used,
        duration_sec=duration_sec,
    )

    hal_norm = (hal_target or "generic").strip().lower()
    mcu_norm = str(mcu_designator or "").strip().upper()
    proj_key = normalize_project_key(analysis.get("project_root") or validated)
    ov_fp = _overrides_fingerprint(proj_key)
    ai_cache_invalidated = False
    _target_artifact_map = {
        "pins": ("header", "board_pins.h"),
        "bringup": ("source", "bringup_test.c"),
        "report": ("report", "report.md"),
    }

    with _PROJECT_AI_CACHE_LOCK:
        cache_entry = _get_or_init_ai_cache_locked(proj_key)
        prev_hal = cache_entry.get("last_hal_target")
        prev_mcu = cache_entry.get("last_mcu_designator")
        prev_ov = cache_entry.get("last_overrides_fp")
        config_changed = (
            (prev_hal is not None and prev_hal != hal_norm)
            or (prev_mcu is not None and prev_mcu != mcu_norm)
            or (prev_ov is not None and prev_ov != ov_fp)
        )
        if config_changed:
            if _entry_has_cached_ai(cache_entry):
                ai_cache_invalidated = True
            cache_entry["revision"] = int(cache_entry.get("revision") or 0) + 1
            cache_entry["llm_artifacts"] = {}
            cache_entry["llm_verify_trace"] = None
            cache_entry["advanced_features"] = {}
            cache_entry["ai_config_version"] = ""
            cache_entry["last_invalidation_reason"] = (
                "hal_target_changed" if (prev_hal is not None and prev_hal != hal_norm) else "config_changed"
            )
        elif not use_llm and _entry_has_cached_ai(cache_entry):
            # 显式重跑确定性生成且配置版本仍存在时，不混入旧 AI 产物，保持失效标记清晰
            ai_cache_invalidated = True
            cache_entry["revision"] = int(cache_entry.get("revision") or 0) + 1
            cache_entry["llm_artifacts"] = {}
            cache_entry["llm_verify_trace"] = None
            cache_entry["advanced_features"] = {}
            cache_entry["ai_config_version"] = ""
            cache_entry["last_invalidation_reason"] = "local_regenerated"
        cache_entry["last_hal_target"] = hal_norm
        cache_entry["last_mcu_designator"] = mcu_norm
        cache_entry["last_overrides_fp"] = ov_fp
        cfg_ver = _compute_config_version(
            proj_key,
            hal_target=hal_norm,
            mcu_designator=mcu_designator,
            rev=int(cache_entry.get("revision") or 0),
        )
        if use_llm:
            req_targets = list(llm_targets) if llm_targets else ["pins", "bringup", "report"]
            llm_meta = bundle.get("llm") or {}
            actual_gen = set(llm_meta.get("generated_files") or [])
            ok_map = {
                "pins": bool(llm_meta.get("header_ok", bundle.get("ok"))),
                "bringup": bool(llm_meta.get("source_ok", bundle.get("ok"))),
                "report": bool(llm_meta.get("report_ok", bundle.get("ok"))),
            }
            if bundle.get("blocked") or not bundle.get("ok"):
                # 失败时清理本次请求目标的旧源码与旧校验日志，防止“旧源码配新日志”
                for tid in req_targets:
                    pair = _target_artifact_map.get(tid)
                    if pair:
                        cache_entry["llm_artifacts"].pop(tid, None)
                        cache_entry["llm_artifacts"].pop(pair[1], None)
                cache_entry["llm_verify_trace"] = None
                cache_entry["llm_artifacts"].pop("trace", None)
                cache_entry["llm_artifacts"].pop("verify_trace.log", None)
                if not cache_entry["llm_artifacts"]:
                    cache_entry["ai_config_version"] = ""
            else:
                if cache_entry.get("ai_config_version") != cfg_ver:
                    cache_entry["llm_artifacts"] = {}
                for tid in req_targets:
                    pair = _target_artifact_map.get(tid)
                    if not pair:
                        continue
                    file_key, fname = pair
                    content = _read_opt(file_key)
                    if tid in actual_gen and ok_map.get(tid) and content:
                        cache_entry["llm_artifacts"][tid] = content
                        cache_entry["llm_artifacts"][fname] = content
                    else:
                        cache_entry["llm_artifacts"].pop(tid, None)
                        cache_entry["llm_artifacts"].pop(fname, None)
                cache_entry["llm_verify_trace"] = trace_raw
                cache_entry["llm_artifacts"]["trace"] = trace_raw
                cache_entry["llm_artifacts"]["verify_trace.log"] = trace_raw
                cache_entry["ai_config_version"] = cfg_ver

    return {
        "ok": bool(bundle.get("ok")),
        "blocked": bool(bundle.get("blocked")),
        "firmware_skipped": bool(bundle.get("firmware_skipped")),
        "block_category": bundle.get("block_category"),
        "blocking_reasons": bundle.get("blocking_reasons") or [],
        "guidance_zh": bundle.get("guidance_zh") or "",
        "pcb_skipped": bool(bundle.get("pcb_skipped")),
        "verification_level": bundle.get("verification_level"),
        "power_on_review": bundle.get("power_on_review"),
        "verification": bundle.get("verification"),
        "syntax_check": bundle.get("syntax_check"),
        "verification_breakdown": bundle.get("verification_breakdown"),
        "l4_constraints": bundle.get("l4_constraints"),
        "pin_overrides_summary": bundle.get("pin_overrides_summary"),
        "hal_target": bundle.get("hal_target", "generic"),
        "preserved_user_hal_files": bundle.get("preserved_user_hal_files") or [],
        "config_version": cfg_ver,
        "ai_cache_invalidated": ai_cache_invalidated,
        "llm": bundle.get("llm"),
        "duration_sec": duration_sec,
        "active_model": active_model_used,
        "output_dir": str(out_dir),
        "artifacts": {
            "board_pins_h": _read_opt("header"),
            "bringup_test_c": _read_opt("source"),
            "report_md": _read_opt("report"),
            "verify_trace": trace_steps,
            "verify_trace_raw": trace_raw,
            **({"pinbridge_hal_h": _read_opt("hal_header")} if files_map.get("hal_header") else {}),
            **({"hal_stm32_c": _read_opt("hal_stm32")} if files_map.get("hal_stm32") else {}),
            **({"hal_stc51_c": _read_opt("hal_stc51")} if files_map.get("hal_stc51") else {}),
            **({"hal_esp32_c": _read_opt("hal_esp32")} if files_map.get("hal_esp32") else {}),
            **({"hal_esp32_cmake": _read_opt("hal_esp32_cmake")} if files_map.get("hal_esp32_cmake") else {}),
            **({"hal_ch32_c": _read_opt("hal_ch32")} if files_map.get("hal_ch32") else {}),
            **({"hal_ch32_makefile": _read_opt("hal_ch32_makefile")} if files_map.get("hal_ch32_makefile") else {}),
            **({"hal_generic_c": _read_opt("hal_generic")} if files_map.get("hal_generic") else {}),
            **({"hal_makefile": _read_opt("hal_makefile")} if files_map.get("hal_makefile") else {}),
        },
        "analysis": analysis,
    }


def _safe_zip_part(raw: str, fallback: str) -> str:
    """清理用于 ZIP 文件名的板卡名或模型名，避免非法路径字符。"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(raw or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:80] or fallback


def build_export_zip(payload: dict[str, Any]) -> tuple[str, bytes]:
    """将当前视图下已生成的文件在内存中打包为 ZIP 字节流返回，并拦截过期的生成产物。"""
    raw_files = payload.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ValueError("当前视图下没有可打包的已生成文件")

    ai_items = [
        item for item in raw_files
        if isinstance(item, dict) and item.get("is_llm") is True
    ]
    project_path_raw = str(payload.get("project_path") or "").strip()
    req_cfg_ver = str(payload.get("config_version") or "").strip()
    check_ai = bool(ai_items) or payload.get("include_ai") is True
    versions = {str(item.get("config_version") or "").strip() for item in raw_files if isinstance(item, dict)}
    versions.add(req_cfg_ver)
    versions.discard("")
    if (check_ai and (project_path_raw or req_cfg_ver)) or (project_path_raw and versions):
        stale_msg = "引脚配置或 HAL 目标已变更，旧 AI 生成代码已失效，请重新生成或改导出本机确定性代码"
        if not project_path_raw:
            raise StaleAiArtifactError(stale_msg)
        mcu_des = payload.get("mcu_designator") or None
        hal_norm = (str(payload.get("hal_target") or "generic")).strip().lower()
        proj_key = _resolve_cache_project_key(project_path_raw, mcu_designator=mcu_des)
        with _PROJECT_AI_CACHE_LOCK:
            entry = _get_or_init_ai_cache_locked(proj_key)
            current_ver = _compute_config_version(
                proj_key,
                hal_target=hal_norm,
                mcu_designator=mcu_des,
                rev=int(entry.get("revision") or 0),
            )
            cached_ai_ver = str(entry.get("ai_config_version") or "")
            if versions - {current_ver} and not check_ai:
                raise StaleAiArtifactError(
                    "配置已变更，旧本地代码已失效，请重新生成后再导出", code="STALE_LOCAL_ARTIFACTS"
                )
            if check_ai and (cached_ai_ver != current_ver or versions - {current_ver}):
                raise StaleAiArtifactError(stale_msg)
            cached_llm = entry.get("llm_artifacts") or {}
            cached_adv = entry.get("advanced_features") or {}
            for item in ai_items:
                fid = str(item.get("file_id") or "").strip()
                fname = Path(str(item.get("filename") or "").replace("\\", "/")).name
                content = str(item.get("content") if item.get("content") is not None else "")
                if fid.startswith("adv:"):
                    feat_key = fid.split(":", 1)[1]
                    cached_obj = cached_adv.get(feat_key)
                    if not cached_obj or cached_obj.get("config_version") != current_ver:
                        raise StaleAiArtifactError(stale_msg)
                    if content and cached_obj.get("content") != content:
                        raise StaleAiArtifactError(stale_msg)
                else:
                    expected = cached_llm.get(fid) if fid in cached_llm else cached_llm.get(fname)
                    if expected is None or (content and expected != content):
                        raise StaleAiArtifactError(stale_msg)

    board_part = _safe_zip_part(str(payload.get("board_name") or ""), "PinBridgeBoard")
    view_part = _safe_zip_part(str(payload.get("view_label") or ""), "本机提取")
    zip_filename = f"{board_part}_{view_part}.zip"

    _ALLOWED_HAL_ZIP_PATHS = frozenset({
        "hal/stm32_hal.c",
        "hal/stc51_hal.c",
        "hal/esp32_hal.c",
        "hal/CMakeLists.txt.esp32.example",
        "hal/ch32_hal.c",
        "hal/Makefile.ch32.example",
        "hal/generic.c",
        "hal/Makefile.stm32.example",
    })
    buf = io.BytesIO()
    written_names: set[str] = set()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            raw_name = str(item.get("filename") or "").strip().replace("\\", "/")
            if raw_name in _ALLOWED_HAL_ZIP_PATHS:
                safe_name = raw_name
            else:
                base_name = Path(raw_name).name
                safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base_name).strip(".")
            content = item.get("content")
            if not safe_name or content is None:
                continue
            if safe_name in written_names:
                continue
            written_names.add(safe_name)
            zf.writestr(safe_name, str(content).encode("utf-8"))

    if not written_names:
        raise ValueError("未包含有效的可导出文件内容")

    return zip_filename, buf.getvalue()


def run_advanced_feature(
    project_path: str,
    feature_id: str,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """调用已配置大模型执行 3 项高级功能（严格基于当前工程真实解析结果）。"""
    feat = ADVANCED_FEATURES.get(feature_id)
    if feat is None:
        raise ValueError(f"未知的高级功能: {feature_id}")

    store = load_models_store()
    active = store.get("active") or {}
    active_id = active.get("id")
    chosen = next((m for m in store.get("configured") or [] if m.get("id") == active_id), None)
    if chosen is None:
        return {
            "ok": False,
            "model_required": True,
            "feature_id": feature_id,
            "filename": feat["filename"],
            "error": "尚未配置或选择生效模型，请先前往「模型设置」填入密钥。",
        }

    validated = validate_project_path(project_path)
    analysis = analyze_project(
        validated,
        mcu_designator=mcu_designator or None,
        include_layout_preview=True,
    )
    overrides = load_pin_overrides(normalize_project_key(analysis.get("project_root") or validated))
    if overrides:
        analysis, _ = apply_pin_overrides_to_analysis(analysis, overrides)
    health = analysis.get("project_health") or {}
    if health.get("is_orphan_index") or not health.get("has_schematics"):
        raise ValueError("当前工程缺少配套原理图文件，请先打开完整工程文件夹后再使用高级功能")
    if feat["content_type"] == "c":
        _block_cat, blocking, guidance_zh = _classify_blocking_gate(analysis)
        if blocking:
            raise ValueError(guidance_zh or blocking[0])

    board_pins_h = ""
    if feature_id == "peripheral_driver":
        if not analysis.get("mcu"):
            raise ValueError("当前工程未检测到主控 MCU，无法生成对齐 board_pins.h 的外设驱动模板（可通过换主控手动指定）")
        board_pins_h = render_board_pins_h(analysis)
    elif analysis.get("mcu"):
        board_pins_h = render_board_pins_h(analysis)

    models = chosen.get("models") or []
    model_name = active.get("model") or (models[0] if models else "") or chosen.get("name")
    client_fn = make_openai_client(
        provider_id=chosen.get("preset") or "custom",
        api_key=chosen.get("api_key") or "",
        model=model_name,
        base_url=chosen.get("base_url") or None,
        protocol=None if chosen.get("protocol") in {None, "", "auto"} else chosen.get("protocol"),
        retry_policy=str(chosen.get("retry") or "default"),
        timeout_sec=120,
        max_total_sec=None,
        max_tokens=None,
    )
    t0 = time.monotonic()
    messages = build_advanced_feature_prompt(feature_id, analysis, board_pins_h=board_pins_h)
    resp = client_fn(messages)
    raw_content = str(resp.get("content") or "").strip()
    content = _extract_code_block(raw_content) if feat["content_type"] == "c" else _unwrap_markdown_fence(raw_content)
    if not content.strip():
        raise LlmClientError("模型返回内容为空，请重试或切换其他模型")
    resolved_model = str(resp.get("model") or model_name)
    content = prepend_llm_source_banner(
        content,
        resolved_model,
        is_markdown=(feat["content_type"] != "c"),
    )
    duration_sec = round(time.monotonic() - t0, 1)
    proj_key = normalize_project_key(analysis.get("project_root") or validated)
    with _PROJECT_AI_CACHE_LOCK:
        entry = _get_or_init_ai_cache_locked(proj_key)
        hal_cur = str(entry.get("last_hal_target") or "generic")
        cfg_ver = _compute_config_version(
            proj_key,
            hal_target=hal_cur,
            mcu_designator=mcu_designator,
            rev=int(entry.get("revision") or 0),
        )
        entry.setdefault("advanced_features", {})[feature_id] = {
            "content": content,
            "model": resolved_model,
            "config_version": cfg_ver,
        }
        if not entry.get("ai_config_version"):
            entry["ai_config_version"] = cfg_ver

    return {
        "ok": True,
        "model_required": False,
        "feature_id": feature_id,
        "title": feat["title"],
        "filename": feat["filename"],
        "content_type": feat["content_type"],
        "content": content,
        "model": resolved_model,
        "provider_name": str(chosen.get("name") or ""),
        "latency_ms": resp.get("latency_ms"),
        "duration_sec": duration_sec,
        "config_version": cfg_ver,
        "disclaimer": "需接入大模型 · 结果仅供参考，通电与打样前请人工复核",
    }


def _build_bom_csv_lines(analysis: dict[str, Any]) -> list[str]:
    comps = (analysis.get("layout_preview") or {}).get("components") or []
    rows = []
    for c in sorted(comps, key=lambda x: str(x.get("designator") or "")):
        rows.append(
            f"{c.get('designator','')},{c.get('name','')},{c.get('footprint','')},{c.get('part_class','')}"
        )
    return rows


def run_diff(
    v1_path: str,
    v2_path: str,
    highlight: bool = False,
    session_id: str | None = None,
) -> dict[str, Any]:
    """对比 V1/V2 工程电气语义变更，过滤坐标噪音并附带 V2 画布预览数据。"""
    p1 = validate_project_path(v1_path)
    p2 = validate_project_path(v2_path)
    diff_res = diff_projects(p1, p2)
    v1_ana = analyze_project(p1)
    v2_ana = analyze_project(p2)

    bom_lines = list(
        difflib.unified_diff(
            _build_bom_csv_lines(v1_ana),
            _build_bom_csv_lines(v2_ana),
            fromfile="a/bom.csv",
            tofile="b/bom.csv",
            lineterm="",
        )
    )
    bom_patch = ("\n".join(bom_lines) + "\n") if bom_lines else ""

    comp_changes = diff_res.get("component_changes") or []
    added_n = sum(1 for c in comp_changes if c.get("change") == "added")
    removed_n = sum(1 for c in comp_changes if c.get("change") == "removed")
    modified_n = sum(1 for c in comp_changes if c.get("change") == "modified")
    remapped_n = len(diff_res.get("remapped_signals") or [])

    live_hl: dict[str, Any] | None = None
    if highlight:
        ht = diff_res.get("highlight_targets") or {}
        comps = ht.get("components") or []
        nets = ht.get("nets") or []
        if comps or nets:
            live_hl = run_highlight(
                components=comps,
                nets=nets,
                session_id=session_id,
                project_path=str(p2),
            )

    return {
        "ok": True,
        **diff_res,
        "kpi_counts": {
            "added": added_n,
            "removed": removed_n,
            "modified": modified_n,
            "remapped": remapped_n,
        },
        "bom_patch": bom_patch,
        "report_md": render_diff_markdown(diff_res),
        "v2_layout_preview": v2_ana.get("layout_preview"),
        "live_highlight": live_hl,
    }


def run_highlight(
    components: list[str] | None = None,
    pins: list[str] | None = None,
    nets: list[str] | None = None,
    session_id: str | None = None,
    project_path: str | None = None,
) -> dict[str, Any]:
    """联动嘉立创EDA客户端实时高亮定位；仅开主页面或未打开工程时自动打开目标工程并置前。"""
    comps = [str(x).strip() for x in (components or []) if str(x).strip()]
    pin_list = [str(x).strip() for x in (pins or []) if str(x).strip()]
    net_list = [str(x).strip() for x in (nets or []) if str(x).strip()]
    if not (comps or pin_list or net_list):
        raise ValueError("请至少提供一个需要高亮定位的目标（器件位号、引脚或网络名）")

    try:
        project_file: Path | None = None
        if project_path:
            validated = validate_project_path(project_path)
            if validated.is_file() and is_epro2_path(validated):
                return {
                    "ok": False,
                    "offline": True,
                    "auto_opened": False,
                    "message": (
                        "当前加载的是离线 .epro2 工程归档，仅支持工作台画布预览定位；"
                        "如需联动嘉立创客户端画布高亮，请打开本地 .eprj3 工程文件夹。"
                    ),
                }
            project_file = resolve_project_file(validated)

        sessions = list_sessions()
        sid: str | None = None
        opened_now = False

        if project_file is not None:
            matched = find_matching_session(sessions, project_file)
            if matched is not None:
                sid = str(matched["sessionId"])
            elif session_id:
                # 检查传入 session_id 是否确实指向目标工程或已打开工程（排除主页面空会话）
                matched_explicit = find_matching_session(
                    [s for s in sessions if str(s.get("sessionId") or "") == str(session_id)],
                    project_file,
                )
                if matched_explicit is not None:
                    sid = str(matched_explicit["sessionId"])
        else:
            if session_id:
                matched_explicit = find_matching_session(
                    [s for s in sessions if str(s.get("sessionId") or "") == str(session_id)],
                    None,
                )
                if matched_explicit is not None:
                    sid = str(matched_explicit["sessionId"])
            if not sid:
                matched_any = find_matching_session(sessions, None)
                if matched_any is not None:
                    sid = str(matched_any["sessionId"])

        if not sid and project_file is not None:
            if not has_client_project_profile(project_file):
                return {
                    "ok": False,
                    "offline": True,
                    "auto_opened": False,
                    "message": (
                        "当前加载的是内置轻量离线样例（缺少完整客户端图页索引），已在工作台预览中完成定位；"
                        "打开真实嘉立创 .eprj3 工程时会自动在客户端打开并跳转高亮。"
                    ),
                }
            opened = open_project(project_file, headless=False)
            sid = str(opened["sessionId"])
            opened_now = True

        if not sid:
            return {
                "ok": False,
                "offline": True,
                "auto_opened": False,
                "message": "当前嘉立创仅停留在主页面且未传入工程路径；已在工作台画布预览中完成定位。",
            }

        page_info = ensure_schematic_open(sid)
        if not (page_info.get("alreadyOpen") or page_info.get("opened")):
            if opened_now:
                try:
                    close_session(sid, destroy=True)
                except Exception:  # noqa: BLE001
                    pass
            return {
                "ok": False,
                "offline": True,
                "auto_opened": False,
                "message": (
                    "该工程缺少嘉立创客户端所需的完整图页索引（如内置轻量离线样例），"
                    "已在工作台预览中完成定位；使用真实嘉立创 .eprj3 工程时会自动在客户端打开并跳转高亮。"
                ),
            }

        hl_res = highlight_targets(
            sid,
            components=comps or None,
            pins=pin_list or None,
            nets=net_list or None,
            zoom=True,
        )
        ok_hl = bool(hl_res.get("crossProbed") or hl_res.get("selected"))
        focused = False
        if ok_hl:
            focused = bring_lceda_window_to_front(project_file.stem if project_file else None)

        target_desc = ", ".join(comps or net_list or pin_list)
        if ok_hl:
            msg = (
                f"已自动在嘉立创打开工程并定位高亮: {target_desc}"
                if opened_now
                else f"已在嘉立创画布中定位并高亮: {target_desc}"
            )
        else:
            msg = f"已在客户端打开工程，但当前图页未匹配到目标: {target_desc}"

        return {
            "ok": ok_hl,
            "offline": False,
            "auto_opened": opened_now,
            "focused": focused,
            "session_id": sid,
            "highlight": hl_res,
            "message": msg,
        }
    except (LcedaBridgeError, OSError) as exc:
        return {
            "ok": False,
            "offline": True,
            "auto_opened": False,
            "message": f"嘉立创实时连接未就绪（{exc}），已在工作台预览中完成高亮。",
        }


def _build_crop_region(
    sch: dict[str, Any] | None,
    cx: float,
    cy: float,
    marker_label: str,
    half_span: float = 160.0,
) -> dict[str, Any] | None:
    """提取聚焦坐标周边局部真实器件与导线坐标（纯 JSON，供前端渲染高可读矢量视口）。"""
    if not sch:
        return None
    min_x, max_x = cx - half_span, cx + half_span
    min_y, max_y = cy - half_span * 0.65, cy + half_span * 0.65
    comps_out: list[dict[str, Any]] = []
    for comp in sch.get("components") or []:
        x = float(comp.get("x") or 0.0)
        y = float(comp.get("y") or 0.0)
        if min_x <= x <= max_x and min_y <= y <= max_y:
            comps_out.append(
                {
                    "designator": str(comp.get("designator") or ""),
                    "name": str(comp.get("name") or ""),
                    "x": round(x, 2),
                    "y": round(y, 2),
                }
            )
            if len(comps_out) >= 24:
                break

    wires_out: list[dict[str, float]] = []
    for w in sch.get("wire_segments") or []:
        sx, sy = float(w.get("start_x") or 0.0), float(w.get("start_y") or 0.0)
        ex, ey = float(w.get("end_x") or 0.0), float(w.get("end_y") or 0.0)
        if (
            max(sx, ex) >= min_x
            and min(sx, ex) <= max_x
            and max(sy, ey) >= min_y
            and min(sy, ey) <= max_y
        ):
            wires_out.append(
                {
                    "x1": round(sx, 2),
                    "y1": round(sy, 2),
                    "x2": round(ex, 2),
                    "y2": round(ey, 2),
                }
            )
            if len(wires_out) >= 60:
                break

    return {
        "bounds": {
            "min_x": round(min_x, 2),
            "max_x": round(max_x, 2),
            "min_y": round(min_y, 2),
            "max_y": round(max_y, 2),
        },
        "marker": {"x": round(cx, 2), "y": round(cy, 2), "label": marker_label},
        "components": comps_out,
        "wires": wires_out,
    }


def run_layout_check(project_path: str, kind: str = "sch") -> dict[str, Any]:
    """基于真实工程数据扫描可选图面排版关注项，返回纯 JSON 局部坐标视口及裁切槽位。"""
    validated = validate_project_path(project_path)
    parsed = parse_eprj3_project(validated)
    health = parsed.get("project_health") or {}
    if health.get("is_orphan_index") or not health.get("has_schematics"):
        return {
            "ok": True,
            "kind": kind,
            "incomplete": True,
            "has_pcb": False,
            "layout_check": _empty_layout(),
            "pcb_skipped": True,
            "items": [],
            "message": "缺少原理图文件，无法执行图面坐标扫描。",
        }

    schematics = parsed.get("schematics") or []
    first_sch = schematics[0] if schematics else None

    if kind == "pcb":
        lc = _web_layout_result(validated, bool(parsed.get("has_pcb") or health.get("has_pcb")))
        items = []
        response = dict(ok=True, kind=kind, has_pcb=lc["has_pcb"], pcb_skipped=lc["pcb_skipped"],
                        layout_check=lc, items=items)
        if lc.get("render_failed"):
            response.update(render_failed=True, error_message=lc["error_message"])
            return response
        if not lc["has_pcb"]:
            response["message"] = "当前工程未发现 .epcb2 板图文件，已跳过 PCB 图面检查。"
            return response
        for issue in lc["issues"]:
            bbox = issue["bbox"]
            silk = issue["code"] == "PCB_SILKSCREEN_ON_PAD"
            items.append(dict(
                id=f"pcb_{issue['index']}", name="丝印压焊盘" if silk else "疑似同面重叠",
                severity="warn", hits=1, rule=issue["code"], what=issue["message"],
                fix="请核对丝印与焊盘间距。" if silk else "请核对器件外形与装配间距。",
                crop_image_url=issue["crop_url"], crop_svg=None, crop_region=None,
                crop_coord=f"{bbox['x1']:.1f}, {bbox['y1']:.1f} mil", crop_layer=issue["side"],
                target_ref=next(iter(issue["targets"]), None), target_type="component",
            ))
        if not items:
            items.append(dict(id="pcb_overview", name="PCB 总览", severity="ok", hits=0,
                              rule="同面重叠与丝印压焊盘", what="坐标初筛未发现疑点。",
                              fix="请结合板图人工复核。", crop_image_url=lc["overview_url"],
                              crop_svg=None, crop_region=None, crop_coord="整板", crop_layer="PCB",
                              target_ref=None, target_type="component"))
        return response

    # 原理图坐标级轻量筛查
    items: list[dict[str, Any]] = []
    sch_by_name: dict[str, dict[str, Any]] = {}
    floating_hits: list[dict[str, Any]] = []
    coord_buckets: dict[tuple[str, int, int], list[dict[str, Any]]] = {}
    missing_fp: list[dict[str, Any]] = []

    for sch in schematics:
        sname = sch.get("title") or sch.get("schematic") or "Sheet1"
        sch_by_name[sname] = sch
        wires = sch.get("wire_segments") or []
        for lbl in sch.get("floating_net_labels") or []:
            lx, ly = float(lbl.get("x") or 0.0), float(lbl.get("y") or 0.0)
            on_wire = any(
                min(float(w["start_x"]), float(w["end_x"])) - 0.5 <= lx <= max(float(w["start_x"]), float(w["end_x"])) + 0.5
                and min(float(w["start_y"]), float(w["end_y"])) - 0.5 <= ly <= max(float(w["start_y"]), float(w["end_y"])) + 0.5
                for w in wires
            )
            if not on_wire:
                floating_hits.append({"sheet": sname, "val": lbl.get("value"), "x": lx, "y": ly})

        for comp in sch.get("components") or []:
            des = str(comp.get("designator") or "").strip()
            if not des:
                continue
            cx = float(comp.get("x") or 0.0)
            cy = float(comp.get("y") or 0.0)
            bucket_key = (sname, int(round(cx / 5.0)), int(round(cy / 5.0)))
            coord_buckets.setdefault(bucket_key, []).append({"des": des, "x": cx, "y": cy})
            if not comp.get("footprint"):
                missing_fp.append({"sheet": sname, "des": des, "x": cx, "y": cy})

    overlaps = [
        (k, v) for k, v in coord_buckets.items() if len({item["des"] for item in v}) > 1
    ]

    if floating_hits:
        first = floating_hits[0]
        target_sch = sch_by_name.get(first["sheet"], first_sch)
        lbl_name = str(first["val"] or "")
        items.append(
            {
                "id": "sch_floating_label",
                "name": "网络标签疑似未吸合导线",
                "severity": "warn",
                "hits": len(floating_hits),
                "rule": "网络标签坐标未落在任意导线线段包围盒内",
                "what": f"例如标签 {lbl_name} 位于 ({first['x']:.1f}, {first['y']:.1f})，附近未检测到重合导线。",
                "fix": "在嘉立创EDA原理图中将该网络标签拖动吸附到导线端点。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_region": _build_crop_region(target_sch, first["x"], first["y"], lbl_name or "悬空标签"),
                "crop_coord": f"({first['x']:.1f}, {first['y']:.1f})",
                "crop_layer": f"原理图 · {first['sheet']}",
                "target_ref": lbl_name,
                "target_type": "net",
            }
        )
    if overlaps:
        (sname, _bx, _by), refs = overlaps[0]
        target_sch = sch_by_name.get(sname, first_sch)
        ref_names = sorted({r["des"] for r in refs})
        cx, cy = refs[0]["x"], refs[0]["y"]
        items.append(
            {
                "id": "sch_overlap",
                "name": "器件坐标距离过近或重叠",
                "severity": "warn",
                "hits": len(overlaps),
                "rule": "同图页器件原点间距 < 5 单位",
                "what": f"图页 {sname} 中 {', '.join(ref_names[:4])} 坐标重合或过近，容易导致位号重叠。",
                "fix": "适当拉开相邻器件间距，避免位号文字互遮。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_region": _build_crop_region(target_sch, cx, cy, ref_names[0]),
                "crop_coord": f"({cx:.1f}, {cy:.1f})",
                "crop_layer": f"原理图 · {sname}",
                "target_ref": ref_names[0],
                "target_type": "component",
            }
        )
    if missing_fp:
        first_fp = missing_fp[0]
        target_sch = sch_by_name.get(first_fp["sheet"], first_sch)
        items.append(
            {
                "id": "sch_missing_fp",
                "name": "器件缺少封装标注",
                "severity": "warn",
                "hits": len(missing_fp),
                "rule": "原理图器件未绑定 PCB 封装",
                "what": f"共 {len(missing_fp)} 颗器件缺少封装（例如 {first_fp['des']}），转 PCB 时会漏件。",
                "fix": "为对应器件绑定标准 PCB 封装后再导出制板。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_region": _build_crop_region(target_sch, first_fp["x"], first_fp["y"], first_fp["des"]),
                "crop_coord": f"({first_fp['x']:.1f}, {first_fp['y']:.1f})",
                "crop_layer": f"原理图 · {first_fp['sheet']}",
                "target_ref": first_fp["des"],
                "target_type": "component",
            }
        )

    if not items:
        comps = (first_sch or {}).get("components") or []
        cx = sum(float(c.get("x") or 0.0) for c in comps[:12]) / max(1, min(12, len(comps))) if comps else 0.0
        cy = sum(float(c.get("y") or 0.0) for c in comps[:12]) / max(1, min(12, len(comps))) if comps else 0.0
        first_des = str(comps[0].get("designator") or "") if comps else ""
        items.append(
            {
                "id": "sch_clean",
                "name": "原理图坐标与标签吸附检查",
                "severity": "ok",
                "hits": 0,
                "rule": "检查悬空标签、器件坐标重叠与封装缺失",
                "what": "当前未发现悬空网络标签、器件重叠或缺失封装异常。",
                "fix": "排版与引脚标签状态良好，可直接生成固件或导出制板。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_region": _build_crop_region(first_sch, cx, cy, first_des or "总览"),
                "crop_coord": f"({cx:.1f}, {cy:.1f})" if comps else "—",
                "crop_layer": f"原理图 · {(first_sch or {}).get('title') or 'Sheet1'}",
                "target_ref": first_des or None,
                "target_type": "component",
            }
        )

    return {
        "ok": True,
        "kind": "sch",
        "pcb_skipped": bool(health.get("pcb_skipped")),
        "items": items,
    }


def _preset_templates() -> list[dict[str, Any]]:
    templates: list[dict[str, Any]] = []
    for pid, meta in PROVIDER_PRESETS.items():
        sub = SUBSCRIPTION_ENDPOINTS.get(pid)
        templates.append(
            {
                "id": pid,
                "name": meta.get("vendor") or pid,
                "base_url": meta.get("base_url") or "",
                "env_key": meta.get("env_key") or "",
                "default_model": meta.get("default_model") or "",
                "tier": meta.get("tier") or "economy",
                "supports_vision": meta.get("supports_vision", "unknown"),
                "subscription_endpoints": sub,
            }
        )
    return templates


def _public_models(store: dict[str, Any]) -> dict[str, Any]:
    pub = to_public_models_view(store)
    vision = _active_vision(pub)
    pub.update(active_vision=vision, non_multimodal_notice_zh=NON_MULTIMODAL_NOTICE_ZH,
               multimodal_not_executed_notice_zh=MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
    if pub["active"]:
        pub["active"] = dict(pub["active"], supports_vision=vision["supports_vision"],
                             multimodal_notice_zh=MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
                             vision_status=vision["vision_status"], notice_zh=NON_MULTIMODAL_NOTICE_ZH)
    for item in pub["configured"]:
        preset = item["preset"]
        capability = resolve_model_vision_capability(preset, item["default_model"])
        item.update(supports_vision=capability["supports_vision"], vision_status=capability["vision_status"],
                    model_vision_map={m: resolve_model_vision_capability(preset, m)["supports_vision"]
                                      for m in item["models"]})
    return pub


def get_models_state() -> dict[str, Any]:
    """获取本机已配置模型（密钥已脱敏）、订阅端点参考与程序所在绝对路径。"""
    pub = _public_models(load_models_store())
    return {
        "ok": True,
        **pub,
        "app_dir": str(_repo_root().resolve()),
        "presets": _preset_templates(),
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS,
    }


def _saved_model_key(existing: dict[str, Any] | None, base_url: str) -> str:
    if not existing or not existing.get("api_key"):
        return ""

    def origin(url: str) -> tuple[str, str]:
        parsed = urllib.parse.urlsplit(url.strip())
        return parsed.scheme.lower(), parsed.netloc.lower()

    if base_url and origin(base_url) != origin(str(existing.get("base_url") or "")):
        raise ValueError("API 地址已变更，请重新输入对应的 API 密钥")
    return str(existing["api_key"])


def discover_models_for_web(payload: dict[str, Any]) -> dict[str, Any]:
    """代理检测可用模型列表；编辑已保存配置未重输密钥时自动复用本机已存密钥，绝不回传明文 Key。"""
    store = load_models_store()
    configured: list[dict[str, Any]] = list(store.get("configured") or [])
    edit_id = str(payload.get("id") or "").strip()
    kind = str(payload.get("kind") or "preset").strip()
    preset_id = str(payload.get("preset") or payload.get("provider") or "").strip()
    raw_key = str(payload.get("api_key") or "").strip()
    raw_base_url = str(payload.get("base_url") or "").strip()
    raw_proto = str(payload.get("protocol") or "").strip()

    existing = None
    if edit_id:
        existing = next((m for m in configured if m.get("id") == edit_id), None)
    if existing is None and kind == "preset" and preset_id:
        existing = next((m for m in configured if m.get("kind") == "preset" and m.get("preset") == preset_id), None)

    effective_pid = preset_id or (str(existing.get("preset") or "") if existing and existing.get("kind") == "preset" else "")
    preset_base = str((PROVIDER_PRESETS.get(effective_pid) or {}).get("base_url") or "").strip()
    resolved_base_url = raw_base_url or (str(existing.get("base_url") or "").strip() if existing else "") or preset_base

    resolved_key = raw_key
    if not raw_key or "••••" in raw_key:
        resolved_key = _saved_model_key(existing, resolved_base_url)

    if raw_proto and raw_proto != "auto":
        resolved_proto: str | None = raw_proto
    elif existing and existing.get("protocol") not in {None, "", "auto"}:
        resolved_proto = str(existing.get("protocol"))
    else:
        resolved_proto = None

    res = discover_models(
        resolved_base_url,
        resolved_key,
        provider_id=effective_pid or None,
        protocol=resolved_proto,
    )
    # 二次剥离安全兜底：绝不向前端返回任何密钥字段
    res.pop("api_key", None)
    return res


_MODELS_LOCK = threading.RLock()


def mutate_models(payload: dict[str, Any]) -> dict[str, Any]:
    """保存、切换或删除本机模型配置，含 sk-sp- 与按量地址错配硬阻断。"""
    action = str(payload.get("action") or "save")
    if action in {"test", "check_mismatch"}:
        return _apply_model_action(payload, action)
    with _MODELS_LOCK:
        return _apply_model_action(payload, action)


def _apply_model_action(payload: dict[str, Any], action: str) -> dict[str, Any]:
    store = load_models_store()
    configured: list[dict[str, Any]] = list(store.get("configured") or [])
    active = store.get("active")

    if action == "check_mismatch":
        res = check_subscription_endpoint_mismatch(
            str(payload.get("api_key") or ""),
            str(payload.get("base_url") or ""),
            provider_id=payload.get("provider_id") or None,
            protocol=payload.get("protocol") or None,
        )
        return {"ok": True, **res}

    if action == "test":
        target_id = str(payload.get("id") or "").strip()
        if target_id:
            found = next((m for m in configured if m.get("id") == target_id), None)
            if not found:
                raise ValueError("未找到指定的模型配置")
            provider_id = str(found.get("preset") or "custom")
            api_key = str(found.get("api_key") or "")
            base_url = str(found.get("base_url") or "")
            protocol = None if found.get("protocol") in {None, "", "auto"} else str(found.get("protocol"))
            models_list = dedupe_model_ids(found.get("models") or [])
            default_choice = str(found.get("default_model") or (models_list[0] if models_list else ""))
            model_name = str(payload.get("model") or default_choice or found.get("name") or "")
        else:
            provider_id = str(payload.get("preset") or payload.get("custom_id") or "custom").strip()
            api_key = str(payload.get("api_key") or "").strip()
            base_url = str(payload.get("base_url") or "").strip()
            raw_proto = str(payload.get("protocol") or "").strip()
            protocol = None if raw_proto in {"", "auto"} else raw_proto
            models_in = [str(m).strip() for m in (payload.get("models") or []) if str(m).strip()]
            model_name = str(payload.get("model") or (models_in[0] if models_in else "")).strip()

        t0 = time.monotonic()
        try:
            client_fn = make_openai_client(
                provider_id=provider_id,
                api_key=api_key or None,
                model=model_name or None,
                base_url=base_url or None,
                protocol=protocol,
            )
            resp = client_fn([{"role": "user", "content": "请仅回复OK"}])
            latency_ms = int(resp.get("latency_ms") or round((time.monotonic() - t0) * 1000))
            reply_text = str(resp.get("content") or "").strip()
            if not reply_text:
                return {
                    "ok": False,
                    "latency_ms": latency_ms,
                    "model": str(resp.get("model") or model_name),
                    "error": "模型返回内容为空",
                    "message": "连接测试失败：模型返回内容为空",
                }
            return {
                "ok": True,
                "latency_ms": latency_ms,
                "model": str(resp.get("model") or model_name),
                "reply_preview": reply_text[:60],
                "message": f"连接成功（{latency_ms} ms）",
            }
        except LlmClientError as exc:
            return {
                "ok": False,
                "latency_ms": int(round((time.monotonic() - t0) * 1000)),
                "error": str(exc),
                "message": f"连接测试失败：{exc}",
            }

    if action == "set_active":
        target_id = str(payload.get("id") or "")
        found = next((m for m in configured if m.get("id") == target_id), None)
        if not found:
            raise ValueError("未找到指定的模型配置")
        models = dedupe_model_ids(found.get("models") or [])
        default_choice = str(found.get("default_model") or (models[0] if models else ""))
        chosen_model = str(payload.get("model") or default_choice or found.get("name") or target_id).strip()
        if chosen_model and chosen_model not in models:
            models = dedupe_model_ids([*models, chosen_model])
        found["models"] = models
        if chosen_model:
            found["default_model"] = chosen_model
        store["configured"] = configured
        store["active"] = {"id": target_id, "name": found.get("name"), "model": chosen_model}
        save_models_store(store)
        return get_models_state()

    if action == "delete":
        target_id = str(payload.get("id") or "")
        configured = [m for m in configured if m.get("id") != target_id]
        store["configured"] = configured
        if isinstance(active, dict) and active.get("id") == target_id:
            if configured:
                first = configured[0]
                f_models = first.get("models") or []
                store["active"] = {
                    "id": first.get("id"),
                    "name": first.get("name"),
                    "model": f_models[0] if f_models else first.get("name"),
                }
            else:
                store["active"] = None
        save_models_store(store)
        return get_models_state()

    if action == "save":
        kind = str(payload.get("kind") or "preset")
        edit_id = str(payload.get("id") or "").strip()
        raw_key = str(payload.get("api_key") or "").strip()
        preset_id = str(payload.get("preset") or "").strip()

        existing = None
        if edit_id:
            existing = next((m for m in configured if m.get("id") == edit_id), None)
        if existing is None and kind == "preset" and preset_id:
            existing = next((m for m in configured if m.get("kind") == "preset" and m.get("preset") == preset_id), None)

        requested_url = str(payload.get("base_url") or "").strip()
        if kind == "preset" and not requested_url:
            requested_url = str((PROVIDER_PRESETS.get(preset_id) or {}).get("base_url") or "")
        resolved_key = raw_key
        if not raw_key or "••••" in raw_key:
            resolved_key = _saved_model_key(existing, requested_url)
            if not resolved_key:
                raise ValueError("请填写有效的 API 密钥")
        if kind == "preset":
            meta = PROVIDER_PRESETS.get(preset_id)
            if not meta:
                raise ValueError(f"未知的预设提供商: {preset_id}")
            name = str(meta.get("vendor") or preset_id)
            base_url = str(payload.get("base_url") or "").strip() or str(meta.get("base_url") or "")
            protocol = str(payload.get("protocol") or "").strip() or "auto"
            default_models = [str(meta.get("default_model") or "")]
        else:
            custom_id = str(payload.get("custom_id") or "").strip()
            if not re.match(r"^[a-z][a-z0-9-]*$", custom_id):
                raise ValueError("Provider ID 需以小写字母开头，仅含小写字母、数字和连字符")
            base_url = str(payload.get("base_url") or "").strip()
            if not base_url:
                raise ValueError("请填写自定义 API 地址")
            parsed_url = urllib.parse.urlparse(base_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                raise ValueError("API 地址格式无效，需以 http:// 或 https:// 开头")
            name = str(payload.get("name") or "").strip() or custom_id
            protocol = str(payload.get("protocol") or "openai").strip()
            default_models = []

        mismatch = check_subscription_endpoint_mismatch(
            resolved_key,
            base_url,
            provider_id=preset_id or None,
            protocol=None if protocol == "auto" else protocol,
        )
        if mismatch.get("mismatch"):
            return {
                "ok": False,
                "blocked_by_mismatch": True,
                "error": mismatch["reason"],
                "mismatch": mismatch,
                **_public_models(store),
            }

        models_in = dedupe_model_ids(payload.get("models") or [])
        models = models_in or dedupe_model_ids(default_models)
        selected_model = str(payload.get("selected_model") or payload.get("active_model") or "").strip()
        if selected_model:
            models = dedupe_model_ids([*models, selected_model])
        chosen_model = selected_model or (models[0] if models else name)
        entry_id = existing.get("id") if existing else (preset_id if kind == "preset" else f"custom_{payload.get('custom_id')}_{int(time.time())}")

        record = {
            "id": entry_id,
            "kind": kind,
            "preset": preset_id if kind == "preset" else str(payload.get("custom_id") or ""),
            "name": name,
            "base_url": base_url,
            "protocol": protocol,
            "retry": str(payload.get("retry") or "default"),
            "models": models,
            "default_model": chosen_model,
            "api_key": resolved_key,
        }

        if existing is not None:
            idx = configured.index(existing)
            configured[idx] = record
        else:
            configured.append(record)

        store["configured"] = configured
        if store.get("active") is None or payload.get("set_active") or (
            isinstance(store.get("active"), dict) and store["active"].get("id") == entry_id
        ):
            store["active"] = {
                "id": entry_id,
                "name": name,
                "model": chosen_model,
            }

        save_models_store(store)
        return get_models_state()

    raise ValueError(f"不支持的模型操作: {action}")
