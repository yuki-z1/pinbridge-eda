"""Offline same-net copper connectivity and pad-to-pad ratsnest in mil."""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import pairwise
from typing import Any

from .pcb_deep_rules import (
    _closest, _copper_layer, _gap, _inside, _issue, _net, _pad_item, _valid, _valid_path,
)
from .pcb_layout import MIL_PER_MM, _Grid, _area, _box, _expand, _has_area, _intersection

_TOL = 0.5


class _UnionFind:
    def __init__(self, count):
        self.parent = list(range(count))
        self.size = [1] * count

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i, j):
        a, b = self.find(i), self.find(j)
        if a == b:
            return
        if self.size[a] < self.size[b]:
            a, b = b, a
        self.parent[b] = a
        self.size[a] += self.size[b]


class _Pour:
    """One conductive island, including cutouts. All rings share the same edge index."""
    def __init__(self, layer, box, vertex, radius):
        self.layer = layer
        self.box = box
        self.vertex = vertex
        self.radius = radius
        self.edges = []
        self.grid = _Grid()

    def add_ring(self, points):
        closed = points if points[0] == points[-1] else [*points, points[0]]
        for a, b in pairwise(closed):
            if a == b:
                continue
            i = len(self.edges)
            box = _box((a, b))
            self.edges.append(((a, b), box))
            self.grid.add("edge", box, i)
            if a[1] != b[1]:
                # Project onto X=0 to reuse the grid's 200 mil Y buckets for ray casting.
                self.grid.add("ray", dict(box, x1=0, x2=0), i)

    def touches_boundary(self, core, box, radius, tolerance):
        search = _expand(box, tolerance)
        for i in self.grid.query("edge", search):
            edge, bounds = self.edges[i]
            if _intersection(search, bounds) and _closest(core, edge)[0] - radius <= tolerance:
                return True
        return False


def _point_in_pour(point, pour):
    row = pour.grid.query("ray", _box([(0, point[1])]))
    return _inside(point, (pour.edges[i][0] for i in row))


def _pour_regions(trace):
    rings = trace.get("contours") or [trace.get("points") or []]
    if not isinstance(rings, (list, tuple)) or not all(_valid_path(ring) for ring in rings):
        return []
    radius = min(max(0.0, float(trace.get("width") or 0.0)) / 2.0, 4.0)
    bounds = [(_box(ring), ring) for ring in rings if len(ring) >= 3 and _has_area(ring)]
    # Process enclosing rings first. A ring in an existing cutout starts a new
    # island, so disjoint filled regions never short through their shared record.
    regions, grid = [], _Grid()
    for box, ring in sorted(bounds, key=lambda pair: -_area(pair[0])):
        vertex = ring[0]
        for i in grid.query(0, _box([vertex])):
            region = regions[i]
            if _intersection(region.box, box) == box and _point_in_pour(vertex, region):
                break
        else:
            region = _Pour(trace["layer"], box, vertex, radius)
            grid.add(0, box, len(regions))
            regions.append(region)
        region.add_ring(ring)
    return regions


def _touches_pour(item, pour):
    g, core, radius, box = item
    points = [(g["cx"], g["cy"])] if "cx" in g else core
    if any(_point_in_pour(p, pour) for p in points):
        return True
    return pour.touches_boundary(core, box, radius, _TOL + pour.radius)


def _pours_touch(left, right):
    if _point_in_pour(left.vertex, right) or _point_in_pour(right.vertex, left):
        return True
    if len(left.edges) > len(right.edges):
        left, right = right, left
    tolerance = _TOL + left.radius + right.radius
    return any(right.touches_boundary(edge, box, 0, tolerance) for edge, box in left.edges)


def _connect(items, pours, adjacent):
    layers = {item[0]["layer"] for item in items} | {p.layer for p in pours}
    through = sorted(layers - {12}) or [12]
    uf = _UnionFind(len(items) + len(pours))
    for i in adjacent:
        uf.union(i-1, i)

    grid = _Grid()
    for i, (g, _, _, box) in enumerate(items):
        search = _expand(box, _TOL)
        for layer in through if g["layer"] == 12 else [g["layer"]]:
            for j in grid.query(layer, search):
                if uf.find(i) == uf.find(j) or not _intersection(search, items[j][3]):
                    continue
                if _gap(items[i], items[j])[0] <= _TOL + 1e-9:
                    uf.union(i, j)
            grid.add(layer, box, i)

    planes = _Grid()
    for i, pour in enumerate(pours, len(items)):
        box = _expand(pour.box, pour.radius)
        search = _expand(box, _TOL)
        for layer in through if pour.layer == 12 else [pour.layer]:
            for j in grid.query(layer, search):
                if uf.find(i) == uf.find(j) or not _intersection(search, items[j][3]):
                    continue
                if _touches_pour(items[j], pour):
                    uf.union(i, j)
            for j in planes.query(layer, search):
                if uf.find(i) == uf.find(j):
                    continue
                other = pours[j-len(items)]
                if _intersection(search, _expand(other.box, other.radius)) and _pours_touch(pour, other):
                    uf.union(i, j)
            planes.add(layer, box, i)
    return uf


