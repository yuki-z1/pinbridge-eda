"""从图页几何连接恢复网表，跨页合并网络别名与器件引脚。"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from ..eprj3_parser import _TEMPLATE_RE
from .signal_rules import _is_multibit_bus_name, _select_canonical_net_name

_EPS = 0.1
_SNAP_GRID_SIZE = 1.0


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
            pins_raw = [p for p in pins_raw if p.get("part_id") == comp_part_id]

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
            pins_raw = [p for p in pins_raw if p.get("part_id") == b_part_id]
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
    # A sheet may tie two global labels together without any component on that sheet.
    for root, labels in root_to_explicit_names.items():
        if len(labels) > 1:
            groups.setdefault(root, [])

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


def _component_value(comp: dict[str, Any]) -> str:
    value = str(comp.get("value") or (comp.get("attributes") or {}).get("Value") or "").strip()
    return "" if _TEMPLATE_RE.match(value) else value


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
                    "value": _component_value(comp),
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
                while global_key in alias_to_canon or global_key in merged_nets:
                    global_key = f"{scope_prefix}{global_key}"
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
