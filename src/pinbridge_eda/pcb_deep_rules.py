"""Offline PCB screening in mil. Keep these findings separate from layout warnings."""
from __future__ import annotations

import math
import re
from itertools import chain, pairwise
from typing import Any

from .pcb_layout import (
    MIL_PER_MM, _Grid, _box, _cross, _expand, _intersection, _local, _pad_polygon,
    _poly_area, _rect, _transform, _union,
)
from .topology.signal_rules import _is_crystal_peer

DEFAULT_CLEARANCE_MIL = 4.5
MIN_DRILL_MIL = 7.5
MIN_ANNULAR_RING_MIL = 3.0

_GROUND = {"GND", "AGND", "DGND", "PGND", "SGND", "VSS"}
_POWER = _GROUND | set("VCC VDD AVCC AVDD DVCC DVDD PVDD VDDIO IOVDD VBUS VBAT VIN".split())
_BULK = re.compile(r"(?<![\d.])(?:4\.7\s*U|4U7|(?:[5-9]|\d{2,})\s*U)|电解|铝壳|ELECTROLY|ALUMIN|CAP-SMD_E", re.I)


def validate_clearance_mil(value: Any) -> float:
    if value is None:
        return DEFAULT_CLEARANCE_MIL
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.5 <= value <= 50.0:
        raise ValueError("clearance_mil 必须为 0.5 至 50.0 之间的有限数值")
    return float(value)


DEFAULT_MIN_POWER_MIL = 8.0
DEFAULT_MIN_SIGNAL_MIL: float | None = None


def _validate_width(value: Any, key: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0.5 <= value <= 100.0 or not math.isfinite(value)):
        raise ValueError(f"{key} 必须为 0.5 至 100.0 之间的有限数值")
    return float(value)


def validate_min_power_mil(value: Any) -> float:
    return DEFAULT_MIN_POWER_MIL if value is None else _validate_width(value, "min_power_mil")


def validate_min_signal_mil(value: Any) -> float | None:
    return None if value is None else _validate_width(value, "min_signal_mil")


def empty_deep_check(clearance_mil: float = DEFAULT_CLEARANCE_MIL, *,
                      min_power_mil: float = DEFAULT_MIN_POWER_MIL,
                      min_signal_mil: float | None = DEFAULT_MIN_SIGNAL_MIL):
    counts = dict(total=0, clearance_risk=0, edge_clearance=0, power_trace_thin=0, signal_trace_thin=0,
                  decoupling_too_far=0, crystal_too_far=0, unrouted_net=0, drill_ring_risk=0,
                  npth_copper_intrusion=0)
    return dict(enabled=False, clearance_mil=validate_clearance_mil(clearance_mil), counts=counts, issues=[], crops=[],
                min_power_mil=validate_min_power_mil(min_power_mil),
                min_signal_mil=validate_min_signal_mil(min_signal_mil))


def _power(net):
    tokens = net.upper().lstrip("+-").split("_")
    if tokens[0] in {"PWR", "SYS"}:
        tokens.pop(0)
    return bool(tokens) and all(t in _POWER or re.fullmatch(r"\d+(?:\.\d+)?V\d*", t) for t in tokens)


def _net(g):
    net = str(g.get("net") or "").strip()
    return "" if net.upper() in {"?", "UNKNOWN"} else net


def _valid(points):
    return all(type(v) in (float, int) and -1e7 <= v <= 1e7 for p in points for v in p)


def _valid_path(points):
    return (isinstance(points, (list, tuple)) and
            all(isinstance(p, (list, tuple)) and len(p) == 2 for p in points) and _valid(points))


def _copper_layer(layer):
    return type(layer) in (int, float) and (layer in (1, 2, 12) or layer in range(15, 47))


def _side(layer):
    return {1: "top", 2: "bottom", 12: "both"}.get(layer, f"inner{layer}")


def _inside(p, edges):
    x, y = p
    return sum((a[1] > y) != (b[1] > y) and
               x < a[0] + (b[0]-a[0])*(y-a[1])/(b[1]-a[1]) for a, b in edges) % 2


