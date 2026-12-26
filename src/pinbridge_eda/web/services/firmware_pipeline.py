"""引脚确认、固件生成、校验轨迹与工程级 AI 产物缓存。"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from pinbridge_eda.epro2_loader import is_epro2_path
from pinbridge_eda.firmware_gen import generate_firmware_bundle
from pinbridge_eda.llm_client import make_openai_client
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.pin_overrides import (
    build_pin_review_rows,
    normalize_project_key,
    sanitize_override_entries,
)
from pinbridge_eda.web.storage import (
    clear_pin_overrides,
    get_data_dir,
    load_models_store,
    load_pin_overrides,
    save_pin_overrides,
)

from ._facade_deps import resolve_service_attr, service_function
from .environment import _slugify, validate_project_path


def _resolve_override_key(validated: Path) -> str:
    """根据用户传入路径解析与 analysis['project_root'] 一致的工程外持久化键。"""
    if validated.is_file() and not service_function(is_epro2_path)(validated):
        return service_function(normalize_project_key)(validated.parent)
    return service_function(normalize_project_key)(validated)


class StaleAiArtifactError(ValueError):
    """导出的 AI 生成产物已因引脚确认、HAL 切换或二次生成失败而失效。"""

    def __init__(self, message: str, *, code: str = "STALE_AI_ARTIFACTS"):
        super().__init__(message)
        self.code = code
        self.ai_cache_invalidated = True


_PROJECT_AI_CACHE_LOCK = threading.RLock()
_PROJECT_AI_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _cache_bucket_key(proj_key: str) -> tuple[str, str]:
    return (str(service_function(get_data_dir)().resolve()), str(proj_key or ""))


def _overrides_fingerprint(proj_key: str) -> str:
    record = service_function(load_pin_overrides)(proj_key)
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
    ov_fp = service_function(_overrides_fingerprint)(proj_key)
    payload = f"{proj_key}|{hal_norm}|{mcu_norm}|{ov_fp}|{rev}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _get_or_init_ai_cache_locked(proj_key: str) -> dict[str, Any]:
    bkey = service_function(_cache_bucket_key)(proj_key)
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
        entry = service_function(_get_or_init_ai_cache_locked)(proj_key)
        had_ai = service_function(_entry_has_cached_ai)(entry)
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
        entry["last_overrides_fp"] = service_function(_overrides_fingerprint)(proj_key)
        cfg_ver = service_function(_compute_config_version)(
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
    validated = service_function(validate_project_path)(project_path)
    try:
        analysis = service_function(analyze_project)(validated, mcu_designator=mcu_designator or None)
        return service_function(normalize_project_key)(analysis.get("project_root") or validated)
    except Exception:  # noqa: BLE001
        return service_function(_resolve_override_key)(validated)


def save_project_pin_overrides(
    project_path: str,
    entries: list[dict[str, Any]] | None = None,
    *,
    reset: bool = False,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """保存或重置指定工程的工程外引脚人工确认记录，作废过期 AI 缓存并返回最新确认表视图。"""
    validated = service_function(validate_project_path)(project_path)
    analysis = service_function(analyze_project)(validated, mcu_designator=mcu_designator or None)
    proj_key = service_function(normalize_project_key)(analysis.get("project_root") or validated)
    if reset:
        service_function(clear_pin_overrides)(proj_key)
        saved = None
    else:
        record = service_function(sanitize_override_entries)(analysis, entries)
        if record.get("entries"):
            saved = service_function(save_pin_overrides)(proj_key, record)
        else:
            service_function(clear_pin_overrides)(proj_key)
            saved = None
    invalidation = service_function(invalidate_project_ai_cache)(
        proj_key,
        reason="pin_overrides_reset" if reset else "pin_overrides_saved",
        mcu_designator=mcu_designator,
    )
    return {
        "ok": True,
        "reset": bool(reset),
        "pin_review": service_function(build_pin_review_rows)(analysis, saved),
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
    validated = service_function(validate_project_path)(project_path)
    base_slug = service_function(_slugify)(validated.stem if validated.is_file() else validated.name)
    run_id = secrets.token_hex(4)
    run_name = f"{base_slug}_llm_{run_id}" if use_llm else f"{base_slug}_{run_id}"
    out_dir = service_function(get_data_dir)() / "runs" / run_name

    llm_client_fn = None
    active_model_used: dict[str, Any] | None = None
    model_name = ""
    if use_llm:
        store = resolve_service_attr("load_models_store", load_models_store)()
        active = store.get("active") or {}
        active_id = active.get("id")
        chosen = next((m for m in store.get("configured") or [] if m.get("id") == active_id), None)
        if chosen is None:
            raise ValueError("尚未配置或选择生效模型，请先到「模型设置」填入密钥")
        models = chosen.get("models") or []
        model_name = str(active.get("model") or (models[0] if models else "") or chosen.get("name") or "")
        proto_raw = chosen.get("protocol")
        resolved_proto = None if proto_raw in {None, "", "auto"} else str(proto_raw)
        llm_client_fn = resolve_service_attr("make_openai_client", make_openai_client)(
            provider_id=chosen.get("preset") or "custom",
            api_key=chosen.get("api_key") or "",
            model=model_name,
            base_url=chosen.get("base_url") or None,
            protocol=resolved_proto,
            retry_policy=str(chosen.get("retry") or "default"),
        )
        active_model_used = {"id": chosen.get("id"), "name": chosen.get("name"), "model": model_name}

    def project_overrides(root):
        key = service_function(normalize_project_key)(root)
        return service_function(load_pin_overrides)(key)

    bundle = service_function(generate_firmware_bundle)(
        validated,
        out_dir,
        allow_warnings=allow_warnings,
        llm_client_fn=llm_client_fn,
        mcu_designator=mcu_designator or None,
        llm_model_name=model_name or None,
        llm_full_suite=use_llm,
        llm_targets=llm_targets,
        pin_overrides=project_overrides,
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
    trace_steps, trace_raw = service_function(_build_verify_trace)(
        analysis,
        bundle,
        llm_trace_data,
        active_model=active_model_used,
        duration_sec=duration_sec,
    )

    hal_norm = (hal_target or "generic").strip().lower()
    mcu_norm = str(mcu_designator or "").strip().upper()
    proj_key = service_function(normalize_project_key)(analysis.get("project_root") or validated)
    ov_fp = service_function(_overrides_fingerprint)(proj_key)
    ai_cache_invalidated = False
    _target_artifact_map = {
        "pins": ("header", "board_pins.h"),
        "bringup": ("source", "bringup_test.c"),
        "report": ("report", "report.md"),
    }

    with _PROJECT_AI_CACHE_LOCK:
        cache_entry = service_function(_get_or_init_ai_cache_locked)(proj_key)
        prev_hal = cache_entry.get("last_hal_target")
        prev_mcu = cache_entry.get("last_mcu_designator")
        prev_ov = cache_entry.get("last_overrides_fp")
        config_changed = (
            (prev_hal is not None and prev_hal != hal_norm)
            or (prev_mcu is not None and prev_mcu != mcu_norm)
            or (prev_ov is not None and prev_ov != ov_fp)
        )
        if config_changed:
            if service_function(_entry_has_cached_ai)(cache_entry):
                ai_cache_invalidated = True
            cache_entry["revision"] = int(cache_entry.get("revision") or 0) + 1
            cache_entry["llm_artifacts"] = {}
            cache_entry["llm_verify_trace"] = None
            cache_entry["advanced_features"] = {}
            cache_entry["ai_config_version"] = ""
            cache_entry["last_invalidation_reason"] = (
                "hal_target_changed" if (prev_hal is not None and prev_hal != hal_norm) else "config_changed"
            )
        elif not use_llm and service_function(_entry_has_cached_ai)(cache_entry):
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
        cfg_ver = service_function(_compute_config_version)(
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
