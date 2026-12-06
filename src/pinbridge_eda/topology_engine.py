"""确定性原理图网表拓扑恢复、主控引脚映射提取与假连接体检引擎。"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from pinbridge_eda.eprj3_parser import parse_eprj3_project

_EPS = 1e-2
_DIGITS_RE = re.compile(r"\d+")
_MCU_KEYWORDS = (
    "STM32",
    "CH32",
    "ESP32",
    "RP2040",
    "RP2350",
    "STC",
    "ATMEGA",
    "NRF52",
    "GD32",
    "AT32",
    "HK32",
    "LPC",
    "MSP430",
    "PIC1",
    "PIC2",
    "PIC3",
)
# 常见成对总线/差分/方向信号对，避免在拼写相似度检查中被误报为假连接
_PAIRED_TOKEN_SWAPS = {
    frozenset({"TX", "RX"}),
    frozenset({"TXD", "RXD"}),
    frozenset({"DP", "DM"}),
    frozenset({"D+", "D-"}),
    frozenset({"SDA", "SCL"}),
    frozenset({"MOSI", "MISO"}),
    frozenset({"IN", "OUT"}),
    frozenset({"EN", "CS"}),
    frozenset({"P", "N"}),
    frozenset({"L", "R"}),
    frozenset({"A", "B"}),
    frozenset({"H", "L"}),
    frozenset({"X", "Y"}),
}


class _UnionFind:
    """轻量并查集，用于合并导线端点、引脚与同名网络。"""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        if item not in self.parent:
            self.parent[item] = item
            return item
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        curr = item
        while self.parent[curr] != root:
            nxt = self.parent[curr]
            self.parent[curr] = root
            curr = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def _pt_key(x: float, y: float) -> str:
    rx = round(x, 3)
    ry = round(y, 3)
    if abs(rx) < 1e-9:
        rx = 0.0
    if abs(ry) < 1e-9:
        ry = 0.0
    return f"{rx:.3f},{ry:.3f}"


def transform_pin_tip(
    pin_x: float,
    pin_y: float,
    origin_x: float,
    origin_y: float,
    rotation_deg: float = 0.0,
    is_mirror: bool = False,
) -> tuple[float, float]:
    """将符号局部坐标系中的引脚连接点转换为原理图图页绝对坐标。"""
    px = -pin_x if is_mirror else pin_x
    py = pin_y
    deg = rotation_deg % 360.0

    if abs(deg) < 1e-6:
        rx, ry = px, py
    elif abs(deg - 90.0) < 1e-6:
        rx, ry = -py, px
    elif abs(deg - 180.0) < 1e-6:
        rx, ry = -px, -py
    elif abs(deg - 270.0) < 1e-6:
        rx, ry = py, -px
    else:
        rad = math.radians(deg)
        c, s = math.cos(rad), math.sin(rad)
        rx = px * c - py * s
        ry = px * s + py * c

    return round(origin_x + rx, 3), round(origin_y + ry, 3)


def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq < 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_len_sq))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _damerau_levenshtein_le1(a: str, b: str) -> bool:
    """判断两字符串是否仅差 1 次增/删/改或 1 次相邻字符换位。"""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            return j == i + 1 and a[i] == b[j] and a[j] == b[i]
        return False
    # 长度差 1：检查单字符插入/删除
    shorter, longer = (a, b) if la < lb else (b, a)
    i = j = 0
    skipped = False
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        elif not skipped:
            skipped = True
            j += 1
        else:
            return False
    return True


def _is_paired_or_indexed_variant(a: str, b: str) -> bool:
    """过滤如 SCL1/SCL2、ROW0/ROW1、USB_DP/USB_DM 等合法成对或编号差异。"""
    if _DIGITS_RE.sub("#", a) == _DIGITS_RE.sub("#", b):
        return True
    ua, ub = a.upper(), b.upper()
    if len(ua) == len(ub):
        diffs = [i for i in range(len(ua)) if ua[i] != ub[i]]
        if len(diffs) == 1:
            idx = diffs[0]
            if frozenset({ua[idx], ub[idx]}) in _PAIRED_TOKEN_SWAPS:
                return True
            for pair in _PAIRED_TOKEN_SWAPS:
                t1, t2 = tuple(pair)
                if len(t1) == len(t2) and len(t1) >= 2:
                    start = max(0, idx - len(t1) + 1)
                    for pos in range(start, min(idx + 1, len(ua) - len(t1) + 1)):
                        if {ua[pos : pos + len(t1)], ub[pos : pos + len(t2)]} == {t1, t2}:
                            return True
    return False


def extract_sheet_netlist(sheet: dict[str, Any]) -> dict[str, Any]:
    """从单张已解析原理图字典中恢复精确电气网表与悬空引脚。"""
    uf = _UnionFind()
    embedded_symbols = sheet.get("embedded_symbols") or {}
    wire_segments = sheet.get("wire_segments") or []
    floating_labels = sheet.get("floating_net_labels") or []
    net_flag_nodes = sheet.get("net_flag_nodes") or []
    components = sheet.get("components") or []

    point_to_seg_node: dict[str, str] = {}
    root_names: dict[str, str] = {}
    net_to_nodes: dict[str, list[str]] = defaultdict(list)

    # 1. 合并线段端点，记录导线网络名
    for idx, seg in enumerate(wire_segments):
        k1 = _pt_key(float(seg["start_x"]), float(seg["start_y"]))
        k2 = _pt_key(float(seg["end_x"]), float(seg["end_y"]))
        uf.union(k1, k2)
        point_to_seg_node.setdefault(k1, k1)
        point_to_seg_node.setdefault(k2, k2)
        net_name = str(seg.get("net") or "").strip()
        if net_name:
            net_to_nodes[net_name].append(k1)

    # 2. 合并落在导线上的 _NETLABEL_
    for lbl in floating_labels:
        lx, ly = float(lbl["x"]), float(lbl["y"])
        val = str(lbl.get("value") or "").strip()
        if not val:
            continue
        for seg in wire_segments:
            if _point_to_segment_dist(lx, ly, seg["start_x"], seg["start_y"], seg["end_x"], seg["end_y"]) < _EPS:
                k1 = _pt_key(float(seg["start_x"]), float(seg["start_y"]))
                net_to_nodes[val].append(k1)
                break

    # 3. 合并电源/全局端口坐标注入点
    for flag in net_flag_nodes:
        net_name = str(flag.get("net") or "").strip()
        fk = _pt_key(float(flag["x"]), float(flag["y"]))
        if net_name:
            net_to_nodes[net_name].append(fk)

    # 4. 同名网络节点全部并查集合并
    for net_name, nodes in net_to_nodes.items():
        if not nodes:
            continue
        first = nodes[0]
        for node in nodes[1:]:
            uf.union(first, node)
        root_names[uf.find(first)] = net_name

    # 5. 计算所有器件引脚的世界坐标并与导线/同点引脚合并
    resolved_pins: list[dict[str, Any]] = []
    comp_pin_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for comp in components:
        sym = embedded_symbols.get(comp.get("symbol_uuid") or "")
        if not sym:
            continue
        pins_raw = sym.get("pins") or []
        comp_part_id = comp.get("part_id") or ""
        if sym.get("multipart") and comp_part_id:
            filtered = [p for p in pins_raw if p.get("part_id") == comp_part_id]
            if filtered:
                pins_raw = filtered

        for pin in pins_raw:
            wx, wy = transform_pin_tip(
                float(pin["x"]),
                float(pin["y"]),
                float(comp.get("x", 0.0)),
                float(comp.get("y", 0.0)),
                float(comp.get("rotation", 0.0)),
                bool(comp.get("is_mirror", False)),
            )
            pk = _pt_key(wx, wy)
            pin_info = {
                "comp_id": comp["id"],
                "designator": comp.get("designator") or "",
                "comp_name": comp.get("name") or "",
                "pin_num": str(pin.get("num") or ""),
                "pin_name": str(pin.get("name") or ""),
                "pin_type": str(pin.get("pin_type") or "Undefined"),
                "x": wx,
                "y": wy,
                "pt_key": pk,
            }
            resolved_pins.append(pin_info)
            comp_pin_buckets[pk].append(pin_info)

    # 同坐标引脚直接互联
    for pk, bucket in comp_pin_buckets.items():
        if len(bucket) > 1:
            uf.find(pk)

    # 引脚匹配导线端点或线段内部 T 型交点
    for pin_info in resolved_pins:
        pk = pin_info["pt_key"]
        if pk in point_to_seg_node:
            uf.union(pk, point_to_seg_node[pk])
            continue
        px, py = pin_info["x"], pin_info["y"]
        for seg in wire_segments:
            if _point_to_segment_dist(px, py, seg["start_x"], seg["start_y"], seg["end_x"], seg["end_y"]) < _EPS:
                k1 = _pt_key(float(seg["start_x"]), float(seg["start_y"]))
                uf.union(pk, k1)
                break

    # 重新收集每个连通分量的显式网络名
    root_to_explicit_name: dict[str, str] = {}
    for net_name, nodes in net_to_nodes.items():
        for node in nodes:
            root_to_explicit_name.setdefault(uf.find(node), net_name)

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pin_info in resolved_pins:
        groups[uf.find(pin_info["pt_key"])].append(pin_info)

    nets: list[dict[str, Any]] = []
    unconnected: list[dict[str, Any]] = []
    auto_idx = 0

    for root, pin_list in groups.items():
        explicit_name = root_to_explicit_name.get(root)
        if not explicit_name:
            if len(pin_list) <= 1:
                unconnected.extend(pin_list)
                continue
            auto_idx += 1
            net_name = f"N${auto_idx}"
            is_auto = True
        else:
            net_name = explicit_name
            is_auto = False

        nets.append(
            {
                "name": net_name,
                "auto": is_auto,
                "pins": pin_list,
            }
        )

    return {
        "sheet": sheet.get("title") or "",
        "schematic": sheet.get("schematic") or "",
        "nets": nets,
        "unconnected_pins": unconnected,
        "resolved_pin_count": len(resolved_pins),
        "global_nets": sorted({str(f["net"]) for f in net_flag_nodes if f.get("net")}),
    }


def build_project_topology(parsed_project: dict[str, Any]) -> dict[str, Any]:
    """跨页聚合整个 .eprj3 工程的电气网表拓扑与器件引脚映射。"""
    sheet_results: list[dict[str, Any]] = []
    merged_nets: dict[str, dict[str, Any]] = {}
    comp_index: dict[str, dict[str, Any]] = {}
    all_unconnected: list[dict[str, Any]] = []
    global_net_set: set[str] = set()

    for sch in parsed_project.get("schematics") or []:
        s_res = extract_sheet_netlist(sch)
        sheet_results.append(s_res)
        global_net_set.update(s_res["global_nets"])
        all_unconnected.extend(
            {"sheet": s_res["sheet"], **pin} for pin in s_res["unconnected_pins"]
        )

        # 建立器件基础索引（含无引脚或仅部分连接的器件，保留真实坐标供工作台定位预览）
        for comp in sch.get("components") or []:
            cid = comp["id"]
            if cid not in comp_index:
                comp_index[cid] = {
                    "id": cid,
                    "designator": comp.get("designator") or "",
                    "name": comp.get("name") or "",
                    "footprint": comp.get("footprint") or "",
                    "lcsc_id": comp.get("lcsc_id") or "",
                    "part_class": comp.get("part_class") or "",
                    "x": float(comp.get("x") or 0.0),
                    "y": float(comp.get("y") or 0.0),
                    "rotation": float(comp.get("rotation") or 0.0),
                    "sheet": s_res["sheet"],
                    "attributes": comp.get("attributes") or {},
                    "pins": [],
                }

        for net_entry in s_res["nets"]:
            raw_name = net_entry["name"]
            is_auto = net_entry["auto"]
            # 自动匿名网络加上图页前缀防止跨页误合并
            global_key = f"{s_res['sheet']}:{raw_name}" if is_auto and s_res["sheet"] else raw_name
            bucket = merged_nets.setdefault(
                global_key,
                {
                    "name": global_key,
                    "auto": is_auto,
                    "is_global_power": global_key in global_net_set,
                    "pins": [],
                },
            )
            for pin in net_entry["pins"]:
                pin_rec = {"sheet": s_res["sheet"], **pin}
                bucket["pins"].append(pin_rec)
                if pin["comp_id"] in comp_index:
                    comp_index[pin["comp_id"]]["pins"].append(
                        {
                            "pin_num": pin["pin_num"],
                            "pin_name": pin["pin_name"],
                            "pin_type": pin["pin_type"],
                            "net": global_key,
                        }
                    )

        for pin in s_res["unconnected_pins"]:
            if pin["comp_id"] in comp_index:
                comp_index[pin["comp_id"]]["pins"].append(
                    {
                        "pin_num": pin["pin_num"],
                        "pin_name": pin["pin_name"],
                        "pin_type": pin["pin_type"],
                        "net": None,
                    }
                )

    raw_meta = parsed_project.get("project_meta")
    project_name = str(raw_meta.get("name") or "") if isinstance(raw_meta, dict) else ""
    return {
        "project_name": project_name,
        "sheets": sheet_results,
        "nets": merged_nets,
        "components": comp_index,
        "unconnected_pins": all_unconnected,
        "global_nets": sorted(global_net_set),
    }


def _classify_signal_role(pin_name: str, net_name: str | None, peer_designators: list[str]) -> str:
    """根据引脚名、网络名与对端器件类型推断信号功能角色。"""
    if not net_name:
        return "UNCONNECTED"
    combined = f"{pin_name} {net_name}".upper()
    peers_upper = " ".join(peer_designators).upper()

    if any(k in combined for k in ("GND", "VSS", "VCC", "VDD", "3V3", "5V", "VBUS", "VBAT", "1V8", "3.3V")):
        return "POWER"
    if any(k in combined for k in ("USB_D", "USBD", "DM", "DP", "CC1", "CC2", "OTG")):
        return "USB"
    if any(k in combined for k in ("SWDIO", "SWCLK", "SWD", "JTAG", "TMS", "TCK")):
        return "SWD"
    if any(k in combined for k in ("SCL", "SDA", "I2C")):
        return "I2C"
    if any(k in combined for k in ("SCK", "SCLK", "MOSI", "MISO", "SPI", "NSS", "_CS", "CS_")):
        return "SPI"
    if any(k in combined for k in ("UART", "USART", "TXD", "RXD", "_TX", "_RX", "TX_", "RX_")):
        return "UART"
    if any(k in combined for k in ("OSC", "XTAL", "HSE", "LSE")):
        return "CLOCK"
    if any(k in combined for k in ("NRST", "RESET", "RST", "BOOT")):
        return "RESET_BOOT"
    if any(k in combined for k in ("KEY", "BTN", "BUTTON")) or any(p.startswith("SW") for p in peer_designators):
        return "BUTTON"
    if "LED" in combined or "LED" in peers_upper or any(k in combined for k in ("ROW", "COL")):
        return "LED"
    return "GPIO"


def _score_mcu_component(comp: dict[str, Any]) -> int:
    """为主控候选器件计算启发式得分。"""
    pins = comp.get("pins") or []
    attrs = comp.get("attributes") or {}
    name_upper = str(comp.get("name") or "").upper()
    desc_upper = str(attrs.get("LCSC Part Name") or attrs.get("Description") or "").upper()

    score = min(len(pins), 64)
    if any(k in attrs for k in ("CPU Core", "Program Storage Size", "Program Memory Type")):
        score += 60
    if any(kw in name_upper or kw in desc_upper for kw in _MCU_KEYWORDS):
        score += 45
    if str(comp.get("designator") or "").startswith("U"):
        score += 10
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
        best_score = -1
        best_comp = None
        for comp in components.values():
            pins = comp.get("pins") or []
            if len(pins) < 8:
                continue
            score = _score_mcu_component(comp)
            if score > best_score:
                best_score = score
                best_comp = comp
        if best_comp is None or best_score < 20:
            return None
        merged_pins = list(best_comp.get("pins") or [])
        merged_ids = {best_comp["id"]}

    mcu_des = best_comp["designator"]
    pin_mappings: list[dict[str, Any]] = []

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
        role = _classify_signal_role(pin["pin_name"], net_name, peer_des_list)
        pin_mappings.append(
            {
                "pin_num": pin["pin_num"],
                "pin_name": pin["pin_name"],
                "net": net_name,
                "role": role,
                "peers": peers,
            }
        )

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


def run_schematic_diagnostics(parsed_project: dict[str, Any], topology: dict[str, Any]) -> dict[str, Any]:
    """执行假连接拼写、单端悬空网络、重复位号与物料完整性确定性体检。"""
    issues: list[dict[str, Any]] = []
    nets = topology.get("nets") or {}
    global_nets = set(topology.get("global_nets") or [])

    # 1. 收集所有非自动网络名
    explicit_names = sorted(
        n["name"] for n in nets.values() if not n.get("auto") and not str(n["name"]).startswith("N$")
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
                if pins_a >= 2 and pins_b >= 2 and len(a) == len(b) and a[0] != b[0] and a[1:] == b[1:]:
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
        upper = net_name.upper()
        if net_name in global_nets or upper in {"NC", "DNC"} or upper.startswith("NC_"):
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
                seen_designators[des].append(
                    {
                        "id": comp["id"],
                        "symbol_uuid": comp.get("symbol_uuid") or "",
                        "part_id": comp.get("part_id") or "",
                        "multipart": bool(sym.get("multipart", False)),
                    }
                )
            if not comp.get("footprint"):
                missing_footprint.append(des or comp["id"])
            if not comp.get("lcsc_id"):
                missing_lcsc.append(des or comp["id"])
            p_cls = comp.get("part_class") or "Unknown"
            part_class_counts[p_cls] += 1

    for des, entries in seen_designators.items():
        if len(entries) <= 1:
            continue
        # 多单元符号共享 symbol_uuid 且 part_id 不同为合法拆分子单元
        same_multi_sym = (
            all(e["multipart"] for e in entries)
            and len({e["symbol_uuid"] for e in entries}) == 1
            and len({e["part_id"] for e in entries}) == len(entries)
        )
        if not same_multi_sym:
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

    return {
        "issue_count": len(issues),
        "issues": issues,
        "part_class_summary": dict(part_class_counts),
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
    """提取真实器件 (X, Y) 坐标与导线线段，供工作台 SVG 定位预览使用。"""
    mcu_des = str((mcu or {}).get("designator") or "").strip().upper()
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
        comp_items.append(
            {
                "designator": des,
                "name": comp.get("name") or "",
                "footprint": comp.get("footprint") or "",
                "part_class": comp.get("part_class") or "",
                "x": cx,
                "y": cy,
                "sheet": comp.get("sheet") or "",
                "is_mcu": bool(mcu_des and des.upper() == mcu_des),
            }
        )

    wire_items: list[dict[str, Any]] = []
    for sch in parsed.get("schematics") or []:
        sheet_title = sch.get("title") or sch.get("schematic") or ""
        for seg in sch.get("wire_segments") or []:
            x1 = round(float(seg.get("start_x") or 0.0), 2)
            y1 = round(float(seg.get("start_y") or 0.0), 2)
            x2 = round(float(seg.get("end_x") or 0.0), 2)
            y2 = round(float(seg.get("end_y") or 0.0), 2)
            xs.extend([x1, x2])
            ys.extend([y1, y2])
            wire_items.append(
                {
                    "net": seg.get("net") or "",
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "sheet": sheet_title,
                }
            )
            if len(wire_items) >= 400:
                break
        if len(wire_items) >= 400:
            break

    bounds = {
        "min_x": min(xs) if xs else 0.0,
        "max_x": max(xs) if xs else 100.0,
        "min_y": min(ys) if ys else 0.0,
        "max_y": max(ys) if ys else 100.0,
    }
    return {
        "components": comp_items,
        "wires": wire_items,
        "bounds": bounds,
    }


def analyze_project(
    project_path: str | Path,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """对 .eprj3 工程执行端到端解析、网表拓扑提取、MCU 引脚映射与体检。"""
    parsed = parse_eprj3_project(project_path)
    topology = build_project_topology(parsed)
    mcu = extract_mcu_pinmap(topology, mcu_designator=mcu_designator)
    diagnostics = run_schematic_diagnostics(parsed, topology)
    health = parsed.get("project_health") or {}
    return {
        "project_name": topology["project_name"] or Path(parsed["project_root"]).name,
        "project_root": parsed["project_root"],
        "index_file": parsed.get("index_file"),
        "resolved_from_subdir": bool(parsed.get("resolved_from_subdir")),
        "file_checklist": parsed.get("file_checklist") or [],
        "project_health": health,
        "has_pcb": bool(health.get("has_pcb")),
        "pcb_skipped": bool(health.get("pcb_skipped")),
        "schematic_count": len(parsed.get("schematics") or []),
        "pcb_count": len(parsed.get("pcbs") or []),
        "pcb_layers": _detect_pcb_layers(parsed),
        "parse_warnings": parsed["warnings"],
        "component_count": len(topology["components"]),
        "net_count": len(topology["nets"]),
        "unconnected_pin_count": len(topology["unconnected_pins"]),
        "mcu": mcu,
        "mcu_candidates": list_mcu_candidates(topology),
        "diagnostics": diagnostics,
        "layout_preview": _build_layout_preview(parsed, topology, mcu),
    }


def main(argv: list[str] | None = None) -> int:
    """命令行入口：分析 .eprj3 工程并打印结构化摘要或完整 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="分析 .eprj3 原理图网表拓扑与假连接体检")
    parser.add_argument("project_dir", help=".eprj3 工程目录或工程索引文件路径")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args(argv)

    summary = analyze_project(args.project_dir)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    print(
        f"工程: {summary['project_name'] or args.project_dir} | "
        f"器件: {summary['component_count']} | 网络: {summary['net_count']} | "
        f"未连引脚: {summary['unconnected_pin_count']} | 解析告警: {len(summary['parse_warnings'])}"
    )
    mcu = summary.get("mcu")
    if mcu:
        print(
            f"识别主控: {mcu['designator']} ({mcu['name']}, {mcu['footprint']}, {mcu['lcsc_id']}) "
            f"— 已连 {mcu['connected_pins']}/{mcu['total_pins']} 脚"
        )
        for p in mcu["pins"]:
            if p["net"] and p["role"] != "POWER":
                peer_str = ", ".join(f"{x['designator']}.{x['pin_num']}({x['name']})" for x in p["peers"][:3])
                print(f"  Pin {p['pin_num']:>2} ({p['pin_name']:<12}) [{p['role']:<10}] -> {p['net']} :: {peer_str}")
    diag = summary["diagnostics"]
    print(f"体检问题 ({diag['issue_count']}): 物料分类 {diag['part_class_summary']}")
    for item in diag["issues"]:
        print(f"  [{item['severity'].upper()}] {item['code']}: {item['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
