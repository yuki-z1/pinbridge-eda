"""工程分析、实时诊断、布局检查与 PCB 预览会话。"""

from __future__ import annotations

import atexit
import re
import secrets
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

from pinbridge_eda.eda_bridge import (
    LcedaBridgeError, ensure_schematic_open, fetch_netlist_and_drc,
    find_matching_session, has_client_project_profile, list_sessions, resolve_project_file,
)
from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.epro2_loader import is_epro2_path
from pinbridge_eda.firmware.storage_and_gate import _path_is_link_or_junction
from pinbridge_eda.firmware_gen import translate_drc_violations
from pinbridge_eda.pcb_deep_rules import empty_deep_check, validate_clearance_mil, validate_min_power_mil, validate_min_signal_mil
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.llm_client import NON_MULTIMODAL_NOTICE_ZH, resolve_model_vision_capability
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.pin_overrides import apply_pin_overrides_to_analysis, build_pin_review_rows, normalize_project_key
from pinbridge_eda.pinout_preview import build_pinout_preview
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.sch_layout_rules import (
    SCH_IN_TITLE_BLOCK_CODE, SCH_LABEL_OVERLAP_CODE, SCH_OUT_OF_FRAME_CODE, SCH_SYMBOL_OVERLAP_CODE, check_schematic_layout,
)
from pinbridge_eda.sch_render import attach_sch_crop_urls, render_sch_for_web_session
from pinbridge_eda.web.storage import load_models_store, load_pin_overrides, record_recent_project

from ._facade_deps import resolve_service_attr, service_function
from .environment import validate_project_path, _friendly_display_name, _read_recent_projects
from .models_store import _configured_vision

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


_SCH_CARDS = {
    SCH_SYMBOL_OVERLAP_CODE: ("sch_overlap", "原理图符号疑似重叠", None),
    SCH_LABEL_OVERLAP_CODE: ("sch_label_overlap", "原理图网络标签重叠/压器件", None),
    SCH_OUT_OF_FRAME_CODE: ("sch_out_of_frame", "原理图对象越出图框", "out_of_frame_count"),
    SCH_IN_TITLE_BLOCK_CODE: ("sch_title_block", "原理图对象侵入标题栏", "title_block_count"),
}
_PCB_ISSUE_TEXT = {
    "PCB_COMPONENT_OVERLAP_SUSPECT": ("疑似同面重叠", "请核对器件外形与装配间距。"),
    "PCB_SILKSCREEN_ON_PAD": ("丝印压焊盘", "请核对丝印与焊盘间距。"),
    "PCB_SILKSCREEN_OVERLAP": ("丝印文字互叠", "请移开同面互叠的丝印文字或缩小字号。"),
}

def _split_diag_title_and_why(code: str, summary_zh: str, targets: list[str]) -> tuple[str, str]:
    """将诊断条目拆分为简洁短标题与通俗危害原因，彻底消除标题与正文复读。"""
    if code in _SCH_CARDS:
        return _SCH_CARDS[code][1], summary_zh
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
        title, why = service_function(_split_diag_title_and_why)(code_str, summary_zh, targets)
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
    if validated.is_file() and service_function(is_epro2_path)(validated):
        return {
            "supported": False,
            "reason": "当前为离线 .epro2 工程归档，仅支持工作台画布预览定位",
        }
    try:
        proj_file = service_function(resolve_project_file)(validated)
    except LcedaBridgeError:
        return {
            "supported": False,
            "reason": "当前工程缺少 .eprj3 客户端索引配置，仅支持工作台画布预览定位",
        }
    if not service_function(has_client_project_profile)(proj_file):
        return {
            "supported": False,
            "reason": "当前为内置轻量离线样例，仅支持工作台画布预览定位；加载真实 .eprj3 工程时可同步客户端高亮",
        }
    return {"supported": True, "reason": ""}


_PCB_VIEW_SESSIONS: dict[str, dict[str, Any]] = {}
_PCB_VIEW_LOCK = threading.Lock()
_PCB_FILENAME = re.compile(r"(?:pcb_overview|crop_(?:deep_)?\d+_[a-z]+)\.svg", re.ASCII)


def cleanup_pcb_view_sessions() -> None:
    with _PCB_VIEW_LOCK:
        sessions = list(_PCB_VIEW_SESSIONS.values())
        _PCB_VIEW_SESSIONS.clear()
    for session in sessions:
        shutil.rmtree(session["session_dir"], ignore_errors=True)