def _project(p, a, b):
    u, v = b[0]-a[0], b[1]-a[1]
    t = ((p[0]-a[0])*u + (p[1]-a[1])*v) / (u*u + v*v or 1)
    q = a if t <= 0 else b if t >= 1 else (a[0]+t*u, a[1]+t*v)
    return math.dist(p, q), p, q


def _segments(a, b, c, d):
    # A proper crossing has no endpoint on the opposite segment.
    s, t = _cross(c, d, a), _cross(c, d, b)
    if s*t < 0 and _cross(a, b, c)*_cross(a, b, d) < 0:
        k = s/(s-t)
        p = (a[0]+k*(b[0]-a[0]), a[1]+k*(b[1]-a[1]))
        return 0, p, p
    return min(_project(a, c, d), _project(b, c, d), _project(c, a, b), _project(d, a, b),
               key=lambda result: result[0])


def _closest(left, right):
    for ring, p in ((left, right[0]), (right, left[0])):
        if len(ring) > 2 and _inside(p, pairwise(ring)):
            return 0, p, p
    return min((_segments(a, b, c, d) for a, b in pairwise(left) for c, d in pairwise(right)),
               key=lambda result: result[0])


def _pad_core(p):
    """Return a closed polygon or capsule axis, plus its radial offset."""
    if points := p.get("points"):
        return [*points, points[0]], 0
    x, y, w, h = p["cx"], p["cy"], p["width"], p["height"]
    angle, kind = p.get("angle", 0), p.get("padType", "RECT")
    if kind == "OVAL" or kind in ("CIRCLE", "ROUND", "ELLIPSE") and w == h:
        r = min(w, h)/2
        return _transform([(r-w/2, r-h/2), (w/2-r, h/2-r)], angle, x, y), r
    if kind in ("CIRCLE", "ROUND", "ELLIPSE"):
        poly = _pad_polygon(p, 0)
        return [*poly, poly[0]], 0
    return _rect(x, y, w, h, angle), 0


def _pad_item(p):
    points = p.get("points") or []
    w, h = p.get("width", 0), p.get("height", 0)
    if not _valid([(p.get("cx"), p.get("cy"), w, h, p.get("angle", 0))]) or min(w, h) < 0:
        return None
    if points:
        if not _valid_path(points) or len(points) < 3:
            return None
    elif min(w, h) == 0:
        return None
    core, radius = _pad_core(p)
    return p, core, radius, _expand(_box(core), radius)


def _gap(a, b):
    _, left, r, _ = a
    h, right, s, _ = b
    # Work in pad coordinates for rotated trace/pad tests. Custom points
    # already include footprint mirroring in board coordinates.
    if len(left) == 2 and h.get("angle") and "cx" in h:
        x, y, theta = h["cx"], h["cy"], h["angle"]
        dist, p, q = _closest(_local(left, x, y, theta), _local(right, x, y, theta))
        p, q = _transform([p, q], theta, x, y)
    else:
        dist, p, q = _closest(left, right)
    return dist-r-s, p, q


def _issue(rule, layer, nets, objects, box, mil, message, *, severity="warning", **extra):
    refs = [g.get("designator") for g in objects if g.get("designator")]
    targets = [f"{g['designator']}.{g['num']}" for g in objects if g.get("designator") and g.get("num")]
    return dict(code="PCB_"+rule, severity=severity,
                side=_side(layer), layer=layer, nets=sorted(nets), components=list(dict.fromkeys(refs)),
                targets=list(dict.fromkeys(refs + targets + sorted(nets))), bbox=box,
                metric_mm=round(mil/MIL_PER_MM, 6), metric_mil=round(mil, 6), message=message, **extra)


def _trace_segments(g):
    width, points = g.get("width", 0), g.get("points")
    if not _valid([(width,)]) or width < 0 or not isinstance(points, (list, tuple)):
        return
    for segment in pairwise(points):
        if _valid_path(segment):
            yield g, segment, width/2, _expand(_box(segment), width/2)


