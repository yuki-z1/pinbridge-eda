"""原理图页内的符号中心间距与显式图框初筛，坐标沿用原图单位。"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any


SCH_SYMBOL_OVERLAP_CODE = "SCH_SYMBOL_OVERLAP"
SCH_OUT_OF_FRAME_CODE = "SCH_OUT_OF_FRAME"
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


def resolve_sheet_frame_bounds(sch: dict[str, Any]) -> dict[str, Any] | None:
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
        return dict(label=template or size or "自定义", min_x=x, max_x=x + w, min_y=low, max_y=high,
                    width=w, height=h)
    return None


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


def _point(obj):
    return {key: obj[key] for key in ("name", "x", "y")}


def _location(obj):
    return f"{obj['name']} ({obj['x']}, {obj['y']})"


def check_schematic_layout(parsed_project: dict[str, Any]) -> list[dict[str, Any]]:
    """每对重叠单独告警，每页越界汇总一次。图页序号用于定位同名页。"""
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

        frame = resolve_sheet_frame_bounds(sch)
        if not frame:
            continue
        left, right = frame["min_x"], frame["max_x"]
        bottom, top = frame["min_y"], frame["max_y"]
        outside = [obj for obj in objects if not (left - 2 <= obj["x"] <= right + 2
                                                  and bottom - 2 <= obj["y"] <= top + 2)]
        if not outside:
            continue
        components = sum(obj["kind"] == "component" for obj in outside)
        flags = len(outside) - components
        first = outside[0]
        issues.append(dict(
            **common, code=SCH_OUT_OF_FRAME_CODE, frame=frame, out_of_frame_count=len(outside),
            component_count=components, net_flag_count=flags, samples=outside[:6],
            targets=list(dict.fromkeys(obj["name"] for obj in outside))[:6], coords=dict(x=first["x"], y=first["y"]),
            message=(f"图页 {sheet} 的 {frame['label']} 图框（{frame['width']:g} × {frame['height']:g}）"
                     f"范围为 X [{left}, {right}]、Y [{bottom}, {top}]，"
                     f"{components} 个器件、{flags} 个端口越界，例如 {_location(first)}。"),
            fix_hint_zh="将对象移回图框或换用更大图框，检查整页打印与导出预览是否完整。",
        ))
    return issues
