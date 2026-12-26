"""主控候选识别、评分与引脚映射提取。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge_eda.eprj3_parser import _parse_device_name_json

from .polarity_analyzer import _analyze_pin_polarity
from .signal_rules import _MCU_PIN_PORT_RE, _classify_signal_role, _is_software_gpio

_MCU_KEYWORDS = (
    "STM32",
    "CH32",
    "ESP32",
    "ESP8266",
    "RP2040",
    "RP2350",
    "R7FA",
    "F280",
    "F283",
    "TMS320",
    "MSPM0",
    "STC",
    "ATMEGA",
    "ATTINY",
    "NRF51",
    "NRF52",
    "NRF53",
    "NRF54",
    "GD32",
    "AT32",
    "HK32",
    "APM32",
    "MM32",
    "CW32",
    "PY32",
    "N32G",
    "HC32",
    "AIR001",
    "AIR32",
    "BL602",
    "BL616",
    "BL618",
    "SAMD",
    "ATSAM",
    "S32K",
    "MIMX",
    "LPC",
    "MSP430",
    "STM8",
    "PIC1",
    "PIC2",
    "PIC3",
)
_NON_MCU_IC_KEYWORDS = (
    "A3967",
    "DRV88",
    "TMC22",
    "TB6612",
    "L298",
    "ULN2003",
    "AMS1117",
    "LM2596",
    "MP1584",
    "MP23",
    "TPS54",
    "TPS63",
    "TPS61",
    "BQ24",
    "IP53",
    "AXP",
    "ME6211",
    "LM358",
    "NE555",
    "TL07",
    "OPA",
    "INA2",
    "CH340",
    "CP210",
    "FT232",
    "W25Q",
    "AT24C",
    "ES83",
    "MAX98357",
    "74HC",
    "CD40",
    "TYPE-C",
    "HEADER",
    "CONN",
    "BTB-",
    "FPC-",
    "PZ2.54",
    "底板",
    "排针",
    "排母",
)
_MCU_DEBUG_PIN_TOKENS = ("SWDIO", "SWCLK", "SWO", "JTAG", "JTMS", "JTCK", "JTDI", "JTDO", "NRST", "MCLR")


def _has_mcu_pin_evidence(comp: dict[str, Any]) -> bool:
    """检查器件引脚是否包含典型 MCU GPIO 端口或片上调试/复位脚特征。"""
    pins = comp.get("pins") or []
    port_hits = 0
    for p in pins:
        pname = str(p.get("pin_name") or "").strip().upper()
        if not pname:
            continue
        segs = [s.strip() for s in re.split(r"[/\\,\s]+", pname) if s.strip()]
        if any(_MCU_PIN_PORT_RE.match(seg) for seg in segs):
            port_hits += 1
        if any(tok in segs for tok in _MCU_DEBUG_PIN_TOKENS):
            return True
        if port_hits >= 2:
            return True
    return False


def _is_explicit_non_mcu_ic(comp: dict[str, Any]) -> bool:
    """判断器件名称或描述是否明显属于电机驱动、电源转换、运放、桥接或接插件等非 MCU 器件。"""
    attrs = comp.get("attributes") or {}
    text = " ".join(
        str(x or "")
        for x in (
            comp.get("name"),
            attrs.get("LCSC Part Name"),
            attrs.get("Description"),
            attrs.get("Manufacturer Part"),
            _parse_device_name_json(attrs.get("DeviceName")),
        )
    ).upper()
    return any(kw in text for kw in _NON_MCU_IC_KEYWORDS)


def _extract_mcu_text_signals(comp: dict[str, Any]) -> tuple[bool, bool, bool]:
    """联合检索主识别字段与 Description，避免被 LCSC Part Name 短路同时防止外设描述误判为主控。"""
    attrs = comp.get("attributes") or {}
    des_upper = str(comp.get("designator") or "").strip().upper()
    is_ic_des = not des_upper or des_upper.startswith(("U", "IC"))
    primary_text = " ".join(
        str(x or "")
        for x in (
            comp.get("name"),
            attrs.get("LCSC Part Name"),
            attrs.get("Manufacturer Part"),
            _parse_device_name_json(attrs.get("DeviceName")),
        )
    ).upper()
    desc_text = str(attrs.get("Description") or "").upper()
    has_cpu_attrs = any(k in attrs for k in ("CPU Core", "Program Storage Size", "Program Memory Type"))
    is_explicit_non_mcu = _is_explicit_non_mcu_ic(comp)
    has_primary_kw = any(kw in primary_text for kw in _MCU_KEYWORDS)
    has_desc_kw = any(kw in desc_text for kw in _MCU_KEYWORDS) and is_ic_des and not is_explicit_non_mcu
    has_mcu_kw = has_primary_kw or has_desc_kw
    return has_cpu_attrs, has_mcu_kw, is_explicit_non_mcu


def _score_mcu_component(comp: dict[str, Any]) -> int:
    """为主控候选器件计算启发式得分。"""
    pins = comp.get("pins") or []
    des_upper = str(comp.get("designator") or "").strip().upper()
    has_cpu_attrs, has_mcu_kw, is_explicit_non_mcu = _extract_mcu_text_signals(comp)
    has_pin_evidence = _has_mcu_pin_evidence(comp)
    is_non_mcu = is_explicit_non_mcu and not has_cpu_attrs and not has_mcu_kw

    score = min(len(pins), 64)
    if has_cpu_attrs:
        score += 60
    if has_mcu_kw:
        score += 45
    if has_pin_evidence:
        score += 25
    if des_upper.startswith(("U", "IC")):
        score += 10
    if is_non_mcu:
        score -= 50
    return score


def list_mcu_candidates(topology: dict[str, Any], limit: int = 10) -> list[dict[str, Any]]:
    """按位号聚合器件并列出候选主控芯片列表，供命令行与网页工作台手动切换主控。"""
    components = topology.get("components") or {}
    grouped: dict[str, dict[str, Any]] = {}
    for comp in components.values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        entry = grouped.get(des)
        if entry is None:
            grouped[des] = {
                "designator": des,
                "name": comp.get("name") or "",
                "footprint": comp.get("footprint") or "",
                "lcsc_id": comp.get("lcsc_id") or "",
                "attributes": dict(comp.get("attributes") or {}),
                "pins": list(comp.get("pins") or []),
            }
        else:
            entry["pins"].extend(comp.get("pins") or [])

    candidates: list[dict[str, Any]] = []
    for entry in grouped.values():
        pins = entry["pins"]
        score = _score_mcu_component(entry)
        des = entry["designator"]
        if len(pins) >= 4 or des.upper().startswith("U") or score >= 45:
            connected = sum(1 for p in pins if p.get("net") is not None)
            candidates.append(
                {
                    "designator": des,
                    "name": entry["name"],
                    "footprint": entry["footprint"],
                    "lcsc_id": entry["lcsc_id"],
                    "total_pins": len(pins),
                    "connected_pins": connected,
                    "score": score,
                }
            )
    candidates.sort(key=lambda item: (-item["score"], -item["total_pins"], item["designator"]))
    return candidates[:limit]


def extract_mcu_pinmap(
    topology: dict[str, Any],
    mcu_designator: str | None = None,
) -> dict[str, Any] | None:
    """自动识别或按指定位号提取主控 MCU 全部引脚连接与对端外设摘要。"""
    components = topology.get("components") or {}
    nets = topology.get("nets") or {}

    selected_comps: list[dict[str, Any]] = []
    if mcu_designator:
        want = mcu_designator.strip().upper()
        for comp in components.values():
            if str(comp.get("designator") or "").strip().upper() == want:
                selected_comps.append(comp)
        if not selected_comps:
            available = sorted(
                {str(c.get("designator") or "").strip() for c in components.values() if c.get("designator")}
            )
            hint = f"可选器件位号: {', '.join(available[:12])}" if available else "当前工程无可用器件"
            raise ValueError(f"未在工程中找到指定主控位号 '{mcu_designator}'（{hint}）")
        best_comp = selected_comps[0]
        merged_pins = [p for c in selected_comps for p in (c.get("pins") or [])]
        merged_ids = {c["id"] for c in selected_comps}
    else:
        grouped_auto: dict[str, dict[str, Any]] = {}
        fallback_list: list[list[dict[str, Any]]] = []
        for comp in components.values():
            des = str(comp.get("designator") or "").strip()
            if not des:
                fallback_list.append([comp])
                continue
            key = des.upper()
            bucket = grouped_auto.get(key)
            if bucket is None:
                grouped_auto[key] = {
                    "designator": des,
                    "name": str(comp.get("name") or "").strip(),
                    "footprint": str(comp.get("footprint") or "").strip(),
                    "lcsc_id": str(comp.get("lcsc_id") or "").strip(),
                    "attributes": dict(comp.get("attributes") or {}),
                    "pins": list(comp.get("pins") or []),
                    "comps": [comp],
                }
            else:
                for field in ("name", "footprint", "lcsc_id"):
                    if not bucket[field] and comp.get(field):
                        bucket[field] = str(comp.get(field) or "").strip()
                for ak, av in (comp.get("attributes") or {}).items():
                    if ak not in bucket["attributes"] or not bucket["attributes"][ak]:
                        bucket["attributes"][ak] = av
                bucket["pins"].extend(comp.get("pins") or [])
                bucket["comps"].append(comp)

        candidate_groups: list[dict[str, Any]] = list(grouped_auto.values())
        for grp in fallback_list:
            c0 = grp[0]
            candidate_groups.append(
                {
                    "designator": c0.get("designator") or "",
                    "name": c0.get("name") or "",
                    "footprint": c0.get("footprint") or "",
                    "lcsc_id": c0.get("lcsc_id") or "",
                    "attributes": dict(c0.get("attributes") or {}),
                    "pins": list(c0.get("pins") or []),
                    "comps": grp,
                }
            )

        best_score = -1
        best_group: dict[str, Any] | None = None
        for grp in candidate_groups:
            pins = grp.get("pins") or []
            if len(pins) < 8:
                continue
            des_upper = str(grp.get("designator") or "").strip().upper()
            has_cpu_attrs, has_mcu_kw, is_explicit_non_mcu = _extract_mcu_text_signals(grp)
            is_ic_des = not des_upper or des_upper.startswith(("U", "IC"))
            if not (
                has_cpu_attrs
                or has_mcu_kw
                or (is_ic_des and not is_explicit_non_mcu and _has_mcu_pin_evidence(grp))
            ):
                continue
            score = _score_mcu_component(grp)
            if score > best_score:
                best_score = score
                best_group = grp
        if best_group is None or best_score < 20:
            return None
        best_comp = best_group
        merged_pins = list(best_group.get("pins") or [])
        merged_ids = {c["id"] for c in best_group["comps"]}

    mcu_des = best_comp["designator"]
    pin_mappings: list[dict[str, Any]] = []
    components_by_des: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for comp in components.values():
        des = str(comp.get("designator") or "").strip().upper()
        if des:
            components_by_des[des].append(comp)

    def _pin_sort_key(p: dict[str, Any]) -> tuple[int, Any]:
        num = str(p.get("pin_num") or "")
        return (0, int(num)) if num.isdigit() else (1, num)

    for pin in sorted(merged_pins, key=_pin_sort_key):
        net_name = pin.get("net")
        peers: list[dict[str, str]] = []
        if net_name and net_name in nets:
            for member in nets[net_name]["pins"]:
                if member["comp_id"] in merged_ids and member["pin_num"] == pin["pin_num"]:
                    continue
                peers.append(
                    {
                        "designator": member["designator"],
                        "name": member["comp_name"],
                        "pin_num": member["pin_num"],
                        "pin_name": member["pin_name"],
                    }
                )
        peer_des_list = [p["designator"] for p in peers]
        role = _classify_signal_role(pin["pin_name"], net_name, peer_des_list, peers=peers, mcu_name=best_comp["name"])
        software_gpio = _is_software_gpio(pin["pin_name"], net_name, role, peers=peers, mcu_name=best_comp["name"])
        polarity_summary, drive_hints = _analyze_pin_polarity(
            pin,
            net_name,
            role,
            merged_ids,
            topology,
            components_by_des,
        )
        has_low = "active_low" in drive_hints
        has_high = "active_high" in drive_hints
        if has_low and not has_high:
            active_polarity = "ACTIVE_LOW"
        elif has_high and not has_low:
            active_polarity = "ACTIVE_HIGH"
        else:
            active_polarity = "UNKNOWN"
        pin_entry = {
            "pin_num": pin["pin_num"],
            "pin_name": pin["pin_name"],
            "net": net_name,
            "role": role,
            "software_gpio": software_gpio,
            "peers": peers,
            "polarity_summary": polarity_summary,
            "active_polarity": active_polarity,
            "drive_hints": drive_hints,
        }
        if pin.get("no_connect"):
            pin_entry["no_connect"] = True
        pin_mappings.append(pin_entry)

    connected_count = sum(1 for m in pin_mappings if m["net"] is not None)
    return {
        "designator": mcu_des,
        "name": best_comp["name"],
        "footprint": best_comp["footprint"],
        "lcsc_id": best_comp["lcsc_id"],
        "total_pins": len(pin_mappings),
        "connected_pins": connected_count,
        "manual_override": bool(mcu_designator),
        "pins": pin_mappings,
    }
