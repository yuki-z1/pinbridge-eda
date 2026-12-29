"""板级接口的离线网表初筛。只给出复核建议，不改变固件生成门禁。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterator

from .polarity_analyzer import (
    _classify_component_kind,
    _get_two_pin_other_net,
    _is_ignored_reserved_component,
    _parse_resistance_ohms,
)
from .signal_rules import (
    _is_buzzer_or_speaker,
    _is_ground_net,
    _is_power_rail_net,
    _split_pin_segments,
)

_Record = dict[str, Any]
_Peers = dict[str, list[tuple[_Record, _Record]]]
_CONNECTOR = re.compile(
    r"CONN|HEADER|HDR|SOCKET|TERMINAL|(?:^|[^A-Z])(?:CON\d|JST|FPC|FFC)"
    r"|排针|排母|连接器|接插件|端子|插座"
)
_TYPE_C = re.compile(r"(?:USB|TYPE)[ _-]?C")
_CRYSTAL = re.compile(r"XTAL|CRYSTAL|晶振", re.I)
_INDUCTOR = re.compile(r"FERRITE|BEAD|磁珠|INDUCTOR|电感|(?:阻抗|Ω)\s*@|BLM\d+|SDCL|@\s*100\s*MHZ")
_RESISTOR_ARRAY = re.compile(
    r"RESIST|排阻|电阻|(?<![A-Z])(?:RES|RN|RP|R)(?:ARRAY|PACK|NET|(?![A-Z]))|\d\s*[KΩ]"
)
_REGULATOR = re.compile(
    r"AMS1117|LM1117|AP2112|ME6211|RT9013|XC6206|HT7333|TLV75[57]|MIC5219|LP2985|SPX3819"
    r"|MCP1700|LD1117|MP1584|MP2359|TPS5430|TPS54331|TPS563201|SY8089|XL4015|LM2596"
    r"|MT3608|RY8310|(?<![A-Z])ETA(?![A-Z])|SGM2019|PW5100|HE9073"
    r"|(?<![A-Z])(?:LDO|BUCK|BOOST)(?![A-Z])"
)
_VIN = {"VIN", "IN", "PVIN", "AVIN", "VDD_IN", "V_IN"}
_VOUT = {"VOUT", "OUT", "VDD_OUT", "V_OUT"}
_SW = {"SW", "LX", "VSW"}


def _warning(code: str, message: str, targets: list[str], hint: str) -> _Record:
    return {
        "code": code, "severity": "warning", "message": message,
        "targets": list(dict.fromkeys(t for t in targets if t)), "fix_hint_zh": hint,
    }


def _group_components(components: _Record | list[_Record]) -> list[_Record]:
    """按位号合并单元，保留所有物理脚（包括悬空脚），不修改原网表。"""
    groups: dict[str, _Record] = {}
    units = components.values() if isinstance(components, dict) else components
    for unit in units:
        ref = str(unit.get("designator") or "").strip()
        if not ref or ref.upper().startswith("TP"):
            continue
        part = groups.setdefault(ref, {
            "designator": ref, "name": "", "footprint": "", "attributes": {}, "pins": [],
        })
        for field in ("name", "footprint"):
            value = str(unit.get(field) or "").strip()
            if value and value != part[field]:
                part[field] = (part[field] + " " + value).strip()
        for key, value in (unit.get("attributes") or {}).items():
            if part["attributes"].get(key) in (None, ""):
                part["attributes"][key] = value
        if unit.get("value") is not None:
            part["attributes"].setdefault("Value", unit["value"])
        for pin in unit.get("pins") or []:
            net = str(pin.get("net") or "").strip()
            if pin.get("no_connect") or _is_ignored_reserved_component({}, net):
                net = ""
            part["pins"].append({**pin, "net": net})

    result = []
    for ref, part in sorted(groups.items()):
        if _is_ignored_reserved_component(part, ""):
            continue
        attrs = part["attributes"]
        part["text"] = " ".join(map(str, (part["name"], part["footprint"], *attrs.values()))).upper()
        value = attrs.get("Value", attrs.get("value"))
        part["value"] = str(part["name"] if value in (None, "") else value).strip()
        part["kind"] = _classify_component_kind(part)
        if _CONNECTOR.search(part["text"]):
            part["kind"] = "CONNECTOR"
        elif re.match(r"^(?:REG|VR|LDO)\d", ref.upper()) and _REGULATOR.search(part["text"]):
            # REG 也会被按 R 前缀归为电阻，需同时有稳压器型号或功能证据。
            part["kind"] = "IC"
        result.append(part)
    return result


def _labels(pin: _Record) -> set[str]:
    labels = set(_split_pin_segments(str(pin.get("pin_name") or "").upper()))
    return labels | {re.sub(r"_\d+$", "", label) for label in labels}


def _links(peers: _Peers, net: str) -> Iterator[tuple[_Record, str]]:
    """只沿已装配的二端器件走一步。"""
    for part, pin in peers.get(net, ()):
        other, _ = _get_two_pin_other_net(part, net, str(pin.get("pin_num") or ""))
        if other and other != net:
            yield part, other


def _is_ic(part: _Record) -> bool:
    ref = part["designator"].upper()
    if ref.startswith(("X", "Y", "RN", "RP")) or re.match(r"^[QDMT]\d", ref):
        return False
    # U/IC 位号的协议芯片名称中也可能写有 TYPE-C。
    if re.match(r"^(?:U(?!SB)|IC)", ref):
        return not (_CONNECTOR.search(part["text"]) or re.search(r"ESD|TVS", part["text"]))
    return part["kind"] == "IC"


def _ohms(part: _Record) -> float | None:
    return _parse_resistance_ohms(re.sub(r"(?<=[kK])\s*[rR]$", "", part["value"]))


def _check_cc(part: _Record, peers: _Peers) -> _Record | None:
    ref = part["designator"]
    if re.match(r"^(?:U(?!SB)|IC)", ref.upper()):
        return None
    if part["kind"] != "CONNECTOR" and not _TYPE_C.search(part["text"]):
        return None
    cc = {label: pin["net"] for pin in part["pins"] for label in _labels(pin) & {"CC1", "CC2"}}
    if not cc:
        return None
    reasons = []
    targets = [ref]
    if cc.get("CC1") and cc["CC1"] == cc.get("CC2"):
        reasons.append(f"CC1 与 CC2 在 {cc['CC1']} 短接，共用下拉可能导致带 eMarker 的线缆协商失败")
        targets.append(cc["CC1"])
    else:
        for label, net in sorted(cc.items()):
            if any(_is_ic(p) for p, _ in peers.get(net, ()) if p is not part):
                continue
            resistors = [p for p, other in _links(peers, net)
                         if p["kind"] == "RESISTOR" and _is_ground_net(other)]
            if not resistors:
                reasons.append(f"{label} 缺少对地下拉电阻")
                targets.append(net)
            for resistor in resistors:
                ohms = _ohms(resistor)
                if ohms is not None and not 4700 <= ohms <= 5600:
                    reasons.append(f"{label} 下拉阻值异常，{resistor['designator']} 标为 {resistor['value']}")
                    targets.extend([net, resistor["designator"]])
    if reasons:
        return _warning(
            "USBC_CC_RESISTOR_ISSUE", f"Type-C 接口 {ref} " + "；".join(reasons), targets,
            "核对端口角色。受电端若无 CC 控制器，请将 CC1、CC2 分开，各用一颗 5.1kΩ 电阻接地。",
        )
    return None


_I2C_LINE = re.compile(r"(?<![A-Z0-9])(?:(?:I2C|IIC)\d*)?(SDA|SCL)(?![A-Z0-9])")


def _is_supply(net: str, nets: _Record, peers: _Peers) -> bool:
    if not net or _is_ground_net(net):
        return False
    entry = nets.get(net) or {}
    if _is_power_rail_net(net) or entry.get("is_global_power"):
        return True
    if any(_is_power_rail_net(alias) for alias in entry.get("aliases") or []):
        return True
    if re.fullmatch(r"V[_-]?PULL[_-]?UP\d*", net.upper()):
        return True
    for part, pin in peers.get(net, ()):
        if _is_ic(part):
            labels = _labels(pin)
            if labels & {"VCC", "VDD", "VDDIO", "IOVDD", "VOUT"}:
                return True
            if labels & _VOUT and _REGULATOR.search(part["text"]):
                return True
    return False


def _has_pullup(net: str, nets: _Record, peers: _Peers) -> bool:
    for part, other in _links(peers, net):
        if part["kind"] == "RESISTOR" and _is_supply(other, nets, peers):
            return True
    for part, _ in peers.get(net, ()):
        if part["designator"].upper().startswith(("RN", "RP")) and (
            _RESISTOR_ARRAY.search(part["text"]) or _ohms(part) is not None
        ):
            # 排阻可能共用电源端，网表未提供内部支路时不猜测脚对。
            if any(p["net"] != net and _is_supply(p["net"], nets, peers) for p in part["pins"]):
                return True
    return False


def _check_i2c(nets: _Record, peers: _Peers) -> Iterator[_Record]:
    missing: dict[str, list[str]] = defaultdict(list)
    for net, entry in sorted(nets.items()):
        match = _I2C_LINE.search(net.upper())
        if not match or entry.get("auto") or len(entry.get("pins") or []) <= 1:
            continue
        members = peers.get(net, ())
        if len(members) <= 1 or not any(_is_ic(p) for p, _ in members):
            continue
        if not _has_pullup(net, nets, peers):
            # 仅替换线名，保留前后缀，避免不同总线误合并。
            bus = net[:match.start(1)] + "#" + net[match.end(1):]
            missing[bus.upper()].append(net)
    for lines in missing.values():
        yield _warning(
            "I2C_PULLUP_MISSING", f"I²C 网络 {'、'.join(lines)} 未发现接至电源轨的上拉电阻。", lines,
            "核对模块自带上拉和总线电压，按总线电容与速率为缺失的信号线分别补装上拉电阻。",
        )


def _cap_pf(value: str) -> float | None:
    match = re.fullmatch(r"(\d+(?:\.\d+)?|\.\d+)\s*([pnuμµ]f?|f)", value.lower())
    if not match:
        return None
    scale = {"p": 1, "n": 1e3, "u": 1e6, "μ": 1e6, "µ": 1e6, "f": 1e12}
    return float(match[1]) * scale[match[2][0]]


def _check_crystal(part: _Record, caps: dict[str, list[_Record]]) -> _Record | None:
    ref, text, pins = part["designator"], part["text"], part["pins"]
    if len(pins) not in (2, 4) or _is_buzzer_or_speaker(ref, text):
        return None
    if _INDUCTOR.search(text):
        return None
    if re.match(r"^(?:L|FB|BEAD|IND)(?:\d+|_)", ref, re.I) and not _CRYSTAL.search(part["name"]):
        return None
    if not (ref.upper().startswith(("X", "Y")) or _CRYSTAL.search(text)):
        # 描述和商品名中的频率可能只是阻抗测试条件或自谐振频率。
        identity = (part["name"], part["value"], part["attributes"].get("DeviceName"), part["footprint"])
        if not any(re.search(r"[MK]HZ", str(field), re.I) for field in identity):
            return None
    # 底层分类会把未识别的四脚器件归入 IC，不能据此排除四脚晶体。
    if part["kind"] not in {"IC", "OTHER"} or ref.upper().startswith(("U", "IC", "RN", "RP")):
        return None
    if _TYPE_C.search(text) or re.search(
        r"OSC|TCXO|VCXO|OCXO|MEMS|ACTIVE|有源|CSTCE|CSTCR|CSTNE|RESONATOR|内置电容", text
    ):
        return None
    if any(_labels(p) & {"VCC", "VDD", "EN", "OE", "OUT", "CLKOUT", "ST", "TRI"} for p in pins):
        return None
    if len(pins) == 4:
        pins = [p for p in pins if p["net"] and not _is_ground_net(p["net"])
                and not re.search(r"GND|CASE|SHIELD|NC", str(p.get("pin_name") or "").upper())]
        if len(pins) != 2:
            return None
    reasons = []
    targets = [ref]
    for pin in pins:
        net = pin["net"]
        values = [_cap_pf(c["value"]) for c in caps.get(net, ())]
        if any(pf is None or 5 <= pf <= 47 for pf in values):
            continue
        where = net or f"引脚 {pin.get('pin_num') or pin.get('pin_name') or '未连接'}"
        reasons.append(where + (" 对地电容超出 5–47pF 范围" if values else " 缺少对地负载电容"))
        targets.append(net)
    if reasons:
        return _warning(
            "XTAL_LOAD_CAP_ISSUE", f"晶振 {ref} " + "；".join(reasons), targets,
            "核对晶体负载规格、芯片内置电容与寄生电容，确认两端是否需分别补装或调整对地电容。",
        )
    return None


def _has_decoupling(net: str, peers: _Peers, caps: dict[str, list[_Record]], terminal: str) -> bool:
    adjacent = []
    for part, other in _links(peers, net):
        if _is_ground_net(other):
            continue
        ref = part["designator"].upper()
        if re.match(r"^(?:L|FB|BEAD)\d", ref) or re.search(r"INDUCTOR|FERRITE|BEAD|电感|磁珠", part["text"]):
            adjacent.append(other)
        elif terminal == "VIN" and (
            re.match(r"^(?:F|FU|FUSE|PTC)\d", ref) or re.search(r"FUSE|保险丝", part["text"])
            or (part["kind"] == "RESISTOR" and _ohms(part) == 0)
        ):
            adjacent.append(other)
    # 有电感时以电感后的输出为准，避免 SW 上的吸收电容掩盖输出缺件。
    if terminal != "SW" or not adjacent:
        adjacent.append(net)
    return any(rail in caps for rail in adjacent)


def _check_regulator(
    part: _Record, peers: _Peers, caps: dict[str, list[_Record]], mcu_ref: str,
) -> _Record | None:
    ref, text = part["designator"], part["text"]
    if ref.upper() == mcu_ref or not _REGULATOR.search(text) or not _is_ic(part):
        return None
    if re.search(r"TP4056|BQ24|MCP73831|MOSFET|三极管|二极管|TRANSISTOR|DIODE", text):
        return None
    by_label: dict[str, set[str]] = defaultdict(set)
    for pin in part["pins"]:
        for label in _labels(pin):
            net = pin["net"]
            if label.startswith(("BAT", "VBAT")):
                return None
            if net and not _is_ground_net(net):
                by_label[label].add(net)
    if re.search(r"CHARG|充电", text) and not {"VIN", "VOUT"} <= by_label.keys():
        return None

    def rails(labels: set[str]) -> set[str]:
        return {net for label in labels for net in by_label.get(label, ())}

    inputs, outputs = rails(_VIN), rails(_VOUT)
    switched = not outputs
    if switched:
        outputs = rails(_SW)
    if not inputs or not outputs:
        return None
    reasons = []
    targets = [ref]
    sides = (("输入侧 VIN", inputs, "VIN"), ("输出侧 VOUT", outputs, "SW" if switched else "VOUT"))
    for side, nets, terminal in sides:
        missing = [n for n in sorted(nets) if not _has_decoupling(n, peers, caps, terminal)]
        if missing:
            reasons.append(f"{side}（{'、'.join(missing)}）")
            targets.extend(missing)
    if reasons:
        return _warning(
            "REGULATOR_DECOUPLING_MISSING",
            f"稳压器 {ref} {'、'.join(reasons)} 未发现对地退耦电容。", targets,
            "按稳压器手册核对输入和输出电容的容量、耐压与 ESR，在缺失侧补装并检查接地回路。",
        )
    return None


def run_interface_checks(
    components: dict[str, Any] | list[dict[str, Any]],
    nets: dict[str, Any],
    *,
    mcu: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """检查 USB-C、I²C、无源晶振和稳压器。结果按规则和位号稳定排序。"""
    parts = _group_components(components)
    peers: _Peers = defaultdict(list)
    caps: dict[str, list[_Record]] = defaultdict(list)
    for part in parts:
        for pin in part["pins"]:
            net = pin["net"]
            if net:
                peers[net].append((part, pin))
                if part["kind"] == "CAPACITOR" and _is_ground_net(net):
                    other, _ = _get_two_pin_other_net(part, net, str(pin.get("pin_num") or ""))
                    if other and not _is_ground_net(other):
                        caps[other].append(part)
    mcu_ref = str((mcu or {}).get("designator") or "").strip().upper()
    issues = [issue for part in parts if (issue := _check_cc(part, peers))]
    issues.extend(_check_i2c(nets, peers))
    issues.extend(issue for part in parts if (issue := _check_crystal(part, caps)))
    issues.extend(issue for part in parts if (issue := _check_regulator(part, peers, caps, mcu_ref)))
    return issues
