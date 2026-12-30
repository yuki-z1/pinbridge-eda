"""从原始分析与可选 PCB 初筛结果生成可交给画板工具的脱敏返工单。"""

from __future__ import annotations

import re
from typing import Any

from .firmware.storage_and_gate import translate_drc_violations
from .check_status import analysis_checks
from .l4_pin_constraints import evaluate_l4_pin_constraints
from .sch_layout_rules import (
    SCH_IN_TITLE_BLOCK_CODE, SCH_LABEL_OVERLAP_CODE, SCH_OUT_OF_FRAME_CODE, SCH_SYMBOL_OVERLAP_CODE,
)


_DISCLAIMER = (
    "本返工单仅基于当前图纸网表与静态规则生成：P0 为必须修复的硬阻断项，"
    "P1 为风险提前说明（是否修改由设计者或上游画板 Agent 决定）；"
    "本工具不担保任何物理或电气安全，不替代原厂数据手册核验与原生 ERC/DRC。"
)
_HEALTH_CODES = {"ORPHAN_INDEX_FILE", "MISSING_SCHEMATIC_FILES", "EMPTY_SCHEMATIC"}
_SCH_LAYOUT_HINTS = {
    SCH_SYMBOL_OVERLAP_CODE: "拉开相邻符号，检查网名、位号和导线端点是否清晰可辨。",
    SCH_LABEL_OVERLAP_CODE: "错开重叠网络标签或将其移出器件本体中心区，核对导线吸附与图面可读性。",
    SCH_OUT_OF_FRAME_CODE: "将越界对象移回图框或更换合适的图框，核对整页导出结果。",
    SCH_IN_TITLE_BLOCK_CODE: "将对象移出标题栏，核对连线及打印预览。",
}
_PCB_DEEP_HINTS = {
    "PCB_CLEARANCE_RISK": "核对异网焊盘与走线，移开冲突铜箔或改层，按板厂间距规则重跑原生 DRC。",
    "PCB_EDGE_CLEARANCE": "复核板框、开槽与机械公差，按板厂要求为焊盘和过孔留出退让距离。",
    "PCB_SIGNAL_TRACE_THIN": "复核板厂最小线宽与阻抗要求，加宽信号线局部细段并复查间距。",
    "PCB_POWER_TRACE_THIN": "按电流、铜厚和温升复核载流能力，必要时加宽电源或地线并检查回流路径。",
    "PCB_DECOUPLING_TOO_FAR": "确认电容服务的器件，将主控去耦电容靠近对应电源脚，缩短供电与回流环路。",
    "PCB_CRYSTAL_TOO_FAR": "将晶振与负载电容靠近主控时钟脚，缩短走线并避开干扰源。",
    "PCB_UNROUTED_NET": "核对断路网络的飞线端点与铺铜隔离，补全走线、过孔或热焊盘桥接，并在原生编辑器重跑飞线/连通性检查。",
    "PCB_NPTH_COPPER_INTRUSION": "移开走线、焊盘或过孔，按板厂要求复核 NPTH 孔边到铜的净距及紧固件接触风险。",
    "PCB_DRILL_RING_RISK": "按板厂最小钻孔与焊环工艺核对过孔和金属化通孔尺寸，扩大外径或缩小孔径，避免破环与钻偏废板。",
}
_L4_HINTS = {
    "INPUT_ONLY_OUTPUT_FORBIDDEN": "将输出网络改接到支持输出的引脚，核对封装脚号与驱动方向。",
    "USB_DATA_GPIO_CONFLICT": "核对 USB 差分对的连接和引脚复用，移除冲突的普通 GPIO 配置。",
    "STRAPPING_PIN_BOOT_SENSITIVE": "核对复位时的上下拉与外设驱动状态，确认启动采样电平。",
    "PULLUP_5V_TOLERANCE_CHECK": "按具体料号和工作模式核对耐压、电压域与掉电倒灌风险。",
}

