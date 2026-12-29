"""离线原理图图页、疑点视口与只读 Web 会话。坐标沿用原图单位。"""
from __future__ import annotations

import atexit
import math
import re
import secrets
import tempfile
import threading
from collections import Counter, defaultdict
from contextlib import nullcontext
from itertools import pairwise
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .eprj3_parser import _extract_attr_map, _extract_bus_entry_endpoints, _to_float as num, parse_eprj3_project
from .epro2_loader import (
    is_epro2_path,
    is_legacy_eprj2_path,
    is_legacy_epro_path,
    open_epro2_as_eprj3_dir,
    raise_if_legacy_project_path,
)
from .firmware.storage_and_gate import _atomic_write_text, _guard_output_path
from .llm_client import resolve_model_vision_capability
from .pcb_layout import _Grid, _arc, _box, _corners, _documents, _expand, _paths, _records, _size, _union
from .sch_layout_rules import (
    SCH_IN_TITLE_BLOCK_CODE, SCH_LABEL_OVERLAP_CODE, SCH_OUT_OF_FRAME_CODE, SCH_SYMBOL_OVERLAP_CODE,
    check_schematic_layout, resolve_sheet_frame_bounds,
)

_CROP_TAGS = {
    SCH_SYMBOL_OVERLAP_CODE: "overlap",
    SCH_LABEL_OVERLAP_CODE: "label",
    SCH_OUT_OF_FRAME_CODE: "frame",
    SCH_IN_TITLE_BLOCK_CODE: "title",
}
from .topology.netlist_builder import _point_to_segment_dist, transform_pin_tip

BLUE, GREEN, POWER = "#1d4ed8", "#15803d", "#ea580c"
_COORDS = set("x y dotX dotY originX originY dotX1 dotY1 dotX2 dotY2 x1 y1 x2 y2 startX startY endX endY "
              "width height length rotation dx dy cx cy centerX centerY r radius rx ry angle sweepAngle "
              "startAngle endAngle sweep".split())
_UNSAFE = re.compile(r"foreignObject|</?script|(?:\bon\w+|href|src)\s*=|url\s*\(|\b(?:nan|infinity)\b", re.I)


def _safe_coord(v):
    return abs(num(v, math.nan)) <= 1e7


def _valid(d):
    return all(_safe_coord(d[k]) for k in _COORDS.intersection(d) if d[k] not in ("", None))


def _put(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k.replace("_", "-"): str(round(v, 5) if isinstance(v, float) else v)
                                       for k, v in attrs.items()})


