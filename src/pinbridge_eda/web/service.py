"""PinBridge-EDA 本地网页工作台纯 JSON 业务聚合层（严禁拼接任何 HTML/CSS）。"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
import urllib.parse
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
from pinbridge_eda.firmware_gen import generate_firmware_bundle, translate_drc_violations
from pinbridge_eda.llm_client import (
    PROVIDER_PRESETS,
    SUBSCRIPTION_ENDPOINTS,
    check_subscription_endpoint_mismatch,
    make_openai_client,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import _detect_c_compiler
from pinbridge_eda.web.storage import (
    get_data_dir,
    load_models_store,
    load_recent_projects,
    record_recent_project,
    save_models_store,
    to_public_models_view,
)

MAX_PROJECT_FILES = 2000
MAX_PROJECT_BYTES = 100 * 1024 * 1024
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_VER_RE = re.compile(r"(\d+\.\d+\.\d+(?:\.[A-Za-z0-9]+)?)")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _slugify(name: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", (name or "project").strip()).strip("_")
    return cleaned or "project"


def validate_project_path(path_str: str) -> Path:
    """校验用户显式传入的工程目录或 .eprj3 文件，防误选超大目录。"""
    clean = (path_str or "").strip().strip('"').strip("'")
    if not clean:
        raise ValueError("请先提供有效的工程目录或 .eprj3 文件路径")

    target = Path(clean)
    if not target.exists():
        raise FileNotFoundError(f"工程路径不存在: {target}")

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
            "健康电路板 · 验证零幻觉生成代码与编译通过",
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
    ]


def _friendly_display_name(project_root: str, fallback: str) -> str:
    """将内置公开测试样例的路径映射为通俗易懂的中文展示名称。"""
    norm_target = os.path.normcase(os.path.normpath(str(project_root or "")))
    for _key, friendly_name, _desc, path in _example_catalog():
        if os.path.normcase(os.path.normpath(str(path))) == norm_target:
            return friendly_name
    return fallback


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


def list_public_examples() -> list[dict[str, str]]:
    """列出仓库 examples/ 中的公开可复现样例工程（绝不扫描用户个人工程目录）。"""
    out: list[dict[str, str]] = []
    for key, name, desc, path in _example_catalog():
        if path.is_dir():
            out.append({"key": key, "name": name, "desc": desc, "path": str(path)})
    return out


def probe_eda_status() -> dict[str, Any]:
    """轻量探测本机嘉立创EDA专业版/国际版 CLI 与当前活跃会话（区分主页面与已打开工程）。"""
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
            "message": "未在本机检测到嘉立创EDA专业版/国际版 CLI（可离线使用工作台）",
        }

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

    return {
        "cli_found": True,
        "connected": connected,
        "client_running": client_running,
        "home_only": home_only,
        "version": version_str,
        "sessions": sessions,
        "active_session_id": active_sid,
        "message": msg,
    }


def get_status() -> dict[str, Any]:
    """返回工作台全局就绪状态、EDA 连接、公开样例、最近工程与当前生效模型。"""
    models_pub = to_public_models_view(load_models_store())
    compiler = _detect_c_compiler()
    return {
        "ok": True,
        "service_ready": True,
        "readonly_notice": "本地只读 · 不上传工程文件",
        "eda": probe_eda_status(),
        "compiler": {"name": compiler[0], "path": compiler[1]} if compiler else None,
        "examples": list_public_examples(),
        "recent_projects": _normalize_recent_projects(load_recent_projects()),
        "active_model": models_pub.get("active"),
        "configured_model_count": len(models_pub.get("configured") or []),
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
                title="选择嘉立创工程文件夹或 .eprj3 索引文件",
                filetypes=[("嘉立创工程索引", "*.eprj3"), ("所有文件", "*.*")],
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


def _enrich_diagnostics(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """为前端体检诊断卡片补充可点击定位的目标器件位号与清晰原因说明。"""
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
        items.append(
            {
                "id": f"pw_{idx}",
                "code": code,
                "severity": "bad",
                "title": f"工程文件存在解析告警（第 {pw.get('line', 0)} 行）",
                "why": str(pw.get("message") or ""),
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
        items.append(
            {
                "id": f"diag_{idx}",
                "code": str(item.get("code") or "DIAG"),
                "severity": sev_norm,
                "title": str(item.get("summary_zh") or ""),
                "why": str(item.get("summary_zh") or ""),
                "fix": str(item.get("fix_hint_zh") or ""),
                "meta": f"{item.get('code')} · {', '.join(targets[:3])}" if targets else str(item.get("code") or ""),
                "target_part": part,
                "targets": targets,
            }
        )
    return items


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
        sid = session_id
        if not sid:
            for sess in list_sessions():
                if sess.get("sessionId") and sess.get("status") != "closed":
                    sid = str(sess["sessionId"])
                    break
        if not sid:
            raise LcedaBridgeError("未发现可用的嘉立创EDA活跃会话，请先打开编辑器或指定 session_id")
        page_info = ensure_schematic_open(sid)
        fetched = fetch_netlist_and_drc(sid)
        drc_items = fetched.get("drcViolations") if isinstance(fetched.get("drcViolations"), list) else []
        live_data = {
            "session_id": sid,
            "schematic_page": page_info,
            "component_count": len(fetched.get("components") or []),
            "has_netlist": bool(fetched.get("netlist")),
            "drc_violation_count": len(drc_items),
        }

    drc_zh = translate_drc_violations(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    diagnostics_cards = _enrich_diagnostics(analysis, drc_zh)
    smt_summary = _build_smt_summary(analysis)

    display_name = _friendly_display_name(
        str(analysis.get("project_root") or ""),
        str(analysis.get("project_name") or Path(analysis["project_root"]).name),
    )
    analysis["project_name"] = display_name

    health = analysis.get("project_health") or {}
    if not health.get("is_orphan_index") and health.get("has_schematics"):
        record_recent_project(
            {
                "name": display_name,
                "path": analysis["project_root"],
                "mcu": (analysis.get("mcu") or {}).get("name") or "",
                "components": analysis.get("component_count", 0),
                "nets": analysis.get("net_count", 0),
            }
        )

    live_hint = None
    if not live and len(analysis.get("parse_warnings") or []) >= 3:
        live_hint = "离线解析告警较多，建议启用实时会话模式从嘉立创客户端获取在线网表。"

    return {
        "ok": True,
        "analysis": analysis,
        "diagnostics_cards": diagnostics_cards,
        "smt_summary": smt_summary,
        "live": live_data,
        "live_fallback_hint": live_hint,
        "recent_projects": _normalize_recent_projects(load_recent_projects()),
    }


def _build_verify_trace(
    analysis: dict[str, Any],
    bundle: dict[str, Any],
    llm_trace_data: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str]:
    """将门禁拦截、零幻觉校验、C 编译结果与 LLM 自修复轨迹统一整理为结构化步骤列表与文本日志。"""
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
                if ver.get("ok"):
                    steps.append(
                        {
                            "t": f"LLM #{att}",
                            "kind": "done",
                            "title": f"模型生成通过零幻觉校验（覆盖 {ver.get('checked_pins', 0)}/{ver.get('expected_signal_pins', 0)} 信号脚）",
                        }
                    )
                else:
                    steps.append(
                        {
                            "t": f"LLM #{att}",
                            "kind": "intercept",
                            "title": f"模型第 {att} 轮输出被零幻觉裁判拦截",
                            "reason": "；".join((ver.get("errors") or [])[:3]) or "存在网表不一致宏定义",
                            "fix": "已将精准错误回传模型触发自修复重试" if r.get("feedback_sent") else "已达到最大重试次数",
                            "result": "等待下一轮修正" if r.get("feedback_sent") else "未通过门禁",
                            "resultOk": False,
                        }
                    )

        ver = bundle.get("verification") or {}
        syn = bundle.get("syntax_check") or {}
        if ver.get("ok"):
            steps.append(
                {
                    "t": "Verify",
                    "kind": "done",
                    "title": f"零幻觉逐行核对通过 · {ver.get('checked_pins', 0)}/{ver.get('expected_signal_pins', 0)} 信号脚覆盖 100%",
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

    raw_lines = [
        f"校验轨迹 · {analysis.get('project_name') or '未命名工程'} · {(mcu or {}).get('name', '未识别主控')}",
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
) -> dict[str, Any]:
    """执行真实代码生成与校验门禁，返回生成的全部文件内容与轨迹。"""
    validated = validate_project_path(project_path)
    out_dir = get_data_dir() / "runs" / _slugify(validated.stem if validated.is_file() else validated.name)

    llm_client_fn = None
    active_model_used: dict[str, Any] | None = None
    if use_llm:
        store = load_models_store()
        active = store.get("active") or {}
        active_id = active.get("id")
        chosen = next((m for m in store.get("configured") or [] if m.get("id") == active_id), None)
        if chosen is None:
            raise ValueError("尚未配置或选择生效模型，请先到「模型设置」填入密钥")
        models = chosen.get("models") or []
        model_name = active.get("model") or (models[0] if models else "") or chosen.get("name")
        llm_client_fn = make_openai_client(
            provider_id=chosen.get("preset") or "custom",
            api_key=chosen.get("api_key") or "",
            model=model_name,
            base_url=chosen.get("base_url") or None,
            protocol=chosen.get("protocol") or None,
        )
        active_model_used = {"id": chosen.get("id"), "name": chosen.get("name"), "model": model_name}

    bundle = generate_firmware_bundle(
        validated,
        out_dir,
        allow_warnings=allow_warnings,
        llm_client_fn=llm_client_fn,
        mcu_designator=mcu_designator or None,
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

    trace_steps, trace_raw = _build_verify_trace(analysis, bundle, llm_trace_data)

    return {
        "ok": bool(bundle.get("ok")),
        "blocked": bool(bundle.get("blocked")),
        "block_category": bundle.get("block_category"),
        "blocking_reasons": bundle.get("blocking_reasons") or [],
        "guidance_zh": bundle.get("guidance_zh") or "",
        "pcb_skipped": bool(bundle.get("pcb_skipped")),
        "verification": bundle.get("verification"),
        "syntax_check": bundle.get("syntax_check"),
        "active_model": active_model_used,
        "output_dir": str(out_dir),
        "artifacts": {
            "board_pins_h": _read_opt("header"),
            "bringup_test_c": _read_opt("source"),
            "report_md": _read_opt("report"),
            "verify_trace": trace_steps,
            "verify_trace_raw": trace_raw,
        },
        "analysis": analysis,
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


def run_layout_check(project_path: str, kind: str = "sch") -> dict[str, Any]:
    """基于真实工程数据扫描可选图面排版关注项，并预留 crop_image_url 与 crop_svg 双字段槽位。"""
    validated = validate_project_path(project_path)
    parsed = parse_eprj3_project(validated)
    health = parsed.get("project_health") or {}
    if health.get("is_orphan_index") or not health.get("has_schematics"):
        return {
            "ok": True,
            "kind": kind,
            "incomplete": True,
            "pcb_skipped": True,
            "items": [],
            "message": "缺少原理图文件，无法执行图面坐标扫描。",
        }

    if kind == "pcb":
        pcbs = parsed.get("pcbs") or []
        if not pcbs:
            return {
                "ok": True,
                "kind": "pcb",
                "pcb_skipped": True,
                "items": [],
                "message": "当前工程未包含 .epcb2 板图文件，已跳过 PCB 图面检查。",
            }
        pcb_doc = pcbs[0]
        records = pcb_doc.get("records") or {}
        drc_count = sum(1 for k in records if k.startswith("DRC:"))
        items = [
            {
                "id": "pcb_overview",
                "name": "PCB 板图记录扫描",
                "severity": "info" if drc_count == 0 else "warn",
                "hits": drc_count,
                "rule": "检查 .epcb2 已解析图元记录与坐标范围",
                "what": f"已读取 PCB 文档（{pcb_doc.get('title') or 'PCB1'}），共 {len(records)} 条图元记录。",
                "fix": "如需高精度像素截图，请在第 3 周接入 lceda-pro 图面裁切截图。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_coord": "PCB 原点区",
                "crop_layer": f"PCB · {pcb_doc.get('title') or 'PCB1'}",
                "target_ref": None,
            }
        ]
        return {"ok": True, "kind": "pcb", "pcb_skipped": False, "items": items}

    # 原理图坐标级轻量筛查
    items: list[dict[str, Any]] = []
    schematics = parsed.get("schematics") or []
    floating_hits: list[dict[str, Any]] = []
    coord_buckets: dict[tuple[str, int, int], list[str]] = {}
    missing_fp: list[dict[str, Any]] = []

    for sch in schematics:
        sname = sch.get("title") or sch.get("schematic") or "Sheet1"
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
            coord_buckets.setdefault(bucket_key, []).append(des)
            if not comp.get("footprint"):
                missing_fp.append({"sheet": sname, "des": des, "x": cx, "y": cy})

    overlaps = [(k, v) for k, v in coord_buckets.items() if len(set(v)) > 1]

    if floating_hits:
        first = floating_hits[0]
        items.append(
            {
                "id": "sch_floating_label",
                "name": "网络标签疑似未吸合导线",
                "severity": "warn",
                "hits": len(floating_hits),
                "rule": "网络标签坐标未落在任意导线线段包围盒内",
                "what": f"例如标签 {first['val']} 位于 ({first['x']:.1f}, {first['y']:.1f})，附近未检测到重合导线。",
                "fix": "在嘉立创EDA原理图中将该网络标签拖动吸附到导线端点。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_coord": f"({first['x']:.1f}, {first['y']:.1f})",
                "crop_layer": f"原理图 · {first['sheet']}",
                "target_ref": str(first["val"] or ""),
            }
        )
    if overlaps:
        (sname, bx, by), refs = overlaps[0]
        items.append(
            {
                "id": "sch_overlap",
                "name": "器件坐标距离过近或重叠",
                "severity": "warn",
                "hits": len(overlaps),
                "rule": "同图页器件原点间距 < 5 单位",
                "what": f"图页 {sname} 中 {', '.join(sorted(set(refs))[:4])} 坐标重合或过近，容易导致位号重叠。",
                "fix": "适当拉开相邻器件间距，避免位号文字互遮。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_coord": f"({bx * 5}, {by * 5})",
                "crop_layer": f"原理图 · {sname}",
                "target_ref": refs[0],
            }
        )
    if missing_fp:
        first_fp = missing_fp[0]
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
                "crop_coord": f"({first_fp['x']:.1f}, {first_fp['y']:.1f})",
                "crop_layer": f"原理图 · {first_fp['sheet']}",
                "target_ref": first_fp["des"],
            }
        )

    if not items:
        items.append(
            {
                "id": "sch_clean",
                "name": "原理图坐标与标签吸附检查",
                "severity": "ok",
                "hits": 0,
                "rule": "检查悬空标签、器件坐标重叠与封装缺失",
                "what": "当前未发现悬空网络标签或器件重叠异常。",
                "fix": "无需额外处理；第 3 周接入局部实景截图后可进一步复核文字压线。",
                "crop_image_url": None,
                "crop_svg": None,
                "crop_coord": "—",
                "crop_layer": f"原理图 · {schematics[0].get('title') or 'Sheet1'}",
                "target_ref": None,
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
                "subscription_endpoints": sub,
            }
        )
    return templates


def get_models_state() -> dict[str, Any]:
    """获取本机已配置模型（密钥已脱敏）、未配置预设与订阅端点参考。"""
    pub = to_public_models_view(load_models_store())
    return {
        "ok": True,
        **pub,
        "presets": _preset_templates(),
        "subscription_endpoints": SUBSCRIPTION_ENDPOINTS,
    }


def mutate_models(payload: dict[str, Any]) -> dict[str, Any]:
    """保存、切换或删除本机模型配置，含 sk-sp- 与按量地址错配硬阻断。"""
    action = str(payload.get("action") or "save")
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

    if action == "set_active":
        target_id = str(payload.get("id") or "")
        found = next((m for m in configured if m.get("id") == target_id), None)
        if not found:
            raise ValueError("未找到指定的模型配置")
        models = found.get("models") or []
        chosen_model = str(payload.get("model") or (models[0] if models else found.get("name") or target_id))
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

        if not raw_key or "••••" in raw_key:
            if existing and existing.get("api_key"):
                resolved_key = str(existing["api_key"])
            else:
                raise ValueError("请填写有效的 API 密钥")
        else:
            resolved_key = raw_key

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
                **to_public_models_view(store),
            }

        models_in = [str(m).strip() for m in (payload.get("models") or []) if str(m).strip()]
        models = models_in or [m for m in default_models if m]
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
                "model": models[0] if models else name,
            }

        save_models_store(store)
        return get_models_state()

    raise ValueError(f"不支持的模型操作: {action}")
