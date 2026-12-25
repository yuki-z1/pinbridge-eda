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

from pinbridge_eda.eprj3_parser import _parse_device_name_json, parse_eprj3_project

_EPS = 0.1
_SNAP_GRID_SIZE = 1.0
_DIGITS_RE = re.compile(r"\d+")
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
_MCU_PIN_PORT_RE = re.compile(
    r"^(?:P[A-K]\d{1,2}|GPIO\d{1,3}|IO\d{1,2}|GP[A-Z]\d+|P\d\.\d{1,2}|P\d{3}|[AB]\d{2})$",
    re.IGNORECASE,
)
_MCU_DEBUG_PIN_TOKENS = ("SWDIO", "SWCLK", "SWO", "JTAG", "JTMS", "JTCK", "JTDI", "JTDO", "NRST", "MCLR")
# 常见成对总线/差分/方向信号对，避免在拼写相似度检查中被误报为假连接
_PAIRED_TOKEN_SWAPS = {
    frozenset({"TX", "RX"}),
    frozenset({"SDIO", "SDO"}),
    frozenset({"TXD", "RXD"}),
    frozenset({"DP", "DM"}),
    frozenset({"D+", "D-"}),
    frozenset({"SDA", "SCL"}),
    frozenset({"MOSI", "MISO"}),
    frozenset({"CK", "CS"}),
    frozenset({"CLK", "CS"}),
    frozenset({"D", "Q"}),
    frozenset({"DI", "DO"}),
    frozenset({"IN", "OUT"}),
    frozenset({"EN", "CS"}),
    frozenset({"A", "K"}),
    frozenset({"ANODE", "CATHODE"}),
    frozenset({"P", "N"}),
    frozenset({"L", "R"}),
    frozenset({"A", "B"}),
    frozenset({"H", "L"}),
    frozenset({"X", "Y"}),
    frozenset({"HSYNC", "VSYNC"}),
    frozenset({"+", "-"}),
    frozenset({"RS", "RX"}),
    frozenset({"VDD", "VDDA"}),
}
_PAIRED_TOKEN_GROUPS = (
    frozenset({"HSYNC", "VSYNC"}),
    frozenset({"MCLK", "PCLK", "SCLK", "CCLK", "BCLK", "LRCLK", "LRCK", "WCLK", "XCLK"}),
    frozenset({"PWROK", "PWRON", "PWREN"}),
)
_COMPLEMENTARY_CH_RE = re.compile(r"^CH(\d+)(N)?$", re.IGNORECASE)
_THREE_PHASE_SUFFIX_TOKENS = frozenset({"A", "B", "C"})
_FREQ_TOKEN_RE = re.compile(r"^\d+(?:\.\d+)?(?:[KMG]?HZ)$", re.IGNORECASE)
_CLOCK_DIGIT_TOKEN_GROUPS = (
    frozenset({"H", "HT", "HU"}),
    frozenset({"M", "MT", "MU"}),
    frozenset({"S", "ST", "SU"}),
    frozenset({"H", "M", "S"}),
    frozenset({"HT", "MT", "ST"}),
    frozenset({"HU", "MU", "SU"}),
)
_MCU_ALPHA_PORT_PIN_RE = re.compile(r"^P([A-K])(\d{1,2})$", re.IGNORECASE)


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
    y_axis_direction: str = "up",
) -> tuple[float, float]:
    """将符号局部坐标系中的引脚连接点转换为原理图图页绝对坐标。

    依据嘉立创EDA TYAxisDirection 规范：
    - y_axis_direction == "up"（本地 .eprj3 笛卡尔坐标系）：CCW 为正角，90° -> (-y, x)
    - y_axis_direction == "down"（云端/默认屏幕坐标系）：仅 Y 翻向且不翻 rotation，90° -> (y, -x)
    """
    px = -pin_x if is_mirror else pin_x
    py = pin_y
    deg = rotation_deg % 360.0
    is_up = str(y_axis_direction or "up").lower() == "up"

    if abs(deg) < 1e-6:
        rx, ry = px, py
    elif abs(deg - 90.0) < 1e-6:
        rx, ry = (-py, px) if is_up else (py, -px)
    elif abs(deg - 180.0) < 1e-6:
        rx, ry = -px, -py
    elif abs(deg - 270.0) < 1e-6:
        rx, ry = (py, -px) if is_up else (-py, px)
    else:
        rad = math.radians(deg if is_up else -deg)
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
    """过滤如 SCL1/SCL2、ROW0/ROW1、FLASH_CK/FLASH_CS、LED_A/LED_K、TIM1_CH1/CH1N、BEMF_A/B/C 等合法成对或编号差异。"""
    if _DIGITS_RE.sub("#", a) == _DIGITS_RE.sub("#", b):
        return True
    ua, ub = a.upper(), b.upper()
    toks_a = [t for t in re.split(r"[^A-Z0-9]+", ua) if t]
    toks_b = [t for t in re.split(r"[^A-Z0-9]+", ub) if t]
    if len(toks_a) == len(toks_b) and len(toks_a) >= 1:
        tok_diffs = [i for i in range(len(toks_a)) if toks_a[i] != toks_b[i]]
        if len(tok_diffs) == 1:
            idx_t = tok_diffs[0]
            ta, tb = toks_a[idx_t], toks_b[idx_t]
            ma = _COMPLEMENTARY_CH_RE.match(ta)
            mb = _COMPLEMENTARY_CH_RE.match(tb)
            if ma and mb and ma.group(1) == mb.group(1):
                return True
            if _FREQ_TOKEN_RE.match(ta) and _FREQ_TOKEN_RE.match(tb):
                return True
            ma_p = _MCU_ALPHA_PORT_PIN_RE.match(ta)
            mb_p = _MCU_ALPHA_PORT_PIN_RE.match(tb)
            if ma_p and mb_p and ma_p.group(2) == mb_p.group(2):
                return True
            if len(toks_a) >= 2:
                if idx_t == len(toks_a) - 1 and {ta, tb}.issubset(_THREE_PHASE_SUFFIX_TOKENS):
                    return True
                pair_tok = frozenset({ta, tb})
                if (
                    pair_tok in _PAIRED_TOKEN_SWAPS
                    or any(pair_tok.issubset(grp) for grp in _PAIRED_TOKEN_GROUPS)
                    or any(pair_tok.issubset(grp) for grp in _CLOCK_DIGIT_TOKEN_GROUPS)
                ):
                    return True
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


def _is_multibit_bus_name(name: str) -> bool:
    """判断网络名是否为多路范围/集合总线名（如 DATA[0..7]、BUS[7:0]、A,B），防止多路总线跨分支误短接。"""
    text = str(name or "").strip()
    return any(ch in text for ch in ("[", "]", "..", ":", ",", ";", "{", "}"))


def _select_canonical_net_name(names: set[str], global_nets: set[str]) -> str:
    """在短接合并产生的多个显式网络别名中，按稳定语义优先级选定唯一规范主名。"""
    if len(names) == 1:
        return next(iter(names))
    return min(
        names,
        key=lambda n: (
            1 if _MCU_PIN_PORT_RE.match(n) else 0,
            0 if n in global_nets else 1,
            0 if (_is_ground_net(n) or _is_power_rail_net(n)) else 1,
            n,
        ),
    )