def _copper(layout, *, min_power_mil: float = DEFAULT_MIN_POWER_MIL,
                      min_signal_mil: float | None = DEFAULT_MIN_SIGNAL_MIL):
    pads, copper, thin = [], [], {}
    narrowest = {}
    layers = set()
    for g in chain(layout.get("pads", []), layout.get("vias", []), layout.get("traces", [])):
        layer, net = g.get("layer"), _net(g)
        if not _copper_layer(layer):
            continue
        if layer != 12:
            layers.add(layer)
        if "cx" not in g and (g.get("fill") or g.get("is_pour") or not net or layer == 12):
            continue
        if "cx" in g:
            item = _pad_item(g)
            if item is None:
                continue
            pads.append(item)
            if net:
                copper.append(item)
        else:
            width = g.get("width", 0)
            power = _power(net)
            limit = min_power_mil if power else min_signal_mil
            check_width = limit is not None and width < limit - 1e-9
            for item in _trace_segments(g):
                box = item[3]
                copper.append(item)
                if check_width:
                    key = net, _side(layer)
                    if key not in thin or narrowest[key] > width:
                        narrowest[key] = width
                        count = thin[key]["segment_count"] if key in thin else 0
                        rule, label = ("POWER_TRACE_THIN", "电源或地") if power else ("SIGNAL_TRACE_THIN", "信号")
                        thin[key] = _issue(rule, layer, [net], [], box, width,
                                           f"{label}线宽度小于 {limit:g} mil。", segment_count=count)
                    thin[key]["segment_count"] += 1
    return pads, copper, sorted(layers), thin.values()


def _clearances(copper, layers, clearance_mil=DEFAULT_CLEARANCE_MIL):
    grid, worst = _Grid(), {}
    message = f"同层异网铜间距小于 {clearance_mil:g} mil。"
    for i, item in enumerate(copper):
        g, _, _, box = item
        net, search = _net(g), _expand(box, clearance_mil)
        for layer in layers if g["layer"] == 12 else [g["layer"]]:
            for j in grid.query(layer, search):
                other = copper[j]
                if not _intersection(search, other[3]):
                    continue
                peer = _net(other[0])
                if net == peer:
                    continue
                nets = tuple(sorted((net, peer)))
                key = nets, layer
                gap, p, q = _gap(item, other)
                if gap < clearance_mil - 1e-9 and (key not in worst or gap < worst[key][0]):
                    worst[key] = gap, _issue("CLEARANCE_RISK", layer, nets, [g, other[0]],
                                             _expand(_box([p, q]), 18), gap, message, severity="error")
            grid.add(layer, box, i)
    return [issue for _, issue in sorted(worst.values(), key=lambda pair: pair[0])]


def _edges(layout, pads):
    rings = [g["points"] for g in layout.get("outlines", []) if len(g["points"]) >= 4
             and g["points"][0] == g["points"][-1] and _valid(g["points"]) and _poly_area(g["points"])]
    if not rings:
        return []
    outer = max(rings, key=_poly_area)
    edges = list(chain.from_iterable(map(pairwise, rings)))
    grid, worst = _Grid(), {}
    for i, edge in enumerate(edges):
        grid.add(0, _box(edge), i)
    # Index the outer contour by Y for horizontal ray tests on complex boards.
    boundary = list(pairwise(outer))
    for i, (a, b) in enumerate(boundary):
        grid.add(1, _box([(0, a[1]), (0, b[1])]), i)
    for pad, core, radius, box in pads:
        ref, net, layer = pad.get("designator") or "", _net(pad), pad["layer"]
        if (not ref and not net) or ref.upper().startswith(("MH", "H", "FID", "MK")):
            continue
        crossings = grid.query(1, _box([(0, pad["cy"])]))
        outside = not _inside((pad["cx"], pad["cy"]), (boundary[i] for i in crossings))
        candidates = range(len(edges)) if outside else grid.query(0, _expand(box, 10))
        gap = min((_closest(core, edges[i])[0] for i in candidates), default=math.inf) - radius
        if not outside and gap >= 10 - 1e-9:
            continue
        key, rank = ref or _side(layer), (not outside, gap)
        if key in worst and worst[key][0] <= rank:
            continue
        connector = ref.upper().startswith(("J", "USB", "CN", "TYPEC"))
        msg = "焊盘或过孔中心在板框外。" if outside else "焊盘或过孔距板边不足 10 mil。"
        if connector:
            msg += "板边连接器可能有意贴边，请复核机械边、沉板和伸出公差。"
        worst[key] = rank, _issue("EDGE_CLEARANCE", layer, [net] if net else [], [pad], box, gap, msg,
                                  connector_edge=connector)
    return [issue for _, issue in worst.values()]


