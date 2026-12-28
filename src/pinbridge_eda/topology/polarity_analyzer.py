"""识别外设与无源器件，沿网表追踪端接、有效电平与驱动提示。"""

from __future__ import annotations

import math
import re
from typing import Any

from .signal_rules import _MATRIX_NET_RE, _has_hw_token, _is_ground_net, _is_power_rail_net, _split_net_tokens

_RESERVED_COMP_TOKENS = ("NC", "DNC", "DNP", "DNI", "NM", "NF", "NOPOP", "NO_POP", "UNPOP", "RESERVED", "TESTPOINT")


def _classify_component_kind(comp: dict[str, Any]) -> str:
    des = str(comp.get("designator") or "").strip().upper()
    name = str(comp.get("name") or "").strip().upper()
    pins = comp.get("pins") or []
    is_ic_des = des.startswith(("U", "IC"))
    if des.startswith("LED") or (des.startswith("D") and "LED" in name):
        return "LED"
    if des.startswith("KEYBOARD") and len(pins) > 2:
        return "CONNECTOR"
    if des.startswith(("SW", "KEY", "BTN")) or re.match(r"^K\d+$", des) or (
        not is_ic_des and any(k in name for k in ("KEY", "BUTTON", "TACT", "SWITCH"))
    ):
        return "SWITCH"
    if des.startswith(("J", "P", "CN", "HDR", "USB", "CON")) or any(
        k in name for k in ("HDR", "HEADER", "CONN", "TYPE-C", "USB_C")
    ):
        return "CONNECTOR"
    if des.startswith(("RN", "RP")) and len(pins) > 2:
        return "OTHER"
    if des.startswith("R") and not des.startswith("RN"):
        return "RESISTOR"
    if re.match(r"^C(?:[EPT]?\d+|_|$)", des):
        return "CAPACITOR"
    if des.startswith(("D", "ZD", "TVS")):
        return "DIODE"
    if is_ic_des or len(pins) >= 4:
        return "IC"
    return "OTHER"


def _switch_pattern(marker: str, models: str) -> re.Pattern[str]:
    # 型号允许短字母后缀，型号前后不能截断更长的字母数字串。
    return re.compile(rf"(?<![A-Z0-9])(?:{marker}|(?:{models})[A-Z]{{0,4}})(?![A-Z0-9])", re.I)


_SWITCH_PATTERNS = {
    "NPN": _switch_pattern("NPN",
        r"S{0,2}8050|2N2222|PN2222|MMBT2222|2N3904|MMBT3904|BC547|BC847|S901[348]|"
        r"2SC1815|C1815|BC337|TIP12[02]|2N5551|MMBT5551|D882"),
    "PNP": _switch_pattern("PNP",
        r"S{0,2}8550|2N2907|MMBT2907|2N3906|MMBT3906|BC557|BC857|S901[25]|"
        r"2SA1015|A1015|BC327|TIP127|2N5401|MMBT5401|B772"),
    "NMOS": _switch_pattern(r"N[-_ ]?(?:CH(?:ANNEL)?|MOS(?:FET)?)",
        r"IRL540|IRLZ44|IRF540|IRF3205|AO340[0246]|AO3416|2N700[02]|BSS138|SI230[024]|SI2312|"
        r"CJ2302|CJ3400|AP2302|DMG2302|FDN337|FDS6680|STP55NF06|AOD4184|WST2302|RU30L30|IRLR2905|IRLR7843"),
    "PMOS": _switch_pattern(r"P[-_ ]?(?:CH(?:ANNEL)?|MOS(?:FET)?)",
        r"AO340[17]|AO3415|AO3423|SI230[157]|SI2323|CJ2301|CJ3401|BSS84|IRF9540|IRF4905|"
        r"IRF9Z34|DMG2301|FQP27P06|AP2301|WST2301|PJA3401|LP2301"),
}
_TRANSISTOR_PIN = re.compile(r"(B(?:ASE)?|C(?:OLLECTOR)?|E(?:MITTER)?|G(?:ATE)?|D(?:RAIN)?|S(?:OURCE)?)\d*", re.I)


def _is_transistor_candidate(comp: dict[str, Any], kind: str) -> bool:
    # 带有 “switch” 描述的 Q 管也不能按机械按键处理。
    return kind in {"OTHER", "DIODE"} or (
        kind == "SWITCH" and str(comp.get("designator") or "").upper().startswith(("Q", "VT", "MOS"))
    )