def extract_sheet_netlist(sheet: dict[str, Any]) -> dict[str, Any]:
    """从单张已解析原理图字典中恢复精确电气网表与悬空引脚。"""
    uf = _UnionFind()
    embedded_symbols = sheet.get("embedded_symbols") or {}
    wire_segments = sheet.get("wire_segments") or []
    bus_segments = sheet.get("bus_segments") or []
    bus_entries = sheet.get("bus_entries") or []
    floating_labels = sheet.get("floating_net_labels") or []
    net_flag_nodes = sheet.get("net_flag_nodes") or []
    no_connect_nodes = sheet.get("no_connect_nodes") or []
    short_bridges = sheet.get("short_bridges") or []
    components = sheet.get("components") or []

    nc_comp_pin_keys: set[tuple[str, str]] = set()
    nc_point_keys: set[str] = set()
    for nc in no_connect_nodes:
        cid = str(nc.get("comp_id") or "").strip()
        pid = str(nc.get("pin_id") or "").strip()
        if cid and pid:
            nc_comp_pin_keys.add((cid, pid))
            if pid.lower().startswith("ie") and pid[2:].isdigit():
                nc_comp_pin_keys.add((cid, f"e{pid[2:]}"))
            elif pid.lower().startswith("e") and pid[1:].isdigit():
                nc_comp_pin_keys.add((cid, f"ie{pid[1:]}"))
        if nc.get("x") is not None and nc.get("y") is not None:
            nc_point_keys.add(_pt_key(float(nc["x"]), float(nc["y"])))

    point_to_seg_node: dict[str, str] = {}
    root_names: dict[str, str] = {}
    net_to_nodes: dict[str, list[str]] = defaultdict(list)

    def _grid_cell(px: float, py: float) -> tuple[int, int]:
        return (math.floor(px / _SNAP_GRID_SIZE), math.floor(py / _SNAP_GRID_SIZE))

    def _build_pt_grid(pts: dict[str, tuple[float, float]]) -> dict[tuple[int, int], list[tuple[str, float, float]]]:
        grid: dict[tuple[int, int], list[tuple[str, float, float]]] = defaultdict(list)
        for pkey, (px, py) in pts.items():
            grid[_grid_cell(px, py)].append((pkey, px, py))
        return grid

    def _union_near_pts(pts: dict[str, tuple[float, float]]) -> None:
        if len(pts) < 2:
            return
        grid = _build_pt_grid(pts)
        for pkey, (px, py) in pts.items():
            cx, cy = _grid_cell(px, py)
            for dx_c in (-1, 0, 1):
                for dy_c in (-1, 0, 1):
                    for okey, ox, oy in grid.get((cx + dx_c, cy + dy_c), ()):
                        if pkey < okey and math.hypot(px - ox, py - oy) < _EPS:
                            uf.union(pkey, okey)

    # 1. 合并线段端点，记录导线网络名，并做端点间浮点微差吸附
    unique_wire_pts: dict[str, tuple[float, float]] = {}
    for idx, seg in enumerate(wire_segments):
        sx, sy = float(seg["start_x"]), float(seg["start_y"])
        ex, ey = float(seg["end_x"]), float(seg["end_y"])
        k1 = _pt_key(sx, sy)
        k2 = _pt_key(ex, ey)
        uf.union(k1, k2)
        point_to_seg_node.setdefault(k1, k1)
        point_to_seg_node.setdefault(k2, k2)
        unique_wire_pts.setdefault(k1, (sx, sy))
        unique_wire_pts.setdefault(k2, (ex, ey))
        net_name = str(seg.get("net") or "").strip()
        if net_name:
            net_to_nodes[net_name].append(k1)
    _union_near_pts(unique_wire_pts)

    # Only endpoints form T junctions. Interior crossings stay separate.
    cell_size = 50.0
    max_wire_cells = 1024
    wire_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    wide_wires: list[int] = []
    for idx, seg in enumerate(wire_segments):
        sx, sy = float(seg["start_x"]), float(seg["start_y"])
        ex, ey = float(seg["end_x"]), float(seg["end_y"])
        if not (math.isfinite(sx) and math.isfinite(sy) and math.isfinite(ex) and math.isfinite(ey)):
            continue
        x0, x1 = sorted((sx, ex))
        y0, y1 = sorted((sy, ey))
        gx0, gx1 = math.floor(x0 / cell_size), math.floor(x1 / cell_size)
        gy0, gy1 = math.floor(y0 / cell_size), math.floor(y1 / cell_size)
        if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > max_wire_cells:
            wide_wires.append(idx)
            continue
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                wire_grid[gx, gy].append(idx)

    for pk, (px, py) in unique_wire_pts.items():
        if not (math.isfinite(px) and math.isfinite(py)):
            continue
        gx, gy = math.floor(px / cell_size), math.floor(py / cell_size)
        candidates = set(wide_wires)
        for ix in range(gx - 1, gx + 2):
            for iy in range(gy - 1, gy + 2):
                candidates.update(wire_grid.get((ix, iy), ()))
        for idx in candidates:
            seg = wire_segments[idx]
            sx, sy = float(seg["start_x"]), float(seg["start_y"])
            ex, ey = float(seg["end_x"]), float(seg["end_y"])
            if not (min(sx, ex) - _EPS <= px <= max(sx, ex) + _EPS
                    and min(sy, ey) - _EPS <= py <= max(sy, ey) + _EPS):
                continue
            if pk in (_pt_key(sx, sy), _pt_key(ex, ey)):
                continue
            if _point_to_segment_dist(px, py, sx, sy, ex, ey) < _EPS:
                uf.union(pk, _pt_key(sx, sy))


    # 2. 合并落在导线上的 _NETLABEL_，未命中导线时尝试吸附到 BUSENTRY 或 BUS
    bus_entry_label_nets: dict[int, str] = {}
    bus_seg_label_nets: dict[int, list[str]] = defaultdict(list)
    for lbl in floating_labels:
        lx, ly = float(lbl["x"]), float(lbl["y"])
        val = str(lbl.get("value") or "").strip()
        if not val:
            continue
        matched_wire = False
        for seg in wire_segments:
            if _point_to_segment_dist(lx, ly, seg["start_x"], seg["start_y"], seg["end_x"], seg["end_y"]) < _EPS:
                k1 = _pt_key(float(seg["start_x"]), float(seg["start_y"]))
                net_to_nodes[val].append(k1)
                matched_wire = True
                break
        if matched_wire:
            continue
        matched_entry = False
        for be_idx, be in enumerate(bus_entries):
            if _point_to_segment_dist(lx, ly, be["start_x"], be["start_y"], be["end_x"], be["end_y"]) < _EPS:
                bus_entry_label_nets.setdefault(be_idx, val)
                matched_entry = True
                break
        if matched_entry:
            continue
        for bs_idx, bseg in enumerate(bus_segments):
            if _point_to_segment_dist(lx, ly, bseg["start_x"], bseg["start_y"], bseg["end_x"], bseg["end_y"]) < _EPS:
                bus_seg_label_nets[bs_idx].append(val)
                break

    # 3. 合并电源/全局端口坐标注入点，并吸附微偏移导线
    unique_flag_pts: dict[str, tuple[float, float]] = {}
    for flag in net_flag_nodes:
        net_name = str(flag.get("net") or "").strip()
        if not net_name:
            continue
        fx, fy = float(flag["x"]), float(flag["y"])
        fk = _pt_key(fx, fy)
        net_to_nodes[net_name].append(fk)
        unique_flag_pts.setdefault(fk, (fx, fy))
        for seg in wire_segments:
            sx, sy = float(seg["start_x"]), float(seg["start_y"])
            ex, ey = float(seg["end_x"]), float(seg["end_y"])
            if (
                min(sx, ex) - _EPS <= fx <= max(sx, ex) + _EPS
                and min(sy, ey) - _EPS <= fy <= max(sy, ey) + _EPS
                and _point_to_segment_dist(fx, fy, sx, sy, ex, ey) < _EPS
            ):
                uf.union(fk, _pt_key(sx, sy))
    flag_grid = _build_pt_grid(unique_flag_pts)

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

        comp_y_dir = str(comp.get("y_axis_direction") or sheet.get("y_axis_direction") or "down")
        sym_y_dir = str(sym.get("y_axis_direction") or comp_y_dir)
        for pin in pins_raw:
            pin_y_dir = str(pin.get("y_axis_direction") or sym_y_dir)
            local_px = float(pin["x"])
            local_py = float(pin["y"])
            if pin_y_dir != comp_y_dir:
                local_py = -local_py
            wx, wy = transform_pin_tip(
                local_px,
                local_py,
                float(comp.get("x", 0.0)),
                float(comp.get("y", 0.0)),
                float(comp.get("rotation", 0.0)),
                bool(comp.get("is_mirror", False)),
                y_axis_direction=comp_y_dir,
            )
            pk = _pt_key(wx, wy)
            pin_id = str(pin.get("id") or "")
            is_pin_name_nc = re.fullmatch(r"N\.?C\.?", str(pin.get("name") or "").strip(), re.IGNORECASE)
            is_nc = bool((str(comp["id"]), pin_id) in nc_comp_pin_keys or pk in nc_point_keys or is_pin_name_nc)
            pin_info = {
                "comp_id": comp["id"],
                "pin_id": pin_id,
                "designator": comp.get("designator") or "",
                "comp_name": comp.get("name") or "",
                "pin_num": str(pin.get("num") or ""),
                "pin_name": str(pin.get("name") or ""),
                "pin_type": str(pin.get("pin_type") or "Undefined"),
                "x": wx,
                "y": wy,
                "pt_key": pk,
                "no_connect": is_nc,
            }
            resolved_pins.append(pin_info)
            comp_pin_buckets[pk].append(pin_info)

    # 5a. 计算 Short-Symbol 短接桥世界坐标引脚（不进入普通器件引脚清单）
    bridge_pin_groups: list[list[tuple[str, float, float]]] = []
    for bridge in short_bridges:
        sym = embedded_symbols.get(bridge.get("symbol_uuid") or "")
        if not sym:
            continue
        pins_raw = sym.get("pins") or []
        b_part_id = bridge.get("part_id") or ""
        if sym.get("multipart") and b_part_id:
            filtered = [p for p in pins_raw if p.get("part_id") == b_part_id]
            if filtered:
                pins_raw = filtered
        b_y_dir = str(bridge.get("y_axis_direction") or sheet.get("y_axis_direction") or "down")
        sym_y_dir = str(sym.get("y_axis_direction") or b_y_dir)
        pts: list[tuple[str, float, float]] = []
        for pin in pins_raw:
            pin_y_dir = str(pin.get("y_axis_direction") or sym_y_dir)
            local_px = float(pin["x"])
            local_py = float(pin["y"])
            if pin_y_dir != b_y_dir:
                local_py = -local_py
            wx, wy = transform_pin_tip(
                local_px,
                local_py,
                float(bridge.get("x", 0.0)),
                float(bridge.get("y", 0.0)),
                float(bridge.get("rotation", 0.0)),
                bool(bridge.get("is_mirror", False)),
                y_axis_direction=b_y_dir,
            )
            pts.append((_pt_key(wx, wy), wx, wy))
        if pts:
            bridge_pin_groups.append(pts)

    # 同坐标引脚及微偏移直连引脚互联（含短接桥引脚坐标吸附）
    unique_pin_pts: dict[str, tuple[float, float]] = {}
    for pk, bucket in comp_pin_buckets.items():
        if len(bucket) > 1:
            uf.find(pk)
        unique_pin_pts[pk] = (bucket[0]["x"], bucket[0]["y"])
    for pts in bridge_pin_groups:
        for pk, px, py in pts:
            unique_pin_pts.setdefault(pk, (px, py))
    _union_near_pts(unique_pin_pts)

    def _connect_point_to_wires_and_flags(pk: str, px: float, py: float) -> None:
        if flag_grid:
            cx, cy = _grid_cell(px, py)
            for dx_c in (-1, 0, 1):
                for dy_c in (-1, 0, 1):
                    for fk, fx, fy in flag_grid.get((cx + dx_c, cy + dy_c), ()):
                        if math.hypot(px - fx, py - fy) < _EPS:
                            uf.union(pk, fk)
        if pk in point_to_seg_node:
            uf.union(pk, point_to_seg_node[pk])
            return
        for seg in wire_segments:
            sx, sy = float(seg["start_x"]), float(seg["start_y"])
            ex, ey = float(seg["end_x"]), float(seg["end_y"])
            if (
                min(sx, ex) - _EPS <= px <= max(sx, ex) + _EPS
                and min(sy, ey) - _EPS <= py <= max(sy, ey) + _EPS
                and _point_to_segment_dist(px, py, sx, sy, ex, ey) < _EPS
            ):
                uf.union(pk, _pt_key(sx, sy))
                return

    # 引脚匹配导线端点、线段内部 T 型交点及邻近网络符
    for pin_info in resolved_pins:
        _connect_point_to_wires_and_flags(pin_info["pt_key"], pin_info["x"], pin_info["y"])

    # 将短接桥各脚连接至所在导线/网络符，并在并查集中短接两端成为同一等效网络
    for pts in bridge_pin_groups:
        for pk, px, py in pts:
            _connect_point_to_wires_and_flags(pk, px, py)
        if len(pts) >= 2:
            head_pk = pts[0][0]
            for tail_pk, _, _ in pts[1:]:
                uf.union(head_pk, tail_pk)

    # 5b. 总线 BUS 与 BUSENTRY 连通归并（按同名隔离多路总线，避免不同信号被误短接）
    if bus_segments or bus_entries:
        bus_uf = _UnionFind()
        bus_net_anchors: dict[str, list[str]] = defaultdict(list)
        for bs_idx, bseg in enumerate(bus_segments):
            bk1 = _pt_key(float(bseg["start_x"]), float(bseg["start_y"]))
            bk2 = _pt_key(float(bseg["end_x"]), float(bseg["end_y"]))
            bus_uf.union(bk1, bk2)
            bnet = str(bseg.get("net") or "").strip()
            if bnet:
                bus_net_anchors[bnet].append(bk1)
            for lbl_net in bus_seg_label_nets.get(bs_idx, []):
                bus_net_anchors[lbl_net].append(bk1)

        # 总线线段 T 型相交合并
        for bseg in bus_segments:
            for px, py in ((float(bseg["start_x"]), float(bseg["start_y"])), (float(bseg["end_x"]), float(bseg["end_y"]))):
                pk = _pt_key(px, py)
                for other in bus_segments:
                    if _point_to_segment_dist(px, py, other["start_x"], other["start_y"], other["end_x"], other["end_y"]) < _EPS:
                        ok1 = _pt_key(float(other["start_x"]), float(other["start_y"]))
                        bus_uf.union(pk, ok1)
                        break

        # 同名总线干线合并
        for bnet, nodes in bus_net_anchors.items():
            if nodes:
                first_b = nodes[0]
                for bn in nodes[1:]:
                    bus_uf.union(first_b, bn)

        bus_root_names: dict[str, set[str]] = defaultdict(set)
        for bnet, nodes in bus_net_anchors.items():
            for bn in nodes:
                bus_root_names[bus_uf.find(bn)].add(bnet)

        def _hit_bus_root(x: float, y: float) -> str | None:
            for bseg in bus_segments:
                if _point_to_segment_dist(x, y, bseg["start_x"], bseg["start_y"], bseg["end_x"], bseg["end_y"]) < _EPS:
                    return bus_uf.find(_pt_key(float(bseg["start_x"]), float(bseg["start_y"])))
            return None

        def _hit_branch_node(x: float, y: float) -> str | None:
            pk = _pt_key(x, y)
            if pk in point_to_seg_node:
                return point_to_seg_node[pk]
            for seg in wire_segments:
                if _point_to_segment_dist(x, y, seg["start_x"], seg["start_y"], seg["end_x"], seg["end_y"]) < _EPS:
                    k1 = _pt_key(float(seg["start_x"]), float(seg["start_y"]))
                    uf.union(pk, k1)
                    return pk
            if pk in comp_pin_buckets:
                return pk
            return None

        bus_attached_branches: dict[str, list[str]] = defaultdict(list)
        for be_idx, be in enumerate(bus_entries):
            sx, sy = float(be["start_x"]), float(be["start_y"])
            ex, ey = float(be["end_x"]), float(be["end_y"])
            entry_net = str(be.get("net") or bus_entry_label_nets.get(be_idx) or "").strip()
            broot1 = _hit_bus_root(sx, sy)
            broot2 = _hit_bus_root(ex, ey)
            branch1 = _hit_branch_node(sx, sy)
            branch2 = _hit_branch_node(ex, ey)

            if broot1 and branch2:
                if entry_net:
                    net_to_nodes[entry_net].append(branch2)
                bus_attached_branches[broot1].append(branch2)
            elif broot2 and branch1:
                if entry_net:
                    net_to_nodes[entry_net].append(branch1)
                bus_attached_branches[broot2].append(branch1)
            elif branch1 and branch2:
                uf.union(branch1, branch2)
                if entry_net:
                    net_to_nodes[entry_net].append(branch1)
            elif broot1 and not branch2:
                k2 = _pt_key(ex, ey)
                if entry_net:
                    net_to_nodes[entry_net].append(k2)
                bus_attached_branches[broot1].append(k2)
            elif broot2 and not branch1:
                k1 = _pt_key(sx, sy)
                if entry_net:
                    net_to_nodes[entry_net].append(k1)
                bus_attached_branches[broot2].append(k1)

        for pin_info in resolved_pins:
            pk = pin_info["pt_key"]
            if pk in point_to_seg_node:
                continue
            broot = _hit_bus_root(pin_info["x"], pin_info["y"])
            if broot:
                bus_attached_branches[broot].append(pk)

        # 先跑一次同名归并，使贴在 BUSENTRY / 分支导线上的网络名立即反映到主 uf
        for net_name, nodes in net_to_nodes.items():
            if not nodes:
                continue
            first = nodes[0]
            for node in nodes[1:]:
                uf.union(first, node)

        root_explicit_pre: dict[str, set[str]] = defaultdict(set)
        for net_name, nodes in net_to_nodes.items():
            for node in nodes:
                root_explicit_pre[uf.find(node)].add(net_name)

        for broot, branch_nodes in bus_attached_branches.items():
            if not branch_nodes:
                continue
            bnames = bus_root_names.get(broot, set())
            branch_nets: set[str] = set()
            for bn in branch_nodes:
                branch_nets.update(root_explicit_pre.get(uf.find(bn), set()))
            is_multi = len(branch_nets) > 1 or any(_is_multibit_bus_name(bn) for bn in bnames)
            if is_multi:
                continue

            if len(bnames) == 1:
                single_bnet = next(iter(bnames))
                if not branch_nets or branch_nets == {single_bnet}:
                    first_n = branch_nodes[0]
                    for bn in branch_nodes[1:]:
                        uf.union(first_n, bn)
                    net_to_nodes[single_bnet].extend(branch_nodes)
            elif not bnames and len(branch_nets) == 1:
                only_net = next(iter(branch_nets))
                first_n = branch_nodes[0]
                for bn in branch_nodes[1:]:
                    uf.union(first_n, bn)
                net_to_nodes[only_net].extend(branch_nodes)
            elif not bnames and not branch_nets and len(branch_nodes) >= 2:
                first_n = branch_nodes[0]
                for bn in branch_nodes[1:]:
                    uf.union(first_n, bn)

        # 总线归并补充节点后，再次执行同名合并确保跨总线分支互联
        for net_name, nodes in net_to_nodes.items():
            if not nodes:
                continue
            first = nodes[0]
            for node in nodes[1:]:
                uf.union(first, node)

    # 重新收集每个连通分量的显式网络名集合（保留短接合并产生的多网络别名）
    sheet_global_nets = {str(f["net"]) for f in net_flag_nodes if f.get("net")}
    root_to_explicit_names: dict[str, set[str]] = defaultdict(set)
    for net_name, nodes in net_to_nodes.items():
        for node in nodes:
            root_to_explicit_names[uf.find(node)].add(net_name)

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pin_info in resolved_pins:
        groups[uf.find(pin_info["pt_key"])].append(pin_info)

    nets: list[dict[str, Any]] = []
    unconnected: list[dict[str, Any]] = []
    no_connect_pins: list[dict[str, Any]] = []
    auto_idx = 0

    for root, pin_list in groups.items():
        explicit_names = root_to_explicit_names.get(root)
        if not explicit_names:
            if len(pin_list) <= 1:
                for pin_item in pin_list:
                    if pin_item.get("no_connect"):
                        no_connect_pins.append(pin_item)
                    else:
                        unconnected.append(pin_item)
                continue
            auto_idx += 1
            net_name = f"N${auto_idx}"
            is_auto = True
            aliases = [net_name]
        else:
            net_name = _select_canonical_net_name(explicit_names, sheet_global_nets)
            is_auto = False
            aliases = sorted(explicit_names)

        nets.append(
            {
                "name": net_name,
                "auto": is_auto,
                "aliases": aliases,
                "pins": pin_list,
            }
        )

    return {
        "sheet": sheet.get("title") or "",
        "schematic": sheet.get("schematic") or "",
        "nets": nets,
        "unconnected_pins": unconnected,
        "no_connect_pins": no_connect_pins,
        "resolved_pin_count": len(resolved_pins),
        "short_bridge_count": len(short_bridges),
        "global_nets": sorted(sheet_global_nets),
    }