def _body(comp):
    return comp.get("body_bbox") or comp.get("bbox") or _box([(comp.get("x"), comp.get("y"))])


def _body_distance(center, comp):
    b = _body(comp)
    x, y = center
    return math.hypot(max(b["x1"]-x, 0, x-b["x2"]), max(b["y1"]-y, 0, y-b["y2"]))


def _linked(layout, mcu):
    parts = {c["designator"]: c for c in layout.get("components", [])
             if c.get("designator") and _valid([_body(c).values()])}
    cpu = parts.get(mcu.get("designator"))
    if not cpu:
        return
    rails, clocks, crystals, names = set(), set(), {}, {}
    for pin in mcu.get("pins") or []:
        if not isinstance(pin, dict):
            continue
        net = _net(pin)
        if pin.get("role") == "POWER" and net and net.upper() not in _GROUND:
            rails.add(net)
        if pin.get("role") == "CLOCK":
            clocks.add(str(pin.get("pin_num")))
        for peer in pin.get("peers") or []:
            if not isinstance(peer, dict):
                continue
            ref = peer.get("designator") or ""
            if peer.get("name"):
                names[ref] = peer["name"]
            if pin.get("role") != "CLOCK" or ref not in parts:
                continue
            desc = " ".join(str(s or "") for s in (peer.get("name"), parts[ref].get("name"),
                                                    parts[ref].get("footprint")))
            if re.search(r"FPC|FFC|CONN|HEADER|HDR|SOCKET|USB|排针|排母|连接器", desc, re.I):
                continue
            # Generic X references alone are ambiguous, require oscillator evidence.
            label = "" if ref.upper().startswith("X") and not ref.upper().startswith("XTAL") else ref
            if "晶振" in desc or _is_crystal_peer(dict(peer, designator=label, name=desc), net):
                crystals.setdefault(ref, set()).add(net)
    local = _Grid()
    for ref, c in parts.items():
        if (c is not cpu and len(c.get("pads", [])) >= 3
                and ref.upper().startswith(("U", "IC", "Q", "J", "CN", "P"))):
            local.add(0, _body(c), ref)
    pads = [p for p in cpu.get("pads", []) if _valid([(p.get("cx"), p.get("cy"))])]
    for ref, comp in parts.items():
        is_cap = ref.upper().startswith("C") and not ref.upper().startswith("CN")
        if ref not in crystals and not (rails and is_cap):
            continue
        b = _body(comp)
        center = comp.get("x", (b["x1"]+b["x2"])/2), comp.get("y", (b["y1"]+b["y2"])/2)
        if not _valid([center]):
            continue
        if ref in crystals:
            nets = crystals[ref] - {""}
            pins = [p for p in pads if str(p.get("num")) in clocks]
            distance = min((math.dist(center, (p["cx"], p["cy"])) for p in pins),
                           default=_body_distance(center, cpu))
            rule, limit, msg = "CRYSTAL_TOO_FAR", 15, "晶振距主控时钟脚或本体超过 15 mm。"
        else:
            nets = {_net(p) for p in comp.get("pads", [])}
            common = rails & nets
            grounds = {n for n in nets if n.upper() in _GROUND}
            desc = f"{comp.get('name', '')} {comp.get('footprint', '')} {names.get(ref, '')}"
            if not common or not grounds or _BULK.search(desc.upper().replace("Μ", "U")):
                continue
            nets = common | grounds
            distance = min([_body_distance(center, cpu)] + [math.dist(center, (p["cx"], p["cy"]))
                           for p in pads if _net(p) in common])
            near = min(distance, 8*MIL_PER_MM)
            neighbors = local.query(0, _expand(_box([center]), near))
            if any(_body_distance(center, parts[key]) < near for key in neighbors):
                continue
            rule, limit, msg = "DECOUPLING_TOO_FAR", 12, "候选去耦电容距主控电源脚或本体超过 12 mm。"
        if distance > limit*MIL_PER_MM:
            box = _union([_body(cpu), _body(comp)])
            layer = comp.get("layerId", 2 if comp.get("side") == "bottom" else 1)
            yield _issue(rule, layer, nets, [cpu, comp], box, distance, msg)