def _text(parent, x, y, value, size, color, anchor="start", bold=False, angle=0):
    text = re.sub(r"[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value))
    node = _put(parent, "text", x=x, y=y, fill=color, font_size=size, text_anchor=anchor,
                font_weight="bold" if bold else "normal", dy=".35em")
    if angle:
        node.set("transform", f"rotate({angle} {x} {y})")
    node.text = _UNSAFE.sub("·", text)


def _rect(parent, box, **attrs):
    w, h = _size(box)
    return _put(parent, "rect", x=box["x1"], y=box["y1"], width=w, height=h, **attrs)


def _geometry(kind, d):
    """用经校验的点列表示轮廓，闭合轮廓首尾同点。"""
    if not _valid(d):
        return []
    if kind == "RECT":
        x, y = num(d.get("x")), num(d.get("y"))
        a, b, c, e = (_extract_bus_entry_endpoints(d) if "dotX1" in d else None) or (
            x, y, x + num(d.get("width")), y + num(d.get("height")))
        return [[(a, b), (c, b), (c, e), (a, e), (a, b)]]
    if kind in ("LINE", "WIRE", "BUS", "BUSENTRY", "ARC"):
        if kind == "BUSENTRY" or any(k in d for k in ("startX", "dotX1", "x1")):
            ends = _extract_bus_entry_endpoints(d, d.get("yAxisDirection"))
            if ends:
                a, b = ends[:2], ends[2:]
                sweep = num(d.get("sweepAngle", d.get("sweep", d.get("angle"))))
                return [[a, *_arc(a, b, sweep)]] if kind == "ARC" else [[a, b]]
    if kind in ("CIRCLE", "ELLIPSE", "ARC"):
        x, y = (num(d.get("c"+k, d.get("center"+k.upper(), d.get(k)))) for k in "xy")
        r = d.get("r", d.get("radius"))
        rx, ry = num(d.get("rx", r)), num(d.get("ry", r))
        start, end = (num(d.get("startAngle")), num(d.get("endAngle"))) if kind == "ARC" else (0, 360)
        angles = (math.radians(start+(end-start)*i/72) for i in range(73))
        return [[(round(x+rx*math.cos(t), 4), round(y+ry*math.sin(t), 4)) for t in angles]]
    rings = _paths(d.get("path") or d.get("points"))
    if kind == "POLYGON" or d.get("closed"):
        for ring in rings:
            if ring[0] != ring[-1]:
                ring.append(ring[0])
    return rings


def _fallback(kind, ground, sign, ends):
    if kind == 19:
        return [[(0, 0), (6, -5), (16, 0), (6, 5), (0, 0)]]
    if kind == 18:
        dy = sign if ground else -sign
        bars = (7, 4, 2) if ground else (7,)
        return [[(0, 0), (0, 10*dy)]] + [[(-w, y*dy), (w, y*dy)] for y, w in zip((10, 13, 16), bars)]
    box = _box(ends + [(0, 0)]) if ends else _box([(-20, -12), (20, 12)])
    w, h = _size(box)
    corners = _corners(_expand(box, 6 if w < 1 else 0, 6 if h < 1 else 0))
    return [corners + corners[:1]]


class _Page:
    def __init__(self, sch, library):
        self.sch, self.library = sch, library
        self.groups = {key: ET.Element("g", {"class": key}) for key in
                       ("notes", "bodies", "pins", "wires", "ports", "labels", "issues")}
        self.points, self.tips, self.objects = [], {}, {}
        self.stats = dict(components=0, pins=0, wires=0, ports=0, buses=0, junctions=0)
        self.attrs = defaultdict(dict)
        # 解析器按 DOCHEAD 分页后的最终记录保留 UUID、标题和顺序，同名页也无需按标题反查。
        self.rows = [(rec["type"], key.partition(":")[2], rec["data"])
                     for key, rec in sch["records"].items() if _valid(rec["data"])]
        axis = next((d.get("yAxisDirection") for k, _, d in self.rows if k == "CANVAS"), None)
        if not axis:
            up = any(d.get("yAxisDirection") == "up" for k, _, d in self.rows if k in ("COMPONENT", "WIRE"))
            if up or any(f.get("y_axis_direction") == "up" for f in sch["drawing_frames"]):
                axis = "up"
        self.sign = -1 if axis == "up" else 1
        for k, _, d in self.rows:
            if k == "ATTR":
                parent = d.get("parentId") or d.get("componentId") or d.get("belongTo")
                self.attrs[str(parent)][str(d.get("key") or d.get("name"))] = d

    def project(self, x, y):
        return x, self.sign*y

    def trace(self, layer, points, color, width=1, fill="none", opacity=1):
        if len(points) < 2 or not all(_safe_coord(v) for pt in points for v in pt):
            return False
        self.points.extend(points)
        group = self.groups[layer]
        if len(points) == 2:
            (x, y), (u, v) = points
            _put(group, "line", x1=x, y1=y, x2=u, y2=v, stroke=color, stroke_width=width)
        else:
            closed = points[0] == points[-1]
            _put(group, "polygon" if closed else "polyline", points=" ".join(f"{x},{y}" for x, y in points),
                 stroke=color, stroke_width=width, fill=fill if closed else "none", fill_opacity=opacity)
        return True

    def label(self, layer, value, at, size, color, anchor="middle", bold=False, attr=None):
        attr = attr or {}
        if not value or attr.get("valueVisible") is False:
            return
        placed = attr.get("x") is not None and attr.get("y") is not None
        x, y = self.project(num(attr["x"]), num(attr["y"])) if placed else at
        if not (_safe_coord(x) and _safe_coord(y)):
            return
        angle = -num(attr.get("rotation"))
        _text(self.groups[layer], x, y, value, size, color, anchor, bold, angle)
        width = size * sum(.7 if ch.isascii() else 1 for ch in str(value))
        left = {"middle": -width/2, "start": 0, "end": -width}[anchor]
        self.points.extend(transform_pin_tip(dx, dy, x, y, angle)
                           for dx in (left, left+width) for dy in (-size/2, size/2))

    def component(self, ident, d, comp):
        at = self.attrs[ident]
        values = {k: v.get("value", v.get("val")) for k, v in at.items()}
        inline = d.get("attrs") if isinstance(d.get("attrs"), dict) else {}
        device = self.sch["embedded_devices"].get(str(values.get("Device") or inline.get("Device")), {})
        attrs = {**device.get("attributes", {}), **inline, **values, **comp.get("attributes", {})}
        uid = str(attrs.get("Symbol") or d.get("symbol_uuid") or d.get("symbolUuid") or "")
        sym, meta = self.library.get(uid, {}), self.sch["embedded_symbols"].get(uid, {})
        net = comp.get("net") or attrs.get("Global Net Name")
        kind = num(meta.get("meta_doc_type")) or (19 if net else 2)
        flag, power = kind in (18, 19), kind == 18
        self.stats["ports" if flag else "components"] += 1
        layer, color, fill, opacity = "bodies", "#7f1d1d", "#fef9c3", .72
        if flag:
            layer, color, fill, opacity = "ports", POWER if power else BLUE, "#ffedd5" if power else "#dbeafe", .85
        name = comp.get("name") or attrs.get("Name") or meta.get("title")
        ground = bool(re.search("GND|VSS|地", str(net or name), re.I))
        canvas = next((v for _, v in sym.get("CANVAS", []) if _valid(v)), {})
        ox, oy = num(canvas.get("originX")), num(canvas.get("originY"))
        cx, cy = num(d.get("x")), num(d.get("y"))
        axis = d.get("yAxisDirection") or ("up" if self.sign < 0 else "down")

        def place(x, y):
            return self.project(*transform_pin_tip(x, y, cx, cy, num(d.get("rotation")), d.get("isMirror"), axis))

        def active(data):
            return not d.get("partId") or not data.get("partId") or d["partId"] == data["partId"]

        ends, pin_attrs = [], _extract_attr_map(sym)
        for key, pin in sym.get("PIN", []):
            if not active(pin) or not _valid(pin) or (flag and not pin.get("length")):
                continue
            x, y = num(pin.get("x", pin.get("dotX"))) - ox, num(pin.get("y", pin.get("dotY"))) - oy
            direction = pin.get("yAxisDirection") or canvas.get("yAxisDirection", "down")
            rot = 180 if x > 0 else 0
            if not x and y:
                rot = 90 if (y > 0) == (direction == "down") else -90
            length, rotation = num(pin.get("length"), 10), num(pin.get("rotation"), rot)
            end = transform_pin_tip(length, 0, x, y, rotation, False, direction)
            a, b = place(x, y), place(*end)
            if not self.trace("ports" if flag else "pins", [a, b], color if flag else "#991b1b"):
                continue
            ends.append(end)
            self.tips[ident, key] = a
            self.stats["pins"] += 1
            fields = pin_attrs.get(key, {})
            dx, dy = b[0]-a[0], b[1]-a[1]
            vertical = abs(dy) > abs(dx)
            mid = ((a[0]+b[0])/2 - (3 if vertical else 0), (a[1]+b[1])/2 - (0 if vertical else 3))
            self.label("pins", fields.get("Pin Number"), mid, 4.5, "#991b1b")
            self.label("pins", fields.get("Pin Name"), (b[0]+.25*dx, b[1]+.25*dy), 5, "#334155",
                       "start" if (dy if vertical else dx) > 0 else "end", attr={"rotation": -90 if vertical else 0})
        start = len(self.points)
        for k in ("RECT", "POLY", "POLYGON", "LINE", "CIRCLE", "ELLIPSE", "ARC", "PATH"):
            for _, data in sym.get(k, []):
                if not active(data):
                    continue
                for pts in _geometry(k, data):
                    if all(_safe_coord(v) for pt in pts for v in pt):
                        self.trace(layer, [place(x-ox, y-oy) for x, y in pts], color, 1.2, fill, opacity)
        if len(self.points) == start:
            for pts in _fallback(kind, ground, self.sign, ends):
                self.trace(layer, [place(*pt) for pt in pts], color, 1.2, fill, opacity)
        x, y = place(0, 0)
        box = _box(self.points[start:] + [(x, y)])
        self.objects[cx, cy] = _union([box, self.objects.get((cx, cy), box)])
        if flag:
            pos = place(0, (23 if ground else -18)*self.sign) if power else place(20, 0)
            anchor = "middle" if pos[0] == x else "start" if pos[0] > x else "end"
            self.label("ports", net or name, pos, 7, color, anchor, True, at.get("Global Net Name") or at.get("Name"))
        else:
            self.label("labels", comp.get("designator"), (x, box["y1"]-6), 8, BLUE,
                       bold=True, attr=at.get("Designator"))
            placement = at.get("Name") or (at.get("Value") if name == attrs.get("Value") else None)
            self.label("labels", name, (x, box["y2"]+6), 7, "#334155", attr=placement)
            if attrs.get("Value") != name:
                self.label("labels", attrs.get("Value"), (x, box["y2"]+14), 7, "#334155", attr=at.get("Value"))

    def draw(self):
        parts = {p["id"]: p for key in ("components", "net_flag_nodes", "short_bridges") for p in self.sch[key]}
        buses = {key for k, key, _ in self.rows if k == "BUS"}
        grid, degree, wires = _Grid(), Counter(), set()
        for k, key, d in self.rows:
            if k == "COMPONENT" and key in parts:
                self.component(key, d, parts[key])
            if k in ("TEXT", "STRING", "NETLABEL") or (k == "ATTR" and d.get("key") == "_NETLABEL_"):
                value = d.get("text") or d.get("value") or d.get("string") or d.get("net") or d.get("name")
                layer = "labels" if k in ("ATTR", "NETLABEL") else "notes"
                self.label(layer, value, (0, 0), 8, "#334155", "start", attr=d)
            if k in ("RECT", "POLY", "POLYGON", "WIRE", "BUS", "LINE", "BUSENTRY"):
                if k == "BUSENTRY" and self.sign < 0 and not d.get("yAxisDirection"):
                    d = dict(d, yAxisDirection="up")
                for pts in _geometry(k, d):
                    line = [self.project(*pt) for pt in pts]
                    bus = k in ("BUS", "BUSENTRY") or str(d.get("lineGroup")) in buses
                    if k in ("RECT", "POLY", "POLYGON"):
                        self.trace("notes", line, "#94a3b8", .7)
                    elif bus:
                        self.stats["buses"] += self.trace("wires", line, BLUE, 2)
                    elif self.trace("wires", line, GREEN):
                        wires.add(str(d.get("lineGroup") or key))
                        for a, b in pairwise(line):
                            degree.update((a, b))
                            grid.add(0, _box([a, b]), (a, b))
        self.stats["wires"] = len(wires)
        for p, count in degree.items():
            if count >= 3 or any(p not in s and _point_to_segment_dist(*p, *s[0], *s[1]) < 1e-5
                                 for s in grid.query(0, _box([p]))):
                _put(self.groups["wires"], "circle", cx=p[0], cy=p[1], r=2.2, fill=GREEN)
                self.stats["junctions"] += 1
        for nc in self.sch["no_connect_nodes"]:
            pos = self.tips.get((nc["comp_id"], nc["pin_id"]))
            if nc["x"] is not None and nc["y"] is not None:
                pos = self.project(nc["x"], nc["y"])
            if pos:
                x, y = pos
                for dy in (-3, 3):
                    self.trace("wires", [(x-3, y-dy), (x+3, y+dy)], "#dc2626", 1.5)

    def mark(self, index, issue):
        coords = issue["coords"]
        objects = issue.get("samples") or [coords["a"], coords["b"]]
        boxes = [self.objects.get((p["x"], p["y"]), _box([self.project(p["x"], p["y"])])) for p in objects]
        box = _expand(_union(boxes), 9)
        color = "#ef4444" if issue["code"] in (SCH_SYMBOL_OVERLAP_CODE, SCH_LABEL_OVERLAP_CODE) else "#f97316"
        group = _put(self.groups["issues"], "g", data_code=issue["code"])
        _rect(group, box, stroke=color, stroke_dasharray="5 3", stroke_width=1.6, fill="none")
        x, y = box["x1"], box["y1"]
        _put(group, "rect", x=x, y=y-10, width=10+5*len(str(index)), height=10, rx=2, fill=color)
        _text(group, x+3, y-5, f"#{index}", 7, "white", bold=True)
        self.points.extend(_corners(_expand(box, 10)))
        return box

    def save(self, path, sheet, view, suffix=""):
        w, h = _size(view)
        x, y, u = view["x1"], view["y1"], w/100
        window = f"{x} {y} {w} {h}"
        root = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", viewBox=f"{x} {y-7*u} {w} {h+11*u}",
                          attrib={"font-family":"sans-serif", "stroke-linejoin":"round", "stroke-linecap":"round"})
        _put(root, "rect", x=x, y=y-7*u, width=w, height=h+11*u, fill="#0f172a")
        title = f"P{sheet['page_number']}   {sheet['title']}{suffix}"
        _text(root, x+2*u, y-4.8*u, title, min(2.5, 47/len(title))*u, "white", bold=True)
        stats = "器件 {components}    导线 {wires}    端口 {ports}    告警 ".format(**self.stats)
        _text(root, x+98*u, y-4.8*u, stats+str(sheet["issue_count"]), 1.7*u, "white", "end")
        for i, (label, color) in enumerate(zip(("器件", "导线", "总线 / 端口", "电源", "重叠", "越界"),
                                                ("#fef9c3", "#4ade80", "#93c5fd", "#fdba74", "#f87171", "#fb923c"))):
            _text(root, x+(2+16*i)*u, y-1.7*u, "●  "+label, 1.6*u, color)
        paper = _put(root, "svg", x=x, y=y, width=w, height=h, viewBox=window, overflow="hidden")
        _rect(paper, view, fill="#fafbfc")
        _put(paper, "line", x1=x, x2=x+w, y1=0, y2=0, stroke="#64748b", stroke_dasharray="6 4")
        _text(paper, x+98*u, -u, "Y=0", 1.4*u, "#64748b", "end")
        if frame := sheet["frame_bounds"]:
            box = _box(self.project(frame[k+"_x"], frame[k+"_y"]) for k in ("min", "max"))
            _rect(paper, box, fill="none", stroke="#dc2626", stroke_width=1.5)
            title = "FRAME: {label} [{width:g} × {height:g}]".format(**frame)
            _text(paper, box["x1"], box["y1"]-7, title, 8, "#dc2626", bold=True)
        paper.extend(self.groups.values())
        coords = f"X [{x:g}, {x+w:g}]    Y [{y*self.sign:g}, {(y+h)*self.sign:g}]"
        _text(root, x+2*u, y+h+2*u, coords, 1.6*u, "#cbd5e1")
        _put(root, "line", x1=x+76*u, y1=y+h+2*u, x2=x+86*u, y2=y+h+2*u, stroke="white", stroke_width=.3*u)
        _text(root, x+88*u, y+h+2*u, f"{10*u:.3g} units", 1.5*u, "white")
        _atomic_write_text(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))