def _classify_transistor_switch(comp: dict[str, Any]) -> tuple[str, str, dict[str, Any]] | None:
    """只认角色完整且极性唯一的单管，避免按位号或封装脚序猜测。"""
    pins = comp.get("pins") or []
    if len(pins) != 3:
        return None
    roles = {}
    for pin in pins:
        match = _TRANSISTOR_PIN.fullmatch(str(pin.get("pin_name") or "").strip())
        if not match:
            return None
        roles[match[1][0].upper()] = pin
    if roles.keys() not in (set("BCE"), set("GDS")):
        return None
    attrs = comp.get("attributes") or {}
    # 物料描述可能列出互补对管。仅在主标识无匹配时查描述，同级冲突仍拒绝推断。
    def match_models(*values):
        text = "\n".join(str(v or "") for v in values)
        return [(kind, m[0]) for kind, pattern in _SWITCH_PATTERNS.items() if (m := pattern.search(text))]

    primary = ("Manufacturer Part", "Value", "Comment", "DeviceName")
    matches = match_models(*(attrs.get(k) for k in primary), comp.get("name"))
    if not matches:
        matches = match_models(attrs.get("LCSC Part Name"), attrs.get("Description"))
    if len(matches) != 1:
        return None
    kind, model = matches[0]
    if ("B" in roles) != (kind in {"NPN", "PNP"}):
        return None
    return kind, model, roles


def _component_label(comp: dict[str, Any]) -> str:
    des = str(comp.get("designator") or "").strip()
    name = str(comp.get("name") or "").strip()
    if name and name.upper() != des.upper():
        return f"{des}({name})"
    return des


def _get_component_supply_rails(
    comp: dict[str, Any],
    components_by_des: dict[str, list[dict[str, Any]]],
) -> list[str]:
    des = str(comp.get("designator") or "").strip().upper()
    group = components_by_des.get(des) or [comp]
    rails: list[str] = []
    seen: set[str] = set()
    for unit in group:
        for p in unit.get("pins") or []:
            p_net = p.get("net")
            if p_net and _is_power_rail_net(p_net) and p_net not in seen:
                seen.add(p_net)
                rails.append(p_net)
                if len(rails) >= 2:
                    return rails
    return rails


def _get_two_pin_other_net(comp: dict[str, Any], current_net: str, current_pin_num: str) -> tuple[str | None, str]:
    pins = comp.get("pins") or []
    if len(pins) != 2:
        return None, ""
    for p in pins:
        if str(p.get("pin_num") or "") != current_pin_num:
            return p.get("net"), str(p.get("pin_name") or "")
    for p in pins:
        if p.get("net") != current_net:
            return p.get("net"), str(p.get("pin_name") or "")
    return None, ""


def _is_ignored_reserved_component(comp: dict[str, Any], net_name: str) -> bool:
    des = str(comp.get("designator") or "").strip().upper()
    if re.match(r"^(?:TP\d*|TP_.*|TEST.*|NC\d*)$", des):
        return True
    net_u = str(net_name or "").strip().upper()
    if net_u in {"NC", "DNC"} or net_u.startswith("NC_") or bool(re.match(r"^TP(?:\d+|_|$)", net_u)):
        return True
    attrs = comp.get("attributes") or {}
    bom_val = attrs.get("Add into BOM")
    if bom_val is False or bom_val == 0 or str(bom_val).strip().lower() in {"no", "false", "0"}:
        return True
    dnp_val = attrs.get("DNP")
    if dnp_val is True or dnp_val == 1 or str(dnp_val).strip().lower() in {"yes", "true", "1"}:
        return True
    text_fields = " ".join(
        str(x or "")
        for x in (
            comp.get("name"),
            attrs.get("Value"),
            attrs.get("Comment"),
            attrs.get("Description"),
            attrs.get("LCSC Part Name"),
        )
    )
    # The unit in "100 nF" is not the assembly flag NF.
    text_fields = re.sub(r"(?<=\d)\s+nF\b", "nF", text_fields, flags=re.I)
    if _has_hw_token(text_fields, _RESERVED_COMP_TOKENS):
        return True
    return any(zh in text_fields for zh in ("不焊", "空贴", "预留", "测试点"))


