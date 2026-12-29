"""Execution summaries independent of command success and firmware release gates."""
from __future__ import annotations

CHECK_STATUSES = ("PASS", "FAIL", "SKIPPED", "UNAVAILABLE", "UNKNOWN")
CHECK_LABELS = {
    "schematic_diagnostics": "原理图诊断", "l4_constraints": "L4 引脚约束",
    "pcb_consistency": "PCB 一致性", "pcb_deep_check": "PCB 深度体检", "visual_review": "视觉复核",
    "pin_netlist": "引脚网表", "gpio_mapping": "GPIO 映射", "host_syntax": "宿主语法",
    "target_compile": "目标编译",
}


def normalize_status(value):
    return value if isinstance(value, str) and value in CHECK_STATUSES else "UNKNOWN"


def summarize_checks(statuses, requested):
    """Keep explicitly requested checks in the gate even if a result is absent."""
    result = {k: normalize_status(v) for k, v in statuses.items()} if isinstance(statuses, dict) else {}
    required = set(requested)
    for key in sorted(required - result.keys()):
        result[key] = "UNKNOWN"
    return dict(check_statuses=result, all_requested_checks_passed=bool(required) and
                all(result[k] == "PASS" for k in required))


def summary_zh(summary):
    states = summary["check_statuses"]
    pending = [f"{CHECK_LABELS.get(k, k)} {v}" for k, v in states.items() if v != "PASS"]
    if summary["all_requested_checks_passed"]:
        if not pending:
            return "全部检查通过"
        return "所请求的检查已通过（其余未执行/不可用项已单列标注）"
    return "检查未全部完成或通过：" + "、".join(pending)


def _result(value):
    return "PASS" if value is True else "FAIL" if value is False else "UNKNOWN"


def _issues_status(data):
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        return "UNKNOWN"
    issues = data["issues"]
    if any(not isinstance(i, dict) or i.get("severity") not in ("error", "warning", "info") for i in issues):
        return "UNKNOWN"
    return _result(not any(i["severity"] == "error" for i in issues))


def analysis_checks(analysis, layout=None, *, deep_requested=None, visual_requested=False):
    analysis = analysis if isinstance(analysis, dict) else {}
    states = dict(schematic_diagnostics=_issues_status(analysis.get("diagnostics")),
                  l4_constraints="UNKNOWN", pcb_consistency="SKIPPED", pcb_deep_check="SKIPPED",
                  visual_review="SKIPPED")
    required = {"schematic_diagnostics", "l4_constraints"}
    l4 = analysis.get("l4_constraints")
    if isinstance(l4, dict) and isinstance(l4.get("errors"), list):
        if l4.get("status") == "not_applicable" and not l4["errors"]:
            states["l4_constraints"] = "SKIPPED"
            required.remove("l4_constraints")
        elif l4.get("status") in (None, "pass", "fail", "manual_check"):
            states["l4_constraints"] = _result(not l4["errors"] and l4.get("status") != "fail")

    if deep_requested is None:
        deep_requested = layout is not None
    board = layout if isinstance(layout, dict) else {}
    if (analysis.get("has_pcb", board.get("has_pcb")) and not analysis.get("pcb_skipped")
            and not board.get("pcb_skipped")):
        consistency = analysis.get("pcb_consistency")
        if not isinstance(consistency, dict) or consistency.get("checked") is not False:
            required.add("pcb_consistency")
            states["pcb_consistency"] = "UNKNOWN"
            if isinstance(consistency, dict) and consistency.get("checked") is True:
                states["pcb_consistency"] = _result(consistency.get("ok"))
        if deep_requested:
            required.add("pcb_deep_check")
            deep = board.get("deep_check")
            if not isinstance(deep, dict) or type(deep.get("enabled", True)) is not bool:
                states["pcb_deep_check"] = "UNKNOWN"
            elif deep.get("enabled", True):
                states["pcb_deep_check"] = _issues_status(deep)

    if (visual_requested or analysis.get("visual_review_requested") is True
            or board.get("visual_review_requested") is True):
        required.add("visual_review")
        if board.get("visual_review_executed", analysis.get("visual_review_executed")) is True:
            review = board.get("visual_review", analysis.get("visual_review"))
            states["visual_review"] = normalize_status(review.get("status") if isinstance(review, dict) else None)
    return summarize_checks(states, required)


def verification_checks(verification, syntax, target=None, *, requested=False, hal=None):
    required = {"pin_netlist", "gpio_mapping", "host_syntax"}
    states = dict(pin_netlist="UNKNOWN", gpio_mapping="UNKNOWN", host_syntax="UNKNOWN", target_compile="SKIPPED")
    if isinstance(verification, dict):
        gpio = verification.get("gpio_mapping")
        if isinstance(gpio, dict) and type(gpio.get("errors")) is int and gpio["errors"] >= 0:
            states["gpio_mapping"] = _result(gpio["errors"] == 0)
        errors = verification.get("errors")
        if isinstance(errors, list) and all(isinstance(e, str) for e in errors):
            non_gpio = [e for e in errors if not e.startswith(("GPIO_", "INCOMPLETE_GPIO_MAPPING:",
                                                               "UNVERIFIED_GPIO_MACRO:", "FORBIDDEN_DEDICATED_GPIO_MACRO:"))
                        and not e.startswith("TARGET_COMPILE_FAILED:")]
            if errors:
                states["pin_netlist"] = _result(not non_gpio)
            else:
                states["pin_netlist"] = _result(verification.get("ok"))
    if (isinstance(syntax, dict) and isinstance(syntax.get("errors"), list)
            and syntax.get("verification_level") in (None, "compiled", "static_only", "failed")):
        failed = syntax["errors"] or syntax.get("verification_level") == "failed"
        states["host_syntax"] = "FAIL" if failed else _result(syntax.get("ok"))
    if hal is not None and (not isinstance(hal, dict) or hal.get("ok") is not True):
        errors = hal.get("errors") if isinstance(hal, dict) else None
        if not isinstance(errors, list) or not errors:
            states["gpio_mapping"] = "UNKNOWN"
        elif any(not str(e).startswith("TARGET_COMPILE_FAILED:") for e in errors):
            states["gpio_mapping"] = "FAIL"
    if requested:
        required.add("target_compile")
        status = target.get("status") if isinstance(target, dict) else None
        mapping = {"compiled": "PASS", "compile_failed": "FAIL", "skipped": "SKIPPED",
                   "toolchain_missing": "UNAVAILABLE", "sdk_headers_missing": "UNAVAILABLE",
                   "unavailable": "UNAVAILABLE"}
        states["target_compile"] = mapping.get(status, "UNKNOWN") if isinstance(status, str) else "UNKNOWN"
    return summarize_checks(states, required)