def inspect_and_render_schematic(project_path, out_dir=None, *, board=None, max_crops=4, provider_id=None,
                                 model=None, explicit_supports_vision=None, parsed_project=None) -> dict[str, Any]:
    """按解析器选板及图页顺序返回检查结果，指定输出目录时另存总览与局部 SVG。"""
    raise_if_legacy_project_path(project_path)
    archive = is_epro2_path(project_path)
    with open_epro2_as_eprj3_dir(project_path) if archive else nullcontext(project_path) as root:
        parsed = (
            parsed_project
            if not archive and not is_legacy_epro_path(root) and not is_legacy_eprj2_path(root)
            else None
        )
        parsed = parsed or parse_eprj3_project(root, board=board)
        pages = parsed["schematics"] if parsed["project_health"]["has_schematics"] else []
        pages = [dict(s, components=list(filter(_valid, s["components"])),
                      net_flag_nodes=list(filter(_valid, s["net_flag_nodes"]))) for s in pages]
        issues = check_schematic_layout({"schematics": pages})
        warnings = [w["message"] for w in parsed["warnings"]]
        markers = defaultdict(list)
        names = [f"sch_overview_p{i+1}.svg" for i in range(len(pages))]
        crop_names = {}
        for i, issue in enumerate(issues, 1):
            tag = _CROP_TAGS[issue["code"]]
            markers[issue["sheet_index"]].append((i, issue, tag))
            if i <= max_crops:
                crop_names[i] = f"crop_sch_{i}_{tag}.svg"
        if out_dir is not None:
            _guard_output_path(Path(out_dir))
            for name in [*names, *crop_names.values()]:
                _guard_output_path(Path(out_dir) / name)

        sheets, crops, libraries = [], [], {}
        for idx, sch in enumerate(pages):
            path = Path(sch["path"])
            if path not in libraries:
                libraries[path] = {str(h.get("uuid")): r for h, rows in _documents(path, warnings)
                                   if h.get("docType") == "SYMBOL" and (r := _records(rows))}
            page = _Page(sch, libraries[path])
            page.draw()
            frame = resolve_sheet_frame_bounds(sch)
            if frame and all(_safe_coord(frame[k]) for k in ("min_x", "min_y", "max_x", "max_y")):
                page.points.extend(page.project(frame[k+"_x"], frame[k+"_y"]) for k in ("min", "max"))
            else:
                frame = None
            first_crop = len(crops)
            for i, issue, tag in markers[idx]:
                box = page.mark(i, issue)
                if out_dir is not None and i in crop_names:
                    crop = dict(index=i, tag=tag, code=issue["code"], sheet_index=idx, summary=issue["message"],
                                path=str(Path(out_dir) / crop_names[i]), bbox=box, view_bbox=_expand(box, 36))
                    crops.append(crop)
            bounds = _box(page.points or [(0, 0)])
            bounds["y1"], bounds["y2"] = min(bounds["y1"], 0), max(bounds["y2"], 0)
            sheet = dict(sheet_index=idx, page_number=idx+1, title=sch["title"] or sch["schematic"],
                         schematic=sch["schematic"], bounds=bounds, frame_bounds=frame, stats=page.stats,
                         issue_count=len(markers[idx]), overview_svg=None)
            sheets.append(sheet)
            if out_dir is not None:
                sheet["overview_svg"] = str(Path(out_dir) / names[idx])
                page.save(Path(sheet["overview_svg"]), sheet, _expand(bounds, max(24, .02*max(_size(bounds)))))
                for crop in crops[first_crop:]:
                    page.save(Path(crop["path"]), sheet, crop["view_bbox"], f"   #{crop['index']}")
    counts = Counter(i["code"] for i in issues)
    review = resolve_model_vision_capability(provider_id, model, explicit_supports_vision)
    status = "not_executed" if sheets else "skipped"
    notice = "仅完成原理图坐标初筛，未执行 AI 实图视觉复核。" if sheets else "无有效原理图，已跳过视觉复核。"
    review.update(visual_review_status=status, notice_zh=notice, multimodal_notice_zh=notice)
    return dict(ok=True, has_schematics=bool(sheets), sheet_count=len(sheets), sheets=sheets,
                overview_svg=sheets[0]["overview_svg"] if sheets else None, issues=issues,
                issue_counts=dict(total=len(issues), overlap=counts[SCH_SYMBOL_OVERLAP_CODE],
                                  label_overlap=counts[SCH_LABEL_OVERLAP_CODE],
                                  out_of_frame=counts[SCH_OUT_OF_FRAME_CODE], title_block=counts[SCH_IN_TITLE_BLOCK_CODE]),
                crops=crops, cropped_count=len(crops), total_issue_count=len(issues), warnings=warnings,
                visual_review=review, visual_review_executed=False, visual_review_status=status)