def _parse_resistance_ohms(value: Any) -> float | None:
    text = str(value).strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([RrKkMm]?)(\d*)\s*(?:Ω|(?i:ohms?))?", text)
    if not match:
        return None
    number, unit, fraction = match.groups()
    if fraction:
        if not unit or "." in number:
            return None
        number += "." + fraction
    scale = .001 if unit == "m" else {"": 1, "R": 1, "K": 1000, "M": 1000000}[unit.upper()]
    ohms = float(number) * scale
    return ohms if math.isfinite(ohms) else None


def _resolve_two_hop_termination(
    start_net: str,
    exclude_comp_ids: set[str],
    topology: dict[str, Any],
) -> tuple[str, str | None, str | None]:
    """沿 LED/开关 另一端网络做一度/二度追踪，判断接地、接电源轨或经电阻端接。"""
    if _is_ground_net(start_net):
        return "GND", start_net, None
    if _is_power_rail_net(start_net):
        return "POWER", start_net, None

    nets = topology.get("nets") or {}
    components = topology.get("components") or {}
    terminations = set()
    for member in (nets.get(start_net) or {}).get("pins") or []:
        cid = member.get("comp_id")
        if not cid or cid in exclude_comp_ids:
            continue
        comp = components.get(cid)
        if not comp or _is_ignored_reserved_component(comp, "") or _classify_component_kind(comp) != "RESISTOR":
            continue
        other_net, _ = _get_two_pin_other_net(comp, start_net, str(member.get("pin_num") or ""))
        res_label = _component_label(comp)
        if _is_ground_net(other_net):
            terminations.add(("GND", other_net, res_label))
        if _is_power_rail_net(other_net):
            terminations.add(("POWER", other_net, res_label))
    if len({rail for _, rail, _ in terminations}) == 1:
        return min(terminations)
    return "OTHER", start_net, None