def _explicit_npth(p):
    hole = p.get("hole") if isinstance(p.get("hole"), dict) else {}
    return (any(obj.get(key) is False for obj in (p, hole) for key in ("plated", "isPlated"))
            or str(p.get("padType")).upper() == "NPTH" or str(hole.get("type")).upper() == "NPTH")


def _npth_item(p, via):
    hw = p.get("hole_width", 0)
    hh = p.get("hole_height") or hw
    center, angle = (p.get("cx"), p.get("cy")), p.get("angle", 0)
    if not _valid([center, (hw, hh, angle)]) or min(hw, hh) <= 0:
        return None
    if not _explicit_npth(p):
        # A free PTH, even an MH* pad, can have a real copper annulus.
        hole = p.get("hole") if isinstance(p.get("hole"), dict) else {}
        if (via or _net(p) or p.get("points")
                or any(obj.get(k) is True for obj in (p, hole) for k in ("plated", "isPlated"))):
            return None
        w = p.get("raw_pad_width", p.get("width", 0))
        h = p.get("raw_pad_height", p.get("height", w)) or w
        if not _valid([(w, h)]) or min(w, h) < 0 or max(w, h) > max(hw, hh) or min(w, h) > min(hw, hh):
            return None
    # Equal dimensions collapse the rotated capsule axis to one point.
    radius = min(hw, hh)/2
    axis = _transform([(radius-hw/2, radius-hh/2), (hw/2-radius, hh/2-radius)], angle, *center)
    return p, axis, radius, _expand(_box(axis), radius)


def _npth_fill_item(h):
    pts = h.get("points")
    if h.get("kind") == "circle" or not pts:
        x, y, r = h.get("cx"), h.get("cy"), h.get("radius")
        if _valid([(x, y, r)]) and r > 0:
            return h, [(x, y), (x, y)], r, _expand(_box([(x, y)]), r)
    elif _valid_path(pts) and len(pts) >= 3:
        closed = pts if pts[0] == pts[-1] else [*pts, pts[0]]
        if _poly_area(closed) > 0:
            return h, closed, 0.0, _box(closed)
    return None


def _ellipse_gap(hole, pad):
    """Exact axis-to-ellipse distance in pad coordinates, including tangent slots."""
    _, axis, radius, _ = hole
    x, y, angle = pad["cx"], pad["cy"], pad.get("angle", 0)
    a, b = pad["width"]/2, pad["height"]/2
    u, v = _local(axis, x, y, angle)
    scaled = [(px/a, py/b) for px, py in (u, v)]
    distance, _, nearest = _project((0, 0), *scaled)
    if distance <= 1:
        p = q = (nearest[0]*a, nearest[1]*b)
        distance = 0
    else:
        def endpoint(point):
            # Closest boundary point from the Lagrange multiplier of x²/a²+y²/b²=1.
            px, py = point
            lo, hi = 0, math.hypot(a*px, b*py)
            for _ in range(64):
                t = (lo+hi)/2
                if math.hypot(a*px/(a*a+t), b*py/(b*b+t)) > 1:
                    lo = t
                else:
                    hi = t
            other = a*a*px/(a*a+hi), b*b*py/(b*b+hi)
            return math.dist(point, other), point, other

        distance, p, q = min(endpoint(u), endpoint(v))
        if u != v:
            # An interior minimum has a normal perpendicular to the slot axis.
            nx, ny = u[1]-v[1], v[0]-u[0]
            scale = math.hypot(a*nx, b*ny)
            if nx*u[0]+ny*u[1] < 0:
                scale = -scale
            d, support, foot = _project((a*a*nx/scale, b*b*ny/scale), u, v)
            if d < distance:
                distance, p, q = d, foot, support
    p, q = _transform([p, q], angle, x, y)
    return distance-radius, p, q