_SCH_VIEW_SESSIONS = {}
_LOCK = threading.Lock()
_FILENAME = re.compile(r"(?:sch_overview_p\d+|crop_sch_\d+_[a-z]+)\.svg", re.ASCII)


@atexit.register
def cleanup_sch_view_sessions() -> None:
    with _LOCK:
        for tmp, _ in _SCH_VIEW_SESSIONS.values():
            tmp.cleanup()
        _SCH_VIEW_SESSIONS.clear()


def resolve_sch_svg_file(token: str, filename: str) -> tuple[Path, str]:
    with _LOCK:
        if not re.fullmatch(r"[A-Za-z0-9_-]{24}", token) or token not in _SCH_VIEW_SESSIONS:
            raise FileNotFoundError
        tmp, files = _SCH_VIEW_SESSIONS[token]
        if not _FILENAME.fullmatch(filename) or filename not in files:
            raise PermissionError
        target = Path(tmp.name) / filename
        _guard_output_path(target)
        if target.resolve().parent != Path(tmp.name).resolve():
            raise PermissionError
        if not target.is_file():
            raise FileNotFoundError
        return target, filename


def attach_sch_crop_urls(items: list[dict[str, Any]], sch_view: dict[str, Any] | None) -> list[dict[str, Any]]:
    """每条规则的卡片定位首个疑点，保留原坐标视口供无图时使用。"""
    urls = {}
    for crop in (sch_view or {}).get("crops") or []:
        code, url = crop.get("code"), crop.get("url")
        if code and isinstance(url, str) and url.strip():
            urls.setdefault(code, url)
    for item in items:
        if item.get("id") in ("sch_overlap", "sch_label_overlap", "sch_out_of_frame", "sch_title_block"):
            url = urls.get(item.get("rule"))
            if url:
                item["crop_image_url"] = url
    return items


