"""产物导出、高级功能、工程差异与客户端高亮。"""

from __future__ import annotations

import difflib
import io
import re
import time
import zipfile
from pathlib import Path
from typing import Any

from pinbridge_eda.diff_engine import diff_projects, render_diff_markdown
from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    bring_lceda_window_to_front,
    close_session,
    ensure_schematic_open,
    find_matching_session,
    has_client_project_profile,
    highlight_targets,
    list_sessions,
    open_project,
    resolve_project_file,
)
from pinbridge_eda.epro2_loader import is_epro2_path
from pinbridge_eda.firmware_gen import (
    _classify_blocking_gate,
    prepend_llm_source_banner,
    render_board_pins_h,
)
from pinbridge_eda.llm_client import (
    ADVANCED_FEATURES,
    LlmClientError,
    _extract_code_block,
    _unwrap_markdown_fence,
    build_advanced_feature_prompt,
    make_openai_client,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.pin_overrides import apply_pin_overrides_to_analysis, normalize_project_key
from pinbridge_eda.web.storage import load_models_store, load_pin_overrides

from ._facade_deps import resolve_service_attr, service_function
from .environment import validate_project_path
from .firmware_pipeline import (
    StaleAiArtifactError,
    _PROJECT_AI_CACHE_LOCK,
    _compute_config_version,
    _get_or_init_ai_cache_locked,
    _resolve_cache_project_key,
)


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
        proj_key = service_function(_resolve_cache_project_key)(project_path_raw, mcu_designator=mcu_des)
        with _PROJECT_AI_CACHE_LOCK:
            entry = service_function(_get_or_init_ai_cache_locked)(proj_key)
            current_ver = service_function(_compute_config_version)(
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

    board_part = service_function(_safe_zip_part)(str(payload.get("board_name") or ""), "PinBridgeBoard")
    view_part = service_function(_safe_zip_part)(str(payload.get("view_label") or ""), "本机提取")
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

    store = resolve_service_attr("load_models_store", load_models_store)()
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

    validated = service_function(validate_project_path)(project_path)
    analysis = service_function(analyze_project)(
        validated,
        mcu_designator=mcu_designator or None,
        include_layout_preview=True,
    )
    project_key = service_function(normalize_project_key)(analysis.get("project_root") or validated)
    overrides = service_function(load_pin_overrides)(project_key)
    if overrides:
        analysis, _ = service_function(apply_pin_overrides_to_analysis)(analysis, overrides)
    health = analysis.get("project_health") or {}
    if health.get("is_orphan_index") or not health.get("has_schematics"):
        raise ValueError("当前工程缺少配套原理图文件，请先打开完整工程文件夹后再使用高级功能")
    if feat["content_type"] == "c":
        _block_cat, blocking, guidance_zh = service_function(_classify_blocking_gate)(analysis)
        if blocking:
            raise ValueError(guidance_zh or blocking[0])

    board_pins_h = ""
    if feature_id == "peripheral_driver":
        if not analysis.get("mcu"):
            raise ValueError("当前工程未检测到主控 MCU，无法生成对齐 board_pins.h 的外设驱动模板（可通过换主控手动指定）")
        board_pins_h = service_function(render_board_pins_h)(analysis)
    elif analysis.get("mcu"):
        board_pins_h = service_function(render_board_pins_h)(analysis)

    models = chosen.get("models") or []
    model_name = active.get("model") or (models[0] if models else "") or chosen.get("name")
    client_fn = resolve_service_attr("make_openai_client", make_openai_client)(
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
    messages = service_function(build_advanced_feature_prompt)(feature_id, analysis, board_pins_h=board_pins_h)
    resp = client_fn(messages)
    raw_content = str(resp.get("content") or "").strip()
    extract = _extract_code_block if feat["content_type"] == "c" else _unwrap_markdown_fence
    content = service_function(extract)(raw_content)
    if not content.strip():
        raise LlmClientError("模型返回内容为空，请重试或切换其他模型")
    resolved_model = str(resp.get("model") or model_name)
    content = service_function(prepend_llm_source_banner)(
        content,
        resolved_model,
        is_markdown=(feat["content_type"] != "c"),
    )
    duration_sec = round(time.monotonic() - t0, 1)
    proj_key = service_function(normalize_project_key)(analysis.get("project_root") or validated)
    with _PROJECT_AI_CACHE_LOCK:
        entry = service_function(_get_or_init_ai_cache_locked)(proj_key)
        hal_cur = str(entry.get("last_hal_target") or "generic")
        cfg_ver = service_function(_compute_config_version)(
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
    p1 = service_function(validate_project_path)(v1_path)
    p2 = service_function(validate_project_path)(v2_path)
    diff_res = service_function(diff_projects)(p1, p2)
    v1_ana = service_function(analyze_project)(p1)
    v2_ana = service_function(analyze_project)(p2)

    bom_lines = list(
        difflib.unified_diff(
            service_function(_build_bom_csv_lines)(v1_ana),
            service_function(_build_bom_csv_lines)(v2_ana),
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
            live_hl = service_function(run_highlight)(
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
        "report_md": service_function(render_diff_markdown)(diff_res),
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
    def targets(values: list[str] | str | None) -> list[str]:
        if isinstance(values, str):
            values = [values]
        if values is not None and not isinstance(values, (list, tuple)):
            raise ValueError("高亮目标必须是字符串或列表")
        return [str(x).strip() for x in values or [] if str(x).strip()]

    comps, pin_list, net_list = targets(components), targets(pins), targets(nets)
    if not (comps or pin_list or net_list):
        raise ValueError("请至少提供一个需要高亮定位的目标（器件位号、引脚或网络名）")

    try:
        project_file: Path | None = None
        if project_path:
            validated = service_function(validate_project_path)(project_path)
            if validated.is_file() and service_function(is_epro2_path)(validated):
                return {
                    "ok": False,
                    "offline": True,
                    "auto_opened": False,
                    "message": (
                        "当前加载的是离线 .epro2 工程归档，仅支持工作台画布预览定位；"
                        "如需联动嘉立创客户端画布高亮，请打开本地 .eprj3 工程文件夹。"
                    ),
                }
            project_file = service_function(resolve_project_file)(validated)

        sessions = resolve_service_attr("list_sessions", list_sessions)()
        match_session = service_function(find_matching_session)
        sid: str | None = None
        opened_now = False

        if project_file is not None:
            matched = match_session(sessions, project_file)
            if matched is not None:
                sid = str(matched["sessionId"])
            elif session_id:
                # 检查传入 session_id 是否确实指向目标工程或已打开工程（排除主页面空会话）
                matched_explicit = match_session(
                    [s for s in sessions if str(s.get("sessionId") or "") == str(session_id)],
                    project_file,
                )
                if matched_explicit is not None:
                    sid = str(matched_explicit["sessionId"])
        else:
            if session_id:
                matched_explicit = match_session(
                    [s for s in sessions if str(s.get("sessionId") or "") == str(session_id)],
                    None,
                )
                if matched_explicit is not None:
                    sid = str(matched_explicit["sessionId"])
            if not sid:
                matched_any = match_session(sessions, None)
                if matched_any is not None:
                    sid = str(matched_any["sessionId"])

        if not sid and project_file is not None:
            if not service_function(has_client_project_profile)(project_file):
                return {
                    "ok": False,
                    "offline": True,
                    "auto_opened": False,
                    "message": (
                        "当前加载的是内置轻量离线样例（缺少完整客户端图页索引），已在工作台预览中完成定位；"
                        "打开真实嘉立创 .eprj3 工程时会自动在客户端打开并跳转高亮。"
                    ),
                }
            opened = resolve_service_attr("open_project", open_project)(project_file, headless=False)
            sid = str(opened["sessionId"])
            opened_now = True

        if not sid:
            return {
                "ok": False,
                "offline": True,
                "auto_opened": False,
                "message": "当前嘉立创仅停留在主页面且未传入工程路径；已在工作台画布预览中完成定位。",
            }

        page_info = resolve_service_attr("ensure_schematic_open", ensure_schematic_open)(sid)
        if not (page_info.get("alreadyOpen") or page_info.get("opened")):
            if opened_now:
                try:
                    service_function(close_session)(sid, destroy=True)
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

        hl_res = resolve_service_attr("highlight_targets", highlight_targets)(
            sid,
            components=comps or None,
            pins=pin_list or None,
            nets=net_list or None,
            zoom=True,
        )
        ok_hl = bool(hl_res.get("crossProbed") or hl_res.get("selected"))
        focused = False
        if ok_hl:
            focus = resolve_service_attr("bring_lceda_window_to_front", bring_lceda_window_to_front)
            focused = focus(project_file.stem if project_file else None)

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
