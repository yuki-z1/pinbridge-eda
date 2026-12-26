"""Read-only schematic signal preview shared by the workbench and static demo."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any
from xml.sax.saxutils import escape

from .firmware.topology_plan import _build_pin_ident_map, _resolve_led_active_level
from .l4_pin_constraints import evaluate_l4_pin_constraints
from .topology.signal_rules import _pin_number_key

PINOUT_DISCLAIMER_ZH = "基于当前图纸网表的逻辑连接预演 · 非物理/SPICE 仿真，不替代人工上电核验"

_DEDICATED = {"RESET_BOOT": "复位/启动", "SWD": "调试", "CLOCK": "时钟",
              "RF": "射频", "USB": "USB", "ANALOG": "模拟"}
_BUSES = {"I2C": "I2C 总线", "SPI": "SPI 总线", "UART": "UART 串口", "CAN": "CAN 总线"}
_PERIPHERALS = {"LED": "指示灯", "BUTTON": "按键", "PWM": "PWM 信号", "ADC": "ADC 采样"}
_ROLES = {**_DEDICATED, **_BUSES, **_PERIPHERALS, "GPIO": "通用引脚", "OTHER": "其他信号"}
_COLORS = {"peripheral": "#34d399", "gpio": "#5eead4", "bus": "#38bdf8",
           "protected": "#94a3b8", "warning": "#f5b841", "forbidden": "#ff6b6b"}


def _sequence(value):
    return value if isinstance(value, (tuple, list)) else ()


def _records(value):
    return (item for item in _sequence(value) if isinstance(item, dict))


def _signal_pins(mcu):
    pins = []
    for pin in _records(mcu.get("pins")):
        if pin.get("net") is None or str(pin.get("role") or "").upper() == "POWER":
            continue
        hints = pin.get("drive_hints")
        if hints is not None and not isinstance(hints, list):
            hints = [hints] if isinstance(hints, str) else list(_sequence(hints))
            pin = {**pin, "drive_hints": hints}
        pins.append(pin)
    return sorted(pins, key=lambda p: (_pin_number_key(str(p.get("pin_num") or "")),
                                       str(p.get("pin_name") or ""), str(p.get("net") or "")))


def _stats(items):
    counts = Counter(item["category"] for item in items)
    return {
        "total_signals": len(items), "peripheral_count": counts["peripheral"] + counts["gpio"],
        "bus_count": counts["bus"], "protected_count": counts["protected"],
        "l4_risk_count": counts["warning"] + counts["forbidden"],
    }


def build_pinout_preview(analysis: dict[str, Any] | None) -> dict[str, Any]:
    """Return a deterministic, self-contained view, leaving the analysis untouched."""
    data = analysis if isinstance(analysis, dict) else {}
    health = data.get("project_health")
    health = health if isinstance(health, dict) else {}
    mcu = data.get("mcu")
    label = ""
    if isinstance(mcu, dict):
        label = " ".join(str(mcu[k]) for k in ("designator", "name") if mcu.get(k))
    result = {"available": False, "reason_zh": "", "mcu_label": label,
              "disclaimer_zh": PINOUT_DISCLAIMER_ZH, "stats": _stats([]), "items": [], "svg": ""}
    if not isinstance(analysis, dict):
        result["reason_zh"] = "暂无有效的工程分析结果。"
    elif health.get("is_orphan_index") is True or health.get("has_schematics") is False:
        result["reason_zh"] = "工程缺少原理图，请加载完整工程。"
    elif not isinstance(mcu, dict):
        result["reason_zh"] = "未识别到主控，无法预演引脚连接。"
    elif not (pins := _signal_pins(mcu)):
        result["reason_zh"] = "主控没有已连接的非电源信号脚。"
    else:
        items = _build_items(data, mcu, pins)
        result.update(available=True, items=items, stats=_stats(items), svg=_render(mcu, label, items))
    return result


def _build_items(data, mcu, pins):
    l4 = data.get("l4_constraints")
    if not isinstance(l4, dict):
        # Keep malformed rows away from the constraint engine.
        mcu = {**mcu, "pins": pins}
        l4 = evaluate_l4_pin_constraints(mcu)
    errors, warnings, issues = defaultdict(list), defaultdict(list), defaultdict(list)
    for key, index in (("errors", errors), ("warnings", warnings)):
        for finding in _records(l4.get(key)):
            index[str(finding.get("pin_num") or "")].append(finding)
    inputs = {s.partition("/")[0] for s in _sequence(l4.get("input_only_pins")) if isinstance(s, str)}
    diagnostics = data.get("diagnostics")
    if isinstance(diagnostics, dict):
        for issue in _records(diagnostics.get("issues")):
            if issue.get("severity") == "info":
                continue
            for target in _sequence(issue.get("targets")):
                issues[str(target)].append(issue)

    prefixes = _build_pin_ident_map(pins)
    des = str(mcu.get("designator") or "")
    items = []
    for pin in pins:
        num, net = str(pin.get("pin_num") or ""), str(pin.get("net") or "")
        alerts = warnings[num] + issues[net] + issues[f"{des}.{num}"]
        items.append(_item(pin, des, num, net, prefixes[num, net], errors[num], alerts, num in inputs))
    return items


def _classify(role, errors, alerts, input_only, dedicated):
    if errors or input_only:
        return "forbidden", "error" if errors else "warning"
    if alerts:
        return "warning", "warning"
    if dedicated:
        return "protected", "info"
    if role in _BUSES:
        return "bus", "ok"
    return ("peripheral" if role in _PERIPHERALS else "gpio"), "ok"


def _connections(pin, role):
    """Prefer the actual switch, LED or bus device over a passive on the same net."""
    refs, peers = [], []
    for peer in _records(pin.get("peers")):
        if not peer.get("designator"):
            continue
        ref = str(peer["designator"])
        contact = peer.get("pin_name") or peer.get("pin_num")
        refs.append(ref)
        peers.append(f"{ref}.{contact}" if contact else ref)
    prefixes = {"LED": ("LED", "D"), "BUTTON": ("SW", "KEY", "BTN", "K", "S")}
    match = next((r for r in refs if r.upper().startswith(prefixes.get(role, ("U", "J", "CN", "P")))), "")
    return peers, match, match or next(iter(refs), "")


def _behavior(pin, role, role_zh, match, dedicated, missing, input_only):
    if dedicated:
        return f"专用{_DEDICATED.get(role, '硬件')}脚（禁止生成 GPIO）"
    hints = {str(h).partition(":")[0].lower() for h in _sequence(pin.get("drive_hints"))}
    pullup = bool(hints & {"external_pullup", "pullup", "pull_up"})
    if role == "LED":
        polarity = {1: "高有效", 0: "低有效"}.get(_resolve_led_active_level(pin))
        if input_only:
            return "图纸标为 LED" + (f"（{match}）" if match else "")
        if polarity:
            return f"{polarity}驱动 {match or 'LED'}"
        return f"{match or 'LED'}（极性待确认）"
    if role == "BUTTON":
        text = ("上拉输入按键" if pullup else "按键输入") + (f" {match}" if match else "")
        if "needs_internal_pullup" in hints and not input_only and not pullup:
            text += "（建议开内部上拉）"
        return text
    if role == "I2C":
        if missing or "missing_external_pullup" in hints:
            return "I2C 总线（未检测到外部上拉）"
        if pullup:
            return "I2C 总线（检测到上拉）"
    return role_zh + (f"（连至 {match}）" if match else "")


def _item(pin, des, num, net, prefix, errors, alerts, input_only):
    role = str(pin.get("role") or "OTHER").upper()
    role_zh = _ROLES.get(role, role)
    dedicated = pin.get("software_gpio") is False or role in _DEDICATED
    category, severity = _classify(role, errors, alerts, input_only, dedicated)
    peers, match, target = _connections(pin, role)
    findings = errors + alerts
    codes = [str(f.get("code") or "") for f in findings]
    missing = "I2C_MISSING_PULLUP" in codes
    behavior = _behavior(pin, role, role_zh, match, dedicated, missing, input_only)
    details = [str(pin.get("polarity_summary") or "")]
    if peers:
        details.append("同网连接 " + "、".join(peers))
    for finding, code in zip(findings, codes):
        message = str(finding.get("message_zh") or finding.get("message") or "")
        details.append(f"{code} {message}".strip().rstrip("。"))
    if not any(details):
        details.append(f"{des}.{num} 连接网络 {net}")
    macro = f"{prefix}_NUM = {num} · {prefix}_PACKAGE_PIN"
    action = "请对照原理图核实接线和有效电平。"
    if dedicated:
        macro += " · 仅网表锚点，禁止生成 GPIO 掩码"
        action = "保留专用功能，禁止作为 GPIO 操作。"
    if alerts:
        action = "请对照原理图和器件手册复核提示。"
    if missing:
        action = "核实图纸或外接模块的上拉电阻与电源轨。"
    if any("STRAPPING" in code for code in codes):
        behavior = "Strapping 启动敏感脚 · " + behavior
        action = "复核上电和复位期间的采样电平与启动配置。"
    if errors:
        behavior = "L4 冲突 · " + behavior
        action = "先核实并解决引脚冲突，暂停驱动。"
    if input_only:
        behavior = "ESP32 纯输入脚（禁止输出驱动） · " + behavior
        macro += " · can_output=0，禁止输出驱动"
        action = "仅作输入，禁止输出驱动。请复核外部接线。"
    if pin.get("exclude_from_bringup"):
        details.append("已从自检中排除")
    return {
        "pin_num": num, "pin_name": str(pin.get("pin_name") or ""), "net_name": net,
        "category": category, "role": role, "role_zh": role_zh, "behavior_zh": behavior,
        "detail_zh": "。".join(dict.fromkeys(filter(None, details))), "action_hint_zh": action,
        "macro_hint": macro, "severity": severity, "target_part": target or des,
        "peers": peers, "software_gpio": not dedicated,
    }


def _xml(value):
    # Drop invalid XML controls. Keep attribute-like text inert even in raw markup scans.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "�", str(value))
    return escape(text, {'"': "&quot;", "'": "&apos;", "=": "&#61;", "(": "&#40;"})


def _width(text):
    # Conservative advances in em for monospace Latin and fallback CJK glyphs.
    return sum(.75 if c.isascii() else 1.15 for c in text)


def _fit(text, units):
    if _width(text) <= units:
        return text
    remaining = units - _width("…")
    for i, c in enumerate(text):
        remaining -= _width(c)
        if remaining < 0:
            return text[:i] + "…"
    return text


def _text(x, y, value, size, color, *, center=False, bold=False, width=None, min_size=None):
    if width is not None:
        if min_size is not None:
            fit_size = int(2 * width / max(_width(value), 1)) / 2
            size = max(min_size, min(size, fit_size))
        value = _fit(value, width / size)
    anchor = "middle" if center else "start"
    weight = 700 if bold else 400
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" '
            f'text-anchor="{anchor}">{_xml(value)}</text>')


def _lock(x, y):
    return (f'<g class="pb-lock" transform="translate({x} {y})" fill="#94a3b8">'
            '<path d="M3 7V5a4 4 0 0 1 8 0v2" stroke="#94a3b8" stroke-width="2" fill="none"/>'
            '<rect y="7" width="14" height="10" rx="2"/><circle cx="7" cy="12" r="1.8" fill="#101b2a"/></g>')


def _node(item, right, y):
    num, category = item["pin_num"], item["category"]
    color = _COLORS[category]
    x, pad, edge = (700, 620, 700) if right else (24, 420, 340)
    mid = (pad + edge) // 2
    name = " · ".join(filter(None, (item["pin_name"], item["net_name"])))
    summary = item["behavior_zh"]
    title = f"{num} · {name} · {summary} · {item['detail_zh']}"
    protected = not item["software_gpio"]
    text_width = 290 - 12 - 8 if protected else 316 - 2 * 12
    fill = "#39222e" if category == "forbidden" else "#142437"
    return "".join([
        f'<g class="pb-pin-node" data-pin-num="{_xml(num)}" data-category="{category}" '
        f'tabindex="0" role="button"><title>{_xml(title)}</title>',
        f'<path d="M{edge} {y}H{pad}" stroke="{color}" stroke-width="2"/>',
        f'<rect x="{pad - 5}" y="{y - 8}" width="10" height="16" rx="2" fill="#b9cbe1"/>',
        f'<rect x="{mid - 22}" y="{y - 11}" width="44" height="22" rx="7" fill="#182a40"/>',
        _text(mid, y + 5, num, 14, "#f8fafc", center=True, bold=True, width=38, min_size=11),
        f'<rect class="pb-pin-card" x="{x}" y="{y - 21}" width="316" height="42" rx="8" '
        f'stroke="{color}" fill="{fill}"/>',
        f'<circle cx="{edge}" cy="{y}" r="4" fill="{color}"/>',
        _text(x + 12, y - 4, name, 13.5, color, bold=True, width=text_width, min_size=12),
        _text(x + 12, y + 14, summary, 11.5, "#eef5ff", width=text_width, min_size=10),
        _lock(x + 290, y - 9) if protected else "",
        "</g>",
    ])


def _render(mcu, label, items):
    rows = (len(items) + 1) // 2
    span = max(4, rows) * 54
    height = 76 + span + 72
    cy = 88 + span // 2
    model = str(mcu.get("name") or "")
    chip_text_width = 176 - 2 * 8
    heading = "主控引脚-外设连接预演"
    label_width = (1040 - 2 * 24) / 20 - _width(f" · {heading}")
    svg = [
        f'<svg class="pb-pinout-svg" xmlns="http://www.w3.org/2000/svg" role="img" '
        f'aria-label="{_xml(label)} · {heading}" viewBox="0 0 1040 {height}" '
        'font-family="Consolas, monospace">',
        f'<rect width="1040" height="{height}" rx="14" fill="#0a1421"/>',
        _text(24, 32, f"{_fit(label, label_width)} · {heading}", 20, "#f8fafc", bold=True),
        _text(24, 60, PINOUT_DISCLAIMER_ZH, 15, "#f5b841"),
        f'<path d="M0 76H1040M0 {height - 48}H1040" stroke="#304562"/>',
        f'<rect x="424" y="88" width="192" height="{span}" rx="13" fill="#202e42" stroke="#657995"/>',
        f'<rect x="432" y="96" width="176" height="{span - 16}" rx="9" fill="#142134"/>',
        '<circle cx="448" cy="112" r="5" fill="#b9cbe1"><title>Pin 1</title></circle>',
        _text(520, cy - 38, str(mcu.get("designator") or ""), 24, "#5eead4",
              center=True, bold=True, width=chip_text_width, min_size=18),
        _text(520, cy - 5, model, 18, "#f8fafc", center=True, bold=True, width=chip_text_width, min_size=10.5),
        _text(520, cy + 21, str(mcu.get("footprint") or ""), 14, "#b9cbe1",
              center=True, width=chip_text_width, min_size=11),
        f'<path d="M468 {cy + 36}h104" stroke="#405573"/>',
        _text(520, cy + 61, f"{len(items)} 条已连信号", 14, "#d0deef", center=True),
    ]
    for i, item in enumerate(items):
        right = i >= rows
        count = len(items) - rows if right else rows
        svg.append(_node(item, right, cy + (i % rows * 2 - count + 1) * 27))
    for x, category, name in (
        (24, "peripheral", "常规外设 / GPIO"), (215, "bus", "I2C/SPI/UART/CAN 总线"),
        (464, "protected", "专用保护脚"), (644, "warning", "L4 / 图纸提醒"),
        (815, "forbidden", "纯输入 / 违规风险脚"),
    ):
        y = height - 24
        svg.append(_lock(x, y - 9) if category == "protected" else
                   f'<circle cx="{x + 7}" cy="{y}" r="6" fill="{_COLORS[category]}"/>')
        svg.append(_text(x + 24, y + 5, name, 14, "#d0deef"))
    return "".join(svg) + "</svg>"