def render_sch_for_web_session(project_path: Path, parsed_project: dict[str, Any] | None = None, *,
                               max_crops=8, provider_id=None, model=None, explicit_supports_vision=None) -> dict[str, Any]:
    tmp = tempfile.TemporaryDirectory(prefix="pinbridge_sch_", ignore_cleanup_errors=True)
    token = secrets.token_urlsafe(18)
    files = set()
    registered = False
    try:
        result = inspect_and_render_schematic(
            project_path, tmp.name, parsed_project=parsed_project, max_crops=max_crops,
            provider_id=provider_id, model=model, explicit_supports_vision=explicit_supports_vision,
        )
        result.pop("overview_svg")
        for item in result["sheets"] + result["crops"]:
            sheet = "overview_svg" in item
            path = Path(item.pop("overview_svg" if sheet else "path"))
            if not _FILENAME.fullmatch(path.name) or path.parent != Path(tmp.name):
                raise PermissionError
            files.add(path.name)
            item["filename"] = path.name
            item["overview_url" if sheet else "url"] = f"/api/sch-svg/{token}/{path.name}"
        result["overview_url"] = result["sheets"][0]["overview_url"] if files else None
        if files:
            result["session_token"] = token
            with _LOCK:
                _SCH_VIEW_SESSIONS[token] = tmp, files
                registered = True
                if len(_SCH_VIEW_SESSIONS) > 8:
                    oldest, _ = _SCH_VIEW_SESSIONS.pop(next(iter(_SCH_VIEW_SESSIONS)))
                    oldest.cleanup()
        return result
    finally:
        if not registered:
            tmp.cleanup()