atexit.register(cleanup_pcb_view_sessions)

def _checked_svg(directory: Path, filename: str) -> Path:
    target = directory / filename
    if (not _PCB_FILENAME.fullmatch(filename) or _path_is_link_or_junction(directory)
            or _path_is_link_or_junction(target) or target.resolve().parent != directory.resolve()):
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
        return service_function(_checked_svg)(session["session_dir"], filename), filename


def _active_vision(store: dict[str, Any]) -> dict[str, Any]:
    return _configured_vision(store)


def _load_active_vision() -> dict[str, Any]:
    store = resolve_service_attr("load_models_store", load_models_store)()
    return service_function(_active_vision)(store)


def _pcb_rule_options(clearance_mil=None, min_power_mil=None, min_signal_mil=None):
    values = dict(clearance_mil=validate_clearance_mil(clearance_mil),
                  min_power_mil=validate_min_power_mil(min_power_mil),
                  min_signal_mil=validate_min_signal_mil(min_signal_mil))
    if clearance_mil is None and min_power_mil is None and min_signal_mil is None:
        return {}
    return values


def _empty_layout(vision=None, warnings=None, **options) -> dict[str, Any]:
    return dict(has_pcb=False, pcb_skipped=True, session_token=None, overview_url=None,
                board_bbox=None, stats={}, issue_counts=dict(total=0, overlap=0, silkscreen_on_pad=0, silkscreen_overlap=0),
                issues=[], crops=[], cropped_count=0, total_issue_count=0, deep_check=empty_deep_check(**options),
                warnings=list(warnings or []), visual_review_executed=False, visual_review_status="skipped",
                visual_review=dict(vision or service_function(resolve_model_vision_capability)(),
                                   visual_review_executed=False, visual_review_status="skipped"))


def _web_layout_result(validated: Path, has_pcb: bool, analysis: dict[str, Any] | None = None,
                       **options) -> dict[str, Any]:
    try:
        run = resolve_service_attr("_run_pcb_layout_for_web", _run_pcb_layout_for_web)
        layout = run(validated, analysis=analysis, **options) if analysis is not None else run(validated, **options)
    except Exception:
        layout = resolve_service_attr("_empty_layout", _empty_layout)(_load_active_vision(), **options)
    else:
        if layout.get("overview_url") or (not has_pcb and not layout.get("has_pcb")):
            return layout

    message = "PCB 图面生成失败，已降级跳过渲染（原工程含 PCB，请人工复核）。"
    failed = resolve_service_attr("_empty_layout", _empty_layout)(
        layout.get("visual_review"), layout.get("warnings") or [message], **options
    )
    failed.update(has_pcb=True, pcb_skipped=False, render_failed=True, error_message=message,
                  visual_review_status="not_executed")
    failed["visual_review"]["visual_review_status"] = "not_executed"
    return failed


