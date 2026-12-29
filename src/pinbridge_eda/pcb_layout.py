"""Offline PCB geometry in mil, with a right-handed, Y-up board plane."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from itertools import chain, pairwise, product
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .eprj3_parser import (
    _extract_attr_map, _merge_subdoc_records, _resolve_project_root,
    _rank_active_boards, _parse_log_pages,
    _strip_inner_line, _to_float as num,
)
from .epro2_loader import (
    _footprint_uuid,
    _load_json,
    is_epro2_path,
    is_legacy_epro_path,
    open_epro2_as_eprj3_dir,
    raise_if_legacy_project_path,
)
from .llm_client import resolve_model_vision_capability
from .firmware.storage_and_gate import _guard_output_path

MIL_PER_MM = 39.37007874
FLIP = {1: 2, 2: 1, 3: 4, 4: 3, 9: 10, 10: 9}
GROUPS = ("components", "pads", "vias", "outlines", "traces", "silk_texts", "silk_lines", "shapes")
PCB_SILKSCREEN_OVERLAP_CODE = "PCB_SILKSCREEN_OVERLAP"


def _box(points):
    xs, ys = zip(*points)
    return dict(x1=min(xs), y1=min(ys), x2=max(xs), y2=max(ys))


def _union(boxes):
    return _box((b[x], b[y]) for b in boxes for x, y in (("x1", "y1"), ("x2", "y2")))


def _size(b):
    return b["x2"] - b["x1"], b["y2"] - b["y1"]


def _area(b):
    return math.prod(_size(b))


def _expand(b, x, y=None):
    y = x if y is None else y
    return dict(x1=b["x1"]-x, y1=b["y1"]-y, x2=b["x2"]+x, y2=b["y2"]+y)


def _inset(b, d, limit):
    w, h = _size(b)
    return _expand(b, -min(d, w*limit), -min(d, h*limit))


def _intersection(a, b):
    x, y = max(a["x1"], b["x1"]), max(a["y1"], b["y1"])
    u, v = min(a["x2"], b["x2"]), min(a["y2"], b["y2"])
    if x <= u and y <= v:
        return dict(x1=x, y1=y, x2=u, y2=v)


def _safe_coord(v):
    # Leave room for products of coordinate differences in area and distance tests.
    return isinstance(v, (int, float)) and -1e150 <= v <= 1e150


def _valid_geometry(data):
    return all(_safe_coord(num(data[k], math.nan))
               for k in ("x", "y", "centerX", "centerY", "width", "height", "radius", "fontSize",
                         "holeDiameter", "viaDiameter", "angle", "rotation", "padAngle")
               if data.get(k) not in (None, ""))


def _rotate(x, y, angle):
    if not (_safe_coord(x) and _safe_coord(y) and math.isfinite(num(angle, math.nan))):
        return 0.0, 0.0
    r = math.radians(angle % 360)
    c, s = round(math.cos(r), 15), round(math.sin(r), 15)
    return x*c-y*s, x*s+y*c


def _rect(x, y, w, h, angle):
    return [(x+u, y+v) for u, v in
            (_rotate(i*w/2, j*h/2, angle) for i, j in ((-1,-1),(1,-1),(1,1),(-1,1),(-1,-1)))]


def _corners(box):
    x, y, u, v = (box[k] for k in ("x1", "y1", "x2", "y2"))
    return [(x, y), (u, y), (u, v), (x, v)]


def _transform(points, angle, x=0, y=0):
    c, s = _rotate(1, 0, angle)
    return [(x + u*c - v*s, y + u*s + v*c) for u, v in points]


def _local(points, x, y, angle):
    return _transform(((u-x, v-y) for u, v in points), -angle)


def _cross(a, b, p):
    return (b[0]-a[0])*(p[1]-a[1]) - (b[1]-a[1])*(p[0]-a[0])


def _hull(points):
    """Counterclockwise monotone chain without duplicate or collinear vertices."""
    def half(seq):
        result = []
        for p in seq:
            while len(result) >= 2 and _cross(result[-2], result[-1], p) <= 0:
                result.pop()
            result.append(p)
        return result[:-1]

    ordered = sorted(set(points))
    return half(ordered) + half(reversed(ordered))


def _poly_area(poly):
    # Shoelace relative to the first vertex to reduce cancellation far from (0, 0).
    return abs(sum(_cross(poly[0], a, b) for a, b in pairwise(poly))) / 2


def _clip(poly, boundary):
    """Sutherland-Hodgman clipping against a counterclockwise convex polygon."""
    for i, b in enumerate(boundary):
        if not poly:
            break
        a = boundary[i-1]
        output = []
        prev = poly[-1]
        d = _cross(a, b, prev)
        for p in poly:
            e = _cross(a, b, p)
            if (d < 0) != (e < 0):
                t = d / (d-e)
                output.append((prev[0]+t*(p[0]-prev[0]), prev[1]+t*(p[1]-prev[1])))
            if e >= 0:
                output.append(p)
            prev, d = p, e
        poly = output
    return poly


def _poly_overlap(left, right, depth, area):
    """SAT on both sets of edge normals, then measure the clipped polygon."""
    if len(left) < 3 or len(right) < 3:
        return
    for poly in (left, right):
        for i, b in enumerate(poly):
            a = poly[i-1]
            length = math.dist(a, b)
            if not length:
                continue
            # Unnormalized projections. Distances to separation also handle containment.
            u = [_cross(a, b, p) for p in left]
            v = [_cross(a, b, p) for p in right]
            if min(max(u)-min(v), max(v)-min(u)) < (depth-1e-9)*length:
                return
    poly = _clip(left, right)
    overlap = _poly_area(poly)
    if overlap > 0 and overlap + 1e-9 >= area:
        return _box(poly), overlap


def _oblique(p):
    if p.get("angle", 0) % 90:
        return True
    points = p.get("points")
    return bool(points) and any(x != points[i-1][0] and y != points[i-1][1]
                                for i, (x, y) in enumerate(points))


def _pad_axis(p):
    # Custom vertices are already in board coordinates and can encode rotation
    # independently of padAngle. Use their longest hull edge as the local X axis.
    if p.get("points") and _oblique(p):
        hull = _hull(map(tuple, p["points"]))
        if len(hull) >= 3:
            edges = ((hull[i-1], b) for i, b in enumerate(hull))
            a, b = max(edges, key=lambda edge: math.dist(*edge))
            return math.degrees(math.atan2(b[1]-a[1], b[0]-a[0]))
    return p.get("angle", 0)


def _curved(p):
    return p.get("padType") in ("CIRCLE", "ELLIPSE", "ROUND", "OVAL") or p.get("radius", 0) > 0


def _pad_polygon(p, inset=1.5):
    """Inset along pad axes before rotating into the board plane."""
    if not _oblique(p) and not _curved(p):
        return _corners(_inset(p["bbox"], inset, .4))
    x, y, angle = p["cx"], p["cy"], _pad_axis(p)
    if p.get("points"):
        hull = _hull(_local(p["points"], x, y, angle))
        if len(hull) < 3:
            return []
        box = _box(hull)
        w, h = _size(box)
        if min(w, h) <= 0:
            return []
        sx, sy = _size(_inset(box, inset, .4))
        cx, cy = box["x1"]+w/2, box["y1"]+h/2
        local = [(cx+(u-cx)*sx/w, cy+(v-cy)*sy/h) for u, v in hull]
    else:
        w, h = p["width"], p["height"]
        if min(w, h) <= 0:
            return []
        a, b = w/2-min(inset, w*.4), h/2-min(inset, h*.4)
        shape = p.get("padType")
        if shape in ("CIRCLE", "ELLIPSE", "ROUND"):
            local = [(a*c, b*s) for c, s in _UNIT_CIRCLE[:-1]]
        else:
            r = min(a, b) if shape == "OVAL" else min(a, b, max(0, p.get("radius", 0)-inset))
            if r:
                local = [(sx*(a-r)+r*c, sy*(b-r)+r*s)
                         for i, (sx, sy) in enumerate(((1,1), (-1,1), (-1,-1), (1,-1)))
                         for c, s in _UNIT_CIRCLE[i*8:i*8+9]]
            else:
                local = [(-a,-b), (a,-b), (a,b), (-a,b)]
    return _transform(local, angle, x, y)


_UNIT_CIRCLE = [_rotate(1, 0, i*360/32) for i in range(33)]


def _arc(start, end, sweep):
    if not all(_safe_coord(v) for v in (*start, *end)):
        return []
    if not 0 < abs(sweep) < 360 or start == end:
        return [end]
    x, y = start
    u, v = end
    tan_half = math.tan(math.radians(sweep)/2)
    if not math.isfinite(tan_half) or abs(tan_half) < 1e-12:
        return [end]
    k = .5 / tan_half
    cx, cy = (x+u)/2-(v-y)*k, (y+v)/2+(u-x)*k
    if not (math.isfinite(cx) and math.isfinite(cy)):
        return [end]
    n = max(1, min(720, math.ceil(abs(sweep)/5)))
    # Include cardinal extrema even when a five-degree step misses them.
    start_angle = math.degrees(math.atan2(y-cy, x-cx))
    sign = 1 if sweep > 0 else -1
    steps = {abs(sweep)*i/n for i in range(1, n)}
    for axis in (0, 90, 180, 270):
        delta = (sign*(axis-start_angle)) % 360
        if 0 < delta < abs(sweep):
            steps.add(delta)
    return [(cx+a, cy+b) for a, b in
            (_rotate(x-cx, y-cy, sign*t) for t in sorted(steps))] + [end]


def _path(data):
    if not isinstance(data, list) or not data:
        return []
    if isinstance(data[0], dict):
        return [(num(p.get("x"), math.nan), num(p.get("y"), math.nan)) for p in data if isinstance(p, dict)]
    if isinstance(data[0], list):
        return [tuple(num(v, math.nan) for v in p) for p in data if isinstance(p, list) and len(p) == 2]
    if any(v not in ("R", "CIRCLE", "M", "L", "ARC", "CARC", "Z")
           and not _safe_coord(num(v, math.nan)) for v in data):
        return []
    if data[0] == "R" and len(data) >= 5:
        x, y, w, h = map(num, data[1:5])
        angle = num(data[5]) if len(data) > 5 else 0
        radius = min(w/2, h/2, num(data[6])) if len(data) > 6 else 0
        if radius <= 0:
            points = [(0, 0), (w, 0), (w, -h), (0, -h), (0, 0)]
            return _transform(points, angle, x, y)
        points = []
        for i, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
            for deg in range(90*i, 90*i+91, 5):
                a, b = _rotate(radius, 0, deg)
                points.append((w/2 + sx*(w/2-radius)+a, -h/2 + sy*(h/2-radius)+b))
        return _transform(points + [points[0]], angle, x, y)
    if data[0] == "CIRCLE" and len(data) >= 4:
        x, y, r = map(num, data[1:4])
        return [(x+a, y+b) for a, b in (_rotate(r, 0, i) for i in range(0, 361, 5))]
    points = []
    i = 0
    while i < len(data):
        if data[i] in ("L", "M"):
            i += 1
        elif data[i] in ("ARC", "CARC"):
            if i+3 >= len(data):
                break
            end = (num(data[i+2]), num(data[i+3]))
            if points:
                points.extend(_arc(points[-1], end, num(data[i+1])))
            i += 4
        elif data[i] == "Z" and points:
            points.append(points[0])
            i += 1
        elif i+1 < len(data):
            points.append((num(data[i]), num(data[i+1])))
            i += 2
        else:
            break
    return points


def _rings(data):
    """Distinguish a point list from an array of independent contours."""
    stack = [data]
    while stack:
        ring = stack.pop()
        if not isinstance(ring, list) or not ring:
            continue
        if isinstance(ring[0], list) and not all(
            isinstance(p, list) and len(p) == 2 and not isinstance(p[0], (list, dict)) for p in ring
        ):
            stack.extend(reversed(ring))
            continue
        yield ring


def _paths(data):
    result = []
    for ring in _rings(data):
        points = _path(ring)
        if len(points) >= 2 and all(_safe_coord(v) for p in points for v in p):
            result.append(points)
    return result


def _fill_holes(data, world, metadata):
    for ring in _rings(data):
        if ring[0] == "CIRCLE":
            if len(ring) < 4:
                continue
            x, y, r = (num(v, math.nan) for v in ring[1:4])
            if not all(map(_safe_coord, (x, y, r))) or r <= 0:
                continue
            x, y = world(x, y)
            if _safe_coord(x) and _safe_coord(y):
                yield dict(metadata, kind="circle", cx=x, cy=y, radius=r, angle=0.0,
                           hole_width=2*r, hole_height=2*r, bbox=_expand(_box([(x, y)]), r))
            continue
        points = _path(ring)
        if len(points) < 3 or not all(map(_safe_coord, chain.from_iterable(points))) or not _has_area(points):
            continue
        points = [world(*p) for p in points]
        if not all(map(_safe_coord, chain.from_iterable(points))):
            continue
        if points[-1] != points[0]:
            points.append(points[0])
        yield dict(metadata, kind="polygon", points=points, bbox=_box(points))


def _has_area(points):
    # A self-crossing ring can have zero signed area and still cover both lobes.
    a = points[0]
    b = next((p for p in points if p != a), None)
    return b is not None and any(_cross(a, b, p) != 0 for p in points)


def _scale_pour_path(data, factor):
    if not isinstance(data, list) or not data:
        return data
    if isinstance(data[0], list):
        return [_scale_pour_path(ring, factor) for ring in data]
    if isinstance(data[0], dict):
        return [
            {**p, "x": p["x"] * factor if type(p.get("x")) in (int, float) else p.get("x"),
             "y": p["y"] * factor if type(p.get("y")) in (int, float) else p.get("y")}
            if isinstance(p, dict) else p for p in data
        ]
    out, i = [], 0
    while i < len(data):
        v = data[i]
        if v in ("L", "M", "Z"):
            out.append(v); i += 1
        elif v in ("ARC", "CARC") and i + 3 < len(data):
            x, y = data[i+2], data[i+3]
            out.extend([v, data[i+1], x * factor if type(x) in (int, float) else x,
                        y * factor if type(y) in (int, float) else y])
            i += 4
        elif v == "CIRCLE" and i + 3 < len(data):
            out.append(v)
            out.extend(v2 * factor if type(v2) in (int, float) else v2 for v2 in data[i+1:i+4])
            i += 4
        elif v == "R" and i + 4 < len(data):
            out.append(v)
            out.extend(v2 * factor if type(v2) in (int, float) else v2 for v2 in data[i+1:i+5])
            if i + 5 < len(data):
                out.append(data[i+5])
            if i + 6 < len(data):
                r = data[i+6]
                out.append(r * factor if type(r) in (int, float) else r)
            break
        elif type(v) in (int, float):
            out.append(v * factor); i += 1
        else:
            out.append(v); i += 1
    return out


def _pour_fill_scale(source, shapes):
    """Detect EasyEDA Pro 10-mil POURED.pourFill coordinates against parent POUR bounds."""
    spts = [pt for ring in _paths(source.get("path")) for pt in ring]
    if not spts:
        return 1.0
    ppts = [pt for sh in shapes if isinstance(sh, dict)
            for ring in _paths(sh.get("path") or sh.get("points")) for pt in ring]
    if not ppts:
        return 1.0
    sb, pb = _box(spts), _box(ppts)
    sw, sh = sb["x2"] - sb["x1"], sb["y2"] - sb["y1"]
    pw, ph = pb["x2"] - pb["x1"], pb["y2"] - pb["y1"]
    if (pw > 0 and sw < pw * 5) or (ph > 0 and sh < ph * 5) or (pw <= 0 and ph <= 0):
        return 1.0
    if (pb["x1"]*10 >= sb["x1"]-20 and pb["x2"]*10 <= sb["x2"]+20
            and pb["y1"]*10 >= sb["y1"]-20 and pb["y2"]*10 <= sb["y2"]+20):
        return 10.0
    return 1.0


def _pours(records):
    """Resolved copper takes precedence over the uncut POUR boundary."""
    pours = dict(records.get("POUR", []))
    resolved = set()
    for key, data in records.get("POURED", []):
        parent = str(data.get("pourId") or data.get("parentId") or key)
        if key.startswith("["):
            try:
                parts = _load_json(key)
            except ValueError:
                parts = None
            if isinstance(parts, list) and len(parts) == 2 and parts[0] == "POURED":
                parent = str(parts[1])
        source = pours.get(parent, {})
        layer = data.get("layerId", source.get("layerId"))
        # A stale result without its source has no reliable layer.
        if layer is None:
            continue
        has_pour_fill = isinstance(data.get("pourFill"), list)
        shapes = data["pourFill"] if has_pour_fill else [data]
        if not isinstance(shapes, list):
            continue
        factor = _pour_fill_scale(source, shapes) if has_pour_fill else 1.0
        for shape in shapes:
            if not isinstance(shape, dict) or not (shape.get("path") or shape.get("points")):
                continue
            resolved.add(parent)
            sw = shape.get("strokeWidth", shape.get("width"))
            if factor != 1.0 and type(sw) in (int, float):
                sw = sw * factor
            emitted = dict(shape, layerId=layer, width=sw,
                           netName=data.get("netName", source.get("netName")))
            if factor != 1.0:
                if shape.get("path") is not None:
                    emitted["path"] = _scale_pour_path(shape["path"], factor)
                if shape.get("points") is not None:
                    emitted["points"] = _scale_pour_path(shape["points"], factor)
            if has_pour_fill and shape.get("fill") is False:
                emitted["is_pour_spoke"] = True
            yield key, emitted
    for key, data in pours.items():
        if key not in resolved:
            yield key, data


def _join_outlines(segments):
    """Join unambiguous endpoints in either direction, allowing rounding in mil."""
    tolerance = .001
    ends = defaultdict(list)

    def cell(p):
        return tuple(math.floor(v/tolerance) if math.isfinite(v/tolerance) else v for v in p)

    def adjacent(p):
        x, y = cell(p)
        for dx, dy in product((-1, 0, 1), repeat=2):
            for i, end in ends.get((x+dx, y+dy), ()):
                if math.dist(p, segments[i]["points"][end]) <= tolerance:
                    yield i, end

    for i, g in enumerate(segments):
        pts = g["points"]
        if math.dist(pts[0], pts[-1]) > tolerance:
            for end in (0, -1):
                ends[cell(pts[end])].append((i, end))
    used = set()
    for i, g in enumerate(segments):
        if i in used:
            continue
        used.add(i)
        pts = list(g["points"])
        for _ in range(2):
            while math.dist(pts[0], pts[-1]) > tolerance:
                matches = [(j, end) for j, end in adjacent(pts[-1]) if j not in used]
                if len(matches) != 1:
                    break
                j, end = matches[0]
                used.add(j)
                other = segments[j]["points"]
                pts.extend(other[1:] if end == 0 else other[-2::-1])
            if math.dist(pts[0], pts[-1]) <= tolerance:
                pts[-1] = pts[0]
                break
            pts.reverse()
        yield dict(g, points=pts, bbox=_box(pts))


def _documents(path, warnings):
    rows = []
    head = {}
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                raw, inner = line.split("||", 1)
                header = _load_json(raw)
                payload = _strip_inner_line(inner.strip())
                if not payload and isinstance(header, dict) and header.get("type") != "DELETE_DOC":
                    continue
                value = _load_json(payload or "null")
            except (ValueError, RecursionError):
                warnings.append(f"{path.name} 第 {line_no} 行无法解析")
                continue
            if not isinstance(header, dict) or "type" not in header:
                warnings.append(f"{path.name} 第 {line_no} 行缺少记录头")
                continue
            if header.get("type") == "DOCHEAD":
                if rows:
                    yield head, rows
                head, rows = value if isinstance(value, dict) else {}, []
            rows.append((header, value))
    if rows:
        yield head, rows


def _records(rows):
    deleted, merged = _merge_subdoc_records(rows)
    records = defaultdict(list)
    if not deleted:
        for (kind, key), (_, _, data) in merged.items():
            if isinstance(data, dict):
                records[kind].append((key, data))
    return records


def _entries(items):
    if isinstance(items, list):
        items = {str(i): v for i, v in enumerate(items)}
    if not isinstance(items, dict):
        return
    for key, value in items.items():
        meta = value if isinstance(value, dict) else {"name": value}
        yield meta, {str(v) for v in (key, meta.get("name"), meta.get("title"),
                                      meta.get("uuid"), meta.get("id")) if v}


def _board_filter(profile, board, root: Path) -> set[str] | None:
    """An empty set allows any PCB. None means the selected board has no PCB."""
    definitions = profile.get("boards")
    if not board and isinstance(definitions, dict) and len(definitions) > 1:
        owners = {
            str(meta.get("name") or "").strip(): str(meta.get("board") or "").strip()
            for meta, _ in _entries(profile.get("schematics"))
            if str(meta.get("board") or "").strip() in definitions
        }
        sheets = []
        for path in sorted(root.glob("sch/*/*.esch2")):
            if path.parent.name in owners:
                for page in _parse_log_pages(path):
                    if not page.deleted:
                        sheets.append({"board_uuid": owners[path.parent.name], "components": page.components})
        active = _rank_active_boards(definitions, owners, sheets)
        if active:
            board = active[0]["uuid"]

    boards = list(_entries(profile.get("boards")))
    pcbs = list(_entries(profile.get("pcbs")))
    if not boards:
        if not board:
            return set()
        for pcb, keys in pcbs:
            if board in keys or board in (pcb.get("board"), pcb.get("boardName")):
                return keys
        return {board}
    for meta, names in boards:
        if board and board not in names:
            continue
        refs = meta.get("pcbs") or meta.get("pcb") or meta.get("pcbUuid") or []
        if isinstance(refs, dict) and ("uuid" in refs or "id" in refs):
            ids = {str(refs.get("uuid") or refs.get("id"))}
        elif isinstance(refs, (list, dict)):
            ids = {name for _, keys in _entries(refs) for name in keys}
        else:
            ids = {str(refs)}
        # Do not expand a shared page title transitively into another board's UUID.
        explicit = ids.copy()
        for pcb, keys in pcbs:
            owner = pcb.get("board") or pcb.get("boardUuid") or pcb.get("boardId") or pcb.get("boardName")
            if explicit & keys or str(owner) in names:
                ids.update(keys)
        if ids:
            return ids
        if board:
            return None
    if board:
        raise ValueError(f"找不到板卡 {board}")
    return set()


def extract_pcb_layout(project_path: str | Path, board: str | None = None) -> dict[str, Any]:
    raise_if_legacy_project_path(project_path)
    if is_epro2_path(project_path) or is_legacy_epro_path(project_path):
        with open_epro2_as_eprj3_dir(project_path) as directory:
            return extract_pcb_layout(directory, board)
    target = Path(project_path)
    single = target.is_file() and target.suffix.lower() == ".epcb2"
    if single:
        root, index = target.parent, None
    else:
        root, _ = _resolve_project_root(target)
        index = target if target.is_file() else next(root.glob("*.eprj3"), None)
    layout = dict(has_pcb=False, pcb_skipped=True, warnings=[], board_bbox=None, npth_holes=[],
                  **{key: [] for key in GROUPS})
    profile = {}
    if index:
        try:
            meta = _load_json(index.read_text(encoding="utf-8-sig"))
            if not isinstance(meta, dict) or not isinstance(meta.get("profile", {}), dict):
                raise ValueError
            profile = meta.get("profile", {})
        except ValueError:
            layout["warnings"].append("无法读取工程索引")
    selected = _board_filter(profile, board, root)
    if selected is None:
        return layout
    pcbs = profile.get("pcbs")
    known_ids = set()
    if isinstance(pcbs, dict):
        known_ids.update(pcbs)
    for meta, _ in _entries(pcbs):
        known_ids.update(str(meta[k]) for k in ("uuid", "id") if meta.get(k))
    paths = [target] if single else sorted((root/"pcb").rglob("*.epcb2"))
    if selected:
        paths.sort(key=lambda path: path.stem not in selected)
    for path in paths:
        footprints = {}
        devices = {}
        candidates = []
        for head, rows in _documents(path, layout["warnings"]):
            kind = str(head.get("docType", "PCB")).upper()
            if kind == "FOOTPRINT":
                if isinstance(head.get("uuid"), str) and head["uuid"]:
                    footprints[head["uuid"]] = _records(rows)
            elif kind == "DEVICE":
                records = _records(rows)
                attrs = _first(records, "META").get("attributes") or {}
                fp_uuid = (attrs.get("Footprint") or attrs.get("footprintUuid")) if isinstance(attrs, dict) else None
                if not fp_uuid:
                    fp_uuid = next((a["value"] for _, a in records["ATTR"]
                                    if a.get("key") in ("Footprint", "footprintUuid") and a.get("value")), None)
                fp_uuid = _footprint_uuid(fp_uuid)
                if fp_uuid and isinstance(head.get("uuid"), str):
                    devices[head["uuid"]] = fp_uuid
            elif kind == "PCB":
                records = _records(rows)
                title = str(_first(records, "META").get("title") or "")
                uid = str(head.get("uuid") or "")
                keys = (uid,) if uid in known_ids else (path.stem, uid, title)
                if selected and not selected.intersection(keys):
                    continue
                if not any(records[k] for k in ("COMPONENT", "PAD", "VIA", "LINE", "ARC",
                                                "POLY", "PATH", "POUR", "POURED", "FILL")):
                    continue
                candidates.append(records)
        for board_records in candidates:
            _populate(layout, board_records, footprints, devices)
            if any(layout[k] for k in GROUPS) or layout.get("npth_holes"):
                layout.update(has_pcb=True, pcb_skipped=False)
                return layout
            layout["board_bbox"] = None
    return layout


def _first(records, kind):
    return next((item for _, item in records.get(kind, [])), {})


def _populate(layout, records, footprints, devices=None):
    pad_nets_exact, pad_nets_by_num = {}, {}
    for key, data in records.get("PAD_NET", []):
        try:
            parts = _load_json(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(parts, list) or len(parts) not in (3, 4) or parts[0] != "PAD_NET":
            continue
        net = str(data.get("padNet") or data.get("netName") or data.get("net") or "").strip()
        if net:
            lookup = pad_nets_exact if len(parts) == 4 else pad_nets_by_num
            lookup[tuple(map(str, parts[1:]))] = net
    attrs = _extract_attr_map(records)
    for key, item in records["COMPONENT"]:
        if not _valid_geometry(item):
            layout["warnings"].append(f"COMPONENT {key} 坐标或尺寸无效")
            continue
        inline = item.get("attrs")
        attr = {**(inline if isinstance(inline, dict) else {}), **attrs.get(key, {})}
        dev_uuid = str(attr.get("Device") or item.get("deviceUuid") or "")
        uuid = (_footprint_uuid(attr.get("Footprint")) or _footprint_uuid(item.get("footprintUuid"))
                or (devices or {}).get(dev_uuid) or _footprint_uuid(item.get("footprint")))
        fp = footprints.get(uuid, {})
        bottom = num(item.get("layerId")) == 2 or bool(item.get("isMirror"))
        x, y = num(item.get("x")), num(item.get("y"))
        comp = dict(id=key, layerId=int(num(item.get("layerId"), 1)), isMirror=bool(item.get("isMirror")),
                    designator=str(attr.get("Designator") or item.get("designator") or key),
                    footprint_uuid=uuid, footprint=str(_first(fp, "META").get("title") or ""),
                    name=str(attr.get("Name") or item.get("name") or ""), x=x, y=y,
                    angle=num(item.get("angle", item.get("rotation"))),
                    side="bottom" if bottom else "top", pads=[])
        if uuid not in footprints:
            layout["warnings"].append(f"{comp['designator']} 缺少封装几何")
        frames = _geometry(layout, fp, comp)
        pads = comp["pads"]
        for p in pads:
            p["net"] = (pad_nets_exact.get((comp["id"], p["num"], p["id"]))
                        or pad_nets_by_num.get((comp["id"], p["num"])) or p.get("net") or "")
        box = _union(p["bbox"] for p in pads) if pads else _box([(x, y)])
        bodies = [g for g in frames if g["layer"] == 48]
        comp.update(pad_bbox=box, has_l48=bool(bodies))
        if not bodies:
            w, h = _size(box)
            for frame in frames:
                u, v = _size(_union([box, frame["bbox"]]))
                if u <= 1.6*w+30 and v <= 1.6*h+30:
                    bodies.append(frame)
        bounds = [g["bbox"] for g in bodies]
        body = _union([box, *bounds]) if pads or not bodies else _union(bounds)
        comp.update(body_bbox=body, bbox=body)
        axis = comp["angle"]
        if not axis % 90 and not bodies and any(_oblique(p) for p in pads):
            # With no package outline, independently angled pads can themselves
            # form a narrow diagonal body. Only use this fit if it is tighter.
            axis = _pad_axis(max(pads, key=lambda p: _area(p["bbox"])))
        use_hull = not comp["has_l48"] and len(pads) >= 3
        if axis % 90 or use_hull:
            # Use the actual frame vertices and pad outlines, never unrotate a world AABB.
            vertices = [pt for g in bodies for pt in g["points"]]
            for p in pads:
                vertices.extend(_pad_polygon(p, 0))
            if use_hull:
                # A sparse footprint can leave large empty corners inside its AABB.
                hull = _hull(vertices)
                if _poly_area(hull) > 0:
                    comp["body_hull"] = hull
            if vertices and axis % 90:
                local = _box(_local(vertices, x, y, axis))
                if comp["angle"] % 90 or _area(local) < _area(body):
                    comp.update(local_body_bbox=local, body_angle=axis)
        layout["components"].append(comp)
    _geometry(layout, records)
    layout["outlines"] = list(_join_outlines(layout["outlines"]))
    closed = [g for g in layout["outlines"] if g["points"][0] == g["points"][-1]]
    bounds = closed or layout["outlines"] or list(chain.from_iterable(
        layout.get(k, []) for k in (*GROUPS, "npth_holes")))
    layout["board_bbox"] = _union(g["bbox"] for g in bounds) if bounds else _box([(0, 0)])


def _geometry(layout, records, comp=None):
    canvas = _first(records, "CANVAS") if comp else {}
    ox, oy = num(canvas.get("originX")), num(canvas.get("originY"))
    bottom = bool(comp and comp["side"] == "bottom")
    sign = -1 if bottom else 1
    rotation = comp["angle"] if comp else 0
    frames = []

    def world(x, y):
        if not comp:
            return num(x), num(y)
        u, v = _rotate(num(x)-ox, sign*(num(y)-oy), rotation)
        return comp["x"]+u, comp["y"]+v

    # REGION (including PROHIBIT) is a constraint, never a copper primitive.
    for kind in ("PAD", "VIA", "LINE", "ARC", "POLY", "PATH", "FILL", "POUR", "STRING", "ATTR"):
        for key, d in (_pours(records) if kind == "POUR" else records.get(kind, [])):
            if not _valid_geometry(d):
                layout["warnings"].append(f"{kind} {key} 坐标或尺寸无效")
                continue
            layer = int(num(d.get("layerId"), 12))
            if bottom:
                layer = FLIP.get(layer, layer)
            copper = layer in (1, 2) or 15 <= layer <= 46
            if kind == "POUR" and not copper:
                continue
            owner = comp["id"] if comp else d.get("parentId")
            g = dict(layer=layer, layerId=layer, owner=owner, id=key)
            if kind == "FILL" and layer == 12:
                # Require an explicit layer, not the fallback for missing layerId.
                if (num(d.get("layerId")) == 12 and d.get("fill", True) is not False
                        and not str(d.get("netName") or d.get("net") or "").strip()):
                    g.update(designator=comp["designator"] if comp else "",
                             source="footprint_fill_l12" if comp else "board_fill_l12")
                    layout.setdefault("npth_holes", []).extend(
                        _fill_holes(d.get("path") or d.get("points"), world, g))
                continue
            angle = rotation + sign*num(d.get("padAngle", d.get("angle", d.get("rotation"))))
            if kind in ("PAD", "VIA"):
                x, y = world(d.get("centerX", d.get("x")), d.get("centerY", d.get("y")))
                pad = d.get("defaultPad") if isinstance(d.get("defaultPad"), dict) and d["defaultPad"] else d
                hole = d.get("hole") if isinstance(d.get("hole"), dict) else {}
                if not _valid_geometry(pad) or not _valid_geometry(hole):
                    layout["warnings"].append(f"{kind} {key} 焊盘或钻孔尺寸无效")
                    continue
                hw = num(hole.get("width", d.get("holeDiameter")))
                hh = num(hole.get("height")) or hw
                # No separate HOLE record schema in the supported fixtures.
                raw_w = num(pad.get("width", d.get("viaDiameter")))
                raw_h = num(pad.get("height"))
                w = raw_w or hw
                h = raw_h or w
                points = _path(pad.get("points"))
                if points and (not all(_safe_coord(v) for p in points for v in p) or not _has_area(points)):
                    continue
                if points:
                    points = [(x+u, y+v) for u, v in (_rotate(a, sign*b, angle) for a,b in points)]
                shape = "ELLIPSE" if kind == "VIA" else str(pad.get("padType", "RECT")).upper()
                bbox = _box(points or _rect(x, y, w, h, angle))
                if shape in ("CIRCLE", "ELLIPSE", "ROUND"):
                    a, b = _rotate(1, 0, angle)
                    bbox = _expand(_box([(x,y)]), math.hypot(a*w,b*h)/2, math.hypot(b*w,a*h)/2)
                for flag in ("plated", "isPlated"):
                    if flag in d or flag in pad:
                        g[flag] = d.get(flag, pad.get(flag))
                if str(d.get("padType") or "").upper() == "NPTH":
                    shape = "NPTH"
                g.update(cx=x, cy=y, width=w, height=h, angle=angle, bbox=bbox,
                         raw_pad_width=raw_w, raw_pad_height=raw_h,
                         net=str(d.get("netName") or d.get("padNet") or d.get("net") or "").strip(),
                         num=str(d.get("num", "")), padType=shape, points=points,
                         radius=num(pad.get("radius")), hole=hole, hole_width=hw, hole_height=hh,
                         designator=comp["designator"] if comp else "")
                layout["pads" if kind == "PAD" else "vias"].append(g)
                if comp and kind == "PAD":
                    comp["pads"].append(g)
                continue
            if kind in ("STRING", "ATTR"):
                if layer not in (3,4) or (kind == "ATTR" and (comp or not d.get("valueVisible"))):
                    continue
                text = str(d.get("value") or d.get("text") or d.get("string") or "")
                if not text or d.get("x") in (None, "") or d.get("y") in (None, ""):
                    continue
                x, y = world(d["x"], d["y"])
                h = num(d.get("fontSize")) or 40
                lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
                n = len(lines)
                line_step = 1.25*h
                origin = str(d.get("origin", "CENTER_MIDDLE")).upper()
                raw_mirror = d.get("mirror") if d.get("mirror") is not None else d.get("isMirror")
                for i, line in enumerate(lines):
                    if n > 1 and not line.strip():
                        continue
                    w = h*sum(.62 if c.isascii() else .95 for c in line)
                    dx = w/2 if "LEFT" in origin else -w/2 if "RIGHT" in origin else 0
                    if "BOTTOM" in origin:
                        dy = h/2 + (n-1-i)*line_step
                    elif "TOP" in origin:
                        dy = -h/2 - i*line_step
                    else:
                        dy = ((n-1)/2-i)*line_step
                    u, v = _rotate(dx, sign*dy, angle)
                    glyph = dict(g, text=line, cx=x+u, cy=y+v, height=h, width=w, angle=angle,
                                 mirror=bottom ^ bool(raw_mirror),
                                 bbox=_box(_rect(x+u, y+v, .85*w, .78*h, angle)))
                    if n > 1:
                        glyph["line_index"] = i
                    layout["silk_texts"].append(glyph)
                continue
            if kind in ("LINE", "ARC"):
                a = (num(d.get("startX", 0), math.nan), num(d.get("startY", 0), math.nan))
                b = (num(d.get("endX", 0), math.nan), num(d.get("endY", 0), math.nan))
                if not all(_safe_coord(v) for v in (*a, *b)):
                    continue
                paths = [[a] + (_arc(a, b, num(d.get("angle"))) if kind == "ARC" else [b])]
            else:
                paths = _paths(d.get("path") or d.get("points"))
            fill = kind in ("FILL", "POUR") and d.get("fill", True)
            contours = [[world(*p) for p in path] for path in paths if not fill or _has_area(path)]
            for points in contours:
                if (fill or d.get("closed")) and points[-1] != points[0]:
                    points.append(points[0])
            width = num(d.get("width"), 1)
            for points in (contours[:1] if fill else contours):
                shape = dict(g, points=points, bbox=_box(points), width=width if fill else width or 1, fill=fill,
                             net=str(d.get("netName") or d.get("net") or "").strip(),
                             is_pour=(kind == "POUR" or (kind == "FILL" and not fill)))
                if d.get("is_pour_spoke"):
                    shape["is_pour_spoke"] = True
                if fill and len(contours) > 1:
                    shape.update(contours=contours, bbox=_box(chain.from_iterable(contours)))
                if comp and layer in (48, 9, 10, 3, 4):
                    frames.append(shape)
                if layer in (3, 4):
                    layout["silk_lines"].append(shape)
                elif layer == 11:
                    layout["outlines"].append(shape)
                elif copper:
                    layout["traces"].append(shape)
                elif layer in (9, 10, 48):
                    layout["shapes"].append(shape)
    return frames


def _candidate(c):
    if len(c["pads"]) < 2:
        return False
    label = c["designator"]
    desc = " ".join((label, c["name"], c["footprint"], c["footprint_uuid"]))
    return not (re.search("QRCODE|FIDUCIAL|MARK|TESTPOINT|HOLE|MOUNT|SCREW|LOGO", desc, re.I)
                or (len(c["pads"]) <= 2 and re.fullmatch(r"(TP|MH|H|FID|MK|M)\d*", label, re.I)))


def _body_polygon(c):
    local = c.get("local_body_bbox")
    if local and min(_size(local)) > 0:
        angle = c.get("body_angle", c.get("angle", 0))
        polygon = _transform(_corners(_inset(local, 4, .35)), angle, c["x"], c["y"])
    else:
        polygon = _corners(_inset(c["body_bbox"], 4, .35))
    return _clip(c["body_hull"], polygon) if c.get("body_hull") else polygon


def _pad_pairs(a, b, common):
    left = [p for p in a["pads"] if _intersection(p["bbox"], common)]
    right = [p for p in b["pads"] if _intersection(p["bbox"], common)]
    if len(left)*len(right) <= 256:
        yield from product(left, right)
        return
    # Large packages can share almost the entire body box. Preserve pad order
    # for first-hit reporting while excluding distant rows and columns.
    grid = _Grid()
    for j, q in enumerate(right):
        grid.add(b["side"], q["bbox"], j)
    for p in left:
        for j in sorted(grid.query(b["side"], p["bbox"])):
            yield p, right[j]


def _collision(a, b, *, with_area=False):
    def result(reason, box, area):
        return (reason, box, area) if with_area else (reason, box)

    common = _intersection(a["body_bbox"], b["body_bbox"])
    if not common:
        return
    for p, q in _pad_pairs(a, b, common):
        if not _intersection(p["bbox"], q["bbox"]):
            continue
        if _oblique(p) or _oblique(q) or _curved(p) or _curved(q):
            overlap = _poly_overlap(_pad_polygon(p), _pad_polygon(q), 3, 16)
            if overlap:
                return result("pad_overlap", *overlap)
        else:
            hit = _intersection(_inset(p["bbox"], 1.5, .4), _inset(q["bbox"], 1.5, .4))
            if hit and min(_size(hit)) >= 3 and _area(hit) >= 16:
                return result("pad_overlap", hit, _area(hit))
    small, large = sorted((a,b), key=lambda c: _area(c["body_bbox"]))
    s, l = small["body_bbox"], large["body_bbox"]
    inside = _intersection(s, large["pad_bbox"])
    if (inside and max(_size(large["pad_bbox"])) >= 250 and _area(s) < .35*_area(l)
            and _area(inside) >= .85*_area(s)):
        return
    threshold = .30 if a["has_l48"] and b["has_l48"] else .45
    if a.get("local_body_bbox") or b.get("local_body_bbox"):
        pa, pb = _body_polygon(a), _body_polygon(b)
        overlap = _poly_overlap(pa, pb, 12, threshold*min(_poly_area(pa), _poly_area(pb)))
        if overlap:
            return result("body_overlap", *overlap)
        return
    x, y = _inset(s,4,.35), _inset(l,4,.35)
    hit = _intersection(x, y)
    required = threshold*min(_area(x), _area(y))
    if hit and min(_size(hit)) >= 12 and _area(hit) >= required:
        if a.get("body_hull") or b.get("body_hull"):
            overlap = _poly_overlap(_body_polygon(a), _body_polygon(b), 12, required)
            return result("body_overlap", *overlap) if overlap else None
        return result("body_overlap", hit, _area(hit))


def _crosses(a, b, core, pad, own):
    """Liang-Barsky interval, then closest point on the original segment."""
    x, y = a
    dx, dy = b[0]-x, b[1]-y
    length = math.hypot(dx, dy)
    limit = 8 if own else 6
    if length < limit:
        return False
    lo, hi = 0., 1.
    for p, q in ((-dx,x-core["x1"]), (dx,core["x2"]-x),
                 (-dy,y-core["y1"]), (dy,core["y2"]-y)):
        if p < 0:
            lo = max(lo, q/p)
        elif p > 0:
            hi = min(hi, q/p)
        elif q < 0:
            return False
    if (hi-lo)*length + 1e-9 < limit:
        return False
    if not own:
        return True
    u, v = pad["cx"]-x, pad["cy"]-y
    t = min(1, max(0, (dx*u+dy*v)/length**2))
    return math.hypot(u-t*dx, v-t*dy) < .25*min(_size(pad["bbox"]))


def _silk_core(p):
    angle = _pad_axis(p)
    if not angle % 90:
        box = p["bbox"]
        return _inset(box, max(2.5, .20*min(_size(box))), .42), None
    if p.get("points"):
        box = _box(_local(p["points"], p["cx"], p["cy"], angle))
    else:
        box = _expand(_box([(0, 0)]), p["width"]/2, p["height"]/2)
    core = _inset(box, max(2.5, .20*min(_size(box))), .42)
    broad = _box(_transform(_corners(core), angle, p["cx"], p["cy"]))
    return broad, dict(cx=0, cy=0, bbox=box, core=core, angle=angle)


def _silk_hits(g, p, core, local=None):
    hit = _intersection(g["bbox"], core)
    if not hit:
        return False
    if g.get("fill"):
        # A pad can be completely covered without intersecting a contour edge.
        # Use the SVG even-odd rule for holes and nested islands.
        cx, cy = (core["x1"] + core["x2"]) / 2, (core["y1"] + core["y2"]) / 2
        rings = g.get("contours") or [g["points"]]
        crossings = sum(
            cx < ax + (cy - ay) * (bx - ax) / (by - ay)
            for ring in rings for (ax, ay), (bx, by) in pairwise(ring) if (ay > cy) != (by > cy)
        )
        if crossings % 2:
            return True
    if not local and "text" in g and g.get("angle", 0) % 90:
        local = dict(angle=0, core=_box(_local(_corners(core), p["cx"], p["cy"], 0)))
    if local:
        core = local["core"]
        if "text" in g:
            # Use the same estimated glyph rectangle as _geometry, before its AABB.
            if "width" in g and "height" in g:
                rect = _rect(g["cx"], g["cy"], .85*g["width"], .78*g["height"], g.get("angle", 0))[:-1]
            else:
                rect = _corners(g["bbox"])
            rect = _local(rect, p["cx"], p["cy"], local["angle"])
            clipped = _clip(rect, _corners(core))
            return (_poly_area(clipped) >= .25*_area(core) or
                    core["x1"] <= 0 <= core["x2"] and core["y1"] <= 0 <= core["y2"]
                    and all(_cross(rect[i-1], b, (0, 0)) >= -1e-9 for i, b in enumerate(rect)))
        points = _local(g["points"], p["cx"], p["cy"], local["angle"])
        own = p["owner"] and g["owner"] == p["owner"]
        return any(_crosses(a, b, core, local, own) for a, b in pairwise(points))
    if "text" in g:
        return (_area(hit) >= .25*_area(core) or
                hit["x1"] <= p["cx"] <= hit["x2"] and hit["y1"] <= p["cy"] <= hit["y2"])
    own = p["owner"] and g["owner"] == p["owner"]
    return any(_crosses(a,b,core,p,own) for a,b in zip(g["points"], g["points"][1:]))


class _Grid:
    """Index by side or silk layer, bounding storage even for board-wide frames."""
    def __init__(self):
        self.cells = defaultdict(list)
        self.wide = defaultdict(list)
        self.indices = defaultdict(list)

    @staticmethod
    def _box_finite(box):
        return bool(box) and all(_safe_coord(box[k]) for k in ("x1", "y1", "x2", "y2"))

    @staticmethod
    def _cells(box):
        if not _Grid._box_finite(box):
            return ()
        x1, x2 = math.floor(box["x1"]/200), math.floor(box["x2"]/200)
        y1, y2 = math.floor(box["y1"]/200), math.floor(box["y2"]/200)
        if (x2-x1+1)*(y2-y1+1) > 1024:
            return None
        return ((x, y) for x in range(x1, x2+1) for y in range(y1, y2+1))

    def add(self, layer, box, index):
        self.indices[layer].append(index)
        cells = self._cells(box)
        if cells is None:
            self.wide[layer].append(index)
        else:
            for cell in cells:
                self.cells[layer, cell].append(index)

    def query(self, layer, box):
        if layer not in self.indices:
            return ()
        cells = self._cells(box)
        if cells is None:
            return self.indices[layer]
        buckets = (self.cells.get((layer, cell), ()) for cell in cells)
        # Deduplicate per query, so a pair spanning several cells is checked once.
        return dict.fromkeys(chain(chain.from_iterable(buckets), self.wide[layer]))


def _is_large_ic(comp):
    if not comp or not _Grid._box_finite(comp.get("body_bbox")):
        return False
    bw, bh = _size(comp["body_bbox"])
    return min(bw, bh) >= 140.0 and (max(bw, bh) >= 240.0 or len(comp.get("pads") or []) >= 8)


def _on_own_large_ic_center(glyph, comp):
    if not _is_large_ic(comp):
        return False
    if glyph.get("text", "").strip().upper() != str(comp.get("designator") or "").strip().upper():
        return False
    b = comp["body_bbox"]
    bw, bh = _size(b)
    inner = _expand(b, -0.12 * bw, -0.12 * bh)
    return inner["x1"] <= glyph["cx"] <= inner["x2"] and inner["y1"] <= glyph["cy"] <= inner["y2"]


def _silk_text_overlaps(layout):
    comps = {c["id"]: c for c in layout["components"]}
    texts = [
        g for g in layout["silk_texts"]
        if g.get("layer") in (3, 4) and str(g.get("text") or "").strip()
        and _Grid._box_finite(g.get("bbox"))
        and _safe_coord(g.get("cx")) and _safe_coord(g.get("cy"))
        and g.get("width", 0) > 0 and g.get("height", 0) > 0
    ]
    grid = _Grid()
    for i, g in enumerate(texts):
        grid.add(g["layer"], g["bbox"], i)
    findings = []
    for i, a in enumerate(texts):
        ta = str(a["text"]).strip()
        for j in sorted(grid.query(a["layer"], a["bbox"])):
            if j <= i:
                continue
            b = texts[j]
            tb = str(b["text"]).strip()
            if a.get("id") == b.get("id") and a.get("owner") == b.get("owner"):
                continue
            if ta == tb and math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]) <= max(4.0, 0.2 * min(a["height"], b["height"])):
                continue
            if a.get("owner") and a.get("owner") == b.get("owner"):
                owner_comp = comps.get(a["owner"])
                if _is_large_ic(owner_comp) or _on_own_large_ic_center(a, owner_comp) or _on_own_large_ic_center(b, owner_comp):
                    continue
            if not _intersection(a["bbox"], b["bbox"]):
                continue
            wa, ha = 0.85 * a["width"], 0.78 * a["height"]
            wb, hb = 0.85 * b["width"], 0.78 * b["height"]
            pa = _rect(a["cx"], a["cy"], wa, ha, a.get("angle", 0))[:-1]
            pb = _rect(b["cx"], b["cy"], wb, hb, b.get("angle", 0))[:-1]
            min_depth = max(8.0, 0.25 * min(a["height"], b["height"]))
            min_area = max(120.0, 0.15 * min(wa * ha, wb * hb))
            hit = _poly_overlap(pa, pb, min_depth, min_area)
            if not hit:
                continue
            hit_box, ov_area = hit
            first, second = sorted(((ta, a), (tb, b)), key=lambda item: (item[0], item[1]["cx"], item[1]["cy"]))
            t1, g1 = first
            t2, g2 = second
            labels = []
            for label_text, glyph in ((t1, g1), (t2, g2)):
                comp = comps.get(glyph.get("owner"))
                target = comp["designator"] if comp and comp.get("designator") else label_text
                if target not in labels:
                    labels.append(target)
            side = "top" if a["layer"] == 3 else "bottom"
            findings.append(dict(
                code=PCB_SILKSCREEN_OVERLAP_CODE, severity="warning", side=side,
                components=labels, targets=labels, silk_texts=[t1, t2], silk_samples=[t1, t2],
                bbox=hit_box, overlap_area_mil2=round(ov_area, 2),
                message=f"{side} 面丝印文字 {t1} 与 {t2} 疑似互叠（交叠面积 {ov_area:.1f} mil²）",
            ))
    return findings


def _priority(issue):
    code = issue.get("code")
    if code == PCB_SILKSCREEN_OVERLAP_CODE:
        return (2, -issue.get("overlap_area_mil2", 0))
    return (1 if "pad_nums" in issue else 0, -issue.get("overlap_area_mil2", len(issue.get("pad_nums", []))))


def check_pcb_layout(layout: dict[str, Any]) -> dict[str, Any]:
    issues = []
    parts = sorted(filter(_candidate, layout["components"]), key=lambda c:c["body_bbox"]["x1"])
    parts_grid = _Grid()
    for i, a in enumerate(parts):
        parts_grid.add(a["side"], a["body_bbox"], i)
    for i, a in enumerate(parts):
        for j in sorted(parts_grid.query(a["side"], a["body_bbox"])):
            if j <= i:
                continue
            b = parts[j]
            collision = _collision(a, b, with_area=True)
            if collision:
                reason, hit, area = collision
                labels = [a["designator"], b["designator"]]
                issues.append(dict(code="PCB_COMPONENT_OVERLAP_SUSPECT", severity="warning",
                                   side=a["side"], components=labels, targets=labels, reason=reason,
                                   bbox=hit, overlap_area_mil2=area,
                                   message=f"{labels[0]} 与 {labels[1]} 同面疑似重叠（{reason}）"))
    overlap = len(issues)
    grid = _Grid()
    silk = layout["silk_texts"] + layout["silk_lines"]
    for index, g in enumerate(silk):
        grid.add(g["layer"], g["bbox"], index)
    groups = {}
    for p in layout["pads"]:
        if not _Grid._box_finite(p["bbox"]) or not all(_safe_coord(p.get(k, 0)) for k in ("cx", "cy", "angle")):
            continue
        core, local = _silk_core(p)
        if not _Grid._box_finite(local["core"] if local else core):
            continue
        if min(_size(local["core"] if local else core)) <= 1:
            continue
        label = p["designator"] or f"PAD_GRID_{math.floor(p['cx']/200)}_{math.floor(p['cy']/200)}"
        for layer, side in ((3,"top"), (4,"bottom")):
            if p["layer"] not in (layer-2,12):
                continue
            for index in grid.query(layer, core):
                g = silk[index]
                if not _silk_hits(g, p, core, local):
                    continue
                issue = groups.setdefault((side,label), dict(
                    code="PCB_SILKSCREEN_ON_PAD", severity="warning", side=side,
                    target_label=label, components=[label], targets=[label], bbox=p["bbox"],
                    pad_nums=[], silk_samples=[], message=f"{label} 的焊盘核心区存在丝印"))
                issue["bbox"] = _union([issue["bbox"], p["bbox"]])
                number = p["num"] or p["id"]
                if number not in issue["pad_nums"]:
                    issue["pad_nums"].append(number)
                sample = g.get("text", f"LINE {g['id']}")[:80]
                if len(issue["silk_samples"]) < 6 and sample not in issue["silk_samples"]:
                    issue["silk_samples"].append(sample)
    issues.extend(groups.values())
    silk_text_issues = _silk_text_overlaps(layout)
    issues.extend(silk_text_issues)
    issues.sort(key=_priority)
    return dict(has_pcb=layout["has_pcb"], pcb_skipped=layout["pcb_skipped"], issues=issues,
                issue_counts=dict(total=len(issues), overlap=overlap, silkscreen_on_pad=len(groups),
                                  silkscreen_overlap=len(silk_text_issues)),
                stats={k:len(layout[k]) for k in GROUPS}, warnings=layout["warnings"],
                board_bbox=layout["board_bbox"])


def _viewport(b, crop):
    if not _Grid._box_finite(b):
        b = _box([(0, 0)])
    w, h = _size(b)
    margin = max(80, .6*max(w,h)) if crop else max(20, .04*max(w,h))
    margin = max(margin, math.ulp(max(map(abs, b.values()))) * 2)
    return _expand(b, max(margin,110-w/2), max(margin,110-h/2))


def _draw(path, layout, view, markers, title, *, is_crop: bool = False, ratsnest=None):
    x, y = view["x1"], -view["y2"]
    w, h = _size(view)
    unit = w/100
    root = ET.Element("svg", xmlns="http://www.w3.org/2000/svg",
                      viewBox=f"{x} {y-6*unit} {w} {h+12*unit}")

    def put(parent, tag, **attrs):
        return ET.SubElement(parent, tag, {k.replace("_","-"):str(v) for k,v in attrs.items()})

    def rect(parent, b, **attrs):
        bw, bh = _size(b)
        return put(parent, "rect", x=b["x1"], y=-b["y2"], width=bw, height=bh, **attrs)

    def label(parent, x, y, value, size, color, **attrs):
        elem = put(parent, "text", x=x, y=y, font_size=size, fill=color,
                   font_family="sans-serif", dominant_baseline="central", **attrs)
        elem.text = re.sub(r"[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]", "", value)

    put(root, "rect", x=x,y=y-6*unit,width=w,height=h+12*unit,fill="#0f172a")
    legend = [("#ef4444", "TOP"), ("#60a5fa", "BOT"), ("#ef4444", "OVERLAP"), ("#fb923c", "SILK")]
    offsets, title_size = (52, 62, 72, 89), 2.3
    if ratsnest:
        legend.append(("#e879f9", "RATSNEST"))
        offsets = (42, 51, 59, 72, 84)
        title_size = min(title_size, 39 / max(1, sum(.68 if c.isascii() else 1 for c in title)))
    label(root,x+unit,y-3*unit,title,title_size*unit,"#f8fafc")
    for offset, (color, name) in zip(offsets, legend):
        label(root,x+offset*unit,y-3*unit,name,1.9*unit,color)
    panel = put(root, "svg", x=x,y=y,width=w,height=h,viewBox=f"{x} {y} {w} {h}",overflow="hidden")
    if _Grid._box_finite(layout["board_bbox"]):
        rect(panel, layout["board_bbox"], fill="#1e293b")

    def visible(group):
        for g in layout.get(group, []):
            if not _Grid._box_finite(g["bbox"]) or not _intersection(g["bbox"], view):
                continue
            if not all(_safe_coord(g[k]) for k in ("cx", "cy", "angle", "width", "height", "radius",
                                                    "hole_width", "hole_height") if k in g):
                continue
            rings = g.get("contours") or [g.get("points", ())]
            if all(_safe_coord(v) for ring in rings for point in ring for v in point):
                yield g

    def line(g, color, opacity=1):
        if g.get("contours"):
            rings = ["M " + " ".join(f"{a:.5f},{-b:.5f}" for a, b in ring) + " Z"
                     for ring in g["contours"]]
            put(panel, "path", d=" ".join(rings), fill=color, fill_rule="evenodd",
                stroke=color, stroke_width=g["width"], opacity=opacity)
            return
        points = " ".join(f"{a:.5f},{-b:.5f}" for a,b in g["points"])
        put(panel, "polyline", points=points, fill=color if g["fill"] else "none", fill_rule="evenodd",
            stroke=color, stroke_width=g["width"], stroke_linejoin="round",
            stroke_linecap="round", opacity=opacity)

    for g in sorted(visible("traces"), key=lambda g:{2:0,1:2}.get(g["layer"],1)):
        layer = g["layer"]
        line(g, {1:"#ef4444",2:"#2563eb"}.get(layer,"#cbd5e1"), .4 if layer>2 else .9)
    for g in visible("shapes"):
        line(g, "#94a3b8", .48)
    for g in visible("outlines"):
        line(g, "#eab308")
    for group in ("pads", "vias"):
        pads = visible(group)
        if group == "pads":
            pads = sorted(pads, key=lambda p: {2: 0, 1: 2}.get(p["layer"], 1))
        for p in pads:
            opacity = 1 if group == "vias" else {2: .78, 1: .92}.get(p["layer"], .95)
            color = "#a7f3d0" if group=="vias" else {1:"#fda4af",2:"#93c5fd"}.get(p["layer"],"#fde68a")
            transform = f"translate({p['cx']} {-p['cy']}) rotate({-p['angle']})"
            pw, ph = p["width"], p["height"]
            if p["points"]:
                put(panel,"polygon", points=" ".join(f"{a},{-b}" for a,b in p["points"]),fill=color,opacity=opacity)
            elif p["padType"] in ("CIRCLE","ELLIPSE","ROUND"):
                put(panel,"ellipse",rx=pw/2,ry=ph/2,fill=color,opacity=opacity,transform=transform)
            else:
                radius = min(pw,ph)/2 if p["padType"]=="OVAL" else p["radius"]
                put(panel,"rect",x=-pw/2,y=-ph/2,width=pw,height=ph,rx=radius,fill=color,opacity=opacity,transform=transform)
            if p["hole_width"]:
                put(panel,"ellipse",rx=p["hole_width"]/2,ry=p["hole_height"]/2,
                    fill="#0f172a",transform=transform)
    for hole in visible("npth_holes"):
        style = dict(fill="#0f172a", stroke="#64748b")
        if hole["kind"] == "circle":
            put(panel, "circle", cx=hole["cx"], cy=-hole["cy"], r=hole["radius"], **style)
        else:
            put(panel, "polygon", points=" ".join(f"{a},{-b}" for a, b in hole["points"]), **style)
    for c in visible("components"):
        rect(panel, c["bbox"], stroke="#94a3b8", stroke_width=.07*unit, fill="none", opacity=.38)
        bw, bh = _size(c["bbox"])
        des = c["designator"]
        if is_crop:
            font_sz = min(1.5*unit, max(.75*unit, bw / max(1.8, .65 * max(1, len(des)))))
        else:
            font_sz = min(1.1*unit, bw / (.68 * max(2, len(des))), bh * .55)
            if font_sz < .52*unit:
                continue
        label(panel, c["bbox"]["x1"], -c["bbox"]["y2"]-unit, des, font_sz,
              "#e2e8f0" if is_crop else "#cbd5e1", opacity=.92 if is_crop else .72)
    for layer, color, opacity in ((4, "#67e8f9", .62), (3, "#fff", .92)):
        for g in visible("silk_lines"):
            if g["layer"] == layer:
                line(g, color, opacity)
        for g in visible("silk_texts"):
            if g["layer"] != layer:
                continue
            transform = f"translate({g['cx']} {-g['cy']}) rotate({-g['angle']})"
            if g["mirror"]:
                transform += " scale(1 -1)"
            label(panel, 0, 0, g["text"], .82*g["height"], color, opacity=opacity,
                  transform=transform, text_anchor="middle")
    labels = 0
    for wire in ratsnest or ():
        a, b = wire["p1"], wire["p2"]
        if not _intersection(_box([a, b]), view):
            continue
        put(panel, "line", x1=a[0], y1=-a[1], x2=b[0], y2=-b[1], stroke="#e879f9",
            stroke_width=.36*unit, stroke_dasharray=f"{1.2*unit} {.6*unit}", opacity="0.95")
        for u, v in (a, b):
            put(panel, "circle", cx=u, cy=-v, r=.72*unit, fill="none",
                stroke="#f0abfc", stroke_width=.24*unit)
        if labels < 24 and (is_crop or math.dist(a, b) > 12*unit):
            label(panel, (a[0]+b[0])/2, -(a[1]+b[1])/2-unit, wire["net"][:24],
                  1.35*unit, "#f0abfc", text_anchor="middle", font_weight="bold")
            labels += 1
    for i, issue in markers:
        if not _Grid._box_finite(issue["bbox"]):
            continue
        b = _expand(issue["bbox"], .45*unit)
        color = "#fb923c" if ("pad_nums" in issue or issue.get("code") == PCB_SILKSCREEN_OVERLAP_CODE) else "#ff3344"
        if issue.get("code") == "PCB_UNROUTED_NET":
            color = "#e879f9"
        rect(panel,b,fill="none",stroke=color,stroke_width=.35*unit,stroke_dasharray=f"{unit} {unit/2}")
        label(panel,b["x1"],-b["y2"]-1.3*unit,f"#{i}",2.3*unit,color,font_weight="bold")
    scale_arg = w*.25/MIL_PER_MM
    if not math.isfinite(scale_arg) or scale_arg <= 0:
        mm = 1.0
    else:
        mm = 10**math.floor(math.log10(scale_arg))
    length = mm*MIL_PER_MM
    put(root,"line",x1=x+unit,x2=x+unit+length,y1=y+h+3*unit,y2=y+h+3*unit,
        stroke="#fff",stroke_width=.4*unit)
    label(root,x+length+2*unit,y+h+3*unit,f"{mm:g} mm",2*unit,"#fff")
    _guard_output_path(Path(path))
    ET.ElementTree(root).write(path,encoding="utf-8",xml_declaration=True)


def _set_offline_review(result, review):
    status = "skipped" if result["pcb_skipped"] else "not_executed"
    review.update(visual_review_executed=False, visual_review_status=status)
    if result["pcb_skipped"]:
        review["notice_zh"] = "无有效板图，已跳过坐标初筛与视觉复核。"
    result.update(visual_review=review, visual_review_executed=False, visual_review_status=status)


def render_pcb_views(layout: dict[str, Any], check_result: dict[str, Any],
                     out_dir: str | Path, *, max_crops: int = 8, ratsnest=None) -> dict[str, Any]:
    result = dict(check_result, ok=True, overview_svg=None, crops=[], cropped_count=0,
                  total_issue_count=len(check_result["issues"]))
    _set_offline_review(result, resolve_model_vision_capability())
    if not layout["has_pcb"]:
        return result
    directory = Path(out_dir)
    overview = directory/"pcb_overview.svg"
    _guard_output_path(directory)
    _guard_output_path(overview)
    markers = list(enumerate(sorted(result["issues"], key=_priority), 1))
    crops = []
    for i, issue in markers[:max(0, max_crops)]:
        if "pad_nums" in issue:
            tag = "silk"
        elif issue.get("code") == PCB_SILKSCREEN_OVERLAP_CODE:
            tag = "silktext"
        else:
            tag = "overlap"
        path = directory / f"crop_{i}_{tag}.svg"
        _guard_output_path(path)
        crops.append((i, issue, tag, path))
    directory.mkdir(parents=True, exist_ok=True)
    boxes = [g["bbox"] for group in (*GROUPS, "npth_holes") for g in layout.get(group, [])
             if _Grid._box_finite(g["bbox"])]
    bounds = _union(boxes) if boxes else layout["board_bbox"]
    _draw(overview, layout, _viewport(bounds, False), markers, "PCB  /  OVERVIEW", ratsnest=ratsnest)
    result["overview_svg"] = str(overview)
    for i, issue, tag, path in crops:
        view = _viewport(issue["bbox"], True)
        _draw(path, layout, view, [(i,issue)], f"#{i}  /  {tag.upper()}  /  {issue['side'].upper()}", is_crop=True)
        result["crops"].append(dict(index=i, tag=tag, code=issue["code"], side=issue["side"],
                                    path=str(path), bbox=issue["bbox"], view_bbox=view, summary=issue["message"]))
    result["cropped_count"] = len(result["crops"])
    return result


def _ratsnest_wires(issue):
    return [dict(net=issue["nets"][0], p1=a, p2=b) for a, b in issue["ratsnest_lines"]]


def inspect_and_render_pcb_layout(
    project_path: str | Path, out_dir: str | Path | None = None, *, board: str | None = None,
    max_crops: int = 8, provider_id: str | None = None, model: str | None = None,
    explicit_supports_vision: bool | None = None,
    analysis: dict[str, Any] | None = None, include_deep_checks: bool = True, clearance_mil: float = 4.5,
    min_power_mil: float = 8.0, min_signal_mil: float | None = None,
) -> dict[str, Any]:
    from .pcb_deep_rules import empty_deep_check, run_pcb_deep_checks

    layout = extract_pcb_layout(project_path, board)
    checked = check_pcb_layout(layout)
    widths = dict(min_power_mil=min_power_mil, min_signal_mil=min_signal_mil)
    deep = (run_pcb_deep_checks(layout, analysis=analysis, clearance_mil=clearance_mil, **widths)
            if include_deep_checks else empty_deep_check(clearance_mil, **widths))
    if out_dir is not None:
        pending = []
        risks = [item for item in deep["issues"] if item["code"] == "PCB_CLEARANCE_RISK"]
        opens = [item for item in deep["issues"] if item["code"] == "PCB_UNROUTED_NET"]
        ratsnest = [wire for issue in opens for wire in _ratsnest_wires(issue)]
        if layout["has_pcb"]:
            holes = [item for item in deep["issues"] if item["code"] == "PCB_NPTH_COPPER_INTRUSION"]
            for tag, issues in (("clearance", risks), ("unrouted", opens), ("npth", holes)):
                for idx, issue in enumerate(issues[:4], 1):
                    path = Path(out_dir) / f"crop_deep_{idx}_{tag}.svg"
                    _guard_output_path(path)
                    pending.append((idx, tag, issue, path))
        result = render_pcb_views(layout, checked, out_dir, max_crops=max_crops, ratsnest=ratsnest)
        for idx, tag, issue, path in pending:
            view = _viewport(issue["bbox"], True)
            wires = _ratsnest_wires(issue) if tag == "unrouted" else None
            detail = issue["nets"][0][:24] if wires else issue["side"].upper()
            _draw(path, layout, view, [(idx, issue)], f"DEEP #{idx}  /  {tag.upper()}  /  {detail}",
                  is_crop=True, ratsnest=wires)
            deep["crops"].append(dict(index=idx, tag=tag, code=issue["code"], side=issue["side"],
                                      path=str(path), bbox=issue["bbox"], view_bbox=view, summary=issue["message"]))
    else:
        result = dict(checked, ok=True, overview_svg=None, crops=[], cropped_count=0,
                      total_issue_count=len(checked["issues"]))
    result["deep_check"] = deep
    _set_offline_review(result, resolve_model_vision_capability(provider_id, model, explicit_supports_vision))
    return result