def build_project_topology(parsed_project: dict[str, Any]) -> dict[str, Any]:
    """跨页聚合整个 .eprj3 工程的电气网表拓扑与器件引脚映射。"""
    schematics = parsed_project.get("schematics") or []
    sheet_results: list[dict[str, Any]] = []
    global_net_set: set[str] = set()
    for sch in schematics:
        s_res = extract_sheet_netlist(sch)
        sheet_results.append(s_res)
        global_net_set.update(s_res["global_nets"])

    # 跨页聚合短接桥产生的网络别名等价类，选定统一的工程级规范主名
    alias_uf = _UnionFind()
    for s_res in sheet_results:
        for net_entry in s_res["nets"]:
            if net_entry.get("auto"):
                continue
            aliases = [str(a).strip() for a in (net_entry.get("aliases") or [net_entry["name"]]) if str(a).strip()]
            if aliases:
                head_a = aliases[0]
                alias_uf.find(head_a)
                for tail_a in aliases[1:]:
                    alias_uf.union(head_a, tail_a)

    alias_groups: dict[str, set[str]] = defaultdict(set)
    for item_name in list(alias_uf.parent.keys()):
        alias_groups[alias_uf.find(item_name)].add(item_name)

    alias_to_canon: dict[str, str] = {}
    canon_to_aliases: dict[str, list[str]] = {}
    for aset in alias_groups.values():
        canon = _select_canonical_net_name(aset, global_net_set)
        canon_to_aliases[canon] = sorted(aset)
        if aset & global_net_set:
            global_net_set.add(canon)
        for a in aset:
            alias_to_canon[a] = canon

    merged_nets: dict[str, dict[str, Any]] = {}
    comp_index: dict[str, dict[str, Any]] = {}
    all_unconnected: list[dict[str, Any]] = []
    all_no_connect: list[dict[str, Any]] = []

    for sch_idx, (sch, s_res) in enumerate(zip(schematics, sheet_results)):
        scope_prefix = f"s{sch_idx}:"
        all_unconnected.extend(
            {
                "sheet": s_res["sheet"],
                **pin,
                "comp_id": f"{scope_prefix}{pin['comp_id']}",
                "raw_comp_id": pin["comp_id"],
            }
            for pin in s_res["unconnected_pins"]
        )
        all_no_connect.extend(
            {
                "sheet": s_res["sheet"],
                **pin,
                "comp_id": f"{scope_prefix}{pin['comp_id']}",
                "raw_comp_id": pin["comp_id"],
            }
            for pin in (s_res.get("no_connect_pins") or [])
        )

        # 建立器件基础索引（按图页索引加命名空间前缀防止跨页局部 ID 碰撞覆盖）
        for comp in sch.get("components") or []:
            raw_cid = str(comp["id"])
            scoped_cid = f"{scope_prefix}{raw_cid}"
            if scoped_cid not in comp_index:
                comp_index[scoped_cid] = {
                    "id": scoped_cid,
                    "raw_id": raw_cid,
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
            # 自动匿名网络加上图页前缀防止跨页误合并；显式网络归并到短接等价规范主名
            if is_auto:
                global_key = f"{scope_prefix}{s_res['sheet']}:{raw_name}" if s_res["sheet"] else f"{scope_prefix}{raw_name}"
                net_aliases = [global_key]
            else:
                global_key = alias_to_canon.get(raw_name, raw_name)
                net_aliases = canon_to_aliases.get(global_key, [global_key])
            is_global_pwr = global_key in global_net_set or any(a in global_net_set for a in net_aliases)
            bucket = merged_nets.setdefault(
                global_key,
                {
                    "name": global_key,
                    "auto": is_auto,
                    "aliases": net_aliases,
                    "is_global_power": is_global_pwr,
                    "pins": [],
                },
            )
            for pin in net_entry["pins"]:
                raw_cid = str(pin["comp_id"])
                scoped_cid = f"{scope_prefix}{raw_cid}"
                pin_rec = {
                    "sheet": s_res["sheet"],
                    **pin,
                    "comp_id": scoped_cid,
                    "raw_comp_id": raw_cid,
                }
                bucket["pins"].append(pin_rec)
                if scoped_cid in comp_index:
                    comp_index[scoped_cid]["pins"].append(
                        {
                            "pin_num": pin["pin_num"],
                            "pin_name": pin["pin_name"],
                            "pin_type": pin["pin_type"],
                            "net": global_key,
                            **({"no_connect": True} if pin.get("no_connect") else {}),
                        }
                    )

        for pin in s_res["unconnected_pins"]:
            scoped_cid = f"{scope_prefix}{pin['comp_id']}"
            if scoped_cid in comp_index:
                comp_index[scoped_cid]["pins"].append(
                    {
                        "pin_num": pin["pin_num"],
                        "pin_name": pin["pin_name"],
                        "pin_type": pin["pin_type"],
                        "net": None,
                        "no_connect": False,
                    }
                )

        for pin in s_res.get("no_connect_pins") or []:
            scoped_cid = f"{scope_prefix}{pin['comp_id']}"
            if scoped_cid in comp_index:
                comp_index[scoped_cid]["pins"].append(
                    {
                        "pin_num": pin["pin_num"],
                        "pin_name": pin["pin_name"],
                        "pin_type": pin["pin_type"],
                        "net": None,
                        "no_connect": True,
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
        "no_connect_pins": all_no_connect,
        "global_nets": sorted(global_net_set),
    }


def _has_signal_token(text: str, keywords: tuple[str, ...]) -> bool:
    """按英文字符边界匹配信号关键字，兼容 SCL1/CS1 等数字后缀并防止 SCLK 误命中 SCL。"""
    return any(re.search(rf"(?<![A-Z]){re.escape(kw)}(?![A-Z])", text) for kw in keywords)


def _has_hw_token(text: str, keywords: tuple[str, ...]) -> bool:
    """按英文/数字边界匹配硬件引脚功能关键字。"""
    upper = str(text or "").upper()
    for kw in keywords:
        # 短功能名须独立出现，避免把 MD_LED、SWC_LED、VCL_STATUS 当作专用脚。
        boundary = "[A-Z0-9_]" if kw in {"MD", "SWC", "VCL"} else "[A-Z0-9]"
        if re.search(rf"(?<!{boundary}){re.escape(kw)}(?!{boundary})", upper):
            return True
    return False


_GPIO_ALIAS_RE = re.compile(r"^(?:P[A-K]\d{1,2}|GPIO\d{1,3}|IO\d{1,2}|P\d\.\d{1,2}|P\d{3})$", re.IGNORECASE)
_VCAP_PIN_RE = re.compile(r"(?<![A-Z0-9_])VCAP(?:_?\d+)?(?![A-Z0-9_])", re.IGNORECASE)
_DEBUG_HW_TOKENS = (
    "SWDIO",
    "SWCLK",
    "SWIO",
    "SWC",
    "SWO",
    "TRACESWO",
    "JTDOTRACESWO",
    "JTAG",
    "JTMS",
    "JTCK",
    "JTDI",
    "JTDO",
    "NJTRST",
    "TMS",
    "TCK",
    "TDI",
    "TDO",
    "TRST",
)
_CLOCK_HW_TOKENS = (
    "OSC_IN",
    "OSC_OUT",
    "OSCIN",
    "OSCOUT",
    "OSC32_IN",
    "OSC32_OUT",
    "OSC32IN",
    "OSC32OUT",
    "XTAL",
    "XTAL1",
    "XTAL2",
    "XI",
    "XO",
    "XIN",
    "XOUT",
    "HSE_IN",
    "HSE_OUT",
    "LSE_IN",
    "LSE_OUT",
)
_CHIP_RESET_TOKENS = ("NRST", "XRSN", "CHIP_PU", "CHIP_EN")
_RESET_BOOT0_TOKENS = _CHIP_RESET_TOKENS + ("RESET", "NRESET", "RST", "MCLR", "BOOT0")
_VREF_ANALOG_PIN_RE = re.compile(
    r"(?<![A-Z0-9_])(?:VREF(?:HI|LO)[A-D]?|VREF_ADC|DSI_REXT|CSI_REXT|FB_DCDC|EN_DCDC)(?![A-Z0-9_])",
    re.IGNORECASE,
)
_ESP_MCU_NAME_RE = re.compile(r"(?:ESP32|ESP8266|ESP[-_]?12|ESP[-_]?WROOM|ESP[-_]?WROVER)", re.IGNORECASE)
_USB_DIFF_NET_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:USB[12]?_?D[PMN](?:[+-]|\b|_)|USBD[+-]|USBD_[PM]|OTG(?:_FS|_HS)?_?D[PMN]|CC[12])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_USB_HW_TOKENS = (
    "USB_DM",
    "USB_DP",
    "USBDM",
    "USBDP",
    "USB1DM",
    "USB1DP",
    "USB2DM",
    "USB2DP",
    "USB_DN",
    "USB_D_P",
    "USB_D_N",
    "OTG_DM",
    "OTG_DP",
    "OTG_FS_DM",
    "OTG_FS_DP",
    "OTG_HS_DM",
    "OTG_HS_DP",
    "USBD_M",
    "USBD_P",
)
_USB_CONNECTOR_PIN_TOKENS = ("DP", "DM", "DP1", "DP2", "DN1", "DN2", "D+", "D-", "USB_DP", "USB_DM", "USBD+", "USBD-")
_PERIPH_NET_TOKENS = ("LED", "KEY", "BTN", "BUTTON", "PWM", "I2C", "SPI", "UART", "SCL", "SDA", "MOSI", "MISO", "TX", "RX", "GPIO")
_RESERVED_COMP_TOKENS = ("NC", "DNC", "DNP", "DNI", "NM", "NF", "NOPOP", "NO_POP", "UNPOP", "RESERVED", "TESTPOINT")


def _is_usb_connector_peer(peer: dict[str, Any]) -> bool:
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if any(k in name for k in ("TYPE-C", "TYPE_C", "USB-C", "USB_C", "MICRO_USB", "MINI_USB", "USB")):
        return True
    if des.startswith(("J", "P", "CN", "CON", "USB")):
        if pname in _USB_CONNECTOR_PIN_TOKENS or _has_hw_token(pname, ("DP", "DM", "DP1", "DP2", "DN1", "DN2", "USB_DP", "USB_DM")):
            return True
    return False


_POWER_PREFIX_TOKEN_RE = re.compile(
    r"^(?:A|D|P|IO)?(?:VDD|VCC|VSS|VEE|VBAT|VBUS|VREF|LDO)[A-Z0-9]*$",
    re.IGNORECASE,
)


def _split_pin_segments(pin_name: str) -> list[str]:
    result: list[str] = []
    for seg in re.split(r"[/\\,\s()]+", str(pin_name or "")):
        s = seg.strip()
        if not s:
            continue
        if "-" in s:
            sub = [part.strip() for part in s.split("-") if part.strip()]
            if sub and _POWER_PREFIX_TOKEN_RE.match(sub[0]):
                result.append(s)
            else:
                result.extend(sub)
        elif "_" in s:
            result.append(s)
            sub_u = [part.strip() for part in s.split("_") if part.strip()]
            if sub_u and not _POWER_PREFIX_TOKEN_RE.match(sub_u[0]):
                for part in sub_u:
                    if _GPIO_ALIAS_RE.match(part):
                        result.append(part)
        else:
            result.append(s)
    return result


def _has_gpio_alias(pin_name: str) -> bool:
    return any(_GPIO_ALIAS_RE.match(seg) for seg in _split_pin_segments(pin_name))


def _is_esp_chip_enable_pin(pin_name: str, mcu_name: str = "") -> bool:
    """判断引脚是否为无 GPIO 复用名的独立 EN 或通用 CHIP_PU/CHIP_EN 芯片复位使能脚（不误伤外设 LED_EN/3V3-EN/PWR-EN）。"""
    if _has_hw_token(pin_name, ("CHIP_PU", "CHIP_EN")):
        return True
    if _has_gpio_alias(pin_name):
        return False
    raw_segs = [s.strip().upper() for s in re.split(r"[/\\,\s()]+", str(pin_name or "")) if s.strip()]
    if "EN" in raw_segs:
        return True
    return False


def _is_crystal_peer(peer: dict[str, Any]) -> bool:
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if des.startswith(("Y", "X", "XTAL")):
        return True
    if any(k in name for k in ("MHZ", "KHZ", "XTAL", "CRYSTAL", "OSC")):
        return True
    return _has_hw_token(pname, ("OSC", "OSC1", "OSC2", "XTAL", "XI", "XO", "XIN", "XOUT"))


def _is_debug_header_peer(peer: dict[str, Any], allow_generic_header: bool = False) -> bool:
    """判断对端器件是否为调试接口/下载排针，避免仅凭 J* 位号前缀误伤屏幕/触摸 FPC 插座。"""
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if any(
        k in name
        for k in (
            "LED",
            "KEY",
            "BUTTON",
            "SENSOR",
            "IMU",
            "OLED",
            "LCD",
            "TOUCH",
            "DISPLAY",
            "PANEL",
            "FPC",
            "FFC",
            "CAM",
            "USB",
            "TYPE-C",
            "UART",
            "SHW",
            "FH26",
            "AFC01",
        )
    ):
        return False
    if des.startswith(("SWD", "DBG", "JTAG")):
        return True
    if any(k in name for k in ("SWD", "JTAG", "DEBUG", "STLINK", "ST-LINK", "DAP", "CMSIS", "ISP", "PROG")):
        return True
    if _has_hw_token(pname, ("SWDIO", "SWCLK", "SWD", "JTAG", "TMS", "TCK", "TDI", "TDO", "TRST")):
        return True
    if allow_generic_header and (
        des.startswith(("J", "P", "CN", "HDR", "CON"))
        or any(k in name for k in ("HEADER", "HDR", "CONN", "PZ2.54", "PINHEADER"))
    ):
        return True
    return False


def _is_software_gpio(
    pin_name: str,
    net_name: str | None,
    role: str,
    peers: list[dict[str, Any]] | None = None,
    *,
    mcu_name: str = "",
) -> bool:
    """结合复用能力与实际连接外设/网络判断引脚是否允许软件 GPIO 操作。"""
    if role in {"POWER", "RF", "ANALOG"}:
        return False
    if role == "RESET_BOOT" and _has_hw_token(pin_name, ("MD",)):
        return False
    if _is_esp_chip_enable_pin(pin_name, mcu_name):
        return False

    peers_list = peers or []
    segments = _split_pin_segments(pin_name)
    has_alias = any(_GPIO_ALIAS_RE.match(seg) for seg in segments)
    pin_str = str(pin_name or "")
    net_str = str(net_name or "")

    # 1. 无普通 GPIO 复用名的纯专用脚（NRST/BOOT0/电源/地/无复用晶振或调试脚）直接置 False
    if not has_alias:
        if any(_is_ground_net(seg) or _is_power_rail_net(seg) for seg in segments):
            return False
        if _has_hw_token(pin_str, _RESET_BOOT0_TOKENS + _CLOCK_HW_TOKENS + _DEBUG_HW_TOKENS):
            return False
        if role in {"RESET_BOOT", "CLOCK", "SWD"}:
            return False

    if _has_hw_token(pin_str, _CHIP_RESET_TOKENS) or _has_hw_token(net_str, _CHIP_RESET_TOKENS + ("BOOT0",)):
        return False

    # 2. 具备 GPIO 复用能力的晶振脚/下载口：结合实际网络名或对端器件判断是否按专用硬件连接
    has_clock_alias = _has_hw_token(pin_str, _CLOCK_HW_TOKENS)
    has_debug_alias = _has_hw_token(pin_str, _DEBUG_HW_TOKENS)

    if has_clock_alias:
        is_osc_net = _has_hw_token(net_str, _CLOCK_HW_TOKENS + ("OSC", "HSE", "LSE", "XTAL", "CLK"))
        if is_osc_net or any(_is_crystal_peer(p) for p in peers_list):
            return False
        if not has_debug_alias:
            return role != "SWD"

    if has_debug_alias:
        is_dbg_net = _has_hw_token(net_str, _DEBUG_HW_TOKENS + ("SWD", "DBG", "DEBUG"))
        is_periph_net = _has_hw_token(net_str, _PERIPH_NET_TOKENS)
        if is_dbg_net or (
            any(_is_debug_header_peer(p, allow_generic_header=True) for p in peers_list) and not is_periph_net
        ):
            return False
        return True

    if _has_hw_token(net_str, _DEBUG_HW_TOKENS + ("SWD",)) or _has_hw_token(net_str, _CLOCK_HW_TOKENS):
        return False
    if any(_is_crystal_peer(p) for p in peers_list):
        return False

    # 3. USB 专用差分脚（含 PA11/PA12 等具备 GPIO 复用能力的 USB 口）：连向 USB 接口或 USB 差分网络时禁操作
    has_usb_pin_alias = _has_hw_token(pin_str, _USB_HW_TOKENS) or any(
        k in pin_str.upper() for k in ("USB_D", "USBD", "OTG")
    )
    is_usb_net = _has_hw_token(net_str, _USB_HW_TOKENS) or bool(_USB_DIFF_NET_RE.search(net_str))
    is_periph_net = _has_hw_token(net_str, _PERIPH_NET_TOKENS)
    has_usb_peer = any(_is_usb_connector_peer(p) for p in peers_list)
    if role == "USB" or is_usb_net:
        return False
    if has_usb_pin_alias and has_usb_peer:
        return False
    if has_usb_peer and not is_periph_net:
        return False

    return True


def _classify_signal_role(
    pin_name: str,
    net_name: str | None,
    peer_designators: list[str],
    peers: list[dict[str, Any]] | None = None,
    *,
    mcu_name: str = "",
) -> str:
    """根据引脚名、网络名与对端器件类型推断信号功能角色。"""
    net_name = _strip_auto_net_scope_prefix(net_name)
    # 芯片复位和使能优先于按键等对端线索；开关电源和参考脚须排除 GPIO 复用名。
    if _has_hw_token(pin_name, _CHIP_RESET_TOKENS) or _has_hw_token(net_name, _CHIP_RESET_TOKENS) or _is_esp_chip_enable_pin(pin_name, mcu_name):
        return "RESET_BOOT"
    if _has_hw_token(pin_name, ("ANT", "RF_ANT")):
        return "RF"
    has_alias = _has_gpio_alias(pin_name)
    if not has_alias:
        if _has_hw_token(pin_name, ("VSW", "VFBSW", "VCL", "VREGENZ")) or _VCAP_PIN_RE.search(pin_name or ""):
            return "POWER"
        if _VREF_ANALOG_PIN_RE.search(pin_name or ""):
            return "ANALOG"
    has_md = _has_hw_token(pin_name, ("MD",))
    if has_md and (not has_alias or _has_hw_token(net_name, ("MD", "BOOT", "BOOT0"))):
        return "RESET_BOOT"
    if not net_name:
        return "UNCONNECTED"
    combined = f"{pin_name} {net_name}".upper()
    peers_upper = " ".join(peer_designators).upper()
    peers_list = peers or []

    if any(_is_ground_net(name) or _is_power_rail_net(name) or _CORE_GND_PIN_RE.fullmatch(name)
           for name in (pin_name or "", net_name)):
        return "POWER"
    if has_alias:
        net_upper = str(net_name or "").upper()
        is_periph_net = _has_hw_token(net_name, _PERIPH_NET_TOKENS)
        is_usb_net = (
            _has_hw_token(net_name, _USB_HW_TOKENS)
            or bool(_USB_DIFF_NET_RE.search(net_upper))
            or (_has_hw_token(net_name, ("DM", "DP")) and not is_periph_net)
        )
        if is_usb_net or (any(_is_usb_connector_peer(p) for p in peers_list) and not is_periph_net):
            return "USB"
    elif bool(_USB_DIFF_NET_RE.search(combined)) or any(k in combined for k in ("DM", "DP", "CC1", "CC2")):
        return "USB"
    if has_alias:
        is_dbg_net = _has_hw_token(net_name, _DEBUG_HW_TOKENS + ("SWD", "DBG", "DEBUG"))
        is_periph_net = _has_hw_token(net_name, _PERIPH_NET_TOKENS)
        pin_has_dbg_alias = _has_hw_token(pin_name, _DEBUG_HW_TOKENS)
        if is_dbg_net or (
            any(_is_debug_header_peer(p, allow_generic_header=pin_has_dbg_alias) for p in peers_list)
            and not is_periph_net
        ):
            return "SWD"
    elif _has_hw_token(combined, _DEBUG_HW_TOKENS + ("SWD",)):
        return "SWD"
    if _has_signal_token(combined, ("SCL", "SDA", "I2C")):
        return "I2C"
    if _has_signal_token(combined, ("SCLK", "SCK", "MOSI", "MISO", "SPI", "NSS", "CS", "CSN")):
        return "SPI"
    if re.search(r"(?:^|[^A-Z0-9])LED(?:_|$)", str(net_name or "").upper()):
        return "LED"
    if any(k in combined for k in ("UART", "USART", "TXD", "RXD", "_TX", "_RX", "TX_", "RX_")):
        return "UART"
    if has_alias:
        if _has_hw_token(net_name, _CLOCK_HW_TOKENS + ("OSC", "HSE", "LSE", "XTAL")) or any(
            _is_crystal_peer(p) for p in peers_list
        ):
            return "CLOCK"
    elif any(k in combined for k in ("OSC", "XTAL", "HSE", "LSE")) or any(_is_crystal_peer(p) for p in peers_list):
        return "CLOCK"
    # MD 复用脚已按网络词元判定，不能再因 REBOOT_LED 等子串命中 BOOT。
    if any(k in combined for k in ("NRST", "RESET", "RST")) or (not has_md and "BOOT" in combined):
        return "RESET_BOOT"
    if any(k in combined for k in ("KEY", "BTN", "BUTTON")) or any(p.startswith("SW") for p in peer_designators):
        return "BUTTON"
    if "LED" in combined or "LED" in peers_upper or any(k in combined for k in ("ROW", "COL")):
        return "LED"
    return "GPIO"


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


_GND_TOKENS = frozenset({"GND", "VSS", "AGND", "DGND", "PGND", "SGND", "GNDA", "GNDD", "EARTH", "PE"})
_PWR_TOKENS = frozenset(
    {
        "VCC",
        "VDD",
        "AVCC",
        "AVDD",
        "DVCC",
        "DVDD",
        "PVDD",
        "IOVDD",
        "VDDIO",
        "VBUS",
        "VBAT",
        "VIN",
        "VREF",
        "3V3",
        "5V",
        "1V8",
        "2V5",
        "12V",
        "24V",
        "V3P3",
        "V5P0",
        "V1P8",
    }
)
_PWR_EXCLUDE_RE = re.compile(
    r"^(?:EN|CTRL|PG|PGOOD|FLT|FAULT|DET|ADC|MON|SENSE|SW|ENABLE|CONTROL|DETECT|MONITOR|STATUS|PRESENT)\d*$",
    re.IGNORECASE,
)
_PWR_VOLTAGE_RE = re.compile(r"^\+?\d+(?:[._P]\d+)?V$|^V\d+(?:P\d+)?$")


def _split_net_tokens(net_name: str | None) -> list[str]:
    if not net_name:
        return []
    return [tok for tok in re.split(r"[^A-Za-z0-9.+]+", net_name.strip().upper()) if tok]


def _strip_auto_net_scope_prefix(net_name: str | None) -> str:
    name = (net_name or "").strip()
    match = re.fullmatch(r"s\d+:(?:.+:)?(N\$\d+)", name)
    return match.group(1) if match else name


def _is_ground_net(net_name: str | None) -> bool:
    net_name = _strip_auto_net_scope_prefix(net_name)
    if not net_name:
        return False
    upper = net_name.strip().upper()
    if upper in _GND_TOKENS:
        return True
    tokens = _split_net_tokens(upper)
    return any(tok in _GND_TOKENS for tok in tokens)


def _is_power_rail_net(net_name: str | None) -> bool:
    net_name = _strip_auto_net_scope_prefix(net_name)
    if not net_name or _is_ground_net(net_name):
        return False
    upper = net_name.strip().upper()
    tokens = _split_net_tokens(upper)
    if not tokens:
        return False
    if any(_PWR_EXCLUDE_RE.fullmatch(tok) for tok in tokens):
        return False
    for tok in tokens:
        clean_tok = tok.lstrip("+")
        if clean_tok in _PWR_TOKENS:
            return True
        if clean_tok.startswith(("VCC", "VDD", "AVCC", "AVDD", "DVCC", "DVDD", "VBUS", "VBAT")):
            return True
        if _PWR_VOLTAGE_RE.match(clean_tok):
            return True
    return False


def _classify_component_kind(comp: dict[str, Any]) -> str:
    des = str(comp.get("designator") or "").strip().upper()
    name = str(comp.get("name") or "").strip().upper()
    pins = comp.get("pins") or []
    is_ic_des = des.startswith(("U", "IC"))
    if des.startswith("LED") or (des.startswith("D") and "LED" in name):
        return "LED"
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
    if _has_hw_token(text_fields, _RESERVED_COMP_TOKENS):
        return True
    return any(zh in text_fields for zh in ("不焊", "空贴", "预留", "测试点"))


def _parse_resistance_ohms(value: Any) -> float | None:
    text = str(value).strip().upper()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([RKM]?)(\d*)\s*(?:Ω|OHMS?)?", text)
    if not match:
        return None
    number, unit, fraction = match.groups()
    if fraction:
        if not unit or "." in number:
            return None
        number += "." + fraction
    return float(number) * {"": 1, "R": 1, "K": 1000, "M": 1000000}[unit]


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
            return "GND", other_net, res_label
        if _is_power_rail_net(other_net):
            return "POWER", other_net, res_label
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

    nets = topology.get("nets") or {}
    components = topology.get("components") or {}

    pullups: list[tuple[str, str]] = []
    pulldowns: list[tuple[str, str]] = []
    filter_caps: list[tuple[str, str]] = []
    led_notes: list[str] = []
    switch_notes: list[str] = []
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

        if term_kind == "GND":
            _add_hint("active_high")
            if "KATHODE" in other_net_u or "CATHODE" in other_net_u or other_pin_u in {"K", "CATHODE", "-"} or pin_u in {"A", "ANODE", "+"}:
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
            if "ANODE" in other_net_u or other_pin_u in {"A", "ANODE", "+"} or pin_u in {"K", "CATHODE", "-"}:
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
        elif kind == "SWITCH":
            direct_switches.append((comp, m_pin_num))
        elif kind in {"IC", "CONNECTOR"}:
            direct_ics.append((comp, m_pin_name))

    # 二度追踪串联电阻之后的 LED / 按键 / IC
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
            for _, rail in pullups[:2]:
                _add_hint(f"external_pullup:{rail}")
            segments.append(f"经 {pullups[0][0]} 上拉至 {pullups[0][1]}")
        if pulldowns:
            _add_hint("external_pulldown")
            segments.append(f"经 {pulldowns[0][0]} 下拉至 {pulldowns[0][1]}")

    if filter_caps:
        segments.append(f"经 {filter_caps[0][0]} 接地滤波")

    return "；".join(segments), drive_hints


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
_CORE_POWER_PIN_RE = re.compile(
    r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD|IOVDD|VDDIO|VDD_CORE)(?:\d+|[A-Z]?)(?:_(?:\d+|IO|CORE|\d+V\d*))?$",
    re.IGNORECASE,
)
_CORE_GND_PIN_RE = re.compile(r"^(?:GND|VSS|AGND|DGND|PGND|SGND|GNDA|GNDD|VSSA|VSSD)\d*$", re.IGNORECASE)
_AUX_POWER_PIN_TOKENS = frozenset({"VBAT", "VREF", "VREF+", "VREF-", "VBUS", "VOUT"})
_STRICT_PWR_PIN_EXACT = frozenset({"3V3", "3.3V", "5V", "5.0V", "1V8", "1.8V", "12V", "24V", "VIN"})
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


