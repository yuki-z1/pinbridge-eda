"""Offline stage gates for host agents. No model or editor session is required."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from . import check_status, convergence, verifier
from .firmware.storage_and_gate import _atomic_write_text, _guard_output_path
from .l4_pin_constraints import evaluate_l4_pin_constraints
from .pcb_deep_rules import (
    DEFAULT_CLEARANCE_MIL, DEFAULT_MIN_POWER_MIL, validate_clearance_mil,
    validate_min_power_mil, validate_min_signal_mil,
)
from .pcb_layout import inspect_and_render_pcb_layout
from .repair_brief import build_repair_brief
from .requirements import (
    _clean_record as _clean, _decision_results, _manual_evidence, _same_component_value,
    _same_lcsc_part, _summarize, evaluate_requirements, load_requirements,
)
from .topology_engine import analyze_project, build_project_topology, parse_eprj3_project

STAGES = ("S2_SCH", "S3_LAYOUT", "S4_PCB", "S5_FINAL")
_PCB = ("pcb_consistency", "pcb_deep_check")
_FIRMWARE = ("pin_netlist", "gpio_mapping", "host_syntax")
_CHECKS = (*check_status.CHECK_LABELS, "native_erc", "native_drc")
_DISCLAIMER = "门禁仅用于阶段推进。打样和通电前仍须人工核验数据手册、原生检查与实板条件。"


@dataclass(frozen=True)
class WorkflowProfile:
    min_power_mil: float = DEFAULT_MIN_POWER_MIL
    min_signal_mil: float | None = None
    clearance_mil: float = DEFAULT_CLEARANCE_MIL
    require_pcb: bool | None = None
    require_native_check: bool = False
    require_target_compile: bool = False
    require_firmware_verify: bool = False
    max_no_progress_rounds: int = 2
    max_rounds_budget: int = 8
    max_stage_rework_rounds: int | None = None
    max_evidence_retry_rounds: int | None = None

    def __post_init__(self):
        if self.min_power_mil is None or self.clearance_mil is None:
            raise ValueError("电源线宽与间距不可为空")
        validate_min_power_mil(self.min_power_mil)
        validate_min_signal_mil(self.min_signal_mil)
        validate_clearance_mil(self.clearance_mil)
        for key, value in asdict(self).items():
            if key == "require_pcb" and value is None:
                continue
            if key in ("max_stage_rework_rounds", "max_evidence_retry_rounds") and value is None:
                continue
            if key.startswith("require_") and type(value) is not bool:
                raise ValueError(f"{key} 必须为布尔值")
            if key.startswith("max_") and (type(value) is not int or value < 1):
                raise ValueError(f"{key} 必须为正整数")
        for key in ("max_stage_rework_rounds", "max_evidence_retry_rounds"):
            value = getattr(self, key)
            if value is not None and value > self.max_rounds_budget:
                raise ValueError(f"{key} 不得大于 max_rounds_budget")


def _read(path):
    return json.loads(Path(path).read_text("utf-8-sig"))


def load_workflow_profile(profile=None):
    if isinstance(profile, WorkflowProfile):
        return profile
    if profile is None:
        return WorkflowProfile()
    if isinstance(profile, (str, Path)):
        profile = _read(profile)
    if not isinstance(profile, dict):
        raise ValueError("profile 必须为 JSON 对象")
    try:
        return WorkflowProfile(**profile)
    except TypeError as exc:
        raise ValueError("profile 含未知字段") from exc


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


_NATIVE_LISTS = ("drc", "erc", "drcViolations", "violations", "issues", "errors")
_NATIVE_FIELDS = (*_NATIVE_LISTS, "passed", "detailedDrc", "detailedErc")
_MISSING = ("unavailable", "toolchain_missing", "host_unavailable", "cli_not_found")
_NATIVE_UNROUTED_TYPES = frozenset({
    "no connection", "unrouted net", "unrouted", "incomplete net", "ratline", "pcb unrouted net",
})


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _kind(kind):
    if not isinstance(kind, str) or kind.lower() not in ("erc", "drc"):
        raise ValueError("native_kind 仅支持 erc 或 drc")
    return kind.lower()


def _native_message(row, error_type, rule_name, obj1, obj1_type, obj2, obj2_type,
                    position, min_distance, clearance, explanation):
    direct = row.get("message_zh") or row.get("message") or row.get("description")
    if direct:
        return convergence._clean(direct)
    parts = []
    head = error_type or rule_name
    if head:
        if error_type and rule_name and rule_name != error_type:
            head = f"{error_type} ({rule_name})"
        parts.append(head)
    left = f"{obj1_type}({obj1})" if obj1_type and obj1 else (obj1 or obj1_type)
    right = f"{obj2_type}({obj2})" if obj2_type and obj2 else (obj2 or obj2_type)
    if left and right:
        parts.append(f"{left} ↔ {right}")
    elif left:
        parts.append(left)
    if position is not None:
        parts.append(f"@({position['x']:g}, {position['y']:g})")
    if min_distance is not None and clearance is not None:
        parts.append(f"min={min_distance:g}/req={clearance:g}")
    elif min_distance is not None:
        parts.append(f"min={min_distance:g}")
    if explanation and explanation not in (error_type, rule_name):
        parts.append(explanation)
    return convergence._clean(" ".join(parts))


def _native_issues(rows, default="error", *, severity_field=True):
    if not isinstance(rows, list):
        raise ValueError("违规项必须为数组")
    result = []
    for row in rows:
        if isinstance(row, str) and row.strip():
            row = {"message": row}
        if not isinstance(row, dict):
            raise ValueError("违规项格式无效")
        level = str(row.get("severity", "")).lower() if severity_field else ""
        severity = {"warn": "warning", "warning": "warning", "info": "info"}.get(level, default)
        error_type = convergence._clean(row.get("errorType") or row.get("error_type") or row.get("drcType"))
        rule_name = convergence._clean(row.get("ruleName") or row.get("rule_name") or row.get("rule"))
        explanation = convergence._clean(row.get("explanation"))
        obj1 = convergence._clean(row.get("obj1"))
        obj1_type = convergence._clean(row.get("obj1Type"))
        obj2 = convergence._clean(row.get("obj2"))
        obj2_type = convergence._clean(row.get("obj2Type"))
        global_index = convergence._clean(row.get("globalIndex"))
        raw_pos = row.get("position")
        position = None
        if isinstance(raw_pos, dict) and _is_number(raw_pos.get("x")) and _is_number(raw_pos.get("y")):
            position = {"x": float(raw_pos["x"]), "y": float(raw_pos["y"])}
        raw_layers = row.get("layerIds")
        layer_ids = [item for item in raw_layers if isinstance(item, int) and not isinstance(item, bool)] \
            if isinstance(raw_layers, list) else []
        min_distance = float(row["minDistance"]) if _is_number(row.get("minDistance")) else None
        clearance = float(row["clearance"]) if _is_number(row.get("clearance")) else None
        code = convergence._clean(row.get("code")) or error_type or rule_name
        message = _native_message(row, error_type, rule_name, obj1, obj1_type, obj2, obj2_type,
                                  position, min_distance, clearance, explanation)
        entry = dict(severity=severity, code=code, message_zh=message,
                     targets=convergence._names(row.get("targets")))
        for k, v in (("error_type", error_type), ("rule_name", rule_name), ("explanation", explanation),
                     ("obj1", obj1), ("obj1_type", obj1_type), ("obj2", obj2), ("obj2_type", obj2_type),
                     ("global_index", global_index)):
            if v:
                entry[k] = v
        if position is not None:
            entry["position"] = position
        if layer_ids:
            entry["layer_ids"] = layer_ids
        if min_distance is not None:
            entry["min_distance"] = min_distance
        if clearance is not None:
            entry["clearance"] = clearance
        result.append(entry)
    return result


def _decode_native(data):
    for depth in range(3):
        if isinstance(data, list):
            return "array", _native_issues(data), 0
        if not isinstance(data, dict):
            raise ValueError("未知原生回包")
        if any(str(data.get(k)).lower() in _MISSING for k in ("status", "code")):
            raise FileNotFoundError("原生工具不可用")
        if (any(data.get(k, True) is not True for k in ("ok", "success"))
                or data.get("skipped") or data.get("degraded") or data.get("error")
                or data.get("truncated") is True):
            raise ValueError("原生调用失败、跳过、降级或已截断")
        if any(k in data for k in _NATIVE_FIELDS):
            break
        wrappers = [k for k in ("value", "result", "data") if k in data]
        if depth == 2 or len(wrappers) != 1:
            raise ValueError("未知原生信封")
        data = data[wrappers[0]]

    passed = data.get("passed")
    total = data.get("totalCount")
    count_field = data.get("count")
    errors = data.get("errorCount")
    if "passed" in data and type(passed) is not bool:
        raise ValueError("passed 类型无效")
    for key in ("totalCount", "count", "errorCount"):
        if key in data and (type(data[key]) is not int or data[key] < 0):
            raise ValueError("违规计数无效")
    if total is not None and count_field is not None and total != count_field:
        raise ValueError("违规计数矛盾")
    declared_total = total if total is not None else count_field
    if declared_total is not None and errors is not None and errors > declared_total:
        raise ValueError("错误数超过总数")
    summary = (passed is True and declared_total == 0) or (
        passed is False and declared_total is not None and declared_total > 0 and errors != 0)
    if any(data.get(k, False) is None for k in ("detailedDrc", "detailedErc")) and not summary:
        raise ValueError("原生明细缺失")
    keys = [k for k in _NATIVE_LISTS if k in data]
    if not keys and summary:
        return "passed", [], declared_total
    if len(keys) != 1:
        raise ValueError("原生回包缺少一致的明细或计数")
    key = keys[0]
    issues = _native_issues(data[key], severity_field=key != "errors")
    if key == "errors" and data.get("warnings") is not None:
        issues.extend(_native_issues(data["warnings"], "warning", severity_field=False))
    count = sum(i["severity"] == "error" for i in issues)
    if not issues and passed is False and (errors or declared_total) and errors != 0:
        return key, [], errors or declared_total
    if (passed is not None and passed != (count == 0)
            or declared_total is not None and declared_total != len(issues)
            or errors is not None and errors != count):
        raise ValueError("原生明细与计数矛盾")
    return key, issues, 0


def parse_native_check_payload(raw_payload, kind="erc"):
    """Normalize only recognized native responses. Never infer success from missing details."""
    kind = _kind(kind)
    try:
        if isinstance(raw_payload, (str, bytes)):
            raw_payload = json.loads(raw_payload)
        fmt, issues, extra = _decode_native(raw_payload)
    except (ValueError, FileNotFoundError, RecursionError) as exc:
        status = "UNAVAILABLE" if isinstance(exc, FileNotFoundError) else "UNKNOWN"
        reason = "原生工具不可用" if status == "UNAVAILABLE" else "无法确认原生检查结果"
        return dict(kind=kind, status=status, valid=False, details_complete=False, format="unknown", issues=[],
                    error_count=0, warning_count=0, info_count=0, total_count=0,
                    summary_zh=reason, raw_error=reason)
    errors = extra + sum(i["severity"] == "error" for i in issues)
    warnings = sum(i["severity"] == "warning" for i in issues)
    infos = len(issues) + extra - errors - warnings
    details_complete = (extra == 0) and (len(issues) == errors + warnings + infos)
    return dict(kind=kind, status="FAIL" if errors else "PASS", valid=True, details_complete=details_complete,
                format=fmt, issues=issues, error_count=errors, warning_count=warnings, info_count=infos,
                total_count=len(issues) + extra, raw_error="",
                summary_zh=f"{kind.upper()} 错误 {errors}，警告 {warnings}，提示 {infos}")


def _guard_root(root, directory):
    if directory.resolve().is_relative_to(Path(root).resolve()):
        raise PermissionError("门禁目录必须在原工程外")


def _inspect(path, directory, profile, board, mcu, *, need_components=False):
    with convergence._project(path) as project:
        data = analyze_project(project, board=board, mcu_designator=mcu,
                               include_layout_preview=need_components, include_review_summary=True)
        root = Path(data["project_root"])
        _guard_root(root, directory)
        data["l4_constraints"] = evaluate_l4_pin_constraints(data.get("mcu"))
        if data.get("has_pcb") and not data.get("pcb_skipped"):
            with convergence._workspace() as tmp:
                data["layout_check"] = inspect_and_render_pcb_layout(
                    project, tmp, board=board, analysis=data, clearance_mil=profile.clearance_mil,
                    min_power_mil=profile.min_power_mil, min_signal_mil=profile.min_signal_mil)
        topology = build_project_topology(parse_eprj3_project(project, board=board))
        data["topology_summary"] = convergence._topology_summary(dict(topology, mcu=data.get("mcu")))
        return data, data["evidence_fingerprint"]["project_digest"]


def _snapshot(path):
    data = _read(path)
    if not isinstance(data, dict):
        raise ValueError("快照必须为 JSON 对象")
    for key in ("analysis", "compact"):
        if isinstance(data.get(key), dict):
            data = {**data[key], **data}
    if not (isinstance(data.get("repair_brief"), dict)
            or isinstance(data.get("diagnostics"), dict) and isinstance(data["diagnostics"].get("issues"), list)
            or isinstance(data.get("check_statuses"), dict) and "schematic_diagnostics" in data["check_statuses"]
            or any(isinstance(data.get(k), dict) and data[k] for k in
                   ("layout_check", "topology_summary", "verification", "syntax_check", "target_compile"))):
        raise ValueError("JSON 缺少分析结构")
    return data, _digest(_clean(data))


def _prepare(data):
    if "layout_check" in data and data["layout_check"] is not None and not isinstance(data["layout_check"], dict):
        raise ValueError("PCB 检查结构无效")
    layout = dict(data.get("layout_check") or {})
    direct = data.get("check_statuses", {})
    if not isinstance(direct, dict):
        raise ValueError("检查状态必须为对象")
    if "deep_check" in data:
        layout.setdefault("deep_check", data["deep_check"])
    if "pcb_consistency" in layout:
        data.setdefault("pcb_consistency", layout["pcb_consistency"])
    evidence = (data.get("pcb_consistency") is not None or "deep_check" in layout
                or any(direct.get(k) in ("PASS", "FAIL") for k in _PCB))
    data.setdefault("has_pcb", layout.get("has_pcb", evidence))
    layout.setdefault("has_pcb", data["has_pcb"])
    if "l4_constraints" not in data and direct.get("l4_constraints", "SKIPPED") == "SKIPPED":
        data["l4_constraints"] = evaluate_l4_pin_constraints(data.get("mcu"))
    brief = data.get("repair_brief")
    if "repair_brief" not in data:
        brief = build_repair_brief(data, layout_check=layout)
    if not isinstance(brief, dict) or not all(isinstance(brief.get(k), list)
                                             for k in ("p0_blockers", "p1_warnings")):
        raise ValueError("返工单结构无效")
    return layout, brief


def _analysis_states(data, layout, profile, stage):
    states = check_status.analysis_checks(data, layout)["check_statuses"]
    direct = data.get("check_statuses", {})
    for name in states:
        if name in direct:
            saved = check_status.normalize_status(direct[name])
            if saved == "FAIL" or states[name] in ("UNKNOWN", "SKIPPED"):
                states[name] = saved
    requested = ["schematic_diagnostics"]
    l4 = data.get("l4_constraints") or {}
    if l4.get("status") != "not_applicable" or l4.get("errors"):
        requested.append("l4_constraints")
    required = profile.require_pcb
    if required is None:
        required = stage in ("S3_LAYOUT", "S4_PCB")
    available = data["has_pcb"] and not (data.get("pcb_skipped") or layout.get("pcb_skipped"))
    if required or available:
        requested.extend(_PCB)
        for key in _PCB:
            if not available or required and states[key] == "SKIPPED":
                states[key] = "UNAVAILABLE"
            elif states[key] == "SKIPPED":
                states[key] = "UNKNOWN"
    return states, requested


def _firmware(data, profile, header, source, hal, hal_source, target_compile):
    saved_requests = data.get("requested_checks", [])
    verify = profile.require_firmware_verify or header is not None or (
        isinstance(saved_requests, list) and any(k in saved_requests for k in _FIRMWARE)
        and ("verification" in data or "syntax_check" in data))
    cross = profile.require_target_compile or target_compile
    requested = list(_FIRMWARE) if verify else []
    if cross:
        requested.append("target_compile")
    verification = data.get("verification")
    syntax = data.get("syntax_check")
    target = data.get("target_compile")
    hal_result = data.get("hal_verification")
    if header is not None:
        header = Path(header)
        text = header.read_text("utf-8-sig")
        verification = verifier.verify_generated_header(text, data.get("mcu"))
        syntax = verifier.check_c_syntax(header, Path(source) if source else None)
        hal_result = None
        if hal_source:
            hal_result = verifier.verify_hal_source(
                Path(hal_source).read_text("utf-8-sig"), hal or "generic", data,
                header_text=text, hal_file_path=Path(hal_source), out_dir=header.parent)
    if cross and (hal_source or source):
        compiler = verifier.infer_compile_target((data.get("mcu") or {}).get("name"), hal)
        target = verifier.run_target_cross_compile(
            compiler, Path(hal_source or source), include_dirs=[header.parent] if header else [])
    states = check_status.verification_checks(verification, syntax, target, requested=cross,
                                              hal=hal_result)["check_statuses"]
    evidence = {}
    if verify:
        for key, result in (("verification", verification), ("syntax_check", syntax),
                            ("hal_verification", hal_result)):
            if isinstance(result, dict):
                evidence[key] = {k: result[k] for k in ("ok", "errors", "verification_level",
                                                        "signal_coverage", "gpio_mapping") if k in result}
    if cross and isinstance(target, dict):
        evidence["target_compile"] = {k: target[k] for k in ("status", "message", "target") if k in target}
    return states, requested, evidence


def _checks(data, layout, profile, stage, native_kind, native_report, **firmware):
    states, requested = _analysis_states(data, layout, profile, stage)
    native = None
    if profile.require_native_check or native_report is not None:
        raw = data.get("native_report")
        if native_report is not None:
            try:
                raw = Path(native_report).read_bytes()
            except OSError:
                raw = {"status": "unavailable"}
        native = parse_native_check_payload(raw, native_kind)
        key = "native_" + native_kind
        requested.append(key)
        states[key] = native["status"]
    fw_states, fw_requested, evidence = _firmware(data, profile, **firmware)
    requested.extend(fw_requested)
    states.update(fw_states)
    skipped = [k for k in _CHECKS if k not in requested]
    states.update(dict.fromkeys(skipped, "SKIPPED"))
    return dict(requested_checks=requested, skipped_checks=skipped, native_report=native,
                **evidence, **check_status.summarize_checks(states, requested))


def _issue_key(item):
    return _digest([item.get(k) for k in ("code", "targets", "sheet", "side",
                                           "components", "nets", "message_zh")])


def _accept(items, approvals, records, index):
    for item in items:
        code = re.sub(r"[^A-Z0-9_-]", "_", item["code"].upper())
        item["p1_id"] = f"P1-{code}-{_issue_key(item)[:8]}"
    for approval in approvals:
        if not isinstance(approval, str):
            raise ValueError("接受理由必须为字符串")
        key, _, reason = approval.partition(":")
        key, reason = key.strip(), reason.strip()
        if not key or not reason:
            raise ValueError("请使用 p1_id:理由 或 code:理由")
        matches = [i for i in items if key in (i["p1_id"], i["code"])]
        if not matches:
            raise ValueError("未匹配到本轮 P1 风险")
        for item in matches:
            records.append(dict(item, accepted_by=key, reason=convergence._clean(reason),
                                accepted_round=index))
    for item in items:
        item["accepted"] = any(r["p1_id"] == item["p1_id"] or r["accepted_by"] == item["code"]
                               for r in records)


def _is_native_unrouted_issue(issue):
    if not isinstance(issue, dict):
        return False
    raw = issue.get("error_type") if issue.get("error_type") else issue.get("code")
    if not isinstance(raw, str) or not raw.strip():
        return False
    normalized = re.sub(r"[\s_-]+", " ", raw.strip().lower())
    return normalized in _NATIVE_UNROUTED_TYPES


def _evaluate_s3_unrouted_deferral(row):
    """Only in S3_LAYOUT with complete evidence and zero non-routing P0s, defer unrouted items to S4."""
    if row.get("stage") != "S3_LAYOUT":
        return None
    states = row.get("check_statuses") or {}
    requested = row.get("requested_checks") or []
    if any(states.get(k) not in ("PASS", "FAIL") for k in requested):
        return None
    if any(states.get(k) == "FAIL" for k in requested if k not in ("pcb_deep_check", "native_drc")):
        return None

    core_items = list(row.get("p0_items") or [])
    if states.get("pcb_deep_check") == "FAIL":
        if not core_items or any(item.get("code") != "PCB_UNROUTED_NET" for item in core_items):
            return None
        core_unrouted = core_items
    else:
        if core_items:
            return None
        core_unrouted = []

    native_unrouted = []
    if states.get("native_drc") == "FAIL":
        if "native_drc" not in requested:
            return None
        native = row.get("native_report")
        if not isinstance(native, dict) or not native.get("valid") or not native.get("details_complete"):
            return None
        error_issues = [i for i in (native.get("issues") or []) if i.get("severity") == "error"]
        if not error_issues or len(error_issues) != native.get("error_count"):
            return None
        if not all(_is_native_unrouted_issue(i) for i in error_issues):
            return None
        native_unrouted = error_issues

    if not core_unrouted and not native_unrouted:
        return None

    native_source = None
    if native_unrouted:
        native_source = dict(
            kind="drc", status="FAIL", error_count=len(native_unrouted),
            error_types=sorted({i.get("error_type") or i.get("code") for i in native_unrouted}),
            sample_items=native_unrouted[:10],
        )
    return dict(
        active=True, stage="S3_LAYOUT",
        core_unrouted_count=len(core_unrouted),
        native_unrouted_count=len(native_unrouted),
        total_deferred_findings=len(core_unrouted) + len(native_unrouted),
        core_items=[dict(code=i["code"], targets=i.get("targets", []), message_zh=i.get("message_zh", ""))
                    for i in core_unrouted],
        native_source=native_source,
        recheck_required_in_stages=["S4_PCB", "S5_FINAL"],
        summary_zh=(
            f"S3 仅检测到待布线项（Core 未布线 {len(core_unrouted)} 项、原生 DRC 未连接 {len(native_unrouted)} 条），"
            "已列为「待 S4 复核」；仅允许进入 S4 布线，不代表布线通过或整板验收。"
            "S4_PCB 与 S5_FINAL 必须重新核对当前工程，残留飞线/No Connection 将硬阻断。"
        ),
    )


def _effective(row):
    deferred = _evaluate_s3_unrouted_deferral(row)
    row["deferred_to_s4"] = deferred
    pending = [i for i in row["p1_items"] if not i["accepted"]]
    signature = ["P1-" + i["p1_id"] for i in pending]
    if deferred:
        count = 0
    else:
        signature.extend("P0-" + _issue_key(i) for i in row["p0_items"])
        count = row["p0_count"]
        for key, status in row["check_statuses"].items():
            if status != "FAIL":
                continue
            if key.startswith("native_"):
                native = row["native_report"]
                count += native["error_count"]
                signature.append(key + "-" + _digest([native["error_count"], sorted(
                    _issue_key(i) for i in native["issues"] if i["severity"] == "error")]))
            elif key in _FIRMWARE or key in ("target_compile", "evidence_binding") or not row["p0_count"]:
                count += 1
                signature.append(key)
    row.update(effective_p0_count=count, unaccepted_p1_count=len(pending),
               effective_total=count + len(pending), unresolved_signature=sorted(signature))


_BLOCKED_EVIDENCE_HINTS = {
    "native_drc": "需导出有效原生 DRC JSON 报告并通过 --native-report 传入",
    "native_erc": "需导出有效原生 ERC JSON 报告并通过 --native-report 传入",
    "pcb_consistency": "需提供有效 .epcb2 板图并完成 PCB 焊盘网络一致性检查",
    "pcb_deep_check": "需提供有效 .epcb2 板图并完成离线 PCB 深度检查",
    "target_compile": "需配置目标交叉编译工具链与 SDK 头文件并重跑 --target-compile",
    "pin_netlist": "需传入固件头文件完成引脚网表一致性校验",
    "gpio_mapping": "需传入固件头文件/HAL 源文件完成 GPIO 映射校验",
    "host_syntax": "需传入固件头文件/源文件完成宿主 C 语法检查",
    "evidence_binding": "需传入含有效 evidence_fingerprint 的同版验收报告 JSON",
    "requirements_baseline": ("已锁定需求基线，但本轮快照缺少完整器件列表（如 --compact / --review），"
                              "请补交完整 analyze JSON 或原始工程路径重跑门禁"),
    "requirements_evidence": "请核实必需网表外证据，在对应人工项填写 evidence_ref 后重跑门禁",
    "schematic_diagnostics": "需补齐可解析的原理图诊断结果",
    "l4_constraints": "需补齐主控引脚定义以完成 L4 硬件约束检查",
    "visual_review": "需完成图面实图视觉复核并记录结果",
}


def _budget_metrics(row, history, profile, *, is_missing):
    stage = row["stage"]
    stage_rework = sum(
        1 for h in history
        if h.get("stage") == stage and h.get("decision") not in ("READY_FOR_NEXT_STAGE", "BLOCKED_INCOMPLETE")
    )
    if not is_missing and row["effective_total"] > 0:
        stage_rework += 1
    evidence_retries = sum(1 for h in history if h.get("decision") == "BLOCKED_INCOMPLETE")
    if is_missing:
        evidence_retries += 1
    fp = row.get("project_fingerprint")
    same_fp = 0
    if fp and not is_missing and row["effective_total"] > 0:
        same_fp = 1
        prev_was_missing = bool(history and history[-1].get("decision") == "BLOCKED_INCOMPLETE")
        if not prev_was_missing:
            for h in reversed(history):
                if h.get("project_fingerprint") == fp and h.get("decision") != "READY_FOR_NEXT_STAGE":
                    same_fp += 1
                else:
                    break
    return dict(
        total_rounds_used=row["index"],
        max_rounds_budget=profile.max_rounds_budget,
        stage=stage,
        stage_rework_rounds=stage_rework,
        max_stage_rework_rounds=profile.max_stage_rework_rounds,
        evidence_retry_rounds=evidence_retries,
        max_evidence_retry_rounds=profile.max_evidence_retry_rounds,
        same_fingerprint_streak=same_fp,
    )


def _build_escalation_summary(row, history, esc_reasons, missing_reasons=()):
    states = row.get("check_statuses") or {}
    requested = row.get("requested_checks") or []
    failed_checks = sorted(k for k, v in states.items() if v == "FAIL")
    missing_checks = sorted(k for k in requested if states.get(k) not in ("PASS", "FAIL"))
    native = row.get("native_report")
    native_errors = [
        dict(code=i.get("code", ""), error_type=i.get("error_type", ""), message_zh=i.get("message_zh", ""))
        for i in ((native or {}).get("issues") or []) if i.get("severity") == "error"
    ]
    core_p0_items = [
        dict(code=i.get("code", ""), targets=i.get("targets", []), message_zh=i.get("message_zh", ""))
        for i in (row.get("p0_items") or [])
    ]
    core_p1_items = [
        dict(code=i.get("code", ""), targets=i.get("targets", []), message_zh=i.get("message_zh", ""))
        for i in (row.get("p1_items") or []) if not i.get("accepted")
    ]
    binding = row.get("evidence_binding") or {}
    parts = []
    if failed_checks:
        parts.append(f"失败检查 {'、'.join(failed_checks)}")
    if missing_checks:
        parts.append(f"缺失/未知检查 {'、'.join(missing_checks)}")
    if row["effective_p0_count"]:
        parts.append(f"有效 P0 {row['effective_p0_count']} 项")
    if row["unaccepted_p1_count"]:
        parts.append(f"待确认 P1 {row['unaccepted_p1_count']} 项")
    if native_errors:
        parts.append(f"原生错误 {len(native_errors)} 条")
    real_summary = "；".join(parts) if parts else "当前无未决 P0/P1（因预算或升级条件拦截，须人工确认后复核）"

    all_rows = [*history, row]
    trend_rounds = [
        dict(
            round_index=int(h.get("round_index") or h.get("index") or 0),
            stage=h.get("stage", ""),
            decision=h.get("decision", "ESCALATE_TO_HUMAN" if h is row else ""),
            effective_p0_count=int(h.get("effective_p0_count") or 0),
            unaccepted_p1_count=int(h.get("unaccepted_p1_count") or 0),
            effective_total=int(h.get("effective_total") or (
                int(h.get("effective_p0_count") or 0) + int(h.get("unaccepted_p1_count") or 0)
            )),
        )
        for h in all_rows
    ]
    trend_summary = " → ".join(
        f"R{t['round_index']}({t['stage']}:P0={t['effective_p0_count']},P1={t['unaccepted_p1_count']})"
        for t in trend_rounds
    )

    steps = []
    if missing_checks:
        steps.append(f"补齐缺失/未知检查的有效证据：{'、'.join(missing_checks)}。")
    if core_p0_items:
        codes = "、".join(sorted({i["code"] for i in core_p0_items if i["code"]}))
        steps.append(f"人工复核并修复 Core P0 阻断项：{codes or len(core_p0_items)}。")
    if native_errors:
        etypes = "、".join(sorted({(i["error_type"] or i["code"] or "未分类") for i in native_errors}))
        steps.append(f"结合原生编辑器定位并修复原生报错（{len(native_errors)} 条，类型：{etypes}）。")
    if binding.get("status") == "STALE_EVIDENCE":
        steps.append("旧报告指纹已过期，请基于当前工程重新导出分析与原生报告。")
    if core_p1_items:
        steps.append(f"由设计者审阅 {len(core_p1_items)} 项未确认 P1 风险并决定修复或记录接受理由。")
    if any("预算" in r or "上限" in r for r in esc_reasons):
        steps.append("暂停自动返工，人工核对上述趋势与当前故障后再决定是否新开受控复核账本。")
    steps.append("安全边界：ESCALATE_TO_HUMAN 仅为暂停升级，不授予打样或通电放行许可。")

    return dict(
        escalation_reasons=list(esc_reasons),
        current_real_issues=dict(
            failed_checks=failed_checks,
            missing_checks=missing_checks,
            missing_reasons=list(missing_reasons),
            p0_count=row["p0_count"],
            effective_p0_count=row["effective_p0_count"],
            unaccepted_p1_count=row["unaccepted_p1_count"],
            core_p0_items=core_p0_items,
            core_p1_items=core_p1_items,
            native_errors=native_errors[:20],
            native_error_count=len(native_errors),
            evidence_binding_status=binding.get("status"),
            summary_zh=real_summary,
        ),
        improvement_trend=dict(rounds=trend_rounds, summary_zh=trend_summary),
        human_handover_steps=steps,
    )


def _approved_transition(change, old, new):
    """Limit approval to topology dimensions actually changed in the requirements."""
    kind = change["kind"]
    if kind == "mcu_changed":
        return old["mcu"] != new["mcu"]
    if kind == "removed_components":
        before, after = ({c["designator"] for c in req["required_components"]} for req in (old, new))
        return set(change["items"]) <= before - after
    before, after = ({i["mcu_pin"]: i for i in req["required_interfaces"]} for req in (old, new))
    if kind == "disconnected_mcu_pins":
        return set(change["items"]) <= before.keys() - after.keys()
    if kind == "signal_count_decreased":
        return len(before) > len(after)
    nets = set(old["required_power_rails"]) ^ set(new["required_power_rails"])
    for pin in before.keys() | after.keys():
        if before.get(pin) != after.get(pin):
            nets.update(side[pin]["net"] for side in (before, after) if pin in side)
    touched = set(change.get("nets", []))
    touched.update(change[k] for k in ("net", "target_net") if k in change)
    return bool(touched) and touched <= nets


def _decide(row, history, profile, *, approved_pair=None):
    prev = history[-1] if history else None
    transition = convergence._transition(prev, row) if prev else None
    eval_history = [h for h in history if h.get("decision") != "BLOCKED_INCOMPLETE"]
    prev_eval = eval_history[-1] if eval_history else None
    binding = row.get("evidence_binding", {})
    row["transition"] = transition
    check = row.get("requirements_check", {})
    changes = []
    for c in transition["functional_changes"] if transition else []:
        if approved_pair and not check["has_regression"] and _approved_transition(c, *approved_pair):
            continue
        changes.append(dict(c, source_check="convergence_transition", code=c.get("code", c["kind"])))
    changes.extend(dict(c, source_check="requirements_check") for c in check.get("regressed", []))
    row["functional_changes"] = changes
    row["has_functional_regression"] = bool(changes)

    missing = [f"{k} {row['check_statuses'][k]}" for k in row["requested_checks"]
               if row["check_statuses"][k] not in ("PASS", "FAIL")]
    is_missing = bool(missing)
    if is_missing:
        streak = int(prev_eval.get("no_progress_rounds") or 0) if prev_eval else 0
    elif prev_eval:
        clean_advance = (prev_eval.get("decision") == "READY_FOR_NEXT_STAGE"
                         and prev_eval.get("stage") != row["stage"])
        if clean_advance:
            streak = 0
        else:
            progress = (row["effective_p0_count"], row["effective_total"]) < (
                prev_eval.get("effective_p0_count", 0), prev_eval.get("effective_total", 0))
            streak = 0 if progress else int(prev_eval.get("no_progress_rounds") or 0) + 1
    else:
        streak = 0
    row["no_progress_rounds"] = streak

    metrics = _budget_metrics(row, history, profile, is_missing=is_missing)
    row["budget_summary"] = metrics
    row["escalation_summary"] = None

    if any(c.get("code") in ("REQ_BASELINE_SILENT_REPLACED", "REQ_BASELINE_UNAUTHORIZED_CHANGE")
           for c in changes):
        return "FUNCTIONAL_REGRESSION_HOLD", [c["message"] for c in changes] + missing

    if is_missing:
        missing_reasons = list(missing)
        missing_reasons.extend(_missing_detail(m) for m in check.get("missing_required_evidence", []))
        missing_reasons.extend(_missing_detail(m) for m in row.get("locked_missing_evidence", []))
        failed = [f"{k} FAIL" for k, v in row["check_statuses"].items() if v == "FAIL"]
        if failed:
            missing_reasons.append(f"另存在失败项：{'、'.join(failed)}")
        if binding.get("status") == "STALE_EVIDENCE":
            missing_reasons.append(binding["message_zh"])
        if not failed and row["p0_count"]:
            missing_reasons.append(f"另存在 {row['p0_count']} 项 P0 阻断")
        esc_reasons = []
        if (profile.max_evidence_retry_rounds is not None
                and metrics["evidence_retry_rounds"] > profile.max_evidence_retry_rounds):
            esc_reasons.append(
                f"补证重试次数已超限（{metrics['evidence_retry_rounds']}/{profile.max_evidence_retry_rounds}）"
            )
        if row["index"] >= profile.max_rounds_budget:
            esc_reasons.append(f"轮次预算已耗尽（{row['index']}/{profile.max_rounds_budget}）")
        if esc_reasons:
            summary = _build_escalation_summary(row, history, esc_reasons, missing_reasons)
            row["escalation_summary"] = summary
            return "ESCALATE_TO_HUMAN", [*esc_reasons, *missing_reasons]
        return "BLOCKED_INCOMPLETE", missing_reasons

    stale = binding.get("status") == "STALE_EVIDENCE"
    if not stale and row["has_functional_regression"] and not row["allow_functional_regression"]:
        return "FUNCTIONAL_REGRESSION_HOLD", [c["message"] for c in row["functional_changes"]]

    reasons = []
    if row["effective_total"]:
        sig = row["unresolved_signature"]
        changed = False
        for old in reversed(eval_history):
            if old.get("unresolved_signature") != sig:
                changed = True
            elif changed:
                reasons.append(f"问题集震荡，回到 R{old['index']}")
                break
        if streak >= profile.max_no_progress_rounds:
            reasons.append(f"连续 {streak} 次转移无实质进展")
        elif metrics["same_fingerprint_streak"] > profile.max_no_progress_rounds:
            reasons.append(f"反复提交同一工程版本且无进展（连续 {metrics['same_fingerprint_streak']} 轮）")
        if (profile.max_stage_rework_rounds is not None
                and metrics["stage_rework_rounds"] >= profile.max_stage_rework_rounds):
            reasons.append(
                f"阶段 {row['stage']} 返工已达上限（{metrics['stage_rework_rounds']}/{profile.max_stage_rework_rounds}）"
            )
    if row["index"] > profile.max_rounds_budget or (
            row["effective_total"] and row["index"] == profile.max_rounds_budget):
        reasons.append("轮次预算已耗尽")
    if reasons:
        if stale:
            reasons.append(binding["message_zh"])
        summary = _build_escalation_summary(row, history, reasons)
        row["escalation_summary"] = summary
        issue_note = f"当前真实故障：{summary['current_real_issues']['summary_zh']}"
        return "ESCALATE_TO_HUMAN", [*reasons, issue_note]
    if stale:
        return "MUST_FIX_P0", [binding["message_zh"]]
    if row["effective_p0_count"]:
        return "MUST_FIX_P0", [f"仍有 {row['effective_p0_count']} 项阻断"]
    if row["unaccepted_p1_count"]:
        return "USER_DECISION_P1", [f"仍有 {row['unaccepted_p1_count']} 项 P1 待确认"]
    if deferred := row.get("deferred_to_s4"):
        fail_sources = [k for k in ("pcb_deep_check", "native_drc") if row["check_statuses"].get(k) == "FAIL"]
        detail = (
            f"S3 允许进入 S4 布线（仅含待布线项：Core 未布线 {deferred['core_unrouted_count']} 项、"
            f"原生未连接 {deferred['native_unrouted_count']} 条，已列为待 S4 复核；"
            f"原始失败状态保留：{'、'.join(fail_sources)} 仍为 FAIL），不代表整板验收通过"
        )
        skipped = row["skipped_checks"]
        if skipped:
            detail += f"；另有 {len(skipped)} 项未执行（SKIPPED：{'、'.join(skipped)}）"
        return "READY_FOR_NEXT_STAGE", [detail]
    skipped = row["skipped_checks"]
    if skipped:
        return "READY_FOR_NEXT_STAGE", [
            f"本阶段已请求项通过，仍有 {len(skipped)} 项未执行（SKIPPED：{'、'.join(skipped)}），不构成整板最终签核"
        ]
    return "READY_FOR_NEXT_STAGE", ["本阶段所请求检查均为 PASS，未决问题为零"]


def _missing_detail(item):
    return (f"缺失必需证据 {item['id']} {item['description']}，{item['reason']}，"
            f"需提供 {item['required_evidence'] or '对应核验记录'}")


def _table_row(*values):
    return "| " + " | ".join(str(v).replace("|", "\\|") for v in values) + " |"


def _requirements_report(row, check):
    yield from ("", "### 需求核对（已验 / 退化 / 待人工 / 待实物）", check["summary_zh"],
                "", "用户确认了选择 ≠ 工程已核实符合。")
    if status := row.get("requirements_baseline_status"):
        yield f"需求基线 {status}　{row['requirements_fingerprint']}"
    if items := check.get("acceptance_items"):
        yield from ("", "| 原要求 | 确认/核实状态 | 实际结果 | 证据位置 | 下一步 |", "|---|---|---|---|---|")
        for item in items:
            confirmation = "用户已确认" if item["user_confirmed"] else "无有效用户确认"
            yield _table_row(item["original_requirement"], confirmation + " / " + item["engineering_status"],
                             item["actual_result"], item["source_check"] + " / " + item["evidence_location"],
                             item["next_step"])
        yield ""
    if changes := check.get("approved_changes") or row.get("baseline_approved_changes"):
        yield from ("", "#### 已确认的需求基线变更记录", "", "| 编号 | 原决定 | 改动原因 | 新确认记录 |",
                    "|---|---|---|---|")
        for c in changes:
            yield _table_row(c["id"], c["previous_decision"], c["reason"], c["new_confirmation"])
        yield ""
    if missing := check.get("missing_required_evidence"):
        yield from ("", "#### 缺失的必需网表外证据（暂停放行）")
        for item in missing:
            yield "- " + _missing_detail(item)
        yield ""


def _report(history):
    lines = ["# 宿主工作流门禁 · " + history[-1]["project_name"], "", _DISCLAIMER, ""]
    for row in history:
        lines.extend([f"## R{row['index']} · {row.get('stage', '')} · {row.get('label', '')}", "",
                      f"**{row.get('decision', '')}**　" + "、".join(row.get("decision_reasons") or []),
                      f"有效 P0 {row.get('effective_p0_count', 0)}，待确认 P1 {row.get('unaccepted_p1_count', 0)}",
                      "", "|检查|状态|", "|---|---|"])
        lines.extend(f"|{k}|{v}|" for k, v in (row.get("check_statuses") or {}).items())
        lines.extend(["", "未请求（SKIPPED）　" + "、".join(row.get("skipped_checks") or []), ""])
        if row.get("native_report"):
            lines.append(row["native_report"]["summary_zh"])
            lines.extend(f"- {i['severity']} {i['code']} {i['message_zh']}"
                         for i in row["native_report"]["issues"])
        if deferred := row.get("deferred_to_s4"):
            lines.extend(["", "### 待 S4 复核（仅允许 S3 进入布线，不代表整板验收）", deferred["summary_zh"]])
            lines.extend(f"- Core PCB_UNROUTED_NET {'、'.join(i['targets'])} {i['message_zh']}"
                         for i in deferred["core_items"])
            if ns := deferred.get("native_source"):
                lines.append(f"- 原生 DRC（状态保持 FAIL）：共 {ns['error_count']} 条，类型 {'、'.join(ns['error_types'])}")
        for key in ("verification", "syntax_check", "hal_verification", "target_compile"):
            if key in row:
                lines.append(f"- {key}　" + json.dumps(row[key], ensure_ascii=False))
        if binding := row.get("evidence_binding"):
            lines.append(binding["message_zh"])
        if row.get("requirements_baseline_status") == "SKIPPED_INCOMPLETE_SNAPSHOT":
            lines.append("精简快照缺少完整器件列表，本轮跳过锁定需求基线核对。")
            lines.extend("- " + _missing_detail(m) for m in row.get("locked_missing_evidence", []))
        if check := row.get("requirements_check"):
            lines.extend(_requirements_report(row, check))
            for group in ("verified", "regressed", "pending_manual", "pending_hardware"):
                for item in check[group]:
                    lines.append(f"- {item.get('code', group)} {item.get('message') or item.get('description')}")
        change = row.get("transition")
        if change:
            lines.append(f"收敛变化　P0 {change['p0_delta']:+}，P1 {change['p1_delta']:+}，"
                         f"总计 {change['total_delta']:+}。解决 {len(change['resolved'])}，"
                         f"新增 {len(change['introduced'])}，持续 {len(change['persisted'])}。")
            lines.append("功能保持　" + ("、".join(c["message"] for c in change.get("functional_changes", []))
                                      or "可比维度未发现退化"))
            if row["allow_functional_regression"]:
                lines.append("本轮已显式允许功能退化。")
        lines.extend(["", "### 待办 P0 / P1", ""])
        for item in row["p0_items"] + row["p1_items"]:
            if not item.get("accepted"):
                lines.append(f"- {item.get('p1_id', 'P0')} {item['code']} "
                             f"{'、'.join(item['targets'])} {item['message_zh']} {item['fix_hint_zh']}")
        lines.extend(f"- P0 {k} FAIL" for k, v in (row.get("check_statuses") or {}).items() if v == "FAIL")
        if row["decision"] == "ESCALATE_TO_HUMAN" and (esc := row.get("escalation_summary")):
            real = esc["current_real_issues"]
            lines.extend(["", "### 人工升级复盘（ESCALATE_TO_HUMAN）"])
            lines.append("- **升级原因**：" + "；".join(esc["escalation_reasons"]))
            lines.append("- **当前真实故障**：" + real["summary_zh"])
            for err in real.get("native_errors") or []:
                lines.append(f"  - 原生 {err.get('code') or err.get('error_type')}: {err.get('message_zh')}")
            lines.append("- **改善趋势**：" + esc["improvement_trend"]["summary_zh"])
            lines.append("- **人工接手步骤**：")
            lines.extend(f"  {idx}. {step}" for idx, step in enumerate(esc["human_handover_steps"], 1))
        if row["decision"] == "BLOCKED_INCOMPLETE":
            blocked_keys = []
            seen_blocked = set()
            for k in row["requested_checks"]:
                if row["check_statuses"].get(k) not in ("PASS", "FAIL") and k not in seen_blocked:
                    blocked_keys.append(k)
                    seen_blocked.add(k)
            for k, v in row["check_statuses"].items():
                if v in ("UNAVAILABLE", "UNKNOWN") and k not in seen_blocked:
                    blocked_keys.append(k)
                    seen_blocked.add(k)
            for k in blocked_keys:
                v = row["check_statuses"].get(k, "UNKNOWN")
                hint = _BLOCKED_EVIDENCE_HINTS.get(k, "需补齐对应检查的完整有效证据后重跑门禁")
                lines.append(f"- 阻断 {k} {v}：{hint}")
            if not blocked_keys:
                lines.append("- 阻断 检查未完成，需补齐缺失证据后重跑门禁。")
        elif row["decision"] == "FUNCTIONAL_REGRESSION_HOLD":
            for c in row["functional_changes"]:
                lines.append(f"- 功能退化阻断 {c.get('source_check', '历史记录')} "
                             f"{c.get('code', c.get('kind', ''))} {c['message']}。"
                             "下一步请恢复原要求或记录用户批准的变更，再重跑门禁。")
            if not row["functional_changes"]:
                lines.append("- 功能退化阻断，请核对需求或基线变更。")
        elif row.get("deferred_to_s4") and not row["effective_total"]:
            d = row["deferred_to_s4"]
            lines.append(
                f"- 待 S4 复核：本轮 S3 无非待布线类阻断，仍有 Core 未布线 {d['core_unrouted_count']} 项、"
                f"原生未连接 {d['native_unrouted_count']} 条须在 S4 布线清零（可进入布线，不代表整板验收通过）。"
            )
        elif not row["effective_total"]:
            lines.append("无待办风险。")
        lines.append("")
    lines.extend(["## 已接受的 P1 风险与用户理由", ""])
    records = history[-1]["accepted_p1_records"]
    for r in records:
        lines.append(f"- R{r['accepted_round']} {r['p1_id']} {r['code']} {'、'.join(r['targets'])} "
                     f"{r['message_zh']}。接受理由　{r['reason']}")
    if not records:
        lines.append("无")
    lines.extend(["", "## 人工介入建议", "",
                  "优先补齐缺失检查，核对功能变化并修复 P0。P1 由设计者决定，震荡或预算耗尽时暂停返工并人工复盘。"])
    return "\n".join(lines) + "\n"


def _save(path, data):
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write_text(path, content.encode("utf-8"))


def _ledger(directory):
    _guard_output_path(directory)
    state = directory / "workflow_state.json"
    report = directory / "workflow_report.md"
    for path in (state, report):
        convergence._guard_destination(path)
    history = []
    files = []
    for path in directory.glob("round_*_gate.json"):
        match = re.fullmatch(r"round_(\d+)_gate\.json", path.name)
        if match:
            _guard_output_path(path)
            files.append((int(match[1]), path))
    for number, path in sorted(files):
        row = _read(path)
        if not isinstance(row, dict) or row.get("index") != number:
            raise ValueError("历史轮次索引无效")
        history.append(row)
    index = history[-1]["index"] + 1 if history else 1
    dest = directory / f"round_{index:02d}_gate.json"
    convergence._guard_destination(dest)
    records = _read(state)["accepted_p1_records"] if state.exists() else []
    if history:
        for record in history[-1]["accepted_p1_records"]:
            if record not in records:
                records.append(record)
    return history, records, index, dest, state, report


def _refresh(history, state, report):
    latest = history[-1]
    keys = ("schema_version", "project_name", "project_fingerprint", "profile", "accepted_p1_records",
            "skipped_checks", "all_requested_checks_passed", "disclaimer_zh")
    fields = ("round_index", "stage", "label", "decision", "effective_p0_count", "unaccepted_p1_count",
              "project_fingerprint", "all_requested_checks_passed")
    rounds = [dict({k: row[k] for k in fields}, file=f"round_{row['index']:02d}_gate.json")
              for row in history]
    payload = dict({k: latest[k] for k in keys}, latest_round=latest["index"],
                   latest_stage=latest["stage"], latest_decision=latest["decision"], rounds=rounds)
    if "budget_summary" in latest:
        payload["budget_summary"] = latest["budget_summary"]
    _save(state, payload)
    _atomic_write_text(report, _report(history).encode("utf-8"))


def _manual_policy(item):
    return (item["stage"], item["description"], item.get("required_evidence"), bool(item.get("blocks_gate")))


def _diff_requirements(locked, supplied):
    """Compare requirement IDs independently of list order and evidence progress."""
    changes = []
    if locked["mcu"] != supplied["mcu"]:
        changes.append(("mcu", "主控变更"))
    old_rails, new_rails = (set(req["required_power_rails"]) for req in (locked, supplied))
    for net in sorted(old_rails ^ new_rails):
        changes.append(("rail-" + net, "删除供电轨" if net in old_rails else "新增供电轨"))

    groups = (
        ("required_components", "器件", ("designator", "name", "footprint", "category")),
        ("required_interfaces", "接口", ("net", "mcu_pin", "role", "peer_designators")),
        ("manual_verify_items", "人工核验策略", ()),
        ("user_decisions", "用户决定", ("confirmed_requirement", "user_quote", "evidence_required",
                                     "confirmation_status", "linked_component_ids", "linked_interface_ids",
                                     "linked_manual_ids")),
    )
    for group, label, fields in groups:
        old, new = ({item["id"]: item for item in req.get(group, [])} for req in (locked, supplied))
        for key in sorted(old.keys() | new.keys()):
            if key not in old or key not in new:
                changes.append((key, ("删除" if key in old else "新增") + label))
                continue
            before, after = old[key], new[key]
            changed = [k for k in fields if before.get(k) != after.get(k)]
            if group == "required_components":
                for field, same in (("value", _same_component_value), ("lcsc_part", _same_lcsc_part)):
                    if not same(before.get(field) or "", after.get(field) or ""):
                        changed.append(field)
            elif group == "manual_verify_items" and _manual_policy(before) != _manual_policy(after):
                changes.append((key, "人工核验策略变更"))
            if changed:
                changes.append((key, label + "变更 " + "、".join(changed)))

    history = {c["id"]: c for c in supplied.get("change_log", [])}
    for entry in locked.get("change_log", []):
        if history.get(entry["id"]) != entry:
            changes.append((entry["id"], "历史审批被删除或改写"))
    return changes


def _check_retained_baseline(locked, supplied, data, *, unauthorized=(), approved_ids=()):
    # Evidence may arrive after locking. Never accept a relaxed evidence policy as proof.
    manual = {m["id"]: m for m in supplied["manual_verify_items"]}
    items = []
    policy_edited = False
    for item in locked["manual_verify_items"]:
        update = manual.get(item["id"])
        if update:
            if _manual_policy(item) == _manual_policy(update):
                item = dict(item, status=update["status"], evidence_ref=update.get("evidence_ref", ""))
            else:
                policy_edited = True
        items.append(item)
    original = dict(locked, manual_verify_items=items)
    retained = evaluate_requirements(original, data)
    # Preserve both findings and the original blocking reason for an unlogged
    # draft already blocked by the lock. Approval and policy edits take priority.
    blocked_draft = (not policy_edited and locked.get("change_log", []) == supplied.get("change_log", [])
                     and (retained["has_regression"] or retained["has_missing_evidence"]))
    if unauthorized and not blocked_draft:
        detail = "、".join(f"{key}（{description}）" for key, description in unauthorized)
        scope = "、".join(sorted(approved_ids)) or "无"
        retained["regressed"].append(dict(
            id="requirements_baseline", code="REQ_BASELINE_UNAUTHORIZED_CHANGE",
            message=f"越界变更 {detail}，本轮批准范围 {scope}，保留原锁定基线"))
        return _summarize(retained)

    candidate = evaluate_requirements(supplied, data)
    # Preserve both sets of findings. A regenerated draft can drop a decision or reuse its ID.
    for key in ("regressed", "missing_required_evidence", "pending_manual", "pending_hardware"):
        for item in retained[key]:
            if item not in candidate[key]:
                candidate[key].append(item)
    candidate["blocking_manual_count"] = len({m["id"] for req in (locked, supplied)
                                              for m in req["manual_verify_items"] if m.get("blocks_gate")})
    candidate["approved_changes"] = retained["approved_changes"]
    if retained["has_regression"]:
        message = "未经批准替换需求基线，原锁定要求仍有退化"
        candidate["regressed"].append(dict(id="requirements_baseline", code="REQ_BASELINE_SILENT_REPLACED",
                                           message=message))
        impact = candidate["impact_summary"]
        impact["affected_designators"] = sorted(set(impact["affected_designators"]).union(
            retained["impact_summary"]["affected_designators"]))
        failed = {r["id"] for r in candidate["regressed"]}
        candidate["verified"] = [v for v in candidate["verified"] if v["id"] not in failed]
    decisions = {}
    for req in (original, supplied):
        for d in _decision_results(req, candidate["regressed"], candidate["missing_required_evidence"]):
            decisions.setdefault(d["id"], d)
    candidate["user_decision_results"] = list(decisions.values())
    return _summarize(candidate)


def _check_baseline(row, data, requirements, path, history):
    """Return a pending write and the old/new approval scope, without modifying the ledger."""
    locked = load_requirements(path) if path.exists() else None
    last_digest = next((h["requirements_fingerprint"] for h in reversed(history)
                        if "requirements_fingerprint" in h), None)
    if last_digest and (not locked or _digest(locked) != last_digest):
        raise ValueError("锁定需求基线丢失或指纹与历史轮次不一致，请恢复原基线")
    if requirements is None:
        if not locked:
            return None, None
        if row["source_kind"] == "snapshot" and not data.get("components"):
            row["requirements_baseline_status"] = "SKIPPED_INCOMPLETE_SNAPSHOT"
            row["requirements_fingerprint"] = last_digest or _digest(locked)
            states = row["check_statuses"]
            row["requested_checks"].append("requirements_baseline")
            states["requirements_baseline"] = "UNAVAILABLE"
            items = locked["manual_verify_items"]
            if any(m.get("blocks_gate") for m in items):
                missing = _manual_evidence(items)
                row["requested_checks"].append("requirements_evidence")
                states["requirements_evidence"] = "UNAVAILABLE" if missing else "UNKNOWN"
                if missing:
                    row["locked_missing_evidence"] = missing
            row.update(check_status.summarize_checks(states, row["requested_checks"]))
            return None, None
        supplied = locked
    else:
        supplied = load_requirements(_clean(load_requirements(requirements)))

    pending = pair = check = None
    if not locked:
        status = "LOCKED"
        pending = supplied
    elif requirements is None:
        status = "REUSED_LOCKED_BASELINE"
    elif _digest(locked) == _digest(supplied):
        status = "UNCHANGED"
    else:
        old_ids = {c["id"] for c in locked.get("change_log", [])}
        approvals = [c for c in supplied.get("change_log", []) if c["id"] not in old_ids]
        approved_ids = {c["target_id"] for c in approvals if "target_id" in c}
        for approval in approvals:
            approved_ids.update(approval.get("affected_ids", []))
        # A new approval cannot authorize edits to the audit trail itself.
        unauthorized = [(key, detail) for key, detail in _diff_requirements(locked, supplied)
                        if key in old_ids or key not in approved_ids]
        if unauthorized:
            status = "LOCKED_RETAINED_SCOPE_EXCEEDED"
            check = _check_retained_baseline(locked, supplied, data, unauthorized=unauthorized,
                                             approved_ids=approved_ids)
        elif approvals:
            status = "UPDATED_WITH_APPROVAL"
            row["baseline_approved_changes"] = approvals
            pair = locked, supplied
            pending = supplied
        else:
            status = "LOCKED_RETAINED_NO_APPROVAL"
            check = _check_retained_baseline(locked, supplied, data)

    row["requirements_baseline_status"] = status
    row["requirements_fingerprint"] = _digest(pending or locked)
    row["requirements_check"] = check = check or evaluate_requirements(supplied, data)
    if check["blocking_manual_count"]:
        row["requested_checks"].append("requirements_evidence")
        states = row["check_statuses"]
        states["requirements_evidence"] = "UNAVAILABLE" if check["has_missing_evidence"] else "PASS"
        row.update(check_status.summarize_checks(states, row["requested_checks"]))
    return pending, pair


def run_agent_gate(project_or_snapshot, run_dir, stage, *, native_report=None, native_kind=None,
                   profile=None, accept_p1=(), board=None, mcu=None, header=None, source=None,
                   hal=None, hal_source=None, target_compile=False, allow_functional_regression=False,
                   label=None, evidence_report=None, requirements=None):
    """Append one independent round. The two summaries are derived from machine records."""
    if stage not in STAGES:
        raise ValueError("无效门禁阶段")
    if type(allow_functional_regression) is not bool or type(target_compile) is not bool:
        raise ValueError("门禁开关必须为布尔值")
    if native_kind is None:
        native_kind = "erc" if stage == "S2_SCH" else "drc"
    native_kind = _kind(native_kind)
    profile = load_workflow_profile(profile)
    path, directory = Path(project_or_snapshot), Path(run_dir)
    if path.is_dir() or path.suffix.lower() == ".eprj3":
        _guard_root(path if path.is_dir() else path.parent, directory)
    snapshot = path.is_file() and path.suffix.lower() == ".json"
    if not snapshot and not path.is_dir() and path.suffix.lower() not in (
            ".eprj3", ".epro2", ".epru", ".zip"):
        raise ValueError("不支持的工程或快照格式")
    try:
        history, records, index, dest, state, report = _ledger(directory)
        baseline = directory / "requirements_baseline.json"
        convergence._guard_destination(baseline)
        if path.resolve() in (dest.resolve(), state.resolve(), report.resolve(), baseline.resolve()):
            raise PermissionError("门禁文件禁止覆盖输入")
        need_components = requirements is not None or baseline.exists()
        data, fingerprint = (_snapshot(path) if snapshot else
                             _inspect(path, directory, profile, board, mcu, need_components=need_components))
        layout, brief = _prepare(data)
        checks = _checks(data, layout, profile, stage, native_kind, native_report, header=header,
                         source=source, hal=hal, hal_source=hal_source, target_compile=target_compile)
        row = convergence._snapshot_row(brief, {}, index=index, label=label, elapsed_ms=0,
                                        kind="snapshot" if snapshot else "project",
                                        topology=convergence._topology_summary(data))
        # These convergence display fields do not describe a host gate.
        for key in ("status", "ready_for_firmware", "compact_bytes", "elapsed_ms"):
            del row[key]
        _accept(row["p1_items"], [accept_p1] if isinstance(accept_p1, str) else accept_p1 or (),
                records, index)
        row.update(ok=True, schema_version=1, round_index=index, stage=stage, profile=asdict(profile),
                   project_name=data.get("project_name") or brief.get("project_name") or path.stem,
                   project_fingerprint=fingerprint, allow_functional_regression=allow_functional_regression,
                   accepted_p1_records=records, disclaimer_zh=_DISCLAIMER, **checks)
        if evidence_report is not None:
            from .evidence import verify_evidence_binding
            binding = verify_evidence_binding(path, evidence_report)
            row["evidence_binding"] = binding
            row["requested_checks"].append("evidence_binding")
            states = row["check_statuses"]
            states["evidence_binding"] = {"MATCH": "PASS", "STALE_EVIDENCE": "FAIL",
                                          "MISSING_FINGERPRINT": "UNKNOWN"}[binding["status"]]
            row.update(check_status.summarize_checks(states, row["requested_checks"]))
        pending, pair = _check_baseline(row, data, requirements, baseline, history)
        _effective(row)
        row["decision"], row["decision_reasons"] = _decide(row, history, profile, approved_pair=pair)
        if pair:
            row["decision_reasons"].append("已凭用户批准的变更记录更新基线，原始轮次差异保留在 transition")
        if pending:
            _save(baseline, pending)
        _save(dest, _clean(row))
        history.append(_read(dest))
        _refresh(history, state, report)
        return history[-1]
    except (TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise ValueError("工程、快照或门禁记录结构无效") from exc
