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


def _net_labels(sch):
    labels = []
    seen_floating = Counter()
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
                labels.append(dict(kind="net_label", name=val, x=x, y=y))
                if data.get("key") == "_NETLABEL_":
                    seen_floating[(val, x, y)] += 1
        elif kind == "NETLABEL":
            val = str(data.get("net") or data.get("name") or data.get("text") or "").strip()
            x, y = _number(data.get("x")), _number(data.get("y"))
            if val and x is not None and y is not None:
                labels.append(dict(kind="net_label", name=val, x=x, y=y))
    for fl in sch.get("floating_net_labels") or []:
        val = str(fl.get("value") or fl.get("name") or fl.get("net") or "").strip()
        x, y = _number(fl.get("x")), _number(fl.get("y"))
        if not val or x is None or y is None:
            continue
        key = (val, x, y)
        if seen_floating[key] > 0:
            seen_floating[key] -= 1
            continue
        labels.append(dict(kind="net_label", name=val, x=x, y=y))
    return labels


def _near_label_pairs(labels):
    grid = defaultdict(list)
    bucket = 6.5
    for obj in labels:
        x, y = obj["x"], obj["y"]
        col, row = math.floor(x / bucket), math.floor(y / bucket)
        for i in range(col - 1, col + 2):
            for j in range(row - 1, row + 2):
                for other in grid.get((i, j), ()):
                    distance = math.hypot(x - other["x"], y - other["y"])
                    same = obj["name"] == other["name"]
                    if (same and 0.01 < distance < 4.5) or (not same and distance < 6.5):
                        a, b = sorted((obj, other), key=lambda p: (p["name"], p["x"], p["y"]))
                        yield a, b, distance
        grid[col, row].append(obj)


def _labels_on_component_body(sch, labels):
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
        for lbl in labels:
            lx, ly = lbl["x"], lbl["y"]
            if any(math.hypot(lx - px, ly - py) < 10.0 for px, py in pin_pts):
                continue
            ref = None
            if len(pin_pts) >= 3:
                xs, ys = [p[0] for p in pin_pts], [p[1] for p in pin_pts]
                x1, x2, y1, y2 = min(xs), max(xs), min(ys), max(ys)
                w, h = x2 - x1, y2 - y1
                if w >= 24.0 and h >= 24.0:
                    mx, my = max(12.0, 0.22 * w), max(12.0, 0.22 * h)
                    if x1 + mx < lx < x2 - mx and y1 + my < ly < y2 - my:
                        ref = ((x1 + x2) / 2, (y1 + y2) / 2)
            elif len(pin_pts) == 2:
                (p0x, p0y), (p1x, p1y) = pin_pts
                span = math.hypot(p1x - p0x, p1y - p0y)
                if span >= 16.0:
                    mx, my = (p0x + p1x) / 2, (p0y + p1y) / 2
                    ux, uy = (p1x - p0x) / span, (p1y - p0y) / span
                    dx, dy = lx - mx, ly - my
                    along = abs(dx * ux + dy * uy)
                    perp = abs(-dx * uy + dy * ux)
                    if along <= min(6.0, 0.25 * span) and perp <= 4.5:
                        ref = (mx, my)
            elif not pin_pts and math.hypot(lx - cx, ly - cy) < 5.0:
                ref = (cx, cy)
            if ref is not None:
                rx, ry = ref
                yield lbl, dict(kind="component", name=des, x=rx, y=ry), math.hypot(lx - rx, ly - ry)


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
    """每对重叠单独告警，越界与侵入标题栏分别逐页汇总。图页序号用于定位同名页。"""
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

        labels = _net_labels(sch)
        for a, b, distance in _near_label_pairs(labels):
            coords = dict(x=(a["x"] + b["x"]) / 2, y=(a["y"] + b["y"]) / 2, a=_point(a), b=_point(b))
            desc = "同网重复标签" if a["name"] == b["name"] else "异网网络标签"
            issues.append(dict(
                **common, code=SCH_LABEL_OVERLAP_CODE, kind="net_label", subkind="label_pair",
                targets=list(dict.fromkeys([a["name"], b["name"]])), coords=coords, distance=round(distance, 2),
                message=f"图页 {sheet} 的{desc}锚点过近疑似重叠，{_location(a)} 与 {_location(b)} 间距 {distance:.2f}。",
                fix_hint_zh="错开重叠网络标签并核对导线吸附位置，避免文字堆叠误读。",
            ))

        for lbl, comp_pt, distance in _labels_on_component_body(sch, labels):
            coords = dict(x=lbl["x"], y=lbl["y"], a=_point(lbl), b=_point(comp_pt))
            issues.append(dict(
                **common, code=SCH_LABEL_OVERLAP_CODE, kind="net_label", subkind="label_on_component",
                targets=[lbl["name"], comp_pt["name"]], coords=coords, distance=round(distance, 2),
                message=f"图页 {sheet} 的网络标签 {_location(lbl)} 疑似压在器件本体 {_location(comp_pt)} 中心区。",
                fix_hint_zh="将网络标签移出器件本体中心区并对齐外侧导线端点，避免压字遮挡位号或引脚。",
            ))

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