def _is_strict_power_or_gnd_pin(pin_name: str) -> tuple[bool, bool]:
    """严格判断引脚名是否为明确供电/地脚，返回 (is_power_or_gnd, is_core_supply)。"""
    raw = str(pin_name or "").strip()
    if not raw or _has_gpio_alias(raw):
        return False, False
    segs = [s.strip().upper() for s in re.split(r"[/\\,\s]+", raw) if s.strip()]
    if not segs:
        return False, False
    if any(_PWR_EXCLUDE_RE.fullmatch(tok) for tok in _split_net_tokens(raw)):
        return False, False
    has_aux = False
    for seg in segs:
        clean = seg.lstrip("+")
        if _CORE_GND_PIN_RE.match(clean) or _CORE_POWER_PIN_RE.match(clean) or clean in _STRICT_PWR_PIN_EXACT:
            return True, True
        if clean in _AUX_POWER_PIN_TOKENS:
            has_aux = True
    if has_aux:
        return True, False
    return False, False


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
                seen_designators[des].append(
                    {
                        "id": comp["id"],
                        "symbol_uuid": comp.get("symbol_uuid") or "",
                        "part_id": comp.get("part_id") or "",
                        "multipart": bool(sym.get("multipart", False)),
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
        for mp in rail_pins:
            mdes = str(mp.get("designator") or "").strip()
            if not mdes or mdes not in grouped_comps_diag:
                continue
            mc = grouped_comps_diag[mdes]
            if mc["kind"] in {"IC", "LED"}:
                active_loads.add(mdes)
            if not _is_ignored_reserved_component(mc, "") and _is_decoupling_capacitor(mc):
                other_nets = {str(p.get("net") or "") for p in mc["pins"] if p.get("net") and p.get("net") != net_name}
                if any(_is_ground_net(on) for on in other_nets):
                    decoupling_caps.add(mdes)
        if not decoupling_caps and (rail_pin_count >= 10 or len(active_loads) >= 3):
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

    return {
        "issue_count": len(issues),
        "issues": issues,
        "part_class_summary": dict(part_class_counts),
    }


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
                    raw_id = json.loads(raw_id)
                except json.JSONDecodeError:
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
        for pnum in sorted(sp, key=lambda x: (0, int(x)) if x.isdigit() else (1, x)):
            snet, is_auto, aliases_tuple = sp[pnum]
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
                if hit_nets:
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
    pt_to_pin: dict[tuple[float, float], dict[str, Any]] = {}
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
            pt_to_pin.setdefault(
                (px, py),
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
    for sch in parsed.get("schematics") or []:
        sheet_title = sch.get("title") or sch.get("schematic") or ""
        for seg in sch.get("wire_segments") or []:
            x1 = round(float(seg.get("start_x") or 0.0), 2)
            y1 = round(float(seg.get("start_y") or 0.0), 2)
            x2 = round(float(seg.get("end_x") or 0.0), 2)
            y2 = round(float(seg.get("end_y") or 0.0), 2)
            xs.extend([x1, x2])
            ys.extend([y1, y2])
            wire_net = str(seg.get("net") or "")
            p1 = pt_to_pin.get((x1, y1))
            p2 = pt_to_pin.get((x2, y2))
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
        entry = grouped.get(des)
        if entry is None:
            grouped[des] = {
                "designator": des,
                "name": str(comp.get("name") or "").strip(),
                "footprint": str(comp.get("footprint") or "").strip(),
                "lcsc_id": str(comp.get("lcsc_id") or "").strip(),
                "part_class": str(comp.get("part_class") or "").strip(),
                "sheet": str(comp.get("sheet") or "").strip(),
                "kind": _classify_component_kind(comp),
                "pins": list(comp.get("pins") or []),
            }
        else:
            for field in ("name", "footprint", "lcsc_id", "part_class", "sheet"):
                if not entry[field] and comp.get(field):
                    entry[field] = str(comp.get(field) or "").strip()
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
                "lcsc_id": item["lcsc_id"],
                "part_class": item["part_class"],
                "kind": item["kind"],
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
        is_crystal = des_u.startswith(("Y", "X", "XTAL")) or any(k in name_u for k in ("MHZ", "KHZ", "XTAL", "CRYSTAL"))
        is_transistor = des_u.startswith(("Q", "VT", "MOS"))
        is_power_ic = kind == "IC" and (
            _POWER_IC_NAME_RE.search(name_u) is not None or (len(rails) >= 2 and des_u != mcu_des)
        )

        if kind == "CAPACITOR" and rails and has_gnd:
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
    power_on_review = _build_power_on_review(parsed, topology, diagnostics, pcb_consistency, review)
    health = parsed.get("project_health") or {}
    result = {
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
