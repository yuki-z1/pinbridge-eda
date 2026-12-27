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

_GROUND = {"GND", "AGND", "DGND", "PGND", "SGND", "VSS"}
_POWER = _GROUND | set("VCC VDD AVCC AVDD DVCC DVDD PVDD VDDIO IOVDD VBUS VBAT VIN".split())
_BULK = re.compile(r"(?<![\d.])(?:4\.7\s*U|4U7|(?:[5-9]|\d{2,})\s*U)|电解|铝壳|ELECTROLY|ALUMIN|CAP-SMD_E", re.I)


def empty_deep_check():
    return dict(enabled=False, counts=dict(total=0, clearance_risk=0, edge_clearance=0,
                power_trace_thin=0, decoupling_too_far=0, crystal_too_far=0), issues=[], crops=[])


def _power(net):
    tokens = net.upper().lstrip("+-").split("_")
    if tokens[0] in {"PWR", "SYS"}:
        tokens.pop(0)
    return bool(tokens) and all(t in _POWER or re.fullmatch(r"\d+(?:\.\d+)?V\d*", t) for t in tokens)


def _net(g):
    net = str(g.get("net") or "").strip()
    return "" if net.upper() in {"?", "UNKNOWN"} else net


def _valid(points):
    return all(isinstance(v, (float, int)) and -1e7 <= v <= 1e7 for p in points for v in p)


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


def _issue(rule, layer, nets, objects, box, mil, message, **extra):
    refs = [g.get("designator") for g in objects if g.get("designator")]
    targets = [f"{g['designator']}.{g['num']}" for g in objects if g.get("designator") and g.get("num")]
    return dict(code="PCB_"+rule, severity="error" if rule == "CLEARANCE_RISK" else "warning",
                side=_side(layer), layer=layer, nets=sorted(nets), components=list(dict.fromkeys(refs)),
                targets=list(dict.fromkeys(refs + targets + sorted(nets))), bbox=box,
                metric_mm=round(mil/MIL_PER_MM, 6), metric_mil=round(mil, 6), message=message, **extra)


def _copper(layout):
    pads, copper, thin = [], [], {}
    layers = set()
    for g in chain(layout.get("pads", []), layout.get("vias", []), layout.get("traces", [])):
        layer, net = g["layer"], _net(g)
        if layer not in (1, 2, 12) and not 15 <= layer <= 46:
            continue
        if layer != 12:
            layers.add(layer)
        if "cx" not in g and (g.get("fill") or g.get("is_pour") or not net or layer == 12):
            continue
        width = g.get("width", 0)
        if not _valid([(width, g.get("height", 0), g.get("angle", 0))]) or width < 0:
            continue
        if "cx" in g:
            if not _valid([(g["cx"], g["cy"])]) or not _valid(g.get("points") or []):
                continue
            if not g.get("points") and min(width, g["height"]) <= 0:
                continue
            core, radius = _pad_core(g)
            item = g, core, radius, _expand(_box(core), radius)
            pads.append(item)
            if net:
                copper.append(item)
        else:
            check_width = width < 8 and _power(net)
            for segment in pairwise(g["points"]):
                if not _valid(segment):
                    continue
                box = _expand(_box(segment), width/2)
                copper.append((g, segment, width/2, box))
                if check_width:
                    key = net, _side(layer)
                    if key not in thin or thin[key]["metric_mil"] > width:
                        count = thin[key]["segment_count"] if key in thin else 0
                        thin[key] = _issue("POWER_TRACE_THIN", layer, [net], [], box, width,
                                           "电源或地线宽度小于 8 mil。", segment_count=count)
                    thin[key]["segment_count"] += 1
    return pads, copper, sorted(layers), thin.values()


def _clearances(copper, layers):
    grid, worst = _Grid(), {}
    for i, item in enumerate(copper):
        g, _, _, box = item
        net, search = _net(g), _expand(box, 4.5)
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
                if gap < 4.5 - 1e-9 and (key not in worst or gap < worst[key][0]):
                    worst[key] = gap, _issue("CLEARANCE_RISK", layer, nets, [g, other[0]],
                                             _expand(_box([p, q]), 18), gap, "同层异网铜间距小于 4.5 mil。")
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


def run_pcb_deep_checks(layout: dict[str, Any], *, analysis: dict[str, Any] | None = None) -> dict[str, Any]:
    result = empty_deep_check()
    result["enabled"] = True
    if not layout.get("has_pcb") or layout.get("pcb_skipped"):
        return result
    pads, copper, layers, thin = _copper(layout)
    issues = result["issues"]
    issues.extend(_clearances(copper, layers))
    issues.extend(_edges(layout, pads))
    issues.extend(thin)
    if isinstance((analysis or {}).get("mcu"), dict):
        issues.extend(_linked(layout, analysis["mcu"]))
    for issue in issues:
        result["counts"][issue["code"][4:].lower()] += 1
    result["counts"]["total"] = len(issues)
    return result
