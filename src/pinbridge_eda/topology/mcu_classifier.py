"""主控候选识别、评分与引脚映射提取。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge_eda.eprj3_parser import _parse_device_name_json

from .polarity_analyzer import _analyze_pin_polarity
from .signal_rules import _MCU_PIN_PORT_RE, _classify_signal_role, _is_software_gpio, _pin_number_key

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
    has_cpu_attrs = any(str(attrs.get(k) or "").strip() for k in ("CPU Core", "Program Storage Size", "Program Memory Type"))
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


def _mcu_groups(topology: dict[str, Any]) -> list[dict[str, Any]]:
    """Use the same merged records and tie-breaks for the picker and pin map."""
    grouped = {}
    for cid, comp in (topology.get("components") or {}).items():
        des = str(comp.get("designator") or "").strip()
        key = (des.upper(), "" if des else cid)
        if key not in grouped:
            grouped[key] = dict(designator=des, name="", footprint="", lcsc_id="", attributes={}, pins=[], ids=set())
        entry = grouped[key]
        for field in ("name", "footprint", "lcsc_id"):
            if not entry[field] and comp.get(field):
                entry[field] = str(comp[field]).strip()
        attrs = comp.get("attributes")
        if isinstance(attrs, dict):
            for ak, av in attrs.items():
                if not entry["attributes"].get(ak):
                    entry["attributes"][ak] = av
        entry["pins"].extend(comp.get("pins") or [])
        entry["ids"].add(comp.get("id", cid))

    for entry in grouped.values():
        des = entry["designator"].upper()
        cpu, keyword, peripheral = _extract_mcu_text_signals(entry)
        ic = not des or des.startswith(("U", "IC"))
        entry["score"] = _score_mcu_component(entry)
        entry["eligible"] = len(entry["pins"]) >= 8 and entry["score"] >= 20 and (
            cpu or (keyword and (ic or not peripheral)) or (ic and not peripheral and _has_mcu_pin_evidence(entry))
        )
    return sorted(grouped.values(), key=lambda g: (
        not g["eligible"], -g["score"], -len(g["pins"]), g["designator"].upper()
    ))


def list_mcu_candidates(topology: dict[str, Any], limit: int = 10) -> list[dict[str, Any]]:
    """按位号聚合器件并列出候选主控芯片列表，供命令行与网页工作台手动切换主控。"""
    candidates: list[dict[str, Any]] = []
    for entry in _mcu_groups(topology):
        if not entry["designator"]:
            continue
        pins = entry["pins"]
        score = entry["score"]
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
    return candidates[:limit]


def extract_mcu_pinmap(
    topology: dict[str, Any],
    mcu_designator: str | None = None,
) -> dict[str, Any] | None:
    """自动识别或按指定位号提取主控 MCU 全部引脚连接与对端外设摘要。"""
    nets = topology.get("nets") or {}
    groups = _mcu_groups(topology)
    if mcu_designator:
        want = mcu_designator.strip().upper()
        best_comp = next((g for g in groups if g["designator"].upper() == want), None)
        if best_comp is None:
            available = sorted(g["designator"] for g in groups if g["designator"])
            hint = f"可选器件位号: {', '.join(available[:12])}" if available else "当前工程无可用器件"
            raise ValueError(f"未在工程中找到指定主控位号 '{mcu_designator}'（{hint}）")
    else:
        best_comp = next((g for g in groups if g["eligible"]), None)
        if best_comp is None:
            return None
    merged_pins = best_comp["pins"]
    merged_ids = best_comp["ids"]

    mcu_des = best_comp["designator"]
    pin_mappings: list[dict[str, Any]] = []
    components_by_des: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip().upper()
        if des:
            components_by_des[des].append(comp)

    for pin in sorted(merged_pins, key=lambda p: _pin_number_key(str(p.get("pin_num") or ""))):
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
        if str(pin.get("pin_type") or "").strip().upper() in {"POWER", "POWER INPUT", "POWER OUTPUT"}:
            role = "POWER"
        elif role not in {"POWER", "RESET_BOOT", "SWD", "CLOCK", "USB", "RF", "ANALOG"}:
            for alias in nets.get(net_name, {}).get("aliases", []):
                if alias == net_name:
                    continue
                other = _classify_signal_role(pin["pin_name"], alias, peer_des_list, peers=peers, mcu_name=best_comp["name"])
                if other in {"POWER", "RESET_BOOT", "SWD", "CLOCK", "USB"}:
                    role = other
                    break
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