# 目录段允许空格。保留路径外的中文标点、行号及后续诊断文字。
_PATH = re.compile(
    r"""(?:file:///*(?:[a-z]:[/\\])?|(?:\\\\[?.]\\)?(?<![a-z0-9])[a-z]:[/\\]|\\\\|"""
    r"""/(?:home|users|tmp|var|private|mnt)/|(?<![\w/])/(?=[\w.-]+/))"""
    r"""(?:(?!\s)[^/\\\r\n:：<>"“”]*(?<!\s)[/\\]+)*"""
    r"""[^\s/\\:：,，;；。<>"'“”‘’()（）\[\]]*""",
    re.IGNORECASE,
)


def _safe_basename(raw: str) -> str:
    """在任意宿主上剥离两种分隔符、盘符和文件 URL。"""
    value = raw.strip()
    if value.lower().startswith("file://"):
        value = value[7:].split("?", 1)[0].split("#", 1)[0]
    leaf = value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    leaf = re.sub(r"^[a-z]:", "", leaf, flags=re.IGNORECASE).strip()
    return " ".join(leaf.split()) if leaf not in {"", ".", ".."} else "[redacted-path]"


def _sanitize_text(text: str) -> str:
    return _PATH.sub(lambda match: _safe_basename(match.group()), " ".join(text.split()))


def _text(value: Any) -> str:
    return _sanitize_text(str(value)) if value is not None else ""