def _run_pcb_layout_for_web(validated: Path, analysis: dict[str, Any] | None = None,
                            **options) -> dict[str, Any]:
    vision = _load_active_vision()
    session_dir = Path(tempfile.mkdtemp(prefix="pinbridge_pcb_"))
    registered = False
    try:
        res = service_function(inspect_and_render_pcb_layout)(
            validated, session_dir, max_crops=8, provider_id=vision["provider_id"], model=vision["model"],
            **({"analysis": analysis} if analysis is not None else {}), **options,
        )
        review = dict(res.get("visual_review") or vision, notice_zh=NON_MULTIMODAL_NOTICE_ZH,
                      visual_review_executed=False, visual_review_status="not_executed")
        if not res.get("has_pcb") or res.get("pcb_skipped"):
            return resolve_service_attr("_empty_layout", _empty_layout)(review, res.get("warnings"), **options)

        token = secrets.token_urlsafe(18)
        prefix = f"/api/pcb-svg/{token}/"
        allowed_files = set()

        def register_file(path: str) -> str:
            name = Path(path).name
            if Path(path) != service_function(_checked_svg)(session_dir, name):
                raise PermissionError
            allowed_files.add(name)
            return name

        overview = register_file(res["overview_svg"])
        def register_crop(raw):
            name = register_file(raw["path"])
            crop = {k: raw[k] for k in ("index", "tag", "code", "side", "bbox", "view_bbox", "summary")}
            return dict(crop, filename=name, url=prefix + name)

        deep = dict(res.get("deep_check") or empty_deep_check(**options))
        deep["crops"] = [register_crop(raw) for raw in deep["crops"]]
        crops = [register_crop(raw) for raw in res["crops"]]
        by_index = {crop["index"]: crop for crop in crops}
        issues = []
        for index, issue in enumerate(res["issues"], 1):
            crop = by_index.get(index, {})
            issues.append(dict(issue, index=index, crop_url=crop.get("url"), crop_filename=crop.get("filename")))
        result = {k: res[k] for k in ("board_bbox", "stats", "issue_counts", "cropped_count",
                                      "total_issue_count", "warnings")}
        result.update(has_pcb=True, pcb_skipped=False, session_token=token, overview_url=prefix + overview,
                      visual_review_executed=False, visual_review_status="not_executed",
                      crops=crops, issues=issues, visual_review=review, deep_check=deep)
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
    *, clearance_mil=None, min_power_mil=None, min_signal_mil=None,
) -> dict[str, Any]:
    """执行工程解析、拓扑恢复、电气体检与 SMT 成本摘要，并更新最近工程缓存。"""
    options = _pcb_rule_options(clearance_mil, min_power_mil, min_signal_mil)
    validated = service_function(validate_project_path)(project_path)
    analysis = service_function(analyze_project)(validated, mcu_designator=mcu_designator or None)

    drc_items: list[Any] | None = None
    live_data: dict[str, Any] | None = None
    if live:
        sessions = resolve_service_attr("list_sessions", list_sessions)()
        match_session = service_function(find_matching_session)
        if session_id:
            candidates = [s for s in sessions if str(s.get("sessionId")) == str(session_id)]
            matched = match_session(candidates, None)
        else:
            matched = match_session(sessions, validated) or match_session(sessions, None)
        if not matched:
            raise LcedaBridgeError("未发现有效的工程会话，请先在嘉立创EDA中打开工程")
        sid = str(matched["sessionId"])
        page_info = resolve_service_attr("ensure_schematic_open", ensure_schematic_open)(sid)
        live_data = {"session_id": sid, "schematic_page": page_info}
        if page_info.get("alreadyOpen") or page_info.get("opened"):
            fetched = service_function(fetch_netlist_and_drc)(sid)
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

    drc_zh = service_function(translate_drc_violations)(
        drc_items=drc_items, diagnostics=analysis.get("diagnostics")
    )
    diagnostics_cards = service_function(_enrich_diagnostics)(analysis, drc_zh)
    smt_summary = service_function(_build_smt_summary)(analysis)

    display_name = service_function(_friendly_display_name)(
        str(analysis.get("project_root") or ""),
        str(analysis.get("project_name") or Path(analysis["project_root"]).name),
    )
    analysis["project_name"] = display_name
    health = analysis.get("project_health") or {}
    project_key = service_function(normalize_project_key)(analysis.get("project_root") or validated)
    saved_overrides = service_function(load_pin_overrides)(project_key)
    preview_analysis = analysis
    layout_check = resolve_service_attr("_empty_layout", _empty_layout)(**options)
    recent_warning = {}
    if not health.get("is_orphan_index") and health.get("has_schematics"):
        preview_analysis = apply_pin_overrides_to_analysis(analysis, saved_overrides)[0]
        layout_check = service_function(_web_layout_result)(validated, bool(analysis.get("has_pcb")),
                                                            analysis=analysis, **options)
        recent = {
            "name": display_name,
            "path": analysis["project_root"],
            "mcu": (analysis.get("mcu") or {}).get("name") or "",
            "components": analysis.get("component_count", 0),
            "nets": analysis.get("net_count", 0),
        }
        try:
            service_function(record_recent_project)(recent)
        except OSError:
            recent_warning["recent_projects_warning"] = "无法写入最近工程记录（目录只读或权限受限）"

    live_hint = None
    if not live and len(analysis.get("parse_warnings") or []) >= 3:
        live_hint = "离线解析告警较多，建议启用实时会话模式从嘉立创客户端获取在线网表。"

    pinout_preview = build_pinout_preview(preview_analysis)
    repair_brief = build_repair_brief(analysis, layout_check=layout_check)
    return {
        "ok": True,
        "analysis": analysis,
        "diagnostics_cards": diagnostics_cards,
        "smt_summary": smt_summary,
        "pin_review": service_function(build_pin_review_rows)(analysis, saved_overrides),
        "pinout_preview": pinout_preview,
        "client_sync_capability": service_function(_resolve_client_sync_capability)(validated, analysis),
        "live": live_data,
        "live_fallback_hint": live_hint,
        "layout_check": layout_check,
        "repair_brief": repair_brief,
        "recent_projects": service_function(_read_recent_projects)(),
        **recent_warning,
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


def run_layout_check(project_path: str, kind: str = "sch", *, clearance_mil=None, min_power_mil=None, min_signal_mil=None) -> dict[str, Any]:
    """基于真实工程数据扫描可选图面排版关注项，返回纯 JSON 局部坐标视口及裁切槽位。"""
    options = _pcb_rule_options(clearance_mil, min_power_mil, min_signal_mil)
    validated = service_function(validate_project_path)(project_path)
    parsed = service_function(parse_eprj3_project)(validated)
    health = parsed.get("project_health") or {}
    extra = {}
    if kind == "sch":
        try:
            vision = _load_active_vision()
            extra["sch_view"] = render_sch_for_web_session(
                validated, parsed, provider_id=vision["provider_id"], model=vision["model"])
        except Exception:
            extra["sch_view"] = {"ok": False, "warnings": ["原理图渲染失败，仍可查看坐标初筛结果。"]}
    if health.get("is_orphan_index") or not health.get("has_schematics"):
        return {
            **extra,
            "ok": True,
            "kind": kind,
            "incomplete": True,
            "has_pcb": False,
            "layout_check": resolve_service_attr("_empty_layout", _empty_layout)(**options),
            "pcb_skipped": True,
            "items": [],
            "message": "缺少原理图文件，无法执行图面坐标扫描。",
        }

    schematics = parsed.get("schematics") or []
    first_sch = schematics[0] if schematics else None
    crop_region = service_function(_build_crop_region)

    if kind == "pcb":
        has_pcb = bool(parsed.get("has_pcb") or health.get("has_pcb"))
        lc = service_function(_web_layout_result)(validated, has_pcb, **options)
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
            name, fix = _PCB_ISSUE_TEXT.get(issue["code"], _PCB_ISSUE_TEXT["PCB_COMPONENT_OVERLAP_SUSPECT"])
            items.append(dict(
                id=f"pcb_{issue['index']}", name=name, severity="warn", hits=1, rule=issue["code"], what=issue["message"], fix=fix,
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
            if not comp.get("footprint"):
                missing_fp.append({"sheet": sname, "des": des, "x": cx, "y": cy})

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
                "crop_region": crop_region(target_sch, first["x"], first["y"], lbl_name or "悬空标签"),
                "crop_coord": f"({first['x']:.1f}, {first['y']:.1f})",
                "crop_layer": f"原理图 · {first['sheet']}",
                "target_ref": lbl_name,
                "target_type": "net",
            }
        )
    findings = check_schematic_layout(parsed)
    for rule, (key, name, count_field) in _SCH_CARDS.items():
        matches = [issue for issue in findings if issue["code"] == rule]
        if not matches:
            continue
        first = matches[0]
        target_sch = schematics[first["sheet_index"]]
        cx, cy = first["coords"]["x"], first["coords"]["y"]
        target_kind = first.get("kind") or first["samples"][0]["kind"]
        ref = first["targets"][0]
        items.append(dict(
            id=key, name=name, severity="warn", rule=rule, what=first["message"], fix=first["fix_hint_zh"],
            hits=sum(issue[count_field] for issue in matches) if count_field else len(matches),
            crop_image_url=None, crop_svg=None, crop_region=crop_region(target_sch, cx, cy, ref),
            crop_coord=f"({cx}, {cy})", crop_layer=f"原理图 · {first['sheet']}",
            target_ref=ref, target_type="net" if target_kind in ("net_flag", "net_label") else "component",
        ))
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
                "crop_region": crop_region(target_sch, first_fp["x"], first_fp["y"], first_fp["des"]),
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
                "crop_region": crop_region(first_sch, cx, cy, first_des or "总览"),
                "crop_coord": f"({cx:.1f}, {cy:.1f})" if comps else "—",
                "crop_layer": f"原理图 · {(first_sch or {}).get('title') or 'Sheet1'}",
                "target_ref": first_des or None,
                "target_type": "component",
            }
        )

    if kind == "sch":
        attach_sch_crop_urls(items, extra.get("sch_view"))
    return dict(ok=True, kind="sch", pcb_skipped=bool(health.get("pcb_skipped")), items=items, **extra)