def _pad_key(pad):
    return (str(pad.get("designator") or ""), str(pad.get("num", "")), pad["cx"], pad["cy"])


def _pad_groups(pads, vias, traces):
    items = pads.copy()
    for via in vias:
        if item := _pad_item(via):
            items.append(item)
    pours, adjacent = [], []
    for trace in traces:
        width = trace.get("width") or 0
        if not _valid([(width,)]):
            continue
        if trace.get("fill"):
            pours.extend(_pour_regions(trace))
            continue
        points = trace.get("points") or []
        if (trace.get("is_pour") and not trace.get("is_pour_spoke")) or width < 0 or not _valid_path(points):
            continue
        for k, segment in enumerate(pairwise(points)):
            if k:
                adjacent.append(len(items))
            items.append((trace, segment, width/2, _expand(_box(segment), width/2)))

    uf = _connect(items, pours, adjacent)
    groups = defaultdict(list)
    for i, (pad, _, _, _) in enumerate(pads):
        groups[uf.find(i)].append(pad)
    for group in groups.values():
        group.sort(key=_pad_key)
    return sorted(groups.values(), key=lambda group: _pad_key(group[0]))


def _ratsnest(groups):
    """Prim with one best incoming edge per remaining component, no distance matrix."""
    sample = sum(map(len, groups)) > 200
    centers = []
    for group in groups:
        if sample and len(group) > 32:
            group = [group[i*(len(group)-1)//31] for i in range(32)]
        centers.append([(p["cx"], p["cy"]) for p in group])
    current = 0
    best = {i: (math.inf,) for i in range(1, len(groups))}
    lines = []
    while best:
        for i, edge in best.items():
            for a in centers[current]:
                for b in centers[i]:
                    distance = math.dist(a, b)
                    if distance <= edge[0]:
                        candidate = (distance, a, b) if a <= b else (distance, b, a)
                        if candidate < edge:
                            edge = candidate
            best[i] = edge
        current = min(best, key=best.get)
        lines.append(best.pop(current))
    lines.sort()
    return lines[0][0], [((round(x, 4), round(y, 4)), (round(u, 4), round(v, 4)))
                         for _, (x, y), (u, v) in lines]


def _unrouted_issue(net, groups):
    representatives = [group[0] for group in groups]
    reps = []
    for pad in representatives:
        ref, num, x, y = _pad_key(pad)
        reps.append(f"{ref}.{num}" if ref and num else ref or f"PAD@{x:g},{y:g}")
    layers = {p["layer"] for group in groups for p in group}
    layer = next(iter(layers)) if len(layers) == 1 else 12
    distance, lines = _ratsnest(groups)
    message = (f"网络 {net} 存在 {len(groups)} 组未连通焊盘（{' / '.join(reps[:4])}），"
               f"最短飞线间距 {distance/MIL_PER_MM:.2f} mm。")
    issue = _issue("UNROUTED_NET", layer, [net], representatives, _expand(_box(lines[0]), 18),
                   distance, message, severity="error", disconnected_groups=len(groups),
                   group_representatives=reps, ratsnest_lines=lines)
    issue["targets"] = list(dict.fromkeys(issue["components"] + reps + [net]))
    return issue


def find_unrouted_nets(layout: dict[str, Any]) -> list[dict[str, Any]]:
    pads, vias, traces = defaultdict(list), defaultdict(list), defaultdict(list)
    for pad in layout.get("pads", []):
        net = _net(pad)
        if net and _copper_layer(pad.get("layer")) and (item := _pad_item(pad)):
            pads[net].append(item)
    nets = sorted(net for net, items in pads.items() if len(items) >= 2)
    if not nets:
        return []
    for key, grouped in (("vias", vias), ("traces", traces)):
        for g in layout.get(key, []):
            net = _net(g)
            if len(pads.get(net, ())) >= 2 and _copper_layer(g.get("layer")):
                grouped[net].append(g)
    issues = []
    for net in nets:
        groups = _pad_groups(pads[net], vias[net], traces[net])
        if len(groups) > 1:
            issues.append(_unrouted_issue(net, groups))
    return issues