def _strings(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    return [_text(value) for value in values or []]


def _project_blockers(analysis: dict[str, Any], health: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    if (health.get("status") == "incomplete" or health.get("is_orphan_index")
            or (health and not health.get("has_schematics"))):
        items.append({
            "source": "project_health", "code": "INCOMPLETE_PROJECT",
            "message_zh": "工程不完整或缺少原理图。",
            "fix_hint_zh": "请补齐含 sch 目录的完整工程，或重新导出无密码的 .epro2 文件。",
        })
    if (health.get("status") == "no_components"
            or (analysis.get("component_count", 0) == 0 and (analysis.get("schematic_count") or 0) > 0)):
        items.append({
            "source": "project_health", "code": "EMPTY_SCHEMATIC",
            "message_zh": "原理图中未解析出器件。",
            "fix_hint_zh": "请确认图页包含器件，保存工程后重新导出。",
        })
    for warning in analysis.get("parse_warnings") or []:
        if not isinstance(warning, dict):
            warning = {"message": warning}
        if warning.get("code") in _HEALTH_CODES:
            continue
        line = warning.get("line")
        items.append({
            "source": "parse", "code": _text(warning.get("code") or "PARSE_WARNING"),
            "file": _safe_basename(str(warning.get("file") or "")),
            "line": line if isinstance(line, int) else _text(line),
            "message_zh": _text(warning.get("message") or "图纸记录无法解析。"),
            "fix_hint_zh": "核查对应行附近的记录是否损坏或截断，修复后重新导出工程。",
        })
    return items


def _diagnostic_items(issues: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
    if not issues:
        return []
    translated = translate_drc_violations(diagnostics={"issues": issues})
    items = []
    for issue, advice in zip(issues, translated):
        item = {
            "source": source, "code": _text(advice["code"]),
            "targets": _strings(advice["highlight_targets"]),
            "message_zh": _text(advice["summary_zh"] or issue.get("message_zh")),
            "fix_hint_zh": _text(issue.get("fix_hint_zh") or advice["fix_hint_zh"]),
        }
        # 通用诊断中的电源网示例不能当成其他信号网的改名指令。
        if item["code"] == "NET_CASE_MISMATCH" and "VCC_3V3" not in item["targets"]:
            item["fix_hint_zh"] = "先核对所列网络的端点与设计意图。同一网络统一标签拼写和大小写，独立网络改用可区分的名称。"
        if source == "diagnostics" and item["code"] in _SCH_LAYOUT_HINTS:
            item["fix_hint_zh"] = _text(issue.get("fix_hint_zh") or _SCH_LAYOUT_HINTS[item["code"]])
            if issue.get("sheet"):
                item["sheet"] = _text(issue["sheet"])
        if source == "pcb_layout":
            item.update(side=_text(issue.get("side")), components=_strings(issue.get("components")),
                        pad_nums=_strings(issue.get("pad_nums")))
        items.append(item)
    return items


def _pin_item(hit: dict[str, Any], ref: str) -> dict[str, Any]:
    item = {key: _text(hit.get(key)) for key in ("code", "rule_id", "pin_num", "pin_name", "net", "message_zh")}
    pin = f"{ref}.{item['pin_num']}" if ref and item["pin_num"] else ""
    targets = list(dict.fromkeys(t for t in (ref, pin, item["net"]) if t))
    hint = hit.get("fix_hint_zh") or _L4_HINTS.get(item["code"], "请对照原厂手册核对引脚功能、复用与外部连接。")
    return {**item, "source": "l4_constraints", "targets": targets, "fix_hint_zh": _text(hint)}


def _format_item(item: dict[str, Any]) -> str:
    locations = list(item.get("targets") or [])
    if item.get("sheet"):
        locations.insert(0, "图页 " + item["sheet"])
    if item.get("file"):
        locations.append(item["file"] + (f":{item['line']}" if item["line"] else ""))
    if item.get("pin_name"):
        locations.append(item["pin_name"])
    if item.get("side"):
        locations.append(item["side"])
    locations.extend(item.get("components") or [])
    if item.get("source") == "pcb_deep":
        if item.get("nets"):
            locations = [value for value in locations if value not in item["nets"]]
            locations.append("网络 " + "、".join(item["nets"]))
        if item.get("layer") is not None:
            locations.append(f"层 {item['layer']}")
        if item.get("metric_mm") is not None:
            locations.append(f"{item['metric_mm']} mm")
    if item.get("pad_nums"):
        locations.append("焊盘 " + "、".join(item["pad_nums"]))
    where = " · ".join(dict.fromkeys(locations))
    prefix = f"（{where}）" if where else ""
    return f"- [{item['code']}]{prefix} {item['message_zh']} {item['fix_hint_zh']}"


def build_repair_brief(
    analysis: dict[str, Any], *, layout_check: dict[str, Any] | None = None,
    evidence_fingerprint=None, parse_coverage=None,
) -> dict[str, Any]:
    """仅提取定位与修复所需字段，不回写分析结果或 PCB 检查结果。"""
    health = analysis.get("project_health") or {}
    mcu = analysis.get("mcu") or {}
    ref = _text(mcu.get("designator"))
    p0 = _project_blockers(analysis, health)
    p1 = []
    diagnostics = analysis.get("diagnostics")
    issues = diagnostics.get("issues") if isinstance(diagnostics, dict) else None
    issues = [i for i in issues if isinstance(i, dict)] if isinstance(issues, list) else []
    for level, dest in (("error", p0), ("warning", p1)):
        dest.extend(_diagnostic_items([i for i in issues if i.get("severity") == level], "diagnostics"))

    l4 = analysis.get("l4_constraints")
    if not isinstance(l4, dict):
        l4 = evaluate_l4_pin_constraints(analysis.get("mcu"))
    for key, dest in (("errors", p0), ("warnings", p1)):
        hits = l4.get(key)
        if isinstance(hits, list):
            dest.extend(_pin_item(hit, ref) for hit in hits if isinstance(hit, dict))

    if isinstance(layout_check, dict) and layout_check.get("has_pcb") and not layout_check.get("pcb_skipped"):
        if layout_check.get("render_failed"):
            p1.append({
                "source": "pcb_layout", "code": "PCB_RENDER_FAILED",
                "message_zh": "PCB 图面生成失败，无法完整复核布局。",
                "fix_hint_zh": "检查板图文件，重新渲染并在原生编辑器中复核。",
            })
        p1.extend(_diagnostic_items(layout_check.get("issues") or [], "pcb_layout"))
        deep = layout_check.get("deep_check")
        findings = deep.get("issues") if isinstance(deep, dict) else None
        for issue in findings if isinstance(findings, list) else []:
            if not isinstance(issue, dict):
                continue
            dest = {"error": p0, "warning": p1}.get(issue.get("severity"))
            if dest is None:
                continue
            code = _text(issue.get("code"))
            item = {key: _strings(issue.get(key)) for key in ("targets", "components", "nets")}
            for key in ("layer", "metric_mm"):
                value = issue.get(key)
                if isinstance(value, (int, float)):
                    item[key] = value
            dest.append(dict(item, source="pcb_deep", code=code, side=_text(issue.get("side")),
                             message_zh=_text(issue.get("message") or issue.get("message_zh")),
                             fix_hint_zh=_PCB_DEEP_HINTS.get(code, "请结合板图复核。")))

    name = str(analysis.get("project_name") or "未命名工程")
    if "/" in name or "\\" in name or re.match(r"^[a-z]:", name, re.IGNORECASE):
        name = _safe_basename(name)
    controller = " ".join(filter(None, (ref, _text(mcu.get("name"))))) or "未识别"
    checks = analysis_checks({"l4_constraints": l4, **analysis}, layout_check)
    board = layout_check if isinstance(layout_check, dict) else {}
    has_pcb = bool(analysis["has_pcb"]) if "has_pcb" in analysis else bool(board.get("has_pcb"))
    pcb_deep_skipped = has_pcb and checks["check_statuses"].get("pcb_deep_check") == "SKIPPED"
    skipped_checks = []
    lines = [
        "# 画板返工单",
        f"工程：{_sanitize_text(name)} · 主控：{controller}",
        "请按位号、脚号与网名定位，仅精准修改确认有误的部分，不要误改正常电路。修改后重跑体检并核对差异。",
    ]
    if pcb_deep_skipped:
        skipped_checks = [k for k in ("pcb_consistency", "pcb_deep_check")
                          if checks["check_statuses"].get(k) == "SKIPPED"]
        if "pcb_deep_check" not in skipped_checks:
            skipped_checks.append("pcb_deep_check")
        lines.append("> ⚠ 工程含 PCB 但本轮未执行 PCB 深度检查，仅覆盖原理图范围，不可视为全板通过。")
    for heading, items in (("P0 必改项", p0), ("P1 风险提前说明（由设计者或上游画板 Agent 决定是否修改）", p1)):
        lines.extend(("", f"## {heading} · {len(items)}"))
        lines.extend([_format_item(item) for item in items] or ["无"])
    lines.extend(("", "> " + _DISCLAIMER))
    ready = (not p0 and health.get("has_schematics") is not False
             and (analysis.get("component_count") or 0) > 0)
    from .evidence import compact_fingerprint
    from .eprj3_parser import compact_parse_coverage
    fp = compact_fingerprint(evidence_fingerprint or analysis.get("evidence_fingerprint"))
    cov = compact_parse_coverage(parse_coverage or analysis.get("parse_coverage"))
    return {
        **({"evidence_fingerprint": fp} if fp else {}),
        **({"parse_coverage": cov} if cov else {}),
        **checks,
        **({"skipped_checks": skipped_checks} if skipped_checks else {}),
        "status": "blocked" if p0 else "warning_only" if p1 else "pass",
        "ready_for_firmware": ready,
        "p0_count": len(p0), "p1_count": len(p1),
        "p0_blockers": p0, "p1_warnings": p1,
        "disclaimer_zh": _DISCLAIMER, "prompt_markdown": "\n".join(lines),
    }
