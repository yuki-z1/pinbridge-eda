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

    def __post_init__(self):
        if self.min_power_mil is None or self.clearance_mil is None:
            raise ValueError("电源线宽与间距不可为空")
        validate_min_power_mil(self.min_power_mil)
        validate_min_signal_mil(self.min_signal_mil)
        validate_clearance_mil(self.clearance_mil)
        for key, value in asdict(self).items():
            if key == "require_pcb" and value is None:
                continue
            if key.startswith("require_") and type(value) is not bool:
                raise ValueError(f"{key} 必须为布尔值")
            if key.startswith("max_") and (type(value) is not int or value < 1):
                raise ValueError(f"{key} 必须为正整数")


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


def _clean(value):
    if isinstance(value, dict):
        return {convergence._clean(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return convergence._clean(value) if isinstance(value, str) else value


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode("utf-8")).hexdigest()


_NATIVE_LISTS = ("drc", "erc", "drcViolations", "violations", "issues", "errors")
_NATIVE_FIELDS = (*_NATIVE_LISTS, "passed", "detailedDrc", "detailedErc")
_MISSING = ("unavailable", "toolchain_missing", "host_unavailable", "cli_not_found")


def _kind(kind):
    if not isinstance(kind, str) or kind.lower() not in ("erc", "drc"):
        raise ValueError("native_kind 仅支持 erc 或 drc")
    return kind.lower()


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
        message = row.get("message_zh") or row.get("message") or row.get("description")
        result.append(dict(severity=severity, code=convergence._clean(row.get("code")),
                           message_zh=convergence._clean(message),
                           targets=convergence._names(row.get("targets"))))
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
                or data.get("skipped") or data.get("degraded") or data.get("error")):
            raise ValueError("原生调用失败、跳过或降级")
        if any(k in data for k in _NATIVE_FIELDS):
            break
        wrappers = [k for k in ("value", "result", "data") if k in data]
        if depth == 2 or len(wrappers) != 1:
            raise ValueError("未知原生信封")
        data = data[wrappers[0]]

    passed = data.get("passed")
    total = data.get("totalCount")
    errors = data.get("errorCount")
    if "passed" in data and type(passed) is not bool:
        raise ValueError("passed 类型无效")
    for key in ("totalCount", "errorCount"):
        if key in data and (type(data[key]) is not int or data[key] < 0):
            raise ValueError("违规计数无效")
    if total is not None and errors is not None and errors > total:
        raise ValueError("错误数超过总数")
    summary = (passed is True and total == 0) or (
        passed is False and total is not None and total > 0 and errors != 0)
    if any(data.get(k, False) is None for k in ("detailedDrc", "detailedErc")) and not summary:
        raise ValueError("原生明细缺失")
    keys = [k for k in _NATIVE_LISTS if k in data]
    if not keys and summary:
        return "passed", [], total
    if len(keys) != 1:
        raise ValueError("原生回包缺少一致的明细或计数")
    key = keys[0]
    issues = _native_issues(data[key], severity_field=key != "errors")
    if key == "errors" and data.get("warnings") is not None:
        issues.extend(_native_issues(data["warnings"], "warning", severity_field=False))
    count = sum(i["severity"] == "error" for i in issues)
    if not issues and passed is False and (errors or total) and errors != 0:
        return key, [], errors or total
    if (passed is not None and passed != (count == 0)
            or total is not None and total != len(issues)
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
        return dict(kind=kind, status=status, valid=False, format="unknown", issues=[],
                    error_count=0, warning_count=0, info_count=0, total_count=0,
                    summary_zh=reason, raw_error=reason)
    errors = extra + sum(i["severity"] == "error" for i in issues)
    warnings = sum(i["severity"] == "warning" for i in issues)
    infos = len(issues) + extra - errors - warnings
    return dict(kind=kind, status="FAIL" if errors else "PASS", valid=True, format=fmt,
                issues=issues, error_count=errors, warning_count=warnings, info_count=infos,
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


def _effective(row):
    pending = [i for i in row["p1_items"] if not i["accepted"]]
    signature = ["P0-" + _issue_key(i) for i in row["p0_items"]]
    signature.extend("P1-" + i["p1_id"] for i in pending)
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
    "schematic_diagnostics": "需补齐可解析的原理图诊断结果",
    "l4_constraints": "需补齐主控引脚定义以完成 L4 硬件约束检查",
    "visual_review": "需完成图面实图视觉复核并记录结果",
}


def _decide(row, history, profile):
    prev = history[-1] if history else None
    transition = convergence._transition(prev, row) if prev else None
    progress = prev and (row["effective_p0_count"], row["effective_total"]) < (
        prev["effective_p0_count"], prev["effective_total"])
    streak = prev["no_progress_rounds"] + 1 if prev and not progress else 0
    row.update(transition=transition, no_progress_rounds=streak,
               has_functional_regression=bool(transition and transition["has_functional_regression"]),
               functional_changes=transition["functional_changes"] if transition else [])
    binding = row.get("evidence_binding", {})
    if check := row.get("requirements_check"):
        if check["has_regression"] and not row["allow_functional_regression"]:
            row["functional_changes"] = row["functional_changes"] + check["regressed"]
            row["has_functional_regression"] = True
    missing = [f"{k} {row['check_statuses'][k]}" for k in row["requested_checks"]
               if row["check_statuses"][k] not in ("PASS", "FAIL")]
    if missing:
        reasons = list(missing)
        failed = [f"{k} FAIL" for k, v in row["check_statuses"].items() if v == "FAIL"]
        if failed:
            reasons.append(f"另存在失败项：{'、'.join(failed)}")
        if binding.get("status") == "STALE_EVIDENCE":
            reasons.append(binding["message_zh"])
        if not failed and row["p0_count"]:
            reasons.append(f"另存在 {row['p0_count']} 项 P0 阻断")
        return "BLOCKED_INCOMPLETE", reasons
    stale = binding.get("status") == "STALE_EVIDENCE"
    if not stale and row["has_functional_regression"] and not row["allow_functional_regression"]:
        return "FUNCTIONAL_REGRESSION_HOLD", [c["message"] for c in row["functional_changes"]]
    reasons = []
    if row["effective_total"]:
        if streak >= profile.max_no_progress_rounds:
            reasons.append(f"连续 {streak} 次转移无实质进展")
        sig = row["unresolved_signature"]
        changed = False
        for old in reversed(history):
            if old["unresolved_signature"] != sig:
                changed = True
            elif changed:
                reasons.append(f"问题集震荡，回到 R{old['index']}")
                break
    if row["index"] > profile.max_rounds_budget or (
            row["effective_total"] and row["index"] == profile.max_rounds_budget):
        reasons.append("轮次预算已耗尽")
    if reasons:
        if stale:
            reasons.append(binding["message_zh"])
        return "ESCALATE_TO_HUMAN", reasons
    if stale:
        return "MUST_FIX_P0", [binding["message_zh"]]
    if row["effective_p0_count"]:
        return "MUST_FIX_P0", [f"仍有 {row['effective_p0_count']} 项阻断"]
    if row["unaccepted_p1_count"]:
        return "USER_DECISION_P1", [f"仍有 {row['unaccepted_p1_count']} 项 P1 待确认"]
    skipped = row["skipped_checks"]
    if skipped:
        return "READY_FOR_NEXT_STAGE", [
            f"本阶段已请求项通过，仍有 {len(skipped)} 项未执行（SKIPPED：{'、'.join(skipped)}），不构成整板最终签核"
        ]
    return "READY_FOR_NEXT_STAGE", ["本阶段所请求检查均为 PASS，未决问题为零"]


def _report(history):
    lines = ["# 宿主工作流门禁 · " + history[-1]["project_name"], "", _DISCLAIMER, ""]
    for row in history:
        lines.extend([f"## R{row['index']} · {row['stage']} · {row['label']}", "",
                      f"**{row['decision']}**　" + "、".join(row["decision_reasons"]),
                      f"有效 P0 {row['effective_p0_count']}，待确认 P1 {row['unaccepted_p1_count']}",
                      "", "|检查|状态|", "|---|---|"])
        lines.extend(f"|{k}|{v}|" for k, v in row["check_statuses"].items())
        lines.extend(["", "未请求（SKIPPED）　" + "、".join(row["skipped_checks"]), ""])
        if row["native_report"]:
            lines.append(row["native_report"]["summary_zh"])
            lines.extend(f"- {i['severity']} {i['code']} {i['message_zh']}"
                         for i in row["native_report"]["issues"])
        for key in ("verification", "syntax_check", "hal_verification", "target_compile"):
            if key in row:
                lines.append(f"- {key}　" + json.dumps(row[key], ensure_ascii=False))
        if binding := row.get("evidence_binding"):
            lines.append(binding["message_zh"])
        if check := row.get("requirements_check"):
            lines.extend(["", "### 需求核对（已验 / 退化 / 待人工 / 待实物）", check["summary_zh"]])
            for group in ("verified", "regressed", "pending_manual", "pending_hardware"):
                for item in check[group]:
                    lines.append(f"- {item.get('code', group)} {item.get('message') or item.get('description')}")
        change = row["transition"]
        if change:
            lines.append(f"收敛变化　P0 {change['p0_delta']:+}，P1 {change['p1_delta']:+}，"
                         f"总计 {change['total_delta']:+}。解决 {len(change['resolved'])}，"
                         f"新增 {len(change['introduced'])}，持续 {len(change['persisted'])}。")
            lines.append("功能保持　" + ("、".join(c["message"] for c in row["functional_changes"])
                                      or "可比维度未发现退化"))
            if row["allow_functional_regression"]:
                lines.append("本轮已显式允许功能退化。")
        lines.extend(["", "### 待办 P0 / P1", ""])
        for item in row["p0_items"] + row["p1_items"]:
            if not item.get("accepted"):
                lines.append(f"- {item.get('p1_id', 'P0')} {item['code']} "
                             f"{'、'.join(item['targets'])} {item['message_zh']} {item['fix_hint_zh']}")
        lines.extend(f"- P0 {k} FAIL" for k, v in row["check_statuses"].items() if v == "FAIL")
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
        elif row["decision"] == "FUNCTIONAL_REGRESSION_HOLD" and not row["effective_total"]:
            for c in row["functional_changes"]:
                lines.append(f"- 功能退化阻断 {c['message']}")
            if not row["functional_changes"]:
                lines.append("- 功能退化阻断，请核对需求或基线变更。")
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
    _save(state, dict({k: latest[k] for k in keys}, latest_round=latest["index"],
                      latest_stage=latest["stage"], latest_decision=latest["decision"], rounds=rounds))
    _atomic_write_text(report, _report(history).encode("utf-8"))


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
        if path.resolve() in (dest.resolve(), state.resolve(), report.resolve()):
            raise PermissionError("门禁文件禁止覆盖输入")
        data, fingerprint = (_snapshot(path) if snapshot else
                             _inspect(path, directory, profile, board, mcu, need_components=requirements is not None))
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
        if requirements is not None:
            from .requirements import evaluate_requirements
            row["requirements_check"] = evaluate_requirements(requirements, data, board=board, mcu=mcu)
        _effective(row)
        row["decision"], row["decision_reasons"] = _decide(row, history, profile)
        _save(dest, _clean(row))
        history.append(_read(dest))
        _refresh(history, state, report)
        return history[-1]
    except (TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise ValueError("工程、快照或门禁记录结构无效") from exc
