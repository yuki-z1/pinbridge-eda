"""原理图连接、封装、物料完整性与电气风险诊断。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pinbridge_eda.eprj3_parser import _parse_device_name_json
from pinbridge_eda.sch_layout_rules import check_schematic_layout

from .polarity_analyzer import (
    _classify_component_kind,
    _component_label,
    _get_two_pin_other_net,
    _is_ignored_reserved_component,
    _parse_resistance_ohms,
)
from .signal_rules import (
    _damerau_levenshtein_le1,
    _has_signal_token,
    _is_ground_net,
    _is_paired_or_indexed_variant,
    _is_power_rail_net,
    _is_strict_power_or_gnd_pin,
)

_PKG_PIN_PATTERNS = (
    re.compile(r"(?<![A-Z0-9])(?:L|T|P|M|F)?QFP[-_\s]?(\d{2,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])(?:W|U|V|H|VF)?QFN[-_\s]?(\d{1,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])(?:W|U|T)?DFN[-_\s]?(\d{1,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])VFQFPN[-_\s]?(\d{1,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(
        r"(?<![A-Z0-9])(?:SOIC|SOP|SSOP|TSSOP|MSOP|HTSSOP|VSSOP|ESOP|HSOP|TSOP|VSOP)[-_\s]?(\d{1,3})(?![A-Z0-9])",
        re.IGNORECASE,
    ),
    re.compile(r"(?<![A-Z0-9])(\d{1,3})[-_\s]?SOP(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])(?:P|C|S)?DIP[-_\s]?(\d{1,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])(?:LGA|BGA|FBGA|TFBGA|UFBGA|VFBGA|WLCSP)[-_\s]?(\d{1,3})(?![A-Z0-9])", re.IGNORECASE),
    re.compile(r"(?<![A-Z0-9])(?:SOT-?23|SOT-?323|SOT-?363|SC-?70)-(\d{1,2})(?![A-Z0-9])", re.IGNORECASE),
)


def _extract_expected_package_pin_count(footprint: str | None) -> int | None:
    """从 IC 封装名提取标称脚数；忽略 0402/0603/SOT-23(无后缀) 等非脚数数字。"""
    fp = str(footprint or "").strip()
    if not fp:
        return None
    for pat in _PKG_PIN_PATTERNS:
        m = pat.search(fp)
        if m:
            cnt = int(m.group(1))
            if 4 <= cnt <= 1024:
                return cnt
    return None


_MOUNTING_HOLE_DES_RE = re.compile(r"^(?:MH|MHOLE|HOLE|MTG|SCREW)\d*$", re.IGNORECASE)
_SCREW_HOLE_TEXT_RE = re.compile(r"(?:M\d+(?:\.\d+)?\s*螺丝|螺丝孔|SCREW\s*HOLE)", re.IGNORECASE)
_MOUNTING_HOLE_KEYWORDS = (
    "MOUNTING HOLE",
    "MOUNTING_HOLE",
    "MOUNTING-HOLE",
    "MHOLE",
    "FIDUCIAL",
    "安装孔",
    "定位孔",
    "机械孔",
    "螺丝孔",
    "固定孔",
    "光学定位",
)


def _is_mechanical_mounting_hole(comp: dict[str, Any], sym: dict[str, Any] | None) -> bool:
    """判断器件是否为 <= 1 脚的机械安装孔/定位孔/螺丝孔，豁免缺封装/缺 C 码误报。"""
    if isinstance(sym, dict):
        sym_pins = sym.get("pins") or []
    elif "pins" in comp:
        sym_pins = comp.get("pins") or []
    else:
        return False
    if len(sym_pins) > 1:
        return False
    des = str(comp.get("designator") or "").strip()
    if des and _MOUNTING_HOLE_DES_RE.match(des):
        return True
    attrs = comp.get("attributes") or {}
    pin_part_ids = [str(p.get("part_id") or "") for p in sym_pins if isinstance(p, dict)]
    text = " ".join(
        str(x or "")
        for x in (
            comp.get("name"),
            comp.get("footprint"),
            comp.get("part_id"),
            *pin_part_ids,
            attrs.get("DeviceName"),
            attrs.get("Description"),
            attrs.get("LCSC Part Name"),
            attrs.get("Value"),
            attrs.get("Comment"),
        )
    )
    upper_text = text.upper()
    return any(kw in upper_text for kw in _MOUNTING_HOLE_KEYWORDS) or bool(_SCREW_HOLE_TEXT_RE.search(text))


_CAP_DES_RE = re.compile(r"^C(?:[EPT]?\d+|_\d+)", re.IGNORECASE)
_CAP_VALUE_RE = re.compile(r"(?<![A-Z0-9])\d+(?:\.\d+)?\s*[UNPM]?F(?![A-Z0-9])", re.IGNORECASE)
_CONNECTOR_NAME_TOKENS = ("HEADER", "HDR", "CONN", "PZ2.54", "排针", "插座", "FPC", "TYPE-C", "TYPE_C", "USB-C", "USB_C")


def _is_decoupling_capacitor(comp: dict[str, Any]) -> bool:
    """判断器件是否为两脚去耦/滤波电容（严格排除接插件、晶振等非电容件）。"""
    pins = comp.get("pins") or []
    if len(pins) != 2:
        return False
    des_u = str(comp.get("designator") or "").strip().upper()
    name_u = str(comp.get("name") or "").strip().upper()
    if _CAP_DES_RE.match(des_u):
        return True
    if not des_u.startswith(("J", "P", "CN", "CON", "U", "IC", "R", "L", "D", "Q", "Y", "X")):
        return bool(_CAP_VALUE_RE.search(name_u))
    return False


def _is_typec_connector(comp: dict[str, Any]) -> bool:
    """判断器件是否为 Type-C 接口连接器（严格排除 PD/电源管理 IC）。"""
    des_u = str(comp.get("designator") or "").strip().upper()
    if des_u == "U" or bool(re.match(r"^U\d+", des_u)) or des_u.startswith("IC"):
        return False
    attrs = comp.get("attributes") or {}
    text = " ".join(
        str(x or "")
        for x in (
            comp.get("name"),
            comp.get("footprint"),
            _parse_device_name_json(attrs.get("DeviceName")),
            attrs.get("LCSC Part Name"),
            attrs.get("Description"),
        )
    ).upper()
    if any(kw in text for kw in ("TYPE-C", "TYPE_C", "TYPEC", "USB-C", "USB_C")):
        return True
    if _classify_component_kind(comp) == "CONNECTOR":
        pnames = {
            seg.strip().upper()
            for p in (comp.get("pins") or [])
            for seg in re.split(r"[/\\,\s]+", str(p.get("pin_name") or ""))
            if seg.strip()
        }
        if ({"CC1", "CC2"} & pnames) and ({"VBUS", "DP1", "DN1", "SBU1"} & pnames):
            return True
    return False


def run_schematic_diagnostics(
    parsed_project: dict[str, Any],
    topology: dict[str, Any],
    mcu: dict[str, Any] | None = None,
    pcb_consistency: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行假连接拼写、单端悬空网络、重复位号与物料完整性确定性体检。"""
    issues: list[dict[str, Any]] = []
    nets = topology.get("nets") or {}
    global_nets = set(topology.get("global_nets") or [])

    # 1. 收集所有非自动网络名
    explicit_names = sorted(
        n["name"] for n in nets.values() if not n.get("auto")
    )

    # 1a. 大小写冲突假连接（如 VCC_3V3 vs Vcc_3V3）
    by_lower: dict[str, list[str]] = defaultdict(list)
    for name in explicit_names:
        by_lower[name.lower()].append(name)
    for _, variants in by_lower.items():
        if len(variants) > 1:
            issues.append(
                {
                    "code": "NET_CASE_MISMATCH",
                    "severity": "error",
                    "message": f"检测到网络名大小写不一致（高危假连接）：{', '.join(variants)}",
                    "targets": variants,
                }
            )

    # 1b. 近似拼写假连接（编辑距离 1 或相邻换位，严防通道编号、对称左右/AB通道或配对差分误报）
    long_names = [n for n in explicit_names if len(n) >= 4]
    reported_pairs: set[tuple[str, str]] = set()
    for i in range(len(long_names)):
        for j in range(i + 1, len(long_names)):
            a, b = long_names[i], long_names[j]
            if a.lower() == b.lower():
                continue
            if _is_paired_or_indexed_variant(a, b):
                continue
            if _damerau_levenshtein_le1(a.upper(), b.upper()):
                # 若双方均已连接多个器件引脚且首字符不同，仅作普通通道差异处理以减少误报；
                # 但凡内部换位/增删，或至少一侧连接度 <= 1，必报疑似手抖假连接
                pins_a = len(nets.get(a, {}).get("pins") or [])
                pins_b = len(nets.get(b, {}).get("pins") or [])
                if pins_a >= 2 and pins_b >= 2 and len(a) == len(b):
                    if a[0] != b[0] and a[1:] == b[1:]:
                        continue
                    # Keep separators so a change inside a word cannot match a color channel.
                    left, right = (re.split(r"([^A-Z0-9]+)", n.upper()) for n in (a, b))
                    diffs = [(x, y) for x, y in zip(left, right) if x != y]
                    if len(left) == len(right) and len(diffs) == 1 and set(diffs[0]) <= set("RGBWY"):
                        continue
                pair = (a, b)
                if pair not in reported_pairs:
                    reported_pairs.add(pair)
                    issues.append(
                        {
                            "code": "NET_TYPO_SUSPECT",
                            "severity": "warning",
                            "message": f"检测到疑似拼写手抖网络名：{a} <-> {b}",
                            "targets": [a, b],
                        }
                    )

    # 2. 单端悬空命名网络（仅连了 1 个器件引脚且不是电源/NC）
    for net_name, entry in nets.items():
        if entry.get("auto"):
            continue
        aliases = sorted(set(entry.get("aliases") or [net_name]))
        if (any(_is_ground_net(n) and _is_strict_power_or_gnd_pin(n)[0] for n in aliases)
                and any(_is_power_rail_net(n) and _is_strict_power_or_gnd_pin(n)[0] for n in aliases)):
            issues.append({
                "code": "POWER_GND_SHORT", "severity": "error", "targets": aliases,
                "message": f"同一连通网络同时包含供电和地标签 {', '.join(aliases)}，请核对短接与跨页连接",
            })
        upper = net_name.upper()
        if net_name in global_nets or upper in {"NC", "DNC"} or upper.startswith("NC_") or upper.endswith("_NC"):
            continue
        if len(entry["pins"]) == 1:
            only_pin = entry["pins"][0]
            issues.append(
                {
                    "code": "SINGLE_PIN_NET",
                    "severity": "warning",
                    "message": f"网络 {net_name} 仅连接了 1 个引脚 ({only_pin['designator']}.{only_pin['pin_num']})，疑似悬空或标签拼错",
                    "targets": [net_name, only_pin["designator"]],
                }
            )

    # 3. 重复位号检查（允许同一多单元器件共享位号）
    seen_designators: dict[str, list[dict[str, Any]]] = defaultdict(list)
    missing_footprint: list[str] = []
    missing_lcsc: list[str] = []
    part_class_counts: dict[str, int] = defaultdict(int)

    for sch in parsed_project.get("schematics") or []:
        syms = sch.get("embedded_symbols") or {}
        for comp in sch.get("components") or []:
            des = str(comp.get("designator") or "").strip()
            if des:
                sym = syms.get(comp.get("symbol_uuid") or "", {})
                part = comp.get("part_id") or ""
                if sym.get("multipart") and part and not any(p.get("part_id") == part for p in sym.get("pins", [])):
                    issues.append({
                        "code": "UNKNOWN_SYMBOL_PART", "severity": "error", "targets": [des],
                        "message": f"{des} 引用的单元 {part} 在多单元符号中没有对应引脚",
                    })
                attrs = comp.get("attributes") or {}
                seen_designators[des.upper()].append(
                    {
                        "designator": des,
                        "symbol_uuid": comp.get("symbol_uuid") or "",
                        "part_id": part,
                        "multipart": bool(sym.get("multipart", False)),
                        "footprint": str(comp.get("footprint") or "").strip().upper(),
                        "lcsc_id": str(comp.get("lcsc_id") or "").strip().upper(),
                        "mpn": str(attrs.get("Manufacturer Part") or attrs.get("MPN")
                                   or attrs.get("Manufacturer Part Number") or "").strip(),
                    }
                )
            else:
                sym = syms.get(comp.get("symbol_uuid") or "")
            if not _is_mechanical_mounting_hole(comp, sym if isinstance(sym, dict) and sym else None):
                if not comp.get("footprint"):
                    missing_footprint.append(des or comp["id"])
                if not comp.get("lcsc_id"):
                    missing_lcsc.append(des or comp["id"])
            p_cls = comp.get("part_class") or "Unknown"
            part_class_counts[p_cls] += 1

    for entries in seen_designators.values():
        if len(entries) <= 1:
            continue
        des = entries[0]["designator"]
        # 多单元符号共享 symbol_uuid 且 part_id 不同为合法拆分子单元
        same_multi_sym = (
            all(e["multipart"] and e["part_id"] and e["designator"] == des for e in entries)
            and len({e["symbol_uuid"] for e in entries}) == 1
            and len({e["part_id"] for e in entries}) == len(entries)
        )
        if same_multi_sym:
            conflicts = [k for k in ("footprint", "lcsc_id", "mpn") if len({e[k] for e in entries if e[k]}) > 1]
            if conflicts:
                issues.append({
                    "code": "MULTIPART_ATTRIBUTE_CONFLICT", "severity": "error", "targets": [des],
                    "message": f"{des} 多个单元的 {', '.join(conflicts)} 属性互相冲突，请核对物料",
                })
        else:
            issues.append(
                {
                    "code": "DUPLICATE_DESIGNATOR",
                    "severity": "error",
                    "message": f"检测到重复位号 {des}（共出现 {len(entries)} 次）",
                    "targets": [des],
                }
            )

    if missing_footprint:
        issues.append(
            {
                "code": "MISSING_FOOTPRINT",
                "severity": "warning",
                "message": f"有 {len(missing_footprint)} 个器件缺少封装信息: {', '.join(missing_footprint[:8])}",
                "targets": missing_footprint,
            }
        )
    if missing_lcsc:
        issues.append(
            {
                "code": "MISSING_LCSC_ID",
                "severity": "info",
                "message": f"有 {len(missing_lcsc)} 个器件未绑定立创 C 码: {', '.join(missing_lcsc[:8])}",
                "targets": missing_lcsc,
            }
        )

    # 3b. 封装标称脚数 vs 原理图符号提取脚数一致性的通用防呆检查（按位号聚合以兼容多单元拆分）
    grouped_for_pkg: dict[str, dict[str, Any]] = {}
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        bucket = grouped_for_pkg.setdefault(
            des,
            {
                "designator": des,
                "name": str(comp.get("name") or "").strip(),
                "footprint": str(comp.get("footprint") or "").strip(),
                "pin_nums": set(),
            },
        )
        if not bucket["name"] and comp.get("name"):
            bucket["name"] = str(comp.get("name") or "").strip()
        if not bucket["footprint"] and comp.get("footprint"):
            bucket["footprint"] = str(comp.get("footprint") or "").strip()
        for p in comp.get("pins") or []:
            pnum = str(p.get("pin_num") or "").strip()
            if pnum:
                bucket["pin_nums"].add(pnum)

    for des in sorted(grouped_for_pkg):
        info = grouped_for_pkg[des]
        expected_pins = _extract_expected_package_pin_count(info["footprint"])
        extracted_pins = len(info["pin_nums"])
        if expected_pins is not None and 0 < extracted_pins < expected_pins:
            issues.append(
                {
                    "code": "PIN_COUNT_MISMATCH",
                    "severity": "warning",
                    "message": (
                        f"器件 {des} ({info['name'] or des}, 封装 {info['footprint']}) 封装标称 {expected_pins} 脚，"
                        f"但原理图符号仅提取出 {extracted_pins} 脚：原理图使用简化符号，物理脚号未覆盖完整封装，不可直接据此打样或上电"
                    ),
                    "targets": [des],
                }
            )

    # 4. 上浮高风险电气隐患为 warning 级诊断（克制防误报，绝不阻断正常代码生成）
    if mcu:
        mcu_des = str(mcu.get("designator") or "MCU")
        mcu_name = str(mcu.get("name") or "").strip()
        mcu_pins = mcu.get("pins") or []
        total_pins = int(mcu.get("total_pins") if mcu.get("total_pins") is not None else len(mcu_pins))
        connected_pins = int(
            mcu.get("connected_pins")
            if mcu.get("connected_pins") is not None
            else sum(1 for p in mcu_pins if p.get("net") is not None)
        )
        board_wire_count = sum(
            max(int(s.get("wire_count") or 0), len(s.get("wire_segments") or []))
            for s in (parsed_project.get("schematics") or [])
        )
        total_nets = len(nets)
        is_zero_connected = total_pins >= 16 and connected_pins == 0
        is_extreme_low_connected = total_pins >= 16 and connected_pins <= 1 and board_wire_count >= 4
        if is_zero_connected or is_extreme_low_connected:
            mcu_tag = f" ({mcu_name})" if mcu_name else ""
            if connected_pins == 0:
                msg = (
                    f"解析自检异常：识别到主控 {mcu_des}{mcu_tag} 共 {total_pins} 脚，"
                    f"但解析出的已连接网络引脚数为 0（全板共 {board_wire_count} 条导线 / {total_nets} 个网络）。"
                    "可能存在未兼容的符号坐标变换或工程结构，建议核对原图或改用嘉立创客户端导出网表。"
                )
            else:
                msg = (
                    f"解析自检异常：识别到主控 {mcu_des}{mcu_tag} 共 {total_pins} 脚，"
                    f"但仅解析出 {connected_pins} 脚接网（全板共 {board_wire_count} 条导线 / {total_nets} 个网络），连通比例极端异常。"
                    "可能存在未兼容的符号坐标变换或工程结构，建议核对原图或改用嘉立创客户端导出网表。"
                )
            issues.append(
                {
                    "code": "MCU_UNCONNECTED_SUSPECT",
                    "severity": "error",
                    "message": msg,
                    "targets": [mcu_des],
                }
            )

        components = topology.get("components") or {}
        seen_i2c_pullup_nets: set[str] = set()
        seen_floating_des: set[str] = set()

        for p in mcu.get("pins") or []:
            net = str(p.get("net") or "").strip()
            if not net or p.get("role") == "POWER":
                continue

            hints = p.get("drive_hints") or []
            is_explicit_i2c = not nets.get(net, {}).get("auto") and (
                _has_signal_token(net.upper(), ("I2C", "SCL", "SDA")) or bool(p.get("peers"))
            )
            if (
                p.get("role") == "I2C"
                and is_explicit_i2c
                and "missing_external_pullup" in hints
                and net not in seen_i2c_pullup_nets
            ):
                seen_i2c_pullup_nets.add(net)
                issues.append(
                    {
                        "code": "I2C_MISSING_PULLUP",
                        "severity": "warning",
                        "message": (
                            f"I2C 信号网络 {net}（{mcu_des}.{p.get('pin_num')} {p.get('pin_name')}）"
                            "本页未见直连上拉电阻，建议补充上拉电阻或确认启用内部上拉；若外接成品模块请核查模块板内是否已自带上拉"
                        ),
                        "targets": [net, mcu_des],
                    }
                )

            # 外设悬空仅针对直接挂在主控已知信号脚上的孤立单端器件，且自动忽略 NC/DNP/TP* 预留件
            for member in (nets.get(net) or {}).get("pins") or []:
                cid = member.get("comp_id")
                comp = components.get(cid) if cid else None
                if not comp:
                    continue
                des = str(comp.get("designator") or "").strip()
                if not des or des.upper() == mcu_des.upper() or des in seen_floating_des:
                    continue
                kind = _classify_component_kind(comp)
                if kind not in {"LED", "RESISTOR", "SWITCH", "DIODE", "CAPACITOR"}:
                    continue
                if _is_ignored_reserved_component(comp, net):
                    continue
                cpins = comp.get("pins") or []
                if not cpins:
                    continue
                connected_pins = [cp for cp in cpins if cp.get("net") is not None]
                unconnected_pins = [cp for cp in cpins if cp.get("net") is None and not cp.get("no_connect")]
                if not connected_pins or not unconnected_pins:
                    continue
                unique_nets = {str(cp.get("net") or "") for cp in connected_pins if cp.get("net")}
                if len(cpins) == 2 or (kind == "SWITCH" and len(unique_nets) == 1):
                    seen_floating_des.add(des)
                    unconn_nums = ",".join(str(cp.get("pin_num") or "?") for cp in unconnected_pins)
                    issues.append(
                        {
                            "code": "FLOATING_COMPONENT_TERMINAL",
                            "severity": "warning",
                            "message": f"外设器件 {_component_label(comp)} 一端连接至 {net}，另一端（引脚 {unconn_nums}）悬空未接回路",
                            "targets": [des, net],
                        }
                    )

    # 4b. 学生/新手打板防翻车离线体检规则（保守阈值、低误报优先）
    mech_hole_des: set[str] = set()
    for sch in parsed_project.get("schematics") or []:
        syms = sch.get("embedded_symbols") or {}
        for comp in sch.get("components") or []:
            des = str(comp.get("designator") or "").strip()
            if not des:
                continue
            sym = syms.get(comp.get("symbol_uuid") or "")
            if _is_mechanical_mounting_hole(comp, sym if isinstance(sym, dict) and sym else None):
                mech_hole_des.add(des)

    grouped_comps_diag: dict[str, dict[str, Any]] = {}
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        bucket = grouped_comps_diag.get(des)
        if bucket is None:
            grouped_comps_diag[des] = {
                "designator": des,
                "name": str(comp.get("name") or "").strip(),
                "footprint": str(comp.get("footprint") or "").strip(),
                "attributes": dict(comp.get("attributes") or {}),
                "pins": list(comp.get("pins") or []),
            }
        else:
            if not bucket["name"] and comp.get("name"):
                bucket["name"] = str(comp.get("name") or "").strip()
            if not bucket["footprint"] and comp.get("footprint"):
                bucket["footprint"] = str(comp.get("footprint") or "").strip()
            for ak, av in (comp.get("attributes") or {}).items():
                if ak not in bucket["attributes"] or not bucket["attributes"][ak]:
                    bucket["attributes"][ak] = av
            bucket["pins"].extend(comp.get("pins") or [])

    for entry in grouped_comps_diag.values():
        entry["kind"] = _classify_component_kind(entry)
        des = entry["designator"]
        if len(seen_designators.get(des.upper(), ())) > 1:
            pin_nets: dict[str, set[str]] = defaultdict(set)
            for pin in entry["pins"]:
                if pin.get("pin_num") and pin.get("net"):
                    pin_nets[str(pin["pin_num"])].add(pin["net"])
            for num, names in sorted(pin_nets.items()):
                if len(names) > 1:
                    issues.append({
                        "code": "MULTIPART_PIN_CONFLICT", "severity": "error", "targets": [des, *sorted(names)],
                        "message": f"{des}.{num} 在多个单元中接入不同网络 {', '.join(sorted(names))}",
                    })

    mcu_des_str = str((mcu or {}).get("designator") or "").strip()
    mcu_des_upper = mcu_des_str.upper()
    mcu_unconnected_triggered = any(it.get("code") == "MCU_UNCONNECTED_SUSPECT" for it in issues)

    # 规则 1：Type-C 接口缺少 CC1/CC2 下拉电阻或 PD/CC 控制芯片
    for des in sorted(grouped_comps_diag):
        comp = grouped_comps_diag[des]
        if not _is_typec_connector(comp):
            continue
        cc_pins: list[dict[str, Any]] = []
        for p in comp["pins"]:
            psegs = {seg.strip().upper() for seg in re.split(r"[/\\,\s]+", str(p.get("pin_name") or "")) if seg.strip()}
            if psegs & {"CC1", "CC2"}:
                cc_pins.append(p)
        if not cc_pins:
            continue

        def _is_cc_terminated(pin_item: dict[str, Any]) -> bool:
            net_name = str(pin_item.get("net") or "").strip()
            if not net_name or pin_item.get("no_connect"):
                return False
            terminated = False
            for member in (nets.get(net_name) or {}).get("pins") or []:
                mdes = str(member.get("designator") or "").strip()
                if not mdes or mdes.upper() == des.upper():
                    continue
                mcomp = grouped_comps_diag.get(mdes)
                if not mcomp or _is_ignored_reserved_component(mcomp, ""):
                    continue
                if mcomp["kind"] == "IC":
                    return True
                if mcomp["kind"] != "RESISTOR":
                    continue
                other_net, _ = _get_two_pin_other_net(mcomp, net_name, str(member.get("pin_num") or ""))
                if not _is_ground_net(other_net):
                    continue
                value = mcomp["attributes"].get("Value")
                if value is None or value == "":
                    value = mcomp["name"]
                ohms = _parse_resistance_ohms(value)
                if ohms is not None and not 4700.0 <= ohms <= 5600.0:
                    bad_cc_values[mdes] = f"{pin_item.get('pin_name')} {mdes} ({value})"
                terminated = True
            return terminated

        bad_cc_values: dict[str, str] = {}
        missing_cc = [cp for cp in cc_pins if not _is_cc_terminated(cp)]
        if bad_cc_values:
            issues.append({
                "code": "TYPEC_CC_PULLDOWN_VALUE",
                "severity": "warning",
                "message": f"Type-C {des} {', '.join(bad_cc_values.values())} \u4e0b\u62c9\u963b\u503c\u5f02\u5e38\uff0c\u8bf7\u6838\u5bf9\u662f\u5426\u4e3a 5.1k\u03a9\u3002",
                "targets": [des, *bad_cc_values],
            })
        if missing_cc:
            cc_names = sorted({str(cp.get("pin_name") or "CC").strip() for cp in missing_cc})
            cc_nets = sorted(
                {cp["net"] for cp in missing_cc if cp.get("net") and not nets.get(cp["net"], {}).get("auto")}
            )
            issues.append(
                {
                    "code": "TYPEC_CC_MISSING_PULLDOWN",
                    "severity": "warning",
                    "message": (
                        f"Type-C 接口 {_component_label(comp)} 的 {'/'.join(cc_names)} 引脚未检测到下拉电阻或 PD/CC 控制芯片："
                        f"使用双头 Type-C 线时可能无法触发 5V 供电，建议为 {'/'.join(cc_names)} 分别串接 5.1kΩ 电阻到地"
                    ),
                    "targets": [des, *cc_nets[:2]],
                }
            )

    # 规则 2：多脚 IC/功能模块电源或地脚悬空且未标 NC（仅在完整电源上下文中将主控核心供电/地脚设 error 阻断，其余保守降级为 warning）
    gnd_pin_total = sum(len(n.get("pins") or []) for n_name, n in nets.items() if _is_ground_net(n_name))
    pwr_pin_total = sum(len(n.get("pins") or []) for n_name, n in nets.items() if _is_power_rail_net(n_name))

    for des in sorted(grouped_comps_diag):
        comp = grouped_comps_diag[des]
        pins = comp["pins"]
        if len(pins) < 6 or des in mech_hole_des:
            continue
        des_u = des.upper()
        if comp["kind"] == "CONNECTOR" or des_u.startswith(("J", "P", "CN", "CON", "HDR", "USB")):
            continue
        if re.match(r"^H\d+$", des_u) and comp["kind"] != "IC":
            continue
        attrs = comp.get("attributes") or {}
        comp_text = " ".join(
            str(x or "")
            for x in (comp.get("name"), comp.get("footprint"), _parse_device_name_json(attrs.get("DeviceName")))
        ).upper()
        if any(tok in comp_text for tok in _CONNECTOR_NAME_TOKENS):
            continue
        if _is_ignored_reserved_component(comp, ""):
            continue
        is_mcu_comp = bool(mcu_des_upper and des_u == mcu_des_upper)
        if is_mcu_comp and mcu_unconnected_triggered:
            continue

        bad_pwr_pins: list[tuple[str, str, bool]] = []
        for p in pins:
            if p.get("net") is not None or p.get("no_connect"):
                continue
            pname = str(p.get("pin_name") or "").strip()
            is_pwr, is_core = _is_strict_power_or_gnd_pin(pname)
            if is_pwr:
                bad_pwr_pins.append((str(p.get("pin_num") or "?"), pname, is_core))

        if bad_pwr_pins:
            has_core = any(item[2] for item in bad_pwr_pins)
            has_board_power_context = (gnd_pin_total >= 1 and pwr_pin_total >= 1) or (
                len(pins) >= 16 and (gnd_pin_total >= 1 or pwr_pin_total >= 1)
            )
            sev = "error" if (is_mcu_comp and has_core and has_board_power_context) else "warning"
            pin_list_str = "、".join(f"{pnum}({pname})" for pnum, pname, _ in bad_pwr_pins[:6])
            extra_cnt = f" 等共 {len(bad_pwr_pins)} 脚" if len(bad_pwr_pins) > 6 else ""
            issues.append(
                {
                    "code": "IC_POWER_PIN_UNCONNECTED",
                    "severity": sev,
                    "message": (
                        f"{'主控芯片' if is_mcu_comp else '多脚芯片/模块'} {_component_label(comp)} "
                        f"存在未连线且未标 NC 的供电/地脚：{pin_list_str}{extra_cnt}，可能导致芯片无法上电或虚连烧毁"
                    ),
                    "targets": [des],
                }
            )

    # 规则 2 补充：全板高比例引脚孤立悬空 / 电源或地网络极度空虚风险检测
    if not mcu_unconnected_triggered:
        non_mech_pins = sum(len(c["pins"]) for d, c in grouped_comps_diag.items() if d not in mech_hole_des)
        nc_total = len(topology.get("no_connect_pins") or [])
        unc_total = len(topology.get("unconnected_pins") or [])
        eff_total = max(1, non_mech_pins - nc_total)
        unc_ratio = unc_total / eff_total
        has_six_pin_ic = any(c["kind"] == "IC" and len(c["pins"]) >= 6 for c in grouped_comps_diag.values())
        if (eff_total >= 30 and unc_ratio >= 0.60) or (
            has_six_pin_ic and eff_total >= 20 and unc_ratio >= 0.50 and (gnd_pin_total <= 1 or pwr_pin_total <= 1)
        ):
            issues.append(
                {
                    "code": "IC_POWER_PIN_UNCONNECTED",
                    "severity": "warning",
                    "message": (
                        f"全板有效引脚孤立悬空比例偏高（{unc_total}/{eff_total}，{unc_ratio * 100:.0f}% 未连且未标 NC；"
                        f"接地引脚 {gnd_pin_total} 处 / 供电轨引脚 {pwr_pin_total} 处），请核实是否存在大面积导线未贴合引脚或供电/地网络虚连"
                    ),
                    "targets": [mcu_des_str] if mcu_des_str else [],
                }
            )

    # 规则 3：同一主控芯片两个不同编号的普通信号 IO 脚直接短接在同一网络
    if mcu:
        sig_net_to_pins: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for p in mcu.get("pins") or []:
            net = str(p.get("net") or "").strip()
            pname = str(p.get("pin_name") or "").strip()
            pnum = str(p.get("pin_num") or "").strip()
            if not net or not pnum or p.get("no_connect") or p.get("role") == "POWER":
                continue
            if _is_ground_net(net) or _is_power_rail_net(net) or _is_ground_net(pname) or _is_power_rail_net(pname):
                continue
            if "VREF" in net.upper() or "VREF" in pname.upper():
                continue
            if pname.upper() in {"NC", "DNC"} or net.upper() in {"NC", "DNC"}:
                continue
            sig_net_to_pins[net].append((pnum, pname))

        for net in sorted(sig_net_to_pins):
            seen_pnums: dict[str, str] = {}
            for pnum, pname in sig_net_to_pins[net]:
                seen_pnums.setdefault(pnum, pname)
            if len(seen_pnums) >= 2 and len({pn.upper() for pn in seen_pnums.values() if pn}) >= 2:
                pin_pair_str = " / ".join(f"{pn}({pnum})" for pnum, pn in list(seen_pnums.items())[:4])
                issues.append(
                    {
                        "code": "MCU_IO_SHORT_SUSPECT",
                        "severity": "warning",
                        "message": (
                            f"主控 {mcu_des_str} 的信号引脚（{pin_pair_str}）直接短接在同一网络 {net} 上："
                            "同一芯片两个信号引脚被直接短接，程序输出不同电平时可能烧毁端口，请核实是否为有意并联"
                        ),
                        "targets": [mcu_des_str, net],
                    }
                )

    # 规则 4：多负载显式供电轨缺少跨接至 GND 的去耦电容
    for net_name, net_entry in sorted(nets.items()):
        if net_entry.get("auto") or not _is_power_rail_net(net_name) or _is_ground_net(net_name):
            continue
        rail_pins = net_entry.get("pins") or []
        rail_pin_count = len(rail_pins)
        decoupling_caps: set[str] = set()
        active_loads: set[str] = set()
        passive_only = True
        for mp in rail_pins:
            mdes = str(mp.get("designator") or "").strip()
            if not mdes or mdes not in grouped_comps_diag:
                passive_only = False
                continue
            mc = grouped_comps_diag[mdes]
            # 仅由接插件、开关和无源支路形成的扇出不按引脚数推断有源负载。
            if mc["kind"] not in {"CONNECTOR", "SWITCH"} and not (
                mc["kind"] in {"RESISTOR", "DIODE"} and len(mc["pins"]) == 2
            ):
                passive_only = False
            if mc["kind"] in {"IC", "LED"}:
                active_loads.add(mdes)
            if not _is_ignored_reserved_component(mc, "") and _is_decoupling_capacitor(mc):
                other_nets = {str(p.get("net") or "") for p in mc["pins"] if p.get("net") and p.get("net") != net_name}
                if any(_is_ground_net(on) for on in other_nets):
                    decoupling_caps.add(mdes)
        if not passive_only and not decoupling_caps and (rail_pin_count >= 10 or len(active_loads) >= 3):
            issues.append(
                {
                    "code": "POWER_RAIL_NO_DECOUPLING",
                    "severity": "warning",
                    "message": (
                        f"显式供电轨 {net_name} 负载较多（{rail_pin_count} 个器件引脚 / {len(active_loads)} 颗 IC 或灯珠）"
                        "但未检测到跨接至 GND 的去耦/滤波电容，建议补充 100nF/10uF 电容提升稳定性"
                    ),
                    "targets": [net_name, *sorted(active_loads)[:4]],
                }
            )

    if pcb_consistency and pcb_consistency.get("checked") and not pcb_consistency.get("ok"):
        targets: list[str] = []
        for des in (pcb_consistency.get("only_in_schematic") or [])[:5]:
            targets.append(des)
        for des in (pcb_consistency.get("only_in_pcb") or [])[:5]:
            if des not in targets:
                targets.append(des)
        for mm in (pcb_consistency.get("mismatches") or [])[:5]:
            des = str(mm.get("designator") or "")
            if des and des not in targets:
                targets.append(des)
        issues.append(
            {
                "code": "PCB_NET_MISMATCH",
                "severity": "warning",
                "message": str(pcb_consistency.get("summary_zh") or "原理图与 PCB 焊盘网络存在不一致"),
                "targets": targets,
            }
        )

    issues.extend(check_schematic_layout(parsed_project))
    return {
        "issue_count": len(issues),
        "issues": issues,
        "part_class_summary": dict(part_class_counts),
    }
