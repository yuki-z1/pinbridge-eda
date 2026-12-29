"""原理图页内的符号中心间距与显式图框初筛，坐标沿用原图单位。"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any

from .topology.netlist_builder import transform_pin_tip


SCH_SYMBOL_OVERLAP_CODE = "SCH_SYMBOL_OVERLAP"
SCH_LABEL_OVERLAP_CODE = "SCH_LABEL_OVERLAP"
SCH_OUT_OF_FRAME_CODE = "SCH_OUT_OF_FRAME"
SCH_IN_TITLE_BLOCK_CODE = "SCH_IN_TITLE_BLOCK"
STANDARD_FRAME_SIZES = {
    "A4": (1170.0, 825.0), "A3": (1655.0, 1170.0), "A2": (2340.0, 1655.0),
    "A1": (3310.0, 2340.0), "A0": (4680.0, 3310.0),
    "LETTER": (1100.0, 850.0), "TABLOID": (1700.0, 1100.0),
}
_PAPER = re.compile(r"(?<![A-Z0-9])(A[0-4]|LETTER|TABLOID)(?![A-Z0-9])")


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and not isinstance(value, bool) else None


def _legacy_frames(sch):
    """兼容尚未分离 drawing_frames 的解析结果，ATTR 可先于或晚于实例。"""
    records = sch.get("records") or {}
    attrs = defaultdict(dict)
    components = []
    entries = records.items() if isinstance(records, dict) else enumerate(records)
    for record_key, rec in entries:
        data = rec.get("data") or {}
        if rec.get("type") == "ATTR":
            parent = data.get("parentId") or data.get("componentId") or data.get("belongTo")
            key = data.get("key") or data.get("name")
            if parent and key:
                attrs[str(parent)][str(key)] = data.get("value", data.get("val"))
        elif rec.get("type") == "COMPONENT":
            ident = rec.get("id") or str(record_key).removeprefix("COMPONENT:")
            components.append((str(ident), data))
    for ident, data in components:
        inline = data.get("attrs")
        values = {**(inline if isinstance(inline, dict) else {}), **attrs[ident]}
        device = (sch.get("embedded_devices") or {}).get(str(values.get("Device"))) or {}
        values = {**(device.get("attributes") or {}), **values}
        uuid = values.get("Symbol") or data.get("symbol_uuid") or data.get("symbolUuid")
        symbol = (sch.get("embedded_symbols") or {}).get(str(uuid)) or {}
        name = str(values.get("DeviceName") or data.get("DeviceName") or "")
        if symbol.get("meta_doc_type") == 20 or "drawing-symbol" in name.lower():
            yield dict(device_name=name, symbol_title=symbol.get("title"), x=data.get("x"), y=data.get("y"),
                       width=values.get("Width"), height=values.get("Height"),
                       size=values.get("Size"), page_size=values.get("Page Size"))


def _paper(*values):
    for value in values:
        match = _PAPER.search(str(value or "").upper())
        if match:
            return match[1]
    return None


def _objects(sch):
    for key, field, kind in (("components", "designator", "component"), ("net_flag_nodes", "net", "net_flag")):
        for obj in sch.get(key) or []:
            name = str(obj.get(field) or "").strip()
            x, y = _number(obj.get("x")), _number(obj.get("y"))
            if name and x is not None and y is not None:
                yield dict(kind=kind, name=name, x=x, y=y)


def _resolve_sheet_frame(sch):
    """取首个尺寸有效的显式图框。模板名优先，避免虚高的属性掩盖越界。"""
    for frame in sch.get("drawing_frames") or _legacy_frames(sch):
        template = _paper(frame.get("device_name"), frame.get("symbol_title"))
        size = _paper(frame.get("size"), frame.get("page_size"))
        w, h = _number(frame.get("width")), _number(frame.get("height"))
        has_dimensions = (w or 0) > 0 and (h or 0) > 0
        if template:
            tw, th = STANDARD_FRAME_SIZES[template]
            if not has_dimensions:
                w, h = tw, th
            elif abs(w - th) > 40 or abs(h - tw) > 40:
                w, h = min(w, tw), min(h, th)
        elif not has_dimensions:
            if not size:
                continue
            w, h = STANDARD_FRAME_SIZES[size]
        x, y = _number(frame.get("x")) or 0.0, _number(frame.get("y")) or 0.0
        # 方向以全页可用的纵坐标为准，包括尚未标注位号的对象。
        ys = (_number(obj.get("y")) for key in ("components", "net_flag_nodes") for obj in sch.get(key) or [])
        highest = max((value for value in ys if value is not None), default=None)
        low, high = (y - h, y) if highest is not None and highest < y - 1.0 else (y, y + h)
        bounds = dict(label=template or size or "自定义", min_x=x, max_x=x + w, min_y=low, max_y=high,
                      width=w, height=h)
        return bounds, frame
    return None, None


def resolve_sheet_frame_bounds(sch: dict[str, Any]) -> dict[str, Any] | None:
    return _resolve_sheet_frame(sch)[0]


def _title_block_bounds(frame, bounds):
    """仅采信未旋转、未镜像图框中靠右下的小矩形，排除整页 PART.BBOX。"""
    bbox = frame.get("part_bbox")
    if (frame.get("is_mirror") or _number(frame.get("rotation", 0)) != 0
            or not isinstance(bbox, (list, tuple)) or len(bbox) != 4
            or any(type(v) not in (int, float) or _number(v) is None for v in bbox)):
        return None
    x1, y1, x2, y2 = map(float, bbox)
    left, right = sorted((x1, x2))
    bottom, top = sorted((y1, y2))
    w, h = bounds["width"], bounds["height"]
    # A4 标题栏横跨中线，按中心和靠近右下角的两条边判断。
    if not (0 < left < right < w and 0 < bottom < top <= h / 2
            and left + right > w and right > .75 * w and bottom < .25 * h
            and (right - left) * (top - bottom) <= .35 * w * h):
        return None
    x, y = bounds["min_x"], bounds["min_y"]
    return x + left, y + bottom, x + right, y + top


def _near_pairs(objects):
    # 网格只筛候选，跨格近邻也按未舍入的欧氏距离判断。
    grid = defaultdict(list)
    for obj in objects:
        kind = obj["kind"]
        limit = 8.5 if kind == "net_flag" else 5.0
        x, y = obj["x"], obj["y"]
        col, row = math.floor(x / limit), math.floor(y / limit)
        for i in range(col - 1, col + 2):
            for j in range(row - 1, row + 2):
                for other in grid.get((kind, i, j), ()):
                    if obj["name"] == other["name"]:
                        continue
                    distance = math.hypot(x - other["x"], y - other["y"])
                    if distance < limit:
                        a, b = sorted((obj, other), key=lambda p: p["name"])
                        yield a, b, distance
        grid[kind, col, row].append(obj)


def _label_meta(data, default_axis):
    axis = data.get("yAxisDirection") or data.get("y_axis_direction")
    if axis not in ("up", "down"):
        axis = default_axis
    align = str(data.get("align") or data.get("alignType") or data.get("textAlign") or "LEFT_BOTTOM").strip().upper()
    font_size = _number(data.get("fontSize"))
    if font_size is None:
        font_size = _number(data.get("font_size"))
    return dict(
        rotation=_number(data.get("rotation")) or 0.0,
        align=align or "LEFT_BOTTOM",
        font_size=font_size,
        y_axis_direction=axis,
    )


def _net_labels(sch):
    labels = []
    seen_floating = Counter()
    default_axis = sch.get("y_axis_direction") or "down"
    records = sch.get("records") or {}
    entries = records.values() if isinstance(records, dict) else records
    for rec in entries:
        if not isinstance(rec, dict):
            continue
        kind = rec.get("type")
        data = rec.get("data") or {}
        if kind == "ATTR" and data.get("key") in ("NET", "_NETLABEL_"):
            if data.get("valueVisible") is False:
                continue
            val = str(data.get("value") or "").strip()
            x, y = _number(data.get("x")), _number(data.get("y"))
            if val and x is not None and y is not None:
                labels.append(dict(kind="net_label", name=val, x=x, y=y, **_label_meta(data, default_axis)))
                if data.get("key") == "_NETLABEL_":
                    seen_floating[(val, x, y)] += 1
        elif kind == "NETLABEL":
            val = str(data.get("net") or data.get("name") or data.get("text") or "").strip()
            x, y = _number(data.get("x")), _number(data.get("y"))
            if val and x is not None and y is not None:
                labels.append(dict(kind="net_label", name=val, x=x, y=y, **_label_meta(data, default_axis)))
    for fl in sch.get("floating_net_labels") or []:
        val = str(fl.get("value") or fl.get("name") or fl.get("net") or "").strip()
        x, y = _number(fl.get("x")), _number(fl.get("y"))
        if not val or x is None or y is None:
            continue
        key = (val, x, y)
        if seen_floating[key] > 0:
            seen_floating[key] -= 1
            continue
        labels.append(dict(kind="net_label", name=val, x=x, y=y, **_label_meta(fl, default_axis)))
    return labels


def _label_bbox(lbl, y_axis_direction="down"):
    """按保守字高（严格 < 10）与字宽、对齐、旋转与 Y 轴方向估算文字展开矩形 (x1, y1, x2, y2)。"""
    name = str(lbl.get("name") or "")
    h = 5.5
    font_size = _number(lbl.get("font_size"))
    if font_size is not None and font_size > 0:
        h = max(4.2, min(6.2, font_size * 0.56))
    w = max(7.0, len(name) * 4.5)
    align = str(lbl.get("align") or "LEFT_BOTTOM").strip().upper()
    if "RIGHT" in align:
        u0, u1 = -w, 0.0
    elif "LEFT" in align:
        u0, u1 = 0.0, w
    elif "CENTER" in align or "MID" in align:
        u0, u1 = -w / 2.0, w / 2.0
    else:
        u0, u1 = 0.0, w

    if "TOP" in align:
        v0, v1 = -h, 0.0
    elif "BOTTOM" in align:
        v0, v1 = 0.0, h
    elif "MIDDLE" in align or "CENTER" in align:
        v0, v1 = -h / 2.0, h / 2.0
    else:
        v0, v1 = 0.0, h

    rot = (_number(lbl.get("rotation")) or 0.0) % 360.0
    rad = math.radians(rot)
    c, s = math.cos(rad), math.sin(rad)
    axis = lbl.get("y_axis_direction")
    if axis not in ("up", "down"):
        axis = y_axis_direction if y_axis_direction in ("up", "down") else "down"
    sign_y = 1.0 if axis == "up" else -1.0
    lx, ly = lbl["x"], lbl["y"]
    xs, ys = [], []
    for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1)):
        du = u * c - v * s
        dv = u * s + v * c
        xs.append(lx + du)
        ys.append(ly + sign_y * dv)
    return min(xs), min(ys), max(xs), max(ys)


def _rect_overlap(a, b):
    return min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])


def _label_overlap_groups(labels, bboxes):
    """扫描线检出锚点过近或文字展开矩形交叠的标签对，并用并查集将 ≥3 连环压字合并为团簇。"""
    n = len(labels)
    if n < 2:
        return []
    anchor_limit = 6.5
    items = sorted(
        (min(bboxes[i][0], labels[i]["x"] - anchor_limit), i)
        for i in range(n)
    )
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x, y):
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    edges = []
    for pos, (_, i) in enumerate(items):
        li, bi = labels[i], bboxes[i]
        ix_max = max(bi[2], li["x"] + anchor_limit)
        iy_min = min(bi[1], li["y"] - anchor_limit)
        iy_max = max(bi[3], li["y"] + anchor_limit)
        for pos2 in range(pos + 1, n):
            left_j, j = items[pos2]
            if left_j > ix_max:
                break
            lj, bj = labels[j], bboxes[j]
            if max(bj[3], lj["y"] + anchor_limit) < iy_min or min(bj[1], lj["y"] - anchor_limit) > iy_max:
                continue
            dist = math.hypot(li["x"] - lj["x"], li["y"] - lj["y"])
            same = li["name"] == lj["name"]
            if same and dist <= 0.01:
                continue
            near = (same and dist < 4.5) or (not same and dist < anchor_limit)
            ox, oy = _rect_overlap(bi, bj)
            box_hit = ox >= 3.0 and oy >= 2.5
            if near or box_hit:
                edges.append((i, j, dist, ox, oy, near, box_hit))
                union(i, j)

    if not edges:
        return []
    comp_members = defaultdict(set)
    comp_edges = defaultdict(list)
    for edge in edges:
        root = find(edge[0])
        comp_members[root].add(edge[0])
        comp_members[root].add(edge[1])
        comp_edges[root].append(edge)

    groups = []
    for root, idxs in comp_members.items():
        sorted_members = sorted((labels[k] for k in idxs), key=lambda p: (p["name"], p["x"], p["y"]))
        groups.append((sorted_members, comp_edges[root]))
    groups.sort(key=lambda g: (g[0][0]["name"], g[0][0]["x"], g[0][0]["y"]))
    return groups


def _labels_on_component_body(sch, labels, bboxes):
    if not labels:
        return
    syms = sch.get("embedded_symbols") or {}
    default_axis = sch.get("y_axis_direction") or "down"
    for comp in sch.get("components") or []:
        des = str(comp.get("designator") or "").strip()
        cx, cy = _number(comp.get("x")), _number(comp.get("y"))
        if not des or cx is None or cy is None:
            continue
        sym = syms.get(comp.get("symbol_uuid") or "") or {}
        part_id = comp.get("part_id") or ""
        pins = [p for p in (sym.get("pins") or []) if not part_id or not p.get("part_id") or p.get("part_id") == part_id]
        rot = _number(comp.get("rotation", 0)) or 0.0
        mir = bool(comp.get("is_mirror"))
        axis = comp.get("y_axis_direction") or default_axis
        pin_pts = []
        for pin in pins:
            px, py = _number(pin.get("x")), _number(pin.get("y"))
            if px is not None and py is not None:
                pin_pts.append(transform_pin_tip(px, py, cx, cy, rot, mir, axis))
        core = None
        ref = None
        if len(pin_pts) >= 3:
            xs, ys = [p[0] for p in pin_pts], [p[1] for p in pin_pts]
            x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
            w, h = x2 - x1, y2 - y1
            if w >= 24.0 and h >= 24.0:
                mx, my = max(12.0, 0.22 * w), max(12.0, 0.22 * h)
                if x1 + mx < x2 - mx and y1 + my < y2 - my:
                    core = (x1 + mx, y1 + my, x2 - mx, y2 - my)
                    ref = ((x1 + x2) / 2, (y1 + y2) / 2)
        elif len(pin_pts) == 2:
            (p0x, p0y), (p1x, p1y) = pin_pts
            span = math.hypot(p1x - p0x, p1y - p0y)
            if span >= 16.0:
                mx, my = (p0x + p1x) / 2, (p0y + p1y) / 2
                if abs(p1x - p0x) >= abs(p1y - p0y):
                    hw, hh = min(8.0, 0.28 * span), 4.5
                else:
                    hw, hh = 4.5, min(8.0, 0.28 * span)
                core = (mx - hw, my - hh, mx + hw, my + hh)
                ref = (mx, my)
        for lbl, bb in zip(labels, bboxes):
            lx, ly = lbl["x"], lbl["y"]
            if core is not None and ref is not None:
                rx, ry = ref
                # 关键防误报：锚点在引脚端点附近且文字朝器件核心外侧背离展开时放行。
                if any(math.hypot(lx - px, ly - py) <= 2.5 for px, py in pin_pts):
                    tbx, tby = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                    if (tbx - lx) * (rx - lx) + (tby - ly) * (ry - ly) <= 0.0:
                        continue
                anchor_in = (
                    core[0] < lx < core[2] and core[1] < ly < core[3]
                    and not any(math.hypot(lx - px, ly - py) < 10.0 for px, py in pin_pts)
                )
                ox, oy = _rect_overlap(bb, core)
                box_in = max(ox, oy) >= 4.0 and min(ox, oy) >= 2.5
                if anchor_in or box_in:
                    reason = "anchor" if anchor_in else "bbox"
                    yield lbl, dict(kind="component", name=des, x=rx, y=ry), math.hypot(lx - rx, ly - ry), reason, ox, oy
            elif not pin_pts and math.hypot(lx - cx, ly - cy) < 5.0:
                yield lbl, dict(kind="component", name=des, x=cx, y=cy), math.hypot(lx - cx, ly - cy), "anchor", 0.0, 0.0


def _point(obj):
    return {key: obj[key] for key in ("name", "x", "y")}


def _location(obj):
    return f"{obj['name']} ({obj['x']}, {obj['y']})"


def _frame_hits(objects):
    components = sum(obj["kind"] == "component" for obj in objects)
    first = objects[0]
    return dict(component_count=components, net_flag_count=len(objects) - components, samples=objects[:6],
                targets=list(dict.fromkeys(obj["name"] for obj in objects))[:6],
                coords=dict(x=first["x"], y=first["y"]))


def check_schematic_layout(parsed_project: dict[str, Any]) -> list[dict[str, Any]]:
    """每对重叠单独告警（连环 ≥3 个标签互叠自动合并为团簇），越界与侵入标题栏分别逐页汇总。图页序号用于定位同名页。"""
    issues = []
    for index, sch in enumerate(parsed_project.get("schematics") or []):
        sheet = sch.get("title") or sch.get("schematic") or "Sheet1"
        common = dict(severity="warning", sheet=sheet, sheet_index=index)
        objects = list(_objects(sch))
        for a, b, distance in _near_pairs(objects):
            kind = a["kind"]
            label = "异网端口" if kind == "net_flag" else "器件"
            coords = dict(x=(a["x"] + b["x"]) / 2, y=(a["y"] + b["y"]) / 2, a=_point(a), b=_point(b))
            issues.append(dict(
                **common, code=SCH_SYMBOL_OVERLAP_CODE, kind=kind, targets=[a["name"], b["name"]],
                coords=coords, distance=round(distance, 2),
                message=f"图页 {sheet} 的{label}疑似重叠，{_location(a)} 与 {_location(b)} 中心间距 {distance:.2f}。",
                fix_hint_zh=f"拉开两个{label}的位置，核对网名、位号及导线端点，避免误读或误连。",
            ))

        default_axis = sch.get("y_axis_direction") or "down"
        labels = _net_labels(sch)
        bboxes = [_label_bbox(lbl, default_axis) for lbl in labels]
        for members, group_edges in _label_overlap_groups(labels, bboxes):
            if len(members) == 2:
                a, b = members
                _, _, distance, ox, oy, near, box_hit = group_edges[0]
                coords = dict(x=(a["x"] + b["x"]) / 2, y=(a["y"] + b["y"]) / 2, a=_point(a), b=_point(b))
                desc = "同网重复标签" if a["name"] == b["name"] else "异网网络标签"
                if near:
                    msg = f"图页 {sheet} 的{desc}锚点过近疑似重叠，{_location(a)} 与 {_location(b)} 间距 {distance:.2f}。"
                else:
                    msg = (f"图页 {sheet} 的{desc}文字展开矩形交叠（约 {ox:.1f} × {oy:.1f}），"
                           f"{_location(a)} 与 {_location(b)} 锚点间距 {distance:.2f}。")
                entry = dict(
                    **common, code=SCH_LABEL_OVERLAP_CODE, kind="net_label", subkind="label_pair",
                    targets=list(dict.fromkeys([a["name"], b["name"]])), coords=coords, distance=round(distance, 2),
                    message=msg,
                    fix_hint_zh="错开重叠网络标签并核对导线吸附位置或调整对齐方向，避免文字堆叠误读。",
                )
                if box_hit:
                    entry["overlap"] = dict(x=round(ox, 2), y=round(oy, 2))
                issues.append(entry)
            else:
                ordered = sorted(members, key=lambda p: (p["x"], p["y"], p["name"]))
                xs = [p["x"] for p in ordered]
                ys = [p["y"] for p in ordered]
                min_dist = min(e[2] for e in group_edges)
                targets = list(dict.fromkeys(p["name"] for p in ordered))[:6]
                coords = dict(
                    x=(min(xs) + max(xs)) / 2,
                    y=(min(ys) + max(ys)) / 2,
                    a=_point(ordered[0]),
                    b=_point(ordered[-1]),
                )
                issues.append(dict(
                    **common, code=SCH_LABEL_OVERLAP_CODE, kind="net_label", subkind="label_cluster",
                    label_count=len(ordered), pair_count=len(group_edges),
                    targets=targets, samples=[_point(p) for p in ordered[:6]],
                    coords=coords, distance=round(min_dist, 2),
                    message=(f"图页 {sheet} 存在 {len(ordered)} 个网络标签连环压字（{'、'.join(targets[:4])}"
                             f"{' 等' if len(ordered) > 4 else ''}），覆盖 X [{min(xs):g}, {max(xs):g}]、"
                             f"Y [{min(ys):g}, {max(ys):g}]，最小锚点间距 {min_dist:.2f}。"),
                    fix_hint_zh="将该排网络标签改为竖向引出、旋转避让或加大间距，避免文字连环堆叠误读。",
                ))

        for lbl, comp_pt, distance, reason, ox, oy in _labels_on_component_body(sch, labels, bboxes):
            coords = dict(x=lbl["x"], y=lbl["y"], a=_point(lbl), b=_point(comp_pt))
            if reason == "anchor":
                msg = f"图页 {sheet} 的网络标签 {_location(lbl)} 疑似压在器件本体 {_location(comp_pt)} 中心区。"
            else:
                msg = (f"图页 {sheet} 的网络标签 {_location(lbl)} 文字展开矩形压穿器件核心本体 "
                       f"{_location(comp_pt)}（交叠约 {ox:.1f} × {oy:.1f}）。")
            entry = dict(
                **common, code=SCH_LABEL_OVERLAP_CODE, kind="net_label", subkind="label_on_component",
                targets=[lbl["name"], comp_pt["name"]], coords=coords, distance=round(distance, 2),
                message=msg,
                fix_hint_zh="将网络标签移出器件本体中心区或改为朝外侧展开，避免压字遮挡位号或引脚。",
            )
            if reason == "bbox":
                entry["overlap"] = dict(x=round(ox, 2), y=round(oy, 2))
            issues.append(entry)

        frame, source = _resolve_sheet_frame(sch)
        if not frame:
            continue
        left, right = frame["min_x"], frame["max_x"]
        bottom, top = frame["min_y"], frame["max_y"]
        outside = [obj for obj in objects if not (left - 2 <= obj["x"] <= right + 2
                                                  and bottom - 2 <= obj["y"] <= top + 2)]
        if outside:
            hits = _frame_hits(outside)
            issues.append(dict(
                **common, **hits, code=SCH_OUT_OF_FRAME_CODE, frame=frame, out_of_frame_count=len(outside),
                message=(f"图页 {sheet} 的 {frame['label']} 图框（{frame['width']:g} × {frame['height']:g}）"
                         f"范围为 X [{left}, {right}]、Y [{bottom}, {top}]，"
                         f"{hits['component_count']} 个器件、{hits['net_flag_count']} 个端口越界，"
                         f"例如 {_location(outside[0])}。"),
                fix_hint_zh="将对象移回图框或换用更大图框，检查整页打印与导出预览是否完整。",
            ))

        block = _title_block_bounds(source, frame)
        if not block:
            continue
        left, bottom, right, top = block
        inside = [obj for obj in objects if left < obj["x"] < right and bottom < obj["y"] < top]
        if inside:
            hits = _frame_hits(inside)
            issues.append(dict(
                **common, **hits, code=SCH_IN_TITLE_BLOCK_CODE, frame=frame, title_block_count=len(inside),
                title_block=dict(min_x=left, min_y=bottom, max_x=right, max_y=top),
                message=(f"图页 {sheet} 的 {hits['component_count']} 个器件、{hits['net_flag_count']} 个端口"
                         f"侵入标题栏 X [{left}, {right}]、Y [{bottom}, {top}]，例如 {_location(inside[0])}。"),
                fix_hint_zh="将对象移到标题栏外的图框空白区域，核对连线及打印预览。",
            ))
    return issues