def _npth_intrusions(layout, pads, layers, limit):
    """Screen drills and layer-12 cutouts. 未覆盖铺铜轮廓 (pours) 及三维紧固件。"""
    holes, grid = [], _Grid()
    for group in ("pads", "vias", "npth_holes"):
        for p in layout.get(group, []):
            item = _npth_fill_item(p) if group == "npth_holes" else _npth_item(p, group == "vias")
            if item:
                grid.add(12, _expand(item[3], limit), len(holes))
                holes.append(item)
    if not holes:
        return
    excluded = {id(item[0]) for item in holes}
    # Include unassigned traces as well as named nets.
    traces = (item for g in layout.get("traces", []) if _copper_layer(g.get("layer"))
              and not g.get("fill") and not g.get("is_pour") for item in _trace_segments(g))
    worst = {}
    for item in chain(pads, traces):
        owner, _, _, box = item
        if id(owner) in excluded:
            continue
        ellipse = (not owner.get("points") and owner.get("padType") in ("ELLIPSE", "ROUND", "CIRCLE")
                   and owner.get("width") != owner.get("height"))
        if ellipse:
            # The inscribed rendering polygon can miss an off-axis tangency.
            box = _expand(_box([(owner["cx"], owner["cy"])]), max(owner["width"], owner["height"])/2)
        for i in grid.query(12, box):
            hole = holes[i]
            if not _intersection(_expand(hole[3], limit), box):
                continue
            gap, a, b = _ellipse_gap(hole, owner) if ellipse and len(hole[1]) == 2 else _gap(hole, item)
            if gap >= limit - 1e-9:
                continue
            for layer in (layers or [12]) if owner["layer"] == 12 else [owner["layer"]]:
                key = i, layer
                if key not in worst or gap < worst[key][0]:
                    worst[key] = gap, owner, a, b
    for (i, layer), (gap, owner, a, b) in sorted(worst.items()):
        hit = gap <= 1e-9
        message = ("铜侵入 NPTH 孔，钻孔可能切断走线或引发短路。" if hit else
                   f"铜距 NPTH 孔边小于 {limit:g} mil，存在接触金属紧固件的风险。")
        hole_id = holes[i][0].get("id")
        yield _issue("NPTH_COPPER_INTRUSION", layer, [_net(owner)] if _net(owner) else [],
                     [holes[i][0], owner], _expand(_box([a, b]), 18), gap, message,
                     severity="error" if hit else "warning", **({"hole_id": hole_id} if hole_id else {}))


def _drill_geometry(p, via):
    hw, hh = p.get("hole_width", 0), p.get("hole_height", 0)
    center = p.get("cx"), p.get("cy")
    w, h = p.get("width", 0), p.get("height", p.get("width", 0))
    angle = p.get("angle", 0)
    if not _valid([center, (hw, hh, w, h, angle)]) or hw <= 0 or min(hh, w, h) < 0:
        return None
    hh = hh or hw
    hole_max = max(hw, hh)
    hole = p["hole"] if isinstance(p.get("hole"), dict) else {}
    unassigned = not via and not _net(p)
    if _explicit_npth(p):
        return None
    if unassigned and (not _copper_layer(p.get("layer"))
                       or (p.get("designator") or "").upper().startswith(("MH", "H", "FID", "MK"))):
        return None
    if points := p.get("points"):
        if not _valid_path(points) or len(points) < 3:
            return None
        closed = [*points, points[0]]
        distance = min(_project(center, a, b)[0] for a, b in pairwise(closed))
        if unassigned and distance <= hole_max/2 + 1e-9:
            return None
        ring = (distance if _inside(center, pairwise(closed)) else -distance) - hole_max/2
        box = _box(points)
    else:
        if min(w, h) <= 0 or (unassigned and min(w, h) <= hole_max + 1e-9):
            return None
        if str(hole.get("holeType", "")).upper() == "SLOT":
            ring = min(max(w, h) - max(hw, hh), min(w, h) - min(hw, hh)) / 2
        else:
            ring = min(w-hw, h-hh)/2
        box = _box(_rect(*center, w, h, angle))
    return ring, min(hw, hh), box


