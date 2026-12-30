"""汇总工程拓扑、PCB 一致性、布局预览与通电审查结果。"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.epro2_loader import _load_json

from .interface_rules import run_interface_checks
from .diagnostics_rules import _is_mechanical_mounting_hole, run_schematic_diagnostics
from .mcu_classifier import extract_mcu_pinmap, list_mcu_candidates
from .netlist_builder import _component_value, build_project_topology
from .polarity_analyzer import _classify_component_kind, _is_ignored_reserved_component
from .signal_rules import _is_buzzer_or_speaker, _is_ground_net, _is_power_rail_net, _pin_number_key

PCB_MISMATCH_DISPLAY_LIMIT = 10


def _check_pcb_net_consistency(
    parsed_project: dict[str, Any],
    topology: dict[str, Any],
) -> dict[str, Any] | None:
    """对比离线原理图拓扑与 PCB 焊盘 PAD_NET 网络分配一致性（不替代原生走线/铜皮 DRC）。"""
    pcbs = parsed_project.get("pcbs") or []
    if not pcbs:
        return None

    pcb_all_designators: set[str] = set()
    pcb_pads_by_des: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))

    for pcb in pcbs:
        pcb_id_to_des: dict[str, str] = {}
        for comp in pcb.get("components") or []:
            des = str(comp.get("designator") or "").strip()
            cid = str(comp.get("id") or "").strip()
            if des and cid:
                pcb_id_to_des[cid] = des
                pcb_all_designators.add(des)

        for rec in (pcb.get("records") or {}).values():
            if rec.get("type") != "PAD_NET":
                continue
            raw_id = rec.get("id")
            if isinstance(raw_id, str) and raw_id.startswith("["):
                try:
                    raw_id = _load_json(raw_id)
                except ValueError:
                    raw_id = None
            if not isinstance(raw_id, list) or len(raw_id) < 3:
                continue
            cid = str(raw_id[1])
            pad_num = str(raw_id[2]).strip()
            pad_net = str((rec.get("data") or {}).get("padNet") or "").strip()
            des = pcb_id_to_des.get(cid)
            if des and pad_num:
                pcb_pads_by_des[des][pad_num].add(pad_net)

    if not pcb_pads_by_des:
        return {
            "checked": False,
            "ok": True,
            "summary_zh": "PCB 文档不含 PAD_NET 焊盘网络记录，已跳过焊盘一致性比对",
        }

    sch_nets = topology.get("nets") or {}
    pin_conflicts: dict[tuple[str, str], set[str]] = defaultdict(set)
    sch_pins_by_des: dict[str, dict[str, tuple[str, bool, tuple[str, ...]]]] = defaultdict(dict)
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        for pin in comp.get("pins") or []:
            pnum = str(pin.get("pin_num") or "").strip()
            if not pnum:
                continue
            net = str(pin.get("net") or "").strip()
            net_entry = sch_nets.get(net) or {} if net else {}
            is_auto = bool(net_entry.get("auto")) if net else False
            aliases_tuple = tuple(net_entry.get("aliases") or ([net] if net else []))
            previous = sch_pins_by_des[des].get(pnum)
            if previous and previous[0]:
                if net and net != previous[0]:
                    pin_conflicts[des, pnum].update((previous[0], net))
                continue
            sch_pins_by_des[des][pnum] = (net, is_auto, aliases_tuple)

    mech_hole_designators: set[str] = set()
    for sch in parsed_project.get("schematics") or []:
        syms = sch.get("embedded_symbols") or {}
        for comp in sch.get("components") or []:
            des = str(comp.get("designator") or "").strip()
            if not des:
                continue
            sym = syms.get(comp.get("symbol_uuid") or "")
            if _is_mechanical_mounting_hole(comp, sym if isinstance(sym, dict) and sym else None):
                mech_hole_designators.add(des)

    unwired_mech_holes = {
        des
        for des in mech_hole_designators
        if all(not snet for snet, _, _ in sch_pins_by_des.get(des, {}).values())
    }

    sch_des = set(sch_pins_by_des.keys())
    pcb_des_with_pads = set(pcb_pads_by_des.keys())
    pcb_non_electrical = sorted(pcb_all_designators - pcb_des_with_pads)
    only_in_sch = sorted((sch_des - pcb_des_with_pads) - unwired_mech_holes)
    only_in_pcb = sorted(pcb_des_with_pads - sch_des)

    checked_pins = 0
    matched_pins = 0
    mismatches: list[dict[str, Any]] = []
    auto_net_pcb_groups: dict[str, set[str]] = defaultdict(set)
    short_net_pcb_groups: dict[str, set[str]] = defaultdict(set)
    pcb_net_sch_groups: dict[str, set[str]] = defaultdict(set)

    for des in sorted(sch_des & pcb_des_with_pads):
        sp = sch_pins_by_des[des]
        pp = pcb_pads_by_des[des]
        for pnum in sorted(sp, key=_pin_number_key):
            snet, is_auto, aliases_tuple = sp[pnum]
            if (des, pnum) in pin_conflicts:
                checked_pins += 1
                mismatches.append({
                    "designator": des, "pin_num": pnum,
                    "schematic_net": ",".join(sorted(pin_conflicts[des, pnum])),
                    "pcb_net": ",".join(sorted(pp.get(pnum, ()))) or None,
                    "reason": "原理图同一脚号对应多个不同网络",
                })
                continue
            if pnum not in pp:
                if snet:
                    checked_pins += 1
                    mismatches.append(
                        {
                            "designator": des,
                            "pin_num": pnum,
                            "schematic_net": snet,
                            "pcb_net": None,
                            "reason": "PCB 缺少对应编号焊盘",
                        }
                    )
                continue

            checked_pins += 1
            pnets = {n for n in pp[pnum] if n}
            if snet:
                identity = f"AUTO:{snet}" if is_auto else f"NAMED:{snet}"
                for pcb_net in pnets:
                    pcb_net_sch_groups[pcb_net].add(identity)
            if not snet:
                if pnets:
                    mismatches.append(
                        {
                            "designator": des,
                            "pin_num": pnum,
                            "schematic_net": "<未连接>",
                            "pcb_net": ",".join(sorted(pnets)),
                            "reason": "原理图未连但 PCB 焊盘挂有网络",
                        }
                    )
                else:
                    matched_pins += 1
            elif is_auto:
                if not pnets:
                    mismatches.append(
                        {
                            "designator": des,
                            "pin_num": pnum,
                            "schematic_net": snet,
                            "pcb_net": "<未连接>",
                            "reason": "原理图匿名网络在 PCB 焊盘未分配网络",
                        }
                    )
                else:
                    auto_net_pcb_groups[snet].update(pnets)
                    matched_pins += 1
            else:
                alias_set = set(aliases_tuple) if aliases_tuple else {snet}
                hit_nets = pnets & alias_set
                if hit_nets and pnets <= alias_set:
                    matched_pins += 1
                    if len(alias_set) > 1:
                        short_net_pcb_groups[snet].update(hit_nets)
                else:
                    mismatches.append(
                        {
                            "designator": des,
                            "pin_num": pnum,
                            "schematic_net": snet,
                            "pcb_net": ",".join(sorted(pnets)) or "<未连接>",
                            "reason": "原理图与 PCB 焊盘网络名不一致",
                        }
                    )

    for auto_net, pcb_net_set in sorted(auto_net_pcb_groups.items()):
        if len(pcb_net_set) > 1:
            mismatches.append(
                {
                    "designator": "*",
                    "pin_num": "*",
                    "schematic_net": auto_net,
                    "pcb_net": ",".join(sorted(pcb_net_set)),
                    "reason": "同一原理图匿名网络在 PCB 上映射到多个不同网络名",
                }
            )

    for short_net, pcb_net_set in sorted(short_net_pcb_groups.items()):
        if len(pcb_net_set) > 1:
            mismatches.append(
                {
                    "designator": "*",
                    "pin_num": "*",
                    "schematic_net": short_net,
                    "pcb_net": ",".join(sorted(pcb_net_set)),
                    "reason": "同一原理图短接等效网络在 PCB 上映射到多个不同网络名",
                }
            )

    for pcb_net, identities in sorted(pcb_net_sch_groups.items()):
        if len(identities) > 1:
            mismatches.append(
                {
                    "designator": "*",
                    "pin_num": "*",
                    "schematic_net": ",".join(sorted(identities)),
                    "pcb_net": pcb_net,
                    "reason": "同一 PCB 网络在原理图对应多个独立网络（疑似错误合并）",
                }
            )

    shown_mismatches = mismatches[:PCB_MISMATCH_DISPLAY_LIMIT]
    truncated = len(mismatches) > len(shown_mismatches)
    ok = not only_in_sch and not only_in_pcb and not mismatches
    if ok:
        extra = f"，另含无电气焊盘图形件 {', '.join(pcb_non_electrical[:6])}" if pcb_non_electrical else ""
        summary_zh = (
            f"原理图与 PCB 焊盘网络一致（{len(sch_des)} 器件 / {matched_pins} 引脚匹配{extra}；"
            "仍需原生 ERC/DRC 核验走线与铜皮）"
        )
    else:
        note = f"（已截断，展示前 {len(shown_mismatches)} 处）" if truncated else ""
        summary_zh = (
            f"原理图与 PCB 焊盘存在差异（仅原理图 {len(only_in_sch)} 件、仅 PCB {len(only_in_pcb)} 件、"
            f"引脚网络不匹配 {len(mismatches)} 处{note}）"
        )

    return {
        "checked": True,
        "ok": ok,
        "schematic_components": len(sch_des),
        "pcb_electrical_components": len(pcb_des_with_pads),
        "pcb_non_electrical_components": pcb_non_electrical,
        "checked_pins": checked_pins,
        "matched_pins": matched_pins,
        "mismatch_count": len(mismatches),
        "mismatches_total": len(mismatches),
        "mismatches_shown": len(shown_mismatches),
        "mismatches_truncated": truncated,
        "only_in_schematic": only_in_sch[:20],
        "only_in_pcb": only_in_pcb[:20],
        "mismatches": shown_mismatches,
        "summary_zh": summary_zh,
    }


def _detect_pcb_layers(parsed: dict[str, Any]) -> int | None:
    """从已解析 PCB 文档中推断已启用的真实铜层数（过滤 use=False 预留内层与非铜层）。"""
    pcbs = parsed.get("pcbs") or []
    if not pcbs:
        return None
    copper_layers = 0
    for pcb in pcbs:
        records = pcb.get("records") or {}
        for key, rec in records.items():
            if not key.startswith("LAYER:"):
                continue
            data = rec.get("data") or {}
            if data.get("use") is False:
                continue
            layer_type = str(data.get("layerType") or data.get("type") or "").strip().upper()
            layer_name = str(data.get("layerName") or data.get("name") or "").strip().upper()
            is_copper = (
                layer_type in {"TOP", "BOTTOM", "SIGNAL", "PLANE", "INNER", "COPPER"}
                or layer_name in {"TOP", "TOP LAYER", "BOTTOM", "BOTTOM LAYER"}
                or layer_name.startswith("INNER")
            )
            if is_copper:
                copper_layers += 1
        if copper_layers > 0:
            return copper_layers
    return 2


def _build_layout_preview(
    parsed: dict[str, Any],
    topology: dict[str, Any],
    mcu: dict[str, Any] | None,
) -> dict[str, Any]:
    """提取真实器件 (X, Y) 坐标、引脚包围盒、导线归属与小板网表连通，供工作台 SVG 定位预览使用。"""
    mcu_des = str((mcu or {}).get("designator") or "").strip().upper()
    nets_map = topology.get("nets") or {}

    # 1. 从真实 topology["nets"] 收集精确坐标点的引脚归属与器件引脚包围盒
    pt_to_pin: dict[tuple[str, float, float], dict[str, Any]] = {}
    comp_pin_pts: dict[str, list[tuple[float, float]]] = {}
    net_is_power: dict[str, bool] = {}

    for net_name, net_info in nets_map.items():
        if not isinstance(net_info, dict):
            continue
        is_pwr = bool(net_info.get("is_global_power"))
        net_is_power[str(net_name)] = is_pwr
        for pin in net_info.get("pins") or []:
            des = str(pin.get("designator") or "").strip()
            px_raw = pin.get("x")
            py_raw = pin.get("y")
            if not des or px_raw is None or py_raw is None:
                continue
            px = round(float(px_raw), 2)
            py = round(float(py_raw), 2)
            comp_pin_pts.setdefault(des, []).append((px, py))
            scope = str(pin.get("comp_id") or "").partition(":")[0]
            pt_to_pin.setdefault(
                (scope, px, py),
                {
                    "designator": des,
                    "pin_num": str(pin.get("pin_num") or ""),
                    "pin_name": str(pin.get("pin_name") or ""),
                    "net": str(net_name),
                    "is_global_power": is_pwr,
                },
            )

    seen_des: set[str] = set()
    comp_items: list[dict[str, Any]] = []
    xs: list[float] = []
    ys: list[float] = []

    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des or des in seen_des:
            continue
        seen_des.add(des)
        cx = round(float(comp.get("x") or 0.0), 2)
        cy = round(float(comp.get("y") or 0.0), 2)
        xs.append(cx)
        ys.append(cy)
        item: dict[str, Any] = {
            "designator": des,
            "name": comp.get("name") or "",
            "footprint": comp.get("footprint") or "",
            "part_class": comp.get("part_class") or "",
            "x": cx,
            "y": cy,
            "sheet": comp.get("sheet") or "",
            "is_mcu": bool(mcu_des and des.upper() == mcu_des),
        }
        p_pts = comp_pin_pts.get(des) or []
        if p_pts:
            pxs = [pt[0] for pt in p_pts]
            pys = [pt[1] for pt in p_pts]
            xs.extend(pxs)
            ys.extend(pys)
            item["pin_bounds"] = {
                "min_x": round(min(pxs), 2),
                "max_x": round(max(pxs), 2),
                "min_y": round(min(pys), 2),
                "max_y": round(max(pys), 2),
            }
        comp_items.append(item)

    wire_items: list[dict[str, Any]] = []
    wired_pairs: set[tuple[str, frozenset[str]]] = set()
    for sheet_idx, sch in enumerate(parsed.get("schematics") or []):
        sheet_title = sch.get("title") or sch.get("schematic") or ""
        for seg in sch.get("wire_segments") or []:
            x1 = round(float(seg.get("start_x") or 0.0), 2)
            y1 = round(float(seg.get("start_y") or 0.0), 2)
            x2 = round(float(seg.get("end_x") or 0.0), 2)
            y2 = round(float(seg.get("end_y") or 0.0), 2)
            xs.extend([x1, x2])
            ys.extend([y1, y2])
            wire_net = str(seg.get("net") or "")
            p1 = pt_to_pin.get((f"s{sheet_idx}", x1, y1))
            p2 = pt_to_pin.get((f"s{sheet_idx}", x2, y2))
            from_part = p1["designator"] if p1 else ""
            to_part = p2["designator"] if p2 else ""
            is_pwr = bool(
                net_is_power.get(wire_net)
                or (p1 and p1.get("is_global_power"))
                or (p2 and p2.get("is_global_power"))
            )
            w_item: dict[str, Any] = {
                "net": wire_net,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "sheet": sheet_title,
                "is_power": is_pwr,
            }
            if from_part:
                w_item["from_part"] = from_part
            if to_part:
                w_item["to_part"] = to_part
            if wire_net and from_part and to_part and from_part != to_part:
                wired_pairs.add((wire_net, frozenset({from_part, to_part})))
            wire_items.append(w_item)
            if len(wire_items) >= 400:
                break
        if len(wire_items) >= 400:
            break

    # 2. 仅针对稀疏小板（<= 24 器件）补齐由真实网表网络标号连通但无直接实体导线的边
    net_links: list[dict[str, Any]] = []
    if len(comp_items) <= 24:
        mcu_exact = next((c["designator"] for c in comp_items if c["is_mcu"]), "")
        for net_name, net_info in nets_map.items():
            if not isinstance(net_info, dict):
                continue
            is_pwr = bool(net_info.get("is_global_power"))
            by_des: dict[str, tuple[float, float]] = {}
            for pin in net_info.get("pins") or []:
                des = str(pin.get("designator") or "").strip()
                if not des or des not in seen_des:
                    continue
                if des not in by_des and pin.get("x") is not None and pin.get("y") is not None:
                    by_des[des] = (round(float(pin["x"]), 2), round(float(pin["y"]), 2))
            if len(by_des) < 2:
                continue
            if is_pwr and len(by_des) > 6:
                continue

            ordered = sorted(by_des.keys())
            pairs: list[tuple[str, str]] = []
            if mcu_exact and mcu_exact in by_des:
                for other in ordered:
                    if other != mcu_exact:
                        pairs.append((mcu_exact, other))
            else:
                for idx in range(len(ordered) - 1):
                    pairs.append((ordered[idx], ordered[idx + 1]))

            for a_des, b_des in pairs:
                pair_key = (str(net_name), frozenset({a_des, b_des}))
                if pair_key in wired_pairs:
                    continue
                wired_pairs.add(pair_key)
                ax, ay = by_des[a_des]
                bx, by = by_des[b_des]
                net_links.append(
                    {
                        "net": str(net_name),
                        "from_part": a_des,
                        "to_part": b_des,
                        "from_x": ax,
                        "from_y": ay,
                        "to_x": bx,
                        "to_y": by,
                        "is_power": is_pwr,
                    }
                )

    bounds = {
        "min_x": min(xs) if xs else 0.0,
        "max_x": max(xs) if xs else 100.0,
        "min_y": min(ys) if ys else 0.0,
        "max_y": max(ys) if ys else 100.0,
    }
    return {
        "components": comp_items,
        "wires": wire_items,
        "net_links": net_links,
        "bounds": bounds,
    }


_POWER_IC_NAME_RE = re.compile(
    r"(?:LDO|VREG|REGULATOR|BUCK|BOOST|DCDC|DC-DC|PMIC|ME6211|AMS1117|AP2112|SY80\d+|XC6206|LM2596|TPS\d+|MP1584|RT9013|HT7333|TLV\d+)",
    re.IGNORECASE,
)
_FUSE_NAME_RE = re.compile(r"(?:FUSE|PTC|ASMD\d+|POLY|PPTC|MF-MSMF)", re.IGNORECASE)


def _build_review_summaries(
    topology: dict[str, Any],
    mcu: dict[str, Any] | None,
) -> dict[str, Any]:
    """构建完整 analyze --json 所需的非空器件清单、关键器件与供电摘要。"""
    grouped: dict[str, dict[str, Any]] = {}
    for comp in (topology.get("components") or {}).values():
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        attrs = comp.get("attributes") or {}
        extra_desc = " ".join(
            str(attrs.get(k) or "").strip() for k in ("Description", "LCSC Part Name") if attrs.get(k)
        )
        entry = grouped.get(des)
        if entry is None:
            grouped[des] = {
                "designator": des,
                "name": str(comp.get("name") or "").strip(),
                "footprint": str(comp.get("footprint") or "").strip(),
                "value": _component_value(comp),
                "lcsc_id": str(comp.get("lcsc_id") or "").strip(),
                "part_class": str(comp.get("part_class") or "").strip(),
                "sheet": str(comp.get("sheet") or "").strip(),
                "kind": _classify_component_kind(comp),
                "reserved": _is_ignored_reserved_component(comp, ""),
                "extra_desc": extra_desc,
                "pins": list(comp.get("pins") or []),
            }
        else:
            for field in ("name", "value", "footprint", "lcsc_id", "part_class", "sheet"):
                candidate = _component_value(comp) if field == "value" else comp.get(field)
                if not entry[field] and candidate:
                    entry[field] = str(candidate).strip()
            if extra_desc and extra_desc not in entry["extra_desc"]:
                entry["extra_desc"] = f"{entry['extra_desc']} {extra_desc}".strip()
            entry["pins"].extend(comp.get("pins") or [])

    mcu_des = str((mcu or {}).get("designator") or "").strip().upper()
    components_list: list[dict[str, Any]] = []
    led_count = sum(1 for item in grouped.values() if item["kind"] == "LED")

    for des in sorted(grouped):
        item = grouped[des]
        pins = item["pins"]
        nets = sorted({str(p.get("net")) for p in pins if p.get("net")})
        supply_rails = [n for n in nets if _is_power_rail_net(n)]
        connected_pins = sum(1 for p in pins if p.get("net") is not None)
        components_list.append(
            {
                "designator": des,
                "name": item["name"],
                "footprint": item["footprint"],
                "value": item["value"],
                "lcsc_id": item["lcsc_id"],
                "part_class": item["part_class"],
                "kind": item["kind"],
                **({"reserved": True} if item["reserved"] else {}),
                "pin_count": len(pins),
                "connected_pin_count": connected_pins,
                "nets": nets,
                "supply_rails": supply_rails,
                "sheet": item["sheet"],
            }
        )

    key_components: list[dict[str, Any]] = []
    power_components: list[dict[str, Any]] = []
    decoupling_by_rail: dict[str, int] = defaultdict(int)
    decoupling_total = 0

    for comp in components_list:
        des = comp["designator"]
        des_u = des.upper()
        name_u = comp["name"].upper()
        kind = comp["kind"]
        nets = comp["nets"]
        rails = comp["supply_rails"]
        has_gnd = any(_is_ground_net(n) for n in nets)

        is_fuse = (
            (des_u.startswith(("F", "PTC")) and not des_u.startswith("FB"))
            or _FUSE_NAME_RE.search(name_u) is not None
        )
        is_buzzer = _is_buzzer_or_speaker(des, comp["name"], grouped[des].get("extra_desc", ""))
        is_crystal = (not is_buzzer) and (
            des_u.startswith(("Y", "X", "XTAL")) or any(k in name_u for k in ("MHZ", "KHZ", "XTAL", "CRYSTAL"))
        )
        is_transistor = des_u.startswith(("Q", "VT", "MOS"))
        is_power_ic = kind == "IC" and (
            _POWER_IC_NAME_RE.search(name_u) is not None or (len(rails) >= 2 and des_u != mcu_des)
        )

        if kind == "CAPACITOR" and rails and has_gnd and not grouped[des]["reserved"]:
            decoupling_total += 1
            for r in rails:
                decoupling_by_rail[r] += 1

        category = None
        if des_u == mcu_des:
            category = "MCU"
        elif is_power_ic:
            category = "POWER_REGULATOR"
        elif is_fuse:
            category = "FUSE_PROTECTION"
        elif is_buzzer:
            category = "BUZZER"
        elif kind == "IC":
            category = "IC"
        elif kind == "CONNECTOR":
            category = "CONNECTOR"
        elif is_crystal:
            category = "CRYSTAL"
        elif kind == "SWITCH":
            category = "SWITCH"
        elif kind == "DIODE":
            category = "DIODE"
        elif is_transistor:
            category = "TRANSISTOR"
        elif kind == "LED" and led_count <= 16:
            category = "LED"

        if category is not None:
            key_components.append(
                {
                    "designator": des,
                    "name": comp["name"],
                    "footprint": comp["footprint"],
                    "lcsc_id": comp["lcsc_id"],
                    "part_class": comp["part_class"],
                    "category": category,
                    "pin_count": comp["pin_count"],
                    "nets": nets,
                    "supply_rails": rails,
                }
            )

        power_role = None
        if is_power_ic:
            power_role = "regulator_or_converter"
        elif is_fuse:
            power_role = "fuse_or_protection"
        elif kind == "CONNECTOR" and rails:
            power_role = "power_connector"
        elif kind in {"DIODE", "OTHER"} and is_transistor and rails:
            power_role = "power_switch_or_protection"
        elif kind == "DIODE" and rails:
            power_role = "power_diode_or_tvs"

        if power_role is not None:
            power_components.append(
                {
                    "designator": des,
                    "name": comp["name"],
                    "footprint": comp["footprint"],
                    "lcsc_id": comp["lcsc_id"],
                    "role": power_role,
                    "nets": nets,
                }
            )

    power_rails: list[dict[str, Any]] = []
    for net_name, net_entry in sorted((topology.get("nets") or {}).items()):
        if not (_is_power_rail_net(net_name) or _is_ground_net(net_name)):
            continue
        sample_comps = sorted({str(p.get("designator") or "") for p in (net_entry.get("pins") or []) if p.get("designator")})
        power_rails.append(
            {
                "net": net_name,
                "component_count": len(sample_comps),
                "sample_components": sample_comps[:12],
            }
        )

    return {
        "components": components_list,
        "key_components": key_components,
        "power_summary": {
            "power_rails": power_rails,
            "power_components": power_components,
            "decoupling_capacitors": {
                "count": decoupling_total,
                "by_rail": dict(sorted(decoupling_by_rail.items())),
            },
        },
    }


def _build_power_on_review(
    parsed: dict[str, Any],
    topology: dict[str, Any],
    diagnostics: dict[str, Any],
    pcb_consistency: dict[str, Any] | None,
    review_summary: dict[str, Any],
) -> dict[str, Any]:
    """将“草稿可生成”与“硬件可安全通电”解耦，汇总未核验的警告、供电器件与离线边界。"""
    reasons: list[str] = [
        "离线提取仅核验当前图纸网表，不替代原生 ERC/DRC、原厂数据手册核验与电源/热设计签核"
    ]

    parse_warnings = parsed.get("warnings") or []
    if parse_warnings:
        reasons.append(f"存在 {len(parse_warnings)} 条工程解析告警，须先修复源文件后再评估通电")

    issues = diagnostics.get("issues") or []
    error_codes: list[str] = []
    warn_codes: list[str] = []
    diag_targets: set[str] = set()
    for it in issues:
        code = str(it.get("code") or "").strip()
        sev = str(it.get("severity") or "").lower()
        if sev == "error" and code and code not in error_codes:
            error_codes.append(code)
        elif sev == "warning" and code and code not in warn_codes:
            warn_codes.append(code)
        for tgt in it.get("targets") or []:
            tstr = str(tgt).strip()
            if tstr:
                diag_targets.add(tstr)

    if error_codes:
        reasons.append(f"存在 error 级电气冲突（{', '.join(error_codes)}），严禁通电")
    if warn_codes:
        reasons.append(f"存在 warning 级隐患（{', '.join(warn_codes)}），上电前须逐项人工复核")

    health = parsed.get("project_health") or {}
    if health.get("pcb_skipped"):
        reasons.append("缺少 .epcb2 板图，未核验 PCB 焊盘与走线")
    elif isinstance(pcb_consistency, dict) and pcb_consistency.get("checked"):
        if pcb_consistency.get("ok"):
            reasons.append("已核对 PCB 焊盘网络分配，仍须原生 DRC 核验走线与铜皮")
        else:
            reasons.append("原理图与 PCB 焊盘网络存在差异，须先执行设计同步与原生 DRC")

    power_summary = review_summary.get("power_summary") or {}
    power_comps = power_summary.get("power_components") or []
    power_rails = power_summary.get("power_rails") or []
    has_regulator = any(c.get("role") == "regulator_or_converter" for c in power_comps)
    if power_comps:
        reasons.append("首次上电须人工核对供电器件限流、上电时序与防反灌")
    elif power_rails:
        reasons.append("未检测到板载稳压器，请核对外部供电注入点、共地与限流")

    all_des = {
        str(c.get("designator") or "").strip()
        for c in (topology.get("components") or {}).values()
        if str(c.get("designator") or "").strip()
    }
    related: list[str] = []
    seen_rel: set[str] = set()
    for pcomp in power_comps:
        des = str(pcomp.get("designator") or "").strip()
        if des and des not in seen_rel:
            seen_rel.add(des)
            related.append(des)
    for des in sorted(diag_targets & all_des):
        if des not in seen_rel:
            seen_rel.add(des)
            related.append(des)

    return {
        "status": "manual_review_required",
        "reasons": reasons,
        "related_components": related[:12],
    }


def _merge_interface_checks(diagnostics, findings):
    issues = diagnostics["issues"]
    # 旧规则的首个目标分别是网络、连接器位号，其余为辅助定位信息。
    i2c = {i["targets"][0] for i in issues if i["code"] == "I2C_MISSING_PULLUP"}
    cc = {i["targets"][0] for i in issues
          if i["code"] in {"TYPEC_CC_MISSING_PULLDOWN", "TYPEC_CC_PULLDOWN_VALUE"}}
    for issue in findings:
        targets = issue["targets"]
        if issue["code"] == "I2C_PULLUP_MISSING":
            remaining = [net for net in targets if net not in i2c]
            if not remaining:
                continue
            if remaining != targets:
                issue = dict(issue, targets=remaining,
                             message=f"I²C 网络 {'、'.join(remaining)} 未发现接至电源轨的上拉电阻。")
        elif issue["code"] == "USBC_CC_RESISTOR_ISSUE" and targets and targets[0] in cc:
            if not any(word in issue["message"] for word in ("短接", "共用")):
                continue
        issues.append(issue)
    diagnostics["issue_count"] = len(issues)


def analyze_project(
    project_path: str | Path,
    mcu_designator: str | None = None,
    include_layout_preview: bool = True,
    include_review_summary: bool = False,
    board: str | None = None,
) -> dict[str, Any]:
    """对 .eprj3 工程执行端到端解析、网表拓扑提取、MCU 引脚映射与体检。"""
    parsed = parse_eprj3_project(project_path, board=board)
    topology = build_project_topology(parsed)
    mcu = extract_mcu_pinmap(topology, mcu_designator=mcu_designator)
    pcb_consistency = _check_pcb_net_consistency(parsed, topology)
    diagnostics = run_schematic_diagnostics(parsed, topology, mcu=mcu, pcb_consistency=pcb_consistency)
    review = _build_review_summaries(topology, mcu)
    _merge_interface_checks(diagnostics, run_interface_checks(topology["components"], topology["nets"], mcu=mcu))
    power_on_review = _build_power_on_review(parsed, topology, diagnostics, pcb_consistency, review)
    health = parsed.get("project_health") or {}
    result = {
        "evidence_fingerprint": parsed.get("evidence_fingerprint"),
        "parse_coverage": parsed.get("parse_coverage"),
        "project_name": topology["project_name"] or Path(parsed["project_root"]).name,
        "project_root": parsed["project_root"],
        "index_file": parsed.get("index_file"),
        "resolved_from_subdir": bool(parsed.get("resolved_from_subdir")),
        "selected_board": parsed.get("selected_board"),
        "available_boards": parsed.get("available_boards") or [],
        "file_checklist": parsed.get("file_checklist") or [],
        "project_health": health,
        "has_pcb": bool(health.get("has_pcb")),
        "pcb_skipped": bool(health.get("pcb_skipped")),
        "schematic_count": len(parsed.get("schematics") or []),
        "pcb_count": len(parsed.get("pcbs") or []),
        "pcb_layers": _detect_pcb_layers(parsed),
        "pcb_consistency": pcb_consistency,
        "parse_warnings": parsed["warnings"],
        "component_count": len(topology["components"]),
        "net_count": len(topology["nets"]),
        "unconnected_pin_count": len(topology["unconnected_pins"]),
        "no_connect_pin_count": len(topology.get("no_connect_pins") or []),
        "mcu": mcu,
        "mcu_candidates": list_mcu_candidates(topology),
        "diagnostics": diagnostics,
        "power_on_review": power_on_review,
    }
    if include_layout_preview:
        layout_preview = _build_layout_preview(parsed, topology, mcu)
        result["components"] = review["components"]
        result["key_components"] = review["key_components"]
        result["power_summary"] = review["power_summary"]
        result["wires"] = layout_preview["wires"]
        result["bounds"] = layout_preview["bounds"]
        result["layout_preview"] = layout_preview
    elif include_review_summary:
        result["key_components"] = review["key_components"]
        result["power_summary"] = review["power_summary"]
    return result