def _analyze_pin_polarity(
    pin: dict[str, Any],
    net_name: str | None,
    role: str,
    mcu_comp_ids: set[str],
    topology: dict[str, Any],
    components_by_des: dict[str, list[dict[str, Any]]],
) -> tuple[str, list[str]]:
    """对主控非电源引脚追踪一度/二度对端元件与电源极性，生成 AI 友好的接线摘要。"""
    if not net_name or role == "POWER":
        return "", []
    # 复位/启动脚即使直连电源或地也保留专用角色，共轨负载不代表该脚的驱动极性。
    if role == "RESET_BOOT":
        # 仅处理明确的电源网名，保留 NRST_3V3 等带电压后缀的信号分析。
        tokens = _split_net_tokens(net_name)
        if tokens and (all(map(_is_ground_net, tokens)) or all(map(_is_power_rail_net, tokens))):
            return f"直连 {net_name}，请核对复位/启动电平", []

    nets = topology.get("nets") or {}
    components = topology.get("components") or {}

    pullups: list[tuple[str, str]] = []
    pulldowns: list[tuple[str, str]] = []
    filter_caps: list[tuple[str, str]] = []
    led_notes: list[str] = []
    switch_notes: list[str] = []
    transistor_notes: list[str] = []
    ic_notes: list[str] = []
    seen_ic_keys: set[tuple[str, str]] = set()
    drive_hints: list[str] = []

    def _add_hint(hint: str) -> None:
        if hint and hint not in drive_hints:
            drive_hints.append(hint)

    def _scan_pull_resistors(target_net: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        pu: list[tuple[str, str]] = []
        pd: list[tuple[str, str]] = []
        for m in (nets.get(target_net) or {}).get("pins") or []:
            cid = m.get("comp_id")
            c = components.get(cid) if cid else None
            if not c or _is_ignored_reserved_component(c, "") or _classify_component_kind(c) != "RESISTOR":
                continue
            onet, _ = _get_two_pin_other_net(c, target_net, str(m.get("pin_num") or ""))
            if _is_power_rail_net(onet) and onet:
                pu.append((_component_label(c), onet))
            elif _is_ground_net(onet) and onet:
                pd.append((_component_label(c), onet))
        return pu, pd

    def _inspect_transistor(comp: dict[str, Any], attach_net: str, series_res: str | None = None) -> None:
        switch = _classify_transistor_switch(comp)
        if not switch:
            return
        kind, model, roles = switch
        control, output, reference = "BCE" if "B" in roles else "GDS"
        if roles[control].get("net") != attach_net:
            return
        ref_net = roles[reference].get("net")
        load = roles[output].get("net")
        if not ref_net or ref_net == attach_net:
            return
        term, rail, via = _resolve_two_hop_termination(ref_net, {comp["id"]}, topology)
        if term not in {"POWER", "GND"}:
            return
        low_side = kind in {"NPN", "NMOS"}
        label = _component_label(comp)
        if model.upper() not in label.upper():
            label += f"({model})"
        prefix = f"经串联电阻 {series_res} 连至 " if series_res else ""
        ref = "发射极" if reference == "E" else "源极"
        path = f"经 {via} " if via else "直接"
        end = "接地" if term == "GND" else f"接 {rail}"
        note = f"{prefix}{label} {kind}，{ref}{path}{end}"
        if low_side != (term == "GND"):
            transistor_notes.append(f"{note}，接线冲突，请核对极性")
            return
        if not load or load in {attach_net, ref_net, net_name}:
            return
        if (low_side and _is_ground_net(load)) or (not low_side and _is_power_rail_net(load)):
            return
        _add_hint("active_high" if low_side else "active_low")
        side, level = ("低侧", "高") if low_side else ("高侧", "低")
        transistor_notes.append(f"{note}，{side}驱动负载网络 {load}（{level}电平有效）")
        if series_res:
            pu, pd = _scan_pull_resistors(attach_net)
            for lbl, target in pu:
                transistor_notes.append(f"{attach_net} 经 {lbl} 上拉至 {target}")
            for lbl, target in pd:
                transistor_notes.append(f"{attach_net} 经 {lbl} 下拉至 {target}")

    def _inspect_led(comp: dict[str, Any], attach_net: str, attach_pin_num: str, attach_pin_name: str, series_res: str | None = None) -> None:
        label = _component_label(comp)
        other_net, other_pin_name = _get_two_pin_other_net(comp, attach_net, attach_pin_num)
        if not other_net:
            led_notes.append(f"{label} 对端未连接")
            return

        term_kind, rail_name, hop2_res = _resolve_two_hop_termination(other_net, {comp["id"]}, topology)
        pin_u = attach_pin_name.upper()
        other_pin_u = other_pin_name.upper()
        other_net_u = other_net.upper()
        res_via = series_res or hop2_res
        anode = {"A", "ANODE", "+"}
        cathode = {"K", "CATHODE", "KATHODE", "-"}
        if ((term_kind == "GND" and (pin_u in cathode or other_pin_u in anode)) or
                (term_kind == "POWER" and (pin_u in anode or other_pin_u in cathode))):
            led_notes.append(f"{label} 引脚极性与端接方向冲突，请核对接线")
            return

        if term_kind == "GND":
            _add_hint("active_high")
            if "KATHODE" in other_net_u or "CATHODE" in other_net_u or other_pin_u in cathode or pin_u in anode:
                role_text = "阴极"
            else:
                role_text = "另一端"
            if series_res and hop2_res:
                led_notes.append(f"经 {series_res} 串联 {label}，{role_text}经 {hop2_res} 接地（高电平有效）")
            elif series_res:
                led_notes.append(f"经限流电阻 {series_res} 接 {label}，{role_text}接地（高电平有效）")
            elif hop2_res:
                led_notes.append(f"{label} {role_text}经限流电阻 {hop2_res} 接地（高电平有效）")
            else:
                led_notes.append(f"{label} {role_text}直接接地（高电平有效）")
        elif term_kind == "POWER":
            _add_hint("active_low")
            if "ANODE" in other_net_u or other_pin_u in anode or pin_u in cathode:
                role_text = "阳极"
            else:
                role_text = "另一端"
            if res_via:
                led_notes.append(f"{label} {role_text}经限流电阻 {res_via} 接 {rail_name}（低电平有效）")
            else:
                led_notes.append(f"{label} {role_text}接 {rail_name}（低电平有效）")
        else:
            led_notes.append(f"{label} 另一端连至网络 {other_net}")

    def _inspect_switch(comp: dict[str, Any], attach_net: str, attach_pin_num: str, series_res: str | None = None) -> None:
        # 行列扫描的有效电平取决于对侧驱动，不能从其他触点（如屏蔽地）推断。
        if _MATRIX_NET_RE.fullmatch(net_name):
            return
        label = _component_label(comp)
        other_nets: list[str] = []
        for p in comp.get("pins") or []:
            if str(p.get("pin_num") or "") == attach_pin_num:
                continue
            p_net = p.get("net")
            if p_net and p_net != attach_net and p_net not in other_nets:
                other_nets.append(p_net)

        if not other_nets:
            switch_notes.append(f"{label} 对端未连接")
            return

        chosen_kind = "OTHER"
        chosen_rail: str | None = None
        chosen_res: str | None = None
        for onet in other_nets:
            tkind, trail, tres = _resolve_two_hop_termination(onet, {comp["id"]}, topology)
            if tkind in {"GND", "POWER"}:
                chosen_kind, chosen_rail, chosen_res = tkind, trail, tres
                break

        local_pu = list(pullups)
        local_pd = list(pulldowns)
        if attach_net != net_name:
            pu2, pd2 = _scan_pull_resistors(attach_net)
            local_pu.extend(pu2)
            local_pd.extend(pd2)

        if chosen_kind == "GND":
            _add_hint("active_low")
            gnd_via = f"经 {chosen_res} 接地" if chosen_res else "接地"
            series_prefix = f"经 {series_res} 连至 " if series_res else ""
            if local_pu:
                pu_label, pu_rail = local_pu[0]
                _add_hint(f"external_pullup:{pu_rail}")
                switch_notes.append(f"{series_prefix}{label} 另一端{gnd_via}，经 {pu_label} 上拉至 {pu_rail}（低电平有效）")
            else:
                _add_hint("needs_internal_pullup")
                switch_notes.append(f"{series_prefix}{label} 另一端{gnd_via}且无外部上拉（低电平有效，建议开启 MCU 内部上拉）")
        elif chosen_kind == "POWER":
            _add_hint("active_high")
            pwr_via = f"经 {chosen_res} 接 {chosen_rail}" if chosen_res else f"接 {chosen_rail}"
            series_prefix = f"经 {series_res} 连至 " if series_res else ""
            if local_pd:
                pd_label, _ = local_pd[0]
                _add_hint("external_pulldown")
                switch_notes.append(f"{series_prefix}{label} 另一端{pwr_via}，经 {pd_label} 下拉至 GND（高电平有效）")
            else:
                _add_hint("needs_internal_pulldown")
                switch_notes.append(f"{series_prefix}{label} 另一端{pwr_via}且无外部下拉（高电平有效，建议开启 MCU 内部下拉）")
        else:
            switch_notes.append(f"{label} 另一端连至网络 {', '.join(other_nets[:2])}")

    direct_members = [
        m
        for m in (nets.get(net_name) or {}).get("pins") or []
        if not (m.get("comp_id") in mcu_comp_ids and str(m.get("pin_num") or "") == str(pin.get("pin_num") or ""))
    ]

    # 先收集直接上拉/下拉/滤波器件，供后续 LED / 按键 / I2C 判断使用
    series_resistors: list[tuple[dict[str, Any], str, str]] = []
    direct_leds: list[tuple[dict[str, Any], str, str]] = []
    direct_switches: list[tuple[dict[str, Any], str]] = []
    direct_ics: list[tuple[dict[str, Any], str]] = []

    for member in direct_members:
        cid = member.get("comp_id")
        comp = components.get(cid) if cid else None
        if not comp or _is_ignored_reserved_component(comp, ""):
            continue
        kind = _classify_component_kind(comp)
        m_pin_num = str(member.get("pin_num") or "")
        m_pin_name = str(member.get("pin_name") or "")
        label = _component_label(comp)

        if kind == "RESISTOR":
            other_net, _ = _get_two_pin_other_net(comp, net_name, m_pin_num)
            if _is_power_rail_net(other_net) and other_net:
                pullups.append((label, other_net))
            elif _is_ground_net(other_net) and other_net:
                pulldowns.append((label, other_net))
            elif other_net:
                series_resistors.append((comp, label, other_net))
        elif kind == "CAPACITOR":
            other_net, _ = _get_two_pin_other_net(comp, net_name, m_pin_num)
            if _is_ground_net(other_net) and other_net:
                filter_caps.append((label, other_net))
        elif kind == "LED":
            direct_leds.append((comp, m_pin_num, m_pin_name))
        elif _is_transistor_candidate(comp, kind):
            _inspect_transistor(comp, net_name)
        elif kind == "SWITCH":
            direct_switches.append((comp, m_pin_num))
        elif kind in {"IC", "CONNECTOR"}:
            direct_ics.append((comp, m_pin_name))

    # 二度追踪串联电阻之后的 LED / 晶体管 / 按键 / IC
    for res_comp, res_label, mid_net in series_resistors:
        for hop2_m in (nets.get(mid_net) or {}).get("pins") or []:
            h_cid = hop2_m.get("comp_id")
            if not h_cid or h_cid == res_comp["id"] or h_cid in mcu_comp_ids:
                continue
            h_comp = components.get(h_cid)
            if not h_comp or _is_ignored_reserved_component(h_comp, ""):
                continue
            h_kind = _classify_component_kind(h_comp)
            h_pin_num = str(hop2_m.get("pin_num") or "")
            h_pin_name = str(hop2_m.get("pin_name") or "")
            if h_kind == "LED":
                _inspect_led(h_comp, mid_net, h_pin_num, h_pin_name, series_res=res_label)
            elif _is_transistor_candidate(h_comp, h_kind):
                _inspect_transistor(h_comp, mid_net, res_label)
            elif h_kind == "SWITCH":
                _inspect_switch(h_comp, mid_net, h_pin_num, series_res=res_label)
            elif h_kind in {"IC", "CONNECTOR"}:
                ic_key = (str(h_comp.get("designator") or ""), h_pin_name)
                if ic_key not in seen_ic_keys:
                    seen_ic_keys.add(ic_key)
                    rails = _get_component_supply_rails(h_comp, components_by_des)
                    rail_suffix = f"（供电 {'/'.join(rails)}）" if rails else ""
                    pin_suffix = f".{h_pin_name}" if h_pin_name and h_pin_name != h_pin_num else f".{h_pin_num}"
                    ic_notes.append(f"经 {res_label} 连至 {_component_label(h_comp)}{pin_suffix}{rail_suffix}")

    for comp, m_pin_num, m_pin_name in direct_leds:
        _inspect_led(comp, net_name, m_pin_num, m_pin_name)

    for comp, m_pin_num in direct_switches:
        _inspect_switch(comp, net_name, m_pin_num)

    for comp, m_pin_name in direct_ics:
        des = str(comp.get("designator") or "")
        ic_key = (des, m_pin_name)
        if ic_key in seen_ic_keys:
            continue
        seen_ic_keys.add(ic_key)
        rails = _get_component_supply_rails(comp, components_by_des)
        rail_suffix = f"（供电 {'/'.join(rails)}）" if rails else ""
        pin_suffix = f".{m_pin_name}" if m_pin_name else ""
        ic_notes.append(f"连至 {_component_label(comp)}{pin_suffix}{rail_suffix}")

    segments: list[str] = []
    segments.extend(led_notes)
    segments.extend(switch_notes)
    segments.extend(transistor_notes)
    segments.extend(ic_notes[:3])

    if role == "I2C":
        _add_hint("open_drain")
        if pullups:
            pu_desc = "、".join(f"{lbl}->{rail}" for lbl, rail in pullups[:2])
            for _, rail in pullups[:2]:
                _add_hint(f"external_pullup:{rail}")
            if len(pullups) == 1:
                segments.append(f"I2C 总线经 {pullups[0][0]} 上拉至 {pullups[0][1]}（须配开漏输出）")
            else:
                segments.append(f"I2C 总线已上拉（{pu_desc}，须配开漏输出）")
        else:
            _add_hint("missing_external_pullup")
            segments.append("未检测到外部上拉电阻（I2C 须配开漏并启用内部上拉或外补上拉）")
    elif not switch_notes:
        if pullups:
            if not transistor_notes or led_notes:
                for _, rail in pullups[:2]:
                    _add_hint(f"external_pullup:{rail}")
            segments.append(f"经 {pullups[0][0]} 上拉至 {pullups[0][1]}")
        if pulldowns:
            if not transistor_notes or led_notes:
                _add_hint("external_pulldown")
            segments.append(f"经 {pulldowns[0][0]} 下拉至 {pulldowns[0][1]}")

    if filter_caps:
        segments.append(f"经 {filter_caps[0][0]} 接地滤波")

    return "；".join(segments), drive_hints