def _drill_rings(layout):
    reasons = dict(broken_ring="破环或无铜环", small_drill="孔径过小", narrow_ring="焊环过窄",
                   small_drill_and_narrow_ring="孔径过小且焊环过窄")
    groups = {}
    for via, key in ((False, "pads"), (True, "vias")):
        for p in layout.get(key, []):
            geometry = _drill_geometry(p, via)
            if geometry is None:
                continue
            ring, drill, box = geometry
            small, narrow = drill < MIN_DRILL_MIL - 1e-9, ring < MIN_ANNULAR_RING_MIL - 1e-9
            if not (small or narrow):
                continue
            if ring <= 1e-9:
                kind = "broken_ring"
            elif small and narrow:
                kind = "small_drill_and_narrow_ring"
            else:
                kind = "small_drill" if small else "narrow_ring"
            severity = "error" if kind == "broken_ring" else "warning"
            owner = "VIA" if via else p.get("designator") or _side(p.get("layer", 12))
            group = groups.setdefault((severity, owner, kind), dict(count=0, nets=[], rank=(math.inf, math.inf)))
            group["count"] += 1
            net = _net(p)
            if net and net not in group["nets"] and len(group["nets"]) < 5:
                group["nets"].append(net)
            if (ring, drill) < group["rank"]:
                group.update(rank=(ring, drill), pad=p, box=box)
    for (severity, owner, kind), group in groups.items():
        ring, drill = group["rank"]
        pad, count = group["pad"], group["count"]
        name = "过孔" if owner == "VIA" else f"{owner} 焊盘"
        msg = (f"{name}共 {count} 处{reasons[kind]}，最差处孔径 {drill/MIL_PER_MM:.4f} mm，"
               f"焊环 {ring/MIL_PER_MM:.4f} mm。")
        yield _issue("DRILL_RING_RISK", pad.get("layer", 12), group["nets"], [pad], group["box"], ring,
                     msg, severity=severity, risk_kind=kind, affected_count=count,
                     hole_mil=round(drill, 6), hole_mm=round(drill/MIL_PER_MM, 6),
                     annular_ring_mil=round(ring, 6), annular_ring_mm=round(ring/MIL_PER_MM, 6))


def run_pcb_deep_checks(layout: dict[str, Any], *, analysis: dict[str, Any] | None = None,
                        clearance_mil: float = DEFAULT_CLEARANCE_MIL,
                        min_power_mil: float = DEFAULT_MIN_POWER_MIL,
                        min_signal_mil: float | None = DEFAULT_MIN_SIGNAL_MIL) -> dict[str, Any]:
    from .pcb_connectivity import find_unrouted_nets

    result = empty_deep_check(clearance_mil, min_power_mil=min_power_mil, min_signal_mil=min_signal_mil)
    clearance_mil = result["clearance_mil"]
    result["enabled"] = True
    if not layout.get("has_pcb") or layout.get("pcb_skipped"):
        return result
    pads, copper, layers, thin = _copper(layout, min_power_mil=result["min_power_mil"],
                                         min_signal_mil=result["min_signal_mil"])
    issues = result["issues"]
    issues.extend(_clearances(copper, layers, clearance_mil))
    issues.extend(_edges(layout, pads))
    issues.extend(thin)
    if isinstance((analysis or {}).get("mcu"), dict):
        issues.extend(_linked(layout, analysis["mcu"]))
    issues.extend(find_unrouted_nets(layout))
    issues.extend(_drill_rings(layout))
    issues.extend(_npth_intrusions(layout, pads, layers, clearance_mil))
    for issue in issues:
        result["counts"][issue["code"][4:].lower()] += 1
    result["counts"]["total"] = len(issues)
    return result
