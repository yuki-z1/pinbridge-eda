"""Synthetic PCB fixtures only. No client, network or project checkout needed."""
import copy
import io
import json
import math
import os
import shutil
import time
import unittest
from collections import defaultdict
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from pinbridge_eda import cli, mcp_server, pcb_layout
from pinbridge_eda.pcb_connectivity import find_unrouted_nets
from pinbridge_eda.pcb_deep_rules import MIL_PER_MM, empty_deep_check, run_pcb_deep_checks, validate_clearance_mil
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.web import server
from pinbridge_eda.web.services import analysis_pcb


def board(**groups):
    layout = dict(has_pcb=True, pcb_skipped=False, warnings=[], board_bbox=pcb_layout._box([(0, 0), (500, 500)]))
    layout.update({key: [] for key in pcb_layout.GROUPS})
    layout.update(groups)
    return layout


def line(net="A", y=0, width=6, layer=1, points=None, fill=False):
    points = points or [(-100, y), (100, y)]
    return dict(points=points, net=net, layer=layer, width=width, bbox=pcb_layout._box(points), fill=fill)


def pad(x=0, y=0, shape="RECT", w=10, h=10, layer=1, net="B", ref="R1", **kwargs):
    return dict(cx=x, cy=y, width=w, height=h, layer=layer, net=net,
                designator=ref, num="1", padType=shape, **kwargs)


def issues(**groups):
    return run_pcb_deep_checks(board(**groups))["issues"]


def rectangle(x1, y1, x2, y2):
    return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]


def pour(*rings, layer=1, width=0, fill=True):
    return dict(line("B", width=width, layer=layer, points=rings[0], fill=fill),
                is_pour=True, contours=list(rings))


def brief_for(deep):
    return build_repair_brief(dict(component_count=1), layout_check=dict(has_pcb=True, deep_check=deep))


class ConnectivityTests(unittest.TestCase):
    def test_two_groups_p0_and_focused_bbox(self):
        pads = [dict(pad(0, ref="U1", net=" B "), num="7"), pad(30, 40, ref="U2", layer=2)]
        deep = run_pcb_deep_checks(board(pads=pads))
        self.assertEqual(deep["counts"]["unrouted_net"], 1)
        hit, = deep["issues"]
        self.assertEqual((hit["code"], hit["severity"]), ("PCB_UNROUTED_NET", "error"))
        self.assertEqual((hit["layer"], hit["side"], hit["nets"]), (12, "both", ["B"]))
        self.assertEqual(hit["components"], ["U1", "U2"])
        self.assertEqual(hit["targets"], ["U1", "U2", "U1.7", "U2.1", "B"])
        self.assertEqual(hit["disconnected_groups"], 2)
        self.assertEqual(hit["group_representatives"], ["U1.7", "U2.1"])
        self.assertEqual(hit["ratsnest_lines"], [((0, 0), (30, 40))])
        self.assertEqual(hit["bbox"], dict(x1=-18, y1=-18, x2=48, y2=58))
        self.assertEqual((hit["metric_mil"], hit["metric_mm"]), (50, 1.27))
        self.assertIn("最短飞线间距 1.27 mm", hit["message"])
        blocker, = brief_for(deep)["p0_blockers"]
        self.assertIn("飞线端点", blocker["fix_hint_zh"])

    def test_three_groups_mst_uses_nearest_pad_not_representative(self):
        pads = [pad(x, ref=ref) for x, ref in [(200, "C"), (90, "Z"), (0, "A"), (120, "B")]]
        traces = [line("B", points=[(0, 0), (90, 0)])]
        hit, = find_unrouted_nets(board(pads=pads, traces=traces))
        self.assertEqual((hit["disconnected_groups"], hit["side"]), (3, "top"))
        self.assertEqual(hit["group_representatives"], ["A.1", "B.1", "C.1"])
        self.assertEqual(hit["ratsnest_lines"], [((90, 0), (120, 0)), ((120, 0), (200, 0))])
        self.assertEqual(hit["metric_mil"], 30)
        self.assertEqual(find_unrouted_nets(board(pads=pads[::-1], traces=traces)), [hit])

    def test_large_net_deterministic_sampling_and_rounding(self):
        pads = [pad(i*9, ref=f"R{i:03}") for i in range(201)] + [pad(1840.123456, ref="Z")]
        hit, = find_unrouted_nets(board(pads=pads))
        self.assertEqual(hit["ratsnest_lines"], [((1800, 0), (1840.1235, 0))])
        self.assertEqual(find_unrouted_nets(board(pads=pads[::-1])), [hit])

    def test_filters_invalid_objects_and_singletons(self):
        pads = [pad(), pad(40, layer=3), pad(60, layer=47), pad(80, net="A")]
        pads.extend(pad(x) for x in (math.inf, math.nan, -10000001))
        pads.extend(pad(x, net=net) for x in (0, 50) for net in (" ", " ?", "unknown ", None))
        self.assertFalse(find_unrouted_nets(board(pads=pads, vias=[pad(30)])))
        traces = [line("B", layer=4), line("A"), line("B", points=[(0, 0), (math.nan, 0)])]
        hits = find_unrouted_nets(board(pads=pads+[pad(30), pad(50, net="A", layer=2)], traces=traces))
        self.assertEqual([hit["nets"] for hit in hits], [["A"], ["B"]])

    def test_malformed_vertices_do_not_bridge_or_break_screening(self):
        for vertex in (None, (50,), (50, 0, 0), (math.inf, 0), (0, 10000001)):
            with self.subTest(vertex=vertex):
                bad = [(0, 0), vertex, (100, 0)]
                traces = [dict(line("B"), points=bad), pour(rectangle(-10, -10, 120, 20), bad)]
                hit, = issues(pads=[pad(), pad(100), pad(points=bad, hole_width=8)], traces=traces)
                self.assertEqual(hit["disconnected_groups"], 2)

    def test_same_layer_polyline_and_crossing(self):
        pads = [pad(), pad(100, 100)]
        traces = [line("B", points=[(0, 0), (0, 40), (130, 40)]),
                  line("B", points=[(100, 0), (100, 100)])]
        self.assertFalse(find_unrouted_nets(board(pads=pads, traces=traces)))
        traces[1]["layer"] = 2
        self.assertTrue(find_unrouted_nets(board(pads=pads, traces=traces)))

    def test_trace_endpoint_tolerance(self):
        for gap, count in ((0, 0), (.5, 0), (.501, 1)):
            with self.subTest(gap=gap):
                traces = [line("B", width=2, points=[(0, 0), (94-gap, 0)])]
                self.assertEqual(len(find_unrouted_nets(board(pads=[pad(), pad(100)], traces=traces))), count)

    def test_through_via_joins_top_bottom_and_inner(self):
        pads, traces = [], []
        for i, layer in enumerate((1, 2, 15, 46)):
            pads.append(pad(100, i*60, layer=layer))
            traces.append(line("B", layer=layer, points=[(0, 0), (100, i*60)]))
        self.assertFalse(find_unrouted_nets(board(pads=pads, traces=traces, vias=[pad(layer=12)])))
        hit, = find_unrouted_nets(board(pads=pads, traces=traces, vias=[pad(layer=1)]))
        self.assertEqual(len(hit["ratsnest_lines"]), 3)

    def test_only_through_layer(self):
        pads = [pad(0, layer=12), pad(20, layer=12)]
        self.assertFalse(find_unrouted_nets(board(pads=pads, vias=[pad(10, layer=12)])))

    def test_fill_pour_and_poured_from_geometry(self):
        for kind in ("FILL", "POUR", "POURED"):
            with self.subTest(kind=kind):
                layout = board(pads=[pad(), pad(100)])
                data = dict(netName="B", layerId=1, points=[-30, -30, 130, -30, 130, 30, -30, 30])
                pcb_layout._geometry(layout, {kind: [("a", data)]})
                self.assertTrue(layout["traces"][0]["fill"])
                self.assertFalse(find_unrouted_nets(layout))
                data["fill"] = False
                layout = board(pads=[pad(-30, -30), pad(130, -30)])
                pcb_layout._geometry(layout, {kind: [("a", data)]})
                self.assertTrue(find_unrouted_nets(layout))

    def test_cutout_even_odd_and_thermal_contact(self):
        copper = pour(rectangle(-200, -300, 200, 300), rectangle(-20, -40, 20, 40))
        for x, count in ((0, 1), (14.49, 1), (14.5, 0), (18, 0), (65, 0)):
            with self.subTest(x=x):
                layout = board(pads=[pad(x), pad(100)], traces=[copper])
                self.assertEqual(len(find_unrouted_nets(layout)), count)
        copper["width"] = 1000
        self.assertTrue(find_unrouted_nets(board(pads=[pad(), pad(100)], traces=[copper])))

    def test_islands_inside_and_outside_cutout(self):
        copper = pour(rectangle(-10, -10, 10, 10), rectangle(300, 0, 350, 100),
                      rectangle(-50, -50, 50, 50), rectangle(-200, -200, 200, 200))
        pads = [pad(), pad(100), pad(325, 50)]
        hit, = find_unrouted_nets(board(pads=pads, traces=[copper]))
        self.assertEqual(hit["disconnected_groups"], 3)

    def test_trace_crosses_pour_with_both_endpoints_outside(self):
        copper = pour(rectangle(-20, -90, 20, 90))
        self.assertFalse(find_unrouted_nets(board(pads=[pad(-100), pad(0, 60)], traces=[line("B"), copper])))

    def test_two_pours_crossing_containment_and_edge_width(self):
        horizontal = pour(rectangle(-100, -15, 100, 15))
        vertical = pour(rectangle(-15, -100, 15, 100))
        self.assertFalse(find_unrouted_nets(board(pads=[pad(-70), pad(0, 70)], traces=[horizontal, vertical])))
        for gap, width, count in ((-20, 0, 0), (0, 0, 0), (.5, 0, 0), (2.5, 2, 0), (2.51, 2, 1)):
            with self.subTest(gap=gap):
                copper = [pour(rectangle(-30, -30, 40, 30), width=width),
                          pour(rectangle(40+gap, -30, 130, 30), width=width)]
                self.assertEqual(len(find_unrouted_nets(board(pads=[pad(), pad(100)], traces=copper))), count)

    def test_through_pad_and_via_touch_pours_on_multiple_layers(self):
        copper = [pour(rectangle(-120, -30, 20, 30)), pour(rectangle(-20, -30, 120, 30), layer=16)]
        pads = [pad(-100), pad(100, layer=16)]
        self.assertTrue(find_unrouted_nets(board(pads=pads, traces=copper)))
        via = pad(layer=12, shape="CIRCLE", ref="")
        self.assertFalse(find_unrouted_nets(board(pads=pads, vias=[via], traces=copper)))
        self.assertFalse(find_unrouted_nets(board(pads=pads+[dict(via, ref="J1")], traces=copper)))


class FillHoleTests(unittest.TestCase):
    """CASE-006: NPTHs represented by board and footprint FILLs."""

    def footprint(self, path, **placement):
        fp = {"CANVAS": [("c", dict(originX=10, originY=20))],
              "FILL": [("e55", dict(layerId=12, path=path))]}
        comp = dict(designator="J1", x=30, y=60, footprintUuid="fp", **placement)
        layout = board()
        pcb_layout._populate(layout, defaultdict(list, COMPONENT=[("j", comp)]), {"fp": fp})
        return layout

    def hits(self, layout, **groups):
        result = run_pcb_deep_checks(dict(layout, **groups))
        return [i for i in result["issues"] if i["code"] == "PCB_NPTH_COPPER_INTRUSION"]

    def test_mirrored_rotated_circle_clearance(self):
        circle = ["CIRCLE", 14, 28, 5]
        for path, placement, x, y in (
                ([circle], dict(angle=90, layerId=2), 38, 64),
                (circle, dict(angle=180, isMirror=True), 26, 68),
                (circle, dict(angle=90, layerId=1), 22, 64)):
            with self.subTest(placement=placement):
                layout = self.footprint(path, **placement)
                hole, = layout["npth_holes"]
                self.assertAlmostEqual(hole["cx"], x)
                self.assertAlmostEqual(hole["cy"], y)
                self.assertEqual((hole["source"], hole["owner"]), ("footprint_fill_l12", "j"))
                for dy, severity in ((0, "error"), (8, "error"), (10, "warning")):
                    hit, = self.hits(layout, traces=[line(y=y+dy)])
                    self.assertEqual((hit["severity"], hit["hole_id"], hit["components"]),
                                     (severity, "e55", ["J1"]))
                self.assertFalse(self.hits(layout, traces=[line(y=y+12.5)]))

    def test_slot_paths_and_ellipse(self):
        layout = self.footprint([["R", 0, 25, 20, 10, 0, 2]], angle=90, layerId=2)
        hit, = self.hits(layout, traces=[line(y=60)])
        self.assertEqual(hit["severity"], "error")
        hit, = self.hits(layout, pads=[pad(42, 60, "ELLIPSE", 10, 6)])
        self.assertEqual((hit["severity"], hit["metric_mil"]), ("warning", 2))
        for arc in ("ARC", "CARC"):
            path = ["M", -10, 5, "L", 10, 5, arc, 180, 10, -5, "L", -10, -5, "Z"]
            layout = board()
            pcb_layout._geometry(layout, {"FILL": [("slot", dict(layerId=12, points=[[path]]))]})
            hole, = layout["npth_holes"]
            self.assertEqual((hole["source"], hole["kind"]), ("board_fill_l12", "polygon"))
            self.assertEqual(hole["points"][0], hole["points"][-1])
            hit, = self.hits(layout, traces=[line(points=[(-3, 0), (0, 0)])])
            self.assertEqual(hit["severity"], "error")

    def test_excluded_layers_nets_and_degenerate_shapes(self):
        d = dict(layerId=12, path=["CIRCLE", 0, 0, 5])
        fills = [dict(d, layerId=n) for n in (1, 2, 7, 49, 50)]
        fills.extend([dict(d, netName="A"), dict(d, net="B"), dict(d, fill=False),
                      dict(d, path=[["CIRCLE", math.nan, 0, 5], ["CIRCLE", 1, 2, 0],
                                    [0, 0, 1, 1, 2, 2]])])
        layout = board()
        pcb_layout._geometry(layout, dict(FILL=list(enumerate(fills)), REGION=[("a", d)], POUR=[("b", d)]))
        self.assertFalse(layout.get("npth_holes"))
        self.assertEqual(len(layout["traces"]), 2)



class NpthTests(unittest.TestCase):
    def hits(self, hole=None, pads=(), **groups):
        hole = hole or pad(net="", layer=12, hole_width=10)
        deep = run_pcb_deep_checks(board(pads=[hole, *pads], **groups))
        hits = [i for i in deep["issues"] if i["code"] == "PCB_NPTH_COPPER_INTRUSION"]
        self.assertEqual(deep["counts"]["npth_copper_intrusion"], len(hits))
        return hits

    def test_crossing_flags_and_layers(self):
        for flags in (dict(plated=False), dict(isPlated=False), dict(hole={"plated": False}),
                      dict(hole={"isPlated": False}), dict(padType="npth"), dict(hole={"type": "NPTH"})):
            hole = dict(pad(net="A", w=20, h=20, hole_width=10), **flags)
            hits = self.hits(hole, traces=[line(layer=i) for i in (1, 2, 16)] + [line(y=9)])
            self.assertEqual([(i["layer"], i["severity"]) for i in hits],
                             [(1, "error"), (2, "error"), (16, "error")])

    def test_slots_cross_at_far_end(self):
        for w, h, angle in ((10, 50, 0), (50, 10, 90), (50, 10, 45)):
            hole = pad(hole_width=w, hole_height=h, hole={"holeType": "SLOT"}, plated=False, angle=angle)
            hit, = self.hits(hole, traces=[line(y=14, width=2)])
            self.assertEqual(hit["severity"], "error")
            self.assertFalse(self.hits(hole, traces=[line(y=32, width=2)]))

    def test_clearance_and_pours(self):
        hit, = self.hits(traces=[line(y=10, net="")])
        self.assertEqual((hit["severity"], hit["metric_mil"]), ("warning", 2))
        self.assertFalse(self.hits(traces=[line(y=12.5), line(fill=True), dict(line(), is_pour=True)],
                                   pours=[pour(rectangle(-20, -20, 20, 20))]))

    def test_plated_unassigned_and_via_are_not_drill_keepouts(self):
        for ref in ("J1", "MH1", "SCREW1"):
            for net in ("A", ""):
                self.assertFalse(self.hits(pad(net=net, ref=ref, hole_width=8, w=20, h=20),
                                           traces=[line()], vias=[pad(layer=12, hole_width=5)]))
        self.assertFalse(self.hits(pad(net="", plated=True, hole_width=10), traces=[line()]))

    def test_copper_shapes_and_via(self):
        for p in (pad(x=8, angle=45), pad(x=8, shape="ELLIPSE", h=6),
                  pad(points=rectangle(-8, -8, 8, 8))):
            hit, = self.hits(pads=[p])
            self.assertEqual(hit["severity"], "error")
        hit, = self.hits(vias=[pad(x=12, layer=12, shape="CIRCLE", hole_width=4)])
        self.assertEqual((hit["severity"], hit["metric_mil"]), ("warning", 2))

    def test_ellipse_tangency_between_render_vertices(self):
        t = .21
        x, y = 10*math.cos(t), 4*math.sin(t)
        angle = math.atan2(y/16, x/100)
        for distance, expected in ((5, ["error"]), (9.49, ["warning"]), (9.5, [])):
            ellipse = pad(x=x+distance*math.cos(angle), y=y+distance*math.sin(angle),
                          shape="ELLIPSE", w=20, h=8)
            self.assertEqual([i["severity"] for i in self.hits(pads=[ellipse])], expected)
        slot = pad(hole_width=50, hole_height=10, plated=False)
        hit, = self.hits(slot, pads=[pad(y=9, shape="ELLIPSE", w=20, h=8)])
        self.assertEqual(hit["severity"], "error")

    def test_parser_keeps_plating_and_raw_dimensions(self):
        layout = board()
        records = defaultdict(list, PAD=[("hole", dict(layerId=12, holeDiameter=10)),
                                          ("pth", dict(layerId=12, holeDiameter=10, isPlated=True,
                                                       defaultPad=dict(width=18)))])
        pcb_layout._populate(layout, records, {})
        hole, pth = layout["pads"]
        self.assertEqual((hole["width"], hole["raw_pad_width"], pth["raw_pad_width"]), (10, 0, 18))
        self.assertTrue(pth["isPlated"])
        self.assertFalse(self.hits(pth, traces=[line()]))


class DrillRingTests(unittest.TestCase):
    def test_unassigned_mechanical_and_non_copper_holes(self):
        pads = [pad(net="", ref=ref, hole_width=6) for ref in ("MH1", "H1", "FID1", "MK2")]
        pads.extend([pad(net="", hole_width=10), pad(net=None, hole_width=12),
                     pad(net="?", hole_width=6, layer=3),
                     pad(net="", hole_width=8, points=rectangle(-4, -10, 4, 10))])
        for p in pads:
            self.assertFalse(issues(pads=[p]))

    def test_explicit_npth_even_with_net(self):
        for flags in (dict(hole={"plated": False}), dict(hole={"isPlated": False}),
                      dict(padType="npth"), dict(hole={"type": "NPTH"})):
            with self.subTest(flags=flags):
                self.assertFalse(issues(pads=[dict(pad(hole_width=11), **flags)]))

    def test_broken_pad_and_via_both_p0(self):
        deep = run_pcb_deep_checks(board(pads=[pad(hole_width=10, ref="H1")],
                                         vias=[pad(100, ref="", layer=12, net="", hole_width=12)]))
        self.assertEqual(deep["counts"]["drill_ring_risk"], 2)
        self.assertEqual([i["annular_ring_mil"] for i in deep["issues"]], [0, -1])
        for hit in deep["issues"]:
            self.assertEqual((hit["code"], hit["severity"], hit["risk_kind"]),
                             ("PCB_DRILL_RING_RISK", "error", "broken_ring"))
            self.assertEqual(hit["metric_mm"], hit["annular_ring_mm"])
            self.assertIn("破环", hit["message"])
        brief = brief_for(deep)
        self.assertEqual((brief["p0_count"], brief["p1_count"]), (2, 0))
        self.assertIn("最小钻孔", brief["p0_blockers"][0]["fix_hint_zh"])

    def test_polygon_ring_for_slot_and_outside_center(self):
        inside = pad(points=rectangle(-8, -8, 8, 8), hole_width=8, hole_height=18)
        outside = pad(points=rectangle(30, 10, 60, 30), hole_width=8)
        first, = issues(pads=[inside])
        self.assertEqual((first["hole_mil"], first["annular_ring_mil"]), (8, -1))
        second, = issues(pads=[outside])
        self.assertLess(second["annular_ring_mil"], 0)
        self.assertEqual((first["severity"], second["severity"]), ("error", "error"))

    def test_warning_kinds_and_finished_drill_diameter(self):
        for width, height, hole, slot, ring, kind in (
                (20, 20, 6, 0, 7, "small_drill"), (18, 16, 8, 12, 2, "narrow_ring"),
                (12, 10, 8, 6, 2, "small_drill_and_narrow_ring")):
            with self.subTest(kind=kind):
                deep = run_pcb_deep_checks(board(pads=[pad(w=width, h=height, hole_width=hole, hole_height=slot)]))
                hit, = deep["issues"]
                self.assertEqual((hit["risk_kind"], hit["severity"], hit["metric_mil"]), (kind, "warning", ring))
                self.assertEqual(hit["hole_mm"], round(min(hole, slot or hole)/MIL_PER_MM, 6))
                self.assertEqual(hit["targets"], ["R1", "R1.1", "B"])
                self.assertEqual(brief_for(deep)["p1_count"], 1)

    def test_exact_limits_and_invalid_drill_dimensions(self):
        good = pad(w=13.5, h=13.5, hole_width=7.5)
        self.assertFalse(issues(pads=[good]))
        for bad in (dict(cx=math.inf), dict(hole_width=0), dict(hole_width=math.nan),
                    dict(hole_height=-1), dict(height=math.inf), dict(cy=1e8)):
            self.assertFalse(issues(vias=[dict(pad(hole_width=11), **bad)]))

    def test_via_aggregation_worst_first_and_five_nets(self):
        vias = [pad(i*100, ref="", layer=12, net=f"N{i}", w=diameter, h=diameter, hole_width=hole)
                for i, (diameter, hole) in enumerate([(12, 8), (12, 10), (10, 8)] + [(14, 10)]*5)]
        hit, = issues(vias=vias)
        self.assertEqual((hit["affected_count"], hit["metric_mil"], hit["hole_mil"]), (8, 1, 8))
        self.assertEqual(hit["nets"], [f"N{i}" for i in range(5)])
        self.assertEqual(hit["bbox"]["x1"], 195)
        self.assertEqual(hit["side"], "both")

    def test_pad_grouping_by_reference_and_risk(self):
        pads = [dict(pad(i*100, net=f"N{i}", hole_width=d, ref=ref), num=str(i+1))
                for i, (ref, d) in enumerate([("U1", 8), ("U1", 9), ("U1", 10), ("U2", 9)])]
        hits = issues(pads=pads)
        self.assertEqual([h["affected_count"] for h in hits], [2, 1, 1])
        self.assertEqual(hits[0]["targets"], ["U1", "U1.2", "N0", "N1"])
        self.assertEqual(hits[1]["severity"], "error")


class ClearanceTests(unittest.TestCase):
    def test_width_limits(self):
        for key in ("min_power_mil", "min_signal_mil"):
            for bad in (True, "4", 0.49, 101, math.nan, math.inf, -math.inf):
                with self.assertRaisesRegex(ValueError, key):
                    empty_deep_check(**{key: bad})
            for value in (.5, 100):
                self.assertEqual(empty_deep_check(**{key: value})[key], value)

    def test_local_thin_traces(self):
        layout = board(traces=[line(width=5), line(width=3, points=[(0, 0), (10, 0)]),
                               line("GND", 50, width=9), line("X", 100, width=6, fill=True)])
        self.assertEqual(run_pcb_deep_checks(layout)["counts"]["total"], 0)
        deep = run_pcb_deep_checks(layout, min_power_mil=10, min_signal_mil=7)
        self.assertEqual(deep["counts"]["signal_trace_thin"], 1)
        sig, power = deep["issues"]
        self.assertEqual((sig["code"], sig["segment_count"], sig["metric_mil"]),
                         ("PCB_SIGNAL_TRACE_THIN", 2, 3))
        self.assertEqual(sig["bbox"]["x2"], 11.5)
        self.assertEqual(power["message"], "电源或地线宽度小于 10 mil。")
        self.assertEqual(brief_for(deep)["p1_count"], 2)

    def test_public_width_defaults(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        for index in range(1, 7):
            project, = examples.glob(f"0{index}_*")
            for path in ([project / "v1", project / "v2"] if index == 3 else [project]):
                deep = pcb_layout.inspect_and_render_pcb_layout(path, out_dir=None)["deep_check"]
                self.assertEqual(deep["counts"]["signal_trace_thin"], 0)
                self.assertEqual(deep["counts"]["power_trace_thin"], 0)


    def test_clearance_override_and_default_message(self):
        layout = board(traces=[line(), line("B", 10.25)])
        deep = run_pcb_deep_checks(layout)
        self.assertEqual(deep["clearance_mil"], 4.5)
        self.assertEqual(deep["issues"][0]["message"], "同层异网铜间距小于 4.5 mil。")
        self.assertFalse(run_pcb_deep_checks(layout, clearance_mil=4)["issues"])
        self.assertIn("小于 5 mil", run_pcb_deep_checks(layout, clearance_mil=5)["issues"][0]["message"])

    def test_disabled_counts_and_limits(self):
        self.assertEqual(validate_clearance_mil(None), 4.5)
        self.assertEqual(validate_clearance_mil(.5), .5)
        self.assertEqual(validate_clearance_mil(50), 50.0)
        empty = empty_deep_check(4)
        self.assertEqual((empty["enabled"], empty["clearance_mil"], empty["issues"], empty["crops"]),
                         (False, 4, [], []))
        self.assertEqual(set(empty["counts"]), {"total", "clearance_risk", "edge_clearance", "power_trace_thin", "signal_trace_thin",
                                                "decoupling_too_far", "crystal_too_far", "unrouted_net",
                                                "drill_ring_risk", "npth_copper_intrusion"})
        self.assertFalse(any(empty["counts"].values()))

    def test_invalid_values_rejected_even_without_board(self):
        for bad in (0, -1, .49, 50.01, 99, math.nan, math.inf, -math.inf, True, False, "4", []):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "clearance_mil 必须为 0.5 至 50.0"):
                run_pcb_deep_checks(board(has_pcb=False), clearance_mil=bad)


class GeometryTests(unittest.TestCase):
    def test_no_board(self):
        for layout in (board(has_pcb=False), board(pcb_skipped=True)):
            result = run_pcb_deep_checks(layout)
            self.assertFalse(any(result["counts"].values()))
            self.assertEqual(result["issues"], [])

    def test_pad_net_keys_and_fallback(self):
        layout = board()
        records = defaultdict(list, COMPONENT=[("c", {"footprintUuid": "fp"})], PAD_NET=[
            ('["PAD_NET","c",1]', {"netName": " A "}),
            ('["PAD_NET","c","1","a"]', {"padNet": "B", "net": "ignored"}),
            ('[bad', {"net": "ignored"})])
        fp = {"PAD": [(key, dict(num=n, width=10, net="D")) for key, n in zip("abc", "112")]}
        pcb_layout._populate(layout, records, {"fp": fp})
        self.assertEqual([p["net"] for p in layout["pads"]], ["B", "A", "D"])
        self.assertIs(layout["pads"][0], layout["components"][0]["pads"][0])

    def test_poured_net(self):
        source = {"POUR": [("p", dict(layerId=1, netName="P"))],
                  "POURED": [("p", dict(points=[0, 0, 5, 0, 5, 5]))]}
        self.assertEqual(next(pcb_layout._pours(source))[1]["netName"], "P")

    def test_crossing_and_compact_hotspot(self):
        hit, = issues(traces=[line(points=[(-8000, 0), (9000, 0)]), line("B", points=[(42, -20), (42, 20)])])
        self.assertEqual(hit["metric_mil"], -6)
        self.assertEqual(hit["bbox"], dict(x1=24, x2=60, y1=-18, y2=18))

    def test_parallel_threshold_and_endpoints(self):
        self.assertFalse(issues(traces=[line(), line("B", 10.5)]))
        hit, = issues(traces=[line(), line("B", points=[(106, 8), (110, 10)])])
        self.assertEqual(hit["metric_mil"], 4)
        self.assertEqual(hit["metric_mm"], .1016)

    def test_skip_unknown_fill_and_separate_sides(self):
        self.assertFalse(issues(traces=[line(), line(""), line(" "), line("UNKNOWN"), line("B", fill=True),
                                        line("C", layer=2)], pads=[pad(net="A"), pad(net=None)]))

    def test_aggregate_by_layer_and_net_pair(self):
        hits = issues(traces=[line(), line("B", 10), line("B", 8), line("B", layer=2), line(layer=2)])
        self.assertEqual([(i["layer"], i["metric_mil"]) for i in hits], [(2, -6), (1, 2)])

    def test_trace_to_round_and_capsule(self):
        for shape in ("CIRCLE", "ROUND", "ELLIPSE", "OVAL"):
            with self.subTest(shape=shape):
                hit, = issues(traces=[line()], pads=[pad(0, 12, shape, w=30 if shape == "OVAL" else 10)])
                self.assertEqual(hit["metric_mil"], 4)

    def test_rotated_capsule_and_rect(self):
        for shape in ("OVAL", "RECT"):
            hit, = issues(traces=[line()], pads=[pad(0, 22, shape, w=30, angle=90)])
            self.assertEqual(hit["metric_mil"], 4)
        hit, = issues(traces=[line()], pads=[pad(0, 14, angle=45)])
        self.assertAlmostEqual(hit["metric_mil"], 11-math.sqrt(50), places=5)

    def test_polygon_containment(self):
        for p in (pad(), pad(points=[(-10, -10), (-10, 10), (10, 10), (10, -10)])):
            hit, = issues(traces=[line(points=[(0, 1), (1, 2)])], pads=[p])
            self.assertEqual(hit["metric_mil"], -3)

    def test_pad_pairs(self):
        for shape in ("CIRCLE", "RECT", "OVAL"):
            hit, = issues(pads=[pad(shape=shape), pad(14, net="C", shape="CIRCLE")])
            self.assertEqual(hit["metric_mil"], 4)
        hit, = issues(pads=[pad(angle=45), pad(net="C", w=1, h=1)])
        self.assertEqual(hit["metric_mil"], 0)

    def test_via_on_present_copper_only(self):
        via = pad(0, 12, "ELLIPSE", ref="", layer=12)
        hits = issues(vias=[via], traces=[line(layer=15), line(layer=2)])
        self.assertEqual({h["layer"] for h in hits}, {2, 15})
        self.assertFalse(issues(vias=[via, dict(via, net="A")]))

    def test_large_sparse_grid_and_invalid_points(self):
        traces = [line(str(i), y=i*20) for i in range(5000)]
        traces.extend(line("BAD", y=v) for v in (float("nan"), float("inf"), 1e145))
        start = time.perf_counter()
        self.assertFalse(issues(traces=traces))
        self.assertLess(time.perf_counter()-start, 2)


class BoardRulesTests(unittest.TestCase):
    outline = line(points=[(0, 0), (500, 0), (500, 500), (0, 500), (0, 0)])

    def test_outside_and_near_edge(self):
        hits = issues(outlines=[self.outline], pads=[pad(-40, 100), pad(14, 60, ref="R2"), pad(15, 160, ref="R3")])
        self.assertEqual(hits.pop()["code"], "PCB_UNROUTED_NET")
        self.assertIn("板框外", hits[0]["message"])
        self.assertEqual([h["metric_mil"] for h in hits], [35, 9])

    def test_inner_cut_and_open_outline(self):
        cut = line(points=[(50, 50), (150, 50), (150, 150), (50, 150), (50, 50)])
        hit, unrouted = issues(outlines=[cut, self.outline], pads=[pad(160, 80), pad(180, 180, ref="R2")])
        self.assertEqual(unrouted["code"], "PCB_UNROUTED_NET")
        self.assertEqual(hit["metric_mil"], 5)
        self.assertFalse(issues(outlines=[line()], pads=[pad()]))

    def test_connector_and_mechanical_exclusions(self):
        pads = [pad(5, 50, ref=ref) for ref in ("J2", "H1", "MH1", "FID2", "MK3")]
        hit, = issues(outlines=[self.outline], pads=pads+[pad(5, 50, ref="", net="")])
        self.assertTrue(hit["connector_edge"])
        self.assertIn("伸出公差", hit["message"])

    def test_via_group_and_component_group(self):
        hits = issues(outlines=[self.outline], vias=[pad(x, 40, ref="", layer=12) for x in (6, 11)],
                      pads=[pad(7, 90), pad(9, 120)])
        self.assertEqual(hits.pop()["code"], "PCB_UNROUTED_NET")
        self.assertEqual(sorted(h["metric_mil"] for h in hits), [1, 2])

    def test_power_pairs_and_width(self):
        hits = issues(traces=[line("GND", 0, 7), line("GND", 40, 5), line("GND", 0, 4, 2), line("VIN", 60, 8)])
        self.assertEqual([(i["side"], i["metric_mil"], i["segment_count"]) for i in hits],
                         [("top", 5, 2), ("bottom", 4, 1)])

    def test_rail_tokens(self):
        for net in "VDDIO AVCC PGND DVDD IOVDD 3V3 VCC_3V3 3.3V PWR_5V SYS_3V3 24V".split():
            self.assertEqual(issues(traces=[line(net)])[0]["code"], "PCB_POWER_TRACE_THIN")
        for net in "KEY_3V3_EN PG_5V VBUS_DET 5V_ADC VCC_SENSE VDDIO_TX VDD_CLK VIN_LED".split():
            self.assertFalse(issues(traces=[line(net)]))


class LinkedTests(unittest.TestCase):
    def setUp(self):
        self.cpu = dict(designator="U1", x=0, y=0, body_bbox=dict(x1=-20, y1=-20, x2=20, y2=20),
                        pads=[pad(30, net="VDD"), dict(pad(50, net="OSC"), num="2")])
        self.cap = dict(designator="C1", x=550, y=0, pads=[pad(net="VDD"), pad(net="GND")], name="100nF")
        self.xtal = dict(designator="X1", x=700, y=0, pads=[])
        self.peer = dict(designator="X1", name="16 MHz")
        self.analysis = dict(mcu=dict(designator="U1", pins=[
            dict(pin_num="1", role="POWER", net="VDD"), dict(pin_num="3", role="POWER", net="GND"),
            dict(pin_num="2", role="CLOCK", net="OSC", peers=[self.peer])]))

    def check(self, *parts):
        return run_pcb_deep_checks(board(components=[self.cpu, *parts]), analysis=self.analysis)["issues"]

    def test_missing_analysis(self):
        self.assertFalse(issues(components=[self.cpu, self.cap, self.xtal]))

    def test_capacitor_rail_and_nearest_pin(self):
        hit, = self.check(self.cap)
        self.assertEqual(hit["code"], "PCB_DECOUPLING_TOO_FAR")
        self.assertAlmostEqual(hit["metric_mm"], 520/MIL_PER_MM)
        self.assertFalse(self.check(dict(self.cap, x=500)))
        self.assertFalse(self.check(dict(self.cap, pads=[pad(net="GND"), pad(net="VIN")])))

    def test_bulk_caps(self):
        for value in ("4.7u", "4u7", "10uF", "22µF", "47μF", "100u", "220u", "470u", "1000u", "电解"):
            self.assertFalse(self.check(dict(self.cap, name=value)), value)

    def test_peripheral_filter(self):
        for ref in ("U2", "IC2", "J1", "USB1", "Q1", "CN2", "P1"):
            part = dict(designator=ref, x=650, y=0, pads=[pad()]*3)
            self.assertFalse(self.check(self.cap, part))
            self.assertTrue(self.check(self.cap, dict(part, pads=[pad()]*2)))

    def test_crystal_clock_and_fallback(self):
        hit, = self.check(self.xtal)
        self.assertEqual(hit["code"], "PCB_CRYSTAL_TOO_FAR")
        self.assertAlmostEqual(hit["metric_mm"], 650/MIL_PER_MM)
        self.assertFalse(self.check(dict(self.xtal, x=630)))
        self.cpu["pads"] = []
        self.assertAlmostEqual(self.check(self.xtal)[0]["metric_mm"], 680/MIL_PER_MM)

    def test_connector_is_not_crystal(self):
        for name in ("FPC", "排针", "Header 1x2", "Connector", ""):
            self.peer["name"] = name
            self.assertFalse(self.check(self.xtal))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.layout = board(traces=[line("GND"), *(line(str(i)) for i in range(3))])
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Use an isolated directory inside the checkout, inheriting its Windows ACL.
        self.root = Path.cwd() / ("tmp_pcb_" + uuid4().hex)
        self.root.mkdir()
        self.stack.callback(shutil.rmtree, self.root)
        self.out = self.root / "out"
        self.out.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.stack.enter_context(patch.object(pcb_layout, "extract_pcb_layout", return_value=self.layout))

    def test_fill_holes_visible_in_crop(self):
        # CASE-006: one FILL may contain multiple cutouts.
        self.layout["traces"] = [line()]
        rings = [["CIRCLE", 0, 0, 5], ["CIRCLE", 20, 0, 5], ["R", -20, 5, 8, 10]]
        pcb_layout._geometry(self.layout, {"FILL": [("holes", dict(layerId=12, path=rings))]})
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        self.assertEqual(set(result["stats"]), set(pcb_layout.GROUPS))
        crops = result["deep_check"]["crops"]
        self.assertEqual(len(crops), 3)
        elements = [e for e in ET.parse(crops[0]["path"]).iter() if e.get("stroke") == "#64748b"]
        self.assertEqual({e.tag.split("}")[-1] for e in elements}, {"circle", "polygon"})
        self.assertTrue(all("id" not in e.attrib and e.get("fill") == "#0f172a" for e in elements))

    def test_npth_crop_and_brief(self):
        hole = pad(net="", layer=12, ref="MH1", shape="CIRCLE", points=[], angle=0, hole_width=10, hole_height=10,
                   bbox=pcb_layout._box([(-5, -5), (5, 5)]))
        self.layout.update(pads=[hole], traces=[line(), line(layer=2, y=10)])
        deep = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)["deep_check"]
        self.assertEqual(deep["counts"]["npth_copper_intrusion"], 2)
        self.assertEqual([Path(c["path"]).name for c in deep["crops"]],
                         ["crop_deep_1_npth.svg", "crop_deep_2_npth.svg"])
        ET.parse(deep["crops"][0]["path"])
        brief = brief_for(deep)
        self.assertEqual((brief["p0_count"], brief["p1_count"]), (1, 1))
        self.assertIn("NPTH", brief["p0_blockers"][0]["fix_hint_zh"])

    def test_render_separate_crops(self):
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        self.assertEqual(result["issue_counts"], dict(total=0, overlap=0, silkscreen_on_pad=0, silkscreen_overlap=0))
        self.assertEqual((result["crops"], result["cropped_count"]), ([], 0))
        deep = result["deep_check"]
        self.assertEqual(deep["counts"]["clearance_risk"], 6)
        self.assertEqual(len(deep["crops"]), 4)
        path = Path(deep["crops"][0]["path"])
        self.assertEqual(path.name, "crop_deep_1_clearance.svg")
        self.assertIn("DEEP #1", path.read_text(encoding="utf-8"))

    def test_disabled(self):
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out, include_deep_checks=False)
        self.assertEqual(result["deep_check"], analysis_pcb._empty_layout()["deep_check"])
        self.assertFalse(result["deep_check"]["enabled"])
        self.assertFalse(list(self.out.glob("crop_deep*")))

    def check_guard(self, symbolic, name="crop_deep_4_clearance.svg"):
        original = self.project / "original"
        original.write_bytes(b"keep")
        link = self.out / name
        if symbolic:
            try:
                link.symlink_to(original)
            except (OSError, NotImplementedError):
                link.touch()
                is_link = Path.is_symlink
                self.stack.enter_context(patch.object(Path, "is_symlink", lambda p: p == link or is_link(p)))
        else:
            os.link(original, link)
        with self.assertRaises(PermissionError):
            pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        with self.assertRaises(mcp_server.McpProtocolError) as caught:
            mcp_server._execute_tool("pinbridge_pcb_view", dict(project_path=str(self.project), out_dir=str(self.out)))
        self.assertEqual(caught.exception.data["code"], "READONLY_PROJECT_GUARD_VIOLATION")
        self.assertEqual(original.read_bytes(), b"keep")
        self.assertEqual(list(self.out.iterdir()), [link])

    def test_hardlink_preflight(self):
        self.check_guard(False)

    def test_symlink_preflight(self):
        self.check_guard(True)

    def add_open_nets(self, *nets):
        pads = [(f"p{i}_{x}", dict(layerId=1, netName=net, x=x, y=100+i*40, width=10, height=10))
                for i, net in enumerate(nets) for x in (10, 210)]
        pcb_layout._geometry(self.layout, {"PAD": pads})

    def test_unrouted_hardlink_preflight_before_any_svg(self):
        self.add_open_nets("X")
        self.check_guard(False, "crop_deep_1_unrouted.svg")

    def test_last_unrouted_symlink_preflight_before_any_svg(self):
        self.add_open_nets("X1", "X2", "X3", "X4", "X5")
        self.check_guard(True, "crop_deep_4_unrouted.svg")

    def test_ratsnest_legend_and_safe_markers(self):
        self.layout["traces"] = []
        self.add_open_nets("X<&>", "Y")
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        first, second = result["deep_check"]["crops"]
        self.assertEqual(first["tag"], "unrouted")
        self.assertEqual(Path(first["path"]).name, "crop_deep_1_unrouted.svg")
        for path, count in ((result["overview_svg"], 2), (first["path"], 1), (second["path"], 1)):
            root = ET.fromstring(Path(path).read_bytes())
            self.assertIn("RATSNEST", list(root.itertext()))
            lines = root.findall(".//{*}line[@stroke='#e879f9']")
            self.assertEqual(len(lines), count)
            self.assertTrue(all(e.get("stroke-dasharray") and e.get("opacity") == "0.95" for e in lines))
            self.assertEqual(len(root.findall(".//{*}circle[@stroke='#f0abfc'][@fill='none']")), 2*count)
            for node in root.iter():
                self.assertNotEqual(node.tag.split("}")[-1].lower(), "script")
                for attr in node.attrib:
                    name = attr.split("}")[-1].lower()
                    self.assertFalse(name.startswith("on") or name in {"id", "href", "src"})
        crop = ET.fromstring(Path(first["path"]).read_bytes())
        self.assertIn("DEEP #1  /  UNROUTED  /  X<&>", list(crop.itertext()))
        self.assertIsNotNone(crop.find(".//{*}rect[@stroke='#e879f9']"))

    def test_both_crop_limits_and_unchanged_clearance_legend(self):
        self.add_open_nets("X1", "X2", "X3", "X4", "X5")
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        crops = result["deep_check"]["crops"]
        self.assertEqual([c["tag"] for c in crops], ["clearance"]*4+["unrouted"]*4)
        self.assertNotIn("RATSNEST", Path(crops[0]["path"]).read_text(encoding="utf-8"))
        root = ET.fromstring(Path(result["overview_svg"]).read_bytes())
        self.assertEqual(len(root.findall(".//{*}line[@stroke='#e879f9']")), 5)

    def run_cli(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main([*args, "--json"]), status)
        return json.loads(output.getvalue())

    def test_cli_view_threshold_and_readable_counts(self):
        self.layout["traces"] = [line(), line("B", 10.25)]
        self.add_open_nets("X")
        result = self.run_cli("pcb-view", str(self.project), "--out-dir", str(self.out), "--clearance-mil", "4",
                              "--min-power-mil", "9", "--min-signal-mil", "7")
        deep = result["deep_check"]
        self.assertEqual((deep["clearance_mil"], deep["counts"]["clearance_risk"]), (4, 0))
        self.assertEqual((deep["min_power_mil"], deep["min_signal_mil"]), (9, 7))
        output = io.StringIO()
        with redirect_stdout(output):
            cli._print_layout(result)
        self.assertIn("断路飞线 1、钻孔焊环 0", output.getvalue())

    def test_cli_analyze_threshold_only_with_pcb_view_dir(self):
        args = ["analyze", str(self.project), "--clearance-mil", "6.5", "--compact"]
        with patch.object(cli, "analyze_project", return_value=dict(component_count=1)):
            self.assertNotIn("layout_check", self.run_cli(*args))
            result = self.run_cli(*args, "--pcb-view-dir", str(self.out), "--repair-brief",
                                  "--min-power-mil", "9", "--min-signal-mil", "7")
        deep = result["layout_check"]["deep_check"]
        self.assertEqual((deep["clearance_mil"], deep["min_power_mil"], deep["min_signal_mil"]), (6.5, 9, 7))
        self.assertIn("6.5 mil", result["repair_brief"]["prompt_markdown"])

    def test_cli_rejects_invalid_before_project_access(self):
        for command, extra in (("analyze", []), ("pcb-view", ["--out-dir", str(self.out)])):
            for value in ("0", "-1", "nan", "inf", "99"):
                result = self.run_cli(command, str(self.project), *extra, "--clearance-mil", value, status=2)
                self.assertIn("clearance_mil", result["error"])
        self.assertFalse(list(self.out.iterdir()))

    def test_mcp_tool_schemas_and_invalid_params(self):
        definitions = {tool["name"]: tool["inputSchema"] for tool in mcp_server._tool_definitions()}
        self.assertEqual((len(definitions), len(mcp_server._prompt_definitions())), (6, 3))
        for name in ("pinbridge_analyze", "pinbridge_pcb_view"):
            schema = definitions[name]
            value = schema["properties"]["clearance_mil"]
            self.assertEqual((value["type"], value["minimum"], value["maximum"]), ("number", .5, 50))
            self.assertNotIn("clearance_mil", schema["required"])
            for bad in (True, "4.5", 0, None, -1, 99, math.inf, math.nan):
                args = dict(project_path=str(self.project), clearance_mil=bad)
                if name == "pinbridge_pcb_view":
                    args["out_dir"] = str(self.out)
                res = mcp_server.handle_rpc_request(dict(jsonrpc="2.0", id=1, method="tools/call",
                                                        params=dict(name=name, arguments=args)))
                self.assertEqual(res["error"]["code"], -32602)
                self.assertIn("clearance_mil", res["error"]["message"])

    def test_mcp_view_default_and_override(self):
        args = dict(project_path=str(self.project), out_dir=str(self.out))
        for extra, expected in (({}, 4.5), (dict(clearance_mil=4), 4)):
            result = mcp_server._execute_tool("pinbridge_pcb_view", {**args, **extra})
            self.assertEqual(result["deep_check"]["clearance_mil"], expected)

    def test_mcp_analyze_read_only_opt_in_and_brief(self):
        self.layout["traces"] = []
        self.add_open_nets("X")
        args = dict(project_path=str(self.project), board="A", include_repair_brief=True)
        analysis = dict(component_count=1)
        with patch.object(mcp_server, "analyze_project", return_value=analysis), \
                patch.object(mcp_server, "inspect_and_render_pcb_layout",
                             wraps=pcb_layout.inspect_and_render_pcb_layout) as inspect:
            plain = mcp_server._execute_tool("pinbridge_analyze", args)
            self.assertNotIn("layout_check", plain)
            inspect.assert_not_called()
            for mode in ("compact", "review", "full"):
                result = mcp_server._execute_tool("pinbridge_analyze", dict(args, mode=mode, clearance_mil=5))
                check = result["layout_check"]
                self.assertIsNone(check["overview_svg"])
                self.assertEqual(check["deep_check"]["clearance_mil"], 5)
                self.assertEqual(result["repair_brief"]["p0_blockers"][0]["code"], "PCB_UNROUTED_NET")
                self.assertIs(inspect.call_args.kwargs["analysis"], analysis)
                self.assertEqual(inspect.call_args.kwargs["board"], "A")
        self.assertFalse(list(self.root.rglob("*.svg")))

    def post(self, route, **body):
        # Exercise HTTP parsing, dispatch and status codes entirely in memory.
        data = json.dumps(dict(project_path=str(self.project), **body)).encode()
        handler = object.__new__(server.WorkbenchHandler)
        handler.path, handler.request_version, handler.requestline = route, "HTTP/1.1", f"POST {route} HTTP/1.1"
        handler.headers = {"Content-Length": str(len(data))}
        handler.rfile, handler.wfile = io.BytesIO(data), io.BytesIO()
        handler.do_POST()
        headers, payload = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), json.loads(payload)

    def test_web_invalid_before_parsing_not_render_failure(self):
        with patch.object(server.service, "validate_project_path") as validate:
            for route in ("/api/pcb/view", "/api/layout-check", "/api/analyze"):
                for key in ("min_power_mil", "min_signal_mil"):
                    status, res = self.post(route, **{key: 101})
                    self.assertEqual(status, 400)
                    self.assertIn(key, res["error"])
                for bad in (0, True, "5", -1, math.nan, math.inf, 99):
                    status, res = self.post(route, clearance_mil=bad)
                    self.assertEqual(status, 400)
                    self.assertIn("clearance_mil", res["error"])
            validate.assert_not_called()

    def test_web_three_routes_to_svg_session(self):
        self.add_open_nets("X")
        self.addCleanup(analysis_pcb.cleanup_pcb_view_sessions)
        analysis = dict(project_root=str(self.project), project_name="Demo", component_count=1,
                        project_health=dict(has_schematics=True), has_pcb=True)
        self.stack.enter_context(patch.dict(os.environ, PINBRIDGE_HOME=str(self.root)))
        for key, value in (("validate_project_path", self.project), ("analyze_project", analysis),
                           ("parse_eprj3_project", analysis)):
            self.stack.enter_context(patch.object(server.service, key, return_value=value))
        for index, route in enumerate(("/api/pcb/view", "/api/layout-check", "/api/analyze")):
            session = self.root / str(index)
            session.mkdir()
            with patch.object(analysis_pcb.tempfile, "mkdtemp", return_value=str(session)):
                status, res = self.post(route, kind="pcb" if index == 1 else "sch", clearance_mil=5+index, min_power_mil=9, min_signal_mil=4)
            self.assertEqual(status, 200, res)
            if index < 2:
                self.assertEqual(res["kind"], "pcb")
            check = res["layout_check"]
            deep = check["deep_check"]
            self.assertEqual(deep["clearance_mil"], 5+index)
            self.assertEqual((deep["min_power_mil"], deep["min_signal_mil"]), (9, 4))
            crop = next(c for c in deep["crops"] if c["tag"] == "unrouted")
            self.assertNotIn("path", crop)
            path, name = analysis_pcb.resolve_pcb_svg_file(check["session_token"], crop["filename"])
            self.assertEqual(name, "crop_deep_1_unrouted.svg")
            self.assertTrue(path.is_file())

    def test_web_crop_session(self):
        self.addCleanup(analysis_pcb.cleanup_pcb_view_sessions)
        with patch.dict(os.environ, PINBRIDGE_HOME=str(self.root)), \
                patch.object(analysis_pcb.tempfile, "mkdtemp", return_value=str(self.out)):
            result = analysis_pcb._web_layout_result(self.project, True, analysis={})
        crop = result["deep_check"]["crops"][0]
        self.assertNotIn("path", crop)
        token = result["session_token"]
        self.assertEqual(crop["url"], f"/api/pcb-svg/{token}/crop_deep_1_clearance.svg")
        path, name = analysis_pcb.resolve_pcb_svg_file(token, crop["filename"])
        self.assertTrue(path.is_file())
        with self.assertRaises(PermissionError):
            analysis_pcb.resolve_pcb_svg_file(token, name.replace("1", "5"))

    def test_brief_split_and_redaction(self):
        result = pcb_layout.inspect_and_render_pcb_layout(self.project)
        error = result["deep_check"]["issues"][0]
        secret = str(self.root / "private-directory" / "file.svg")
        error.update(targets=[secret], components=[secret], message=secret)
        original = copy.deepcopy(result)
        brief = build_repair_brief(dict(component_count=1), layout_check=result)
        self.assertEqual((brief["p0_count"], brief["p1_count"]), (6, 1))
        self.assertEqual(brief["p1_warnings"][0]["source"], "pcb_deep")
        self.assertNotIn("private-directory", json.dumps(brief))
        self.assertIn("-0.1524 mm", brief["prompt_markdown"])
        self.assertEqual(result, original)

    def test_unfilled_pour_contour_skipped(self):
        pour_trace = {**line("GND", width=1, points=[(0, 0), (100, 0)], fill=False), "is_pour": True}
        sig_trace = line("SIG", width=6, points=[(0, 0), (100, 0)])
        result = run_pcb_deep_checks(board(traces=[pour_trace, sig_trace]))
        self.assertEqual(result["counts"]["clearance_risk"], 0)
        self.assertEqual(result["counts"]["power_trace_thin"], 0)

    def test_rotated_r_outline_uses_top_left_anchor(self):
        pts = pcb_layout._path(["R", 1000, 500, 400, 800, -90, 0])
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.assertAlmostEqual(min(xs), 200.0)
        self.assertAlmostEqual(max(xs), 1000.0)
        self.assertAlmostEqual(min(ys), 100.0)
        self.assertAlmostEqual(max(ys), 500.0)
        layout = board(outlines=[dict(points=pts)], pads=[pad(600, 300, net="VCC", ref="U1")])
        result = run_pcb_deep_checks(layout)
        self.assertEqual(result["counts"]["edge_clearance"], 0)

    def test_poured_ten_mil_scale_and_thermal_spokes_connect(self):
        layout = board(pads=[pad(100, 100, net="GND", ref="C1"), pad(800, 100, net="GND", ref="C2")])
        records = defaultdict(list, POUR=[
            ("p1", dict(layerId=1, netName="GND", path=[["R", 0, 1000, 1000, 1000]])),
        ], POURED=[
            ('["POURED","p1"]', dict(pourFill=[
                # 10-mil pourFill units -> scaled x10 to [20..980, 20..980] with cutout around (800,100)
                dict(fill=True, strokeWidth=0, path=[
                    [2, 2, "L", 98, 2, "L", 98, 98, "L", 2, 98, "Z"],
                    [78, 8, "L", 82, 8, "L", 82, 12, "L", 78, 12, "Z"],
                ]),
                # Thermal relief spoke (fill=False, strokeWidth=1 -> 10 mil wide) bridging (770,100)-(800,100)
                dict(fill=False, strokeWidth=1, path=[[77, 10, "L", 80, 10]]),
            ])),
        ])
        pcb_layout._geometry(layout, records)
        deep = run_pcb_deep_checks(layout)
        self.assertEqual(deep["counts"]["unrouted_net"], 0)
        self.assertEqual(deep["counts"]["power_trace_thin"], 0)

    def test_poured_one_to_one_synthetic_not_overscaled(self):
        records = defaultdict(list, POUR=[
            ("p1", dict(layerId=1, netName="GND", path=[["R", 0, 100, 100, 100]])),
        ], POURED=[
            ('["POURED","p1"]', dict(pourFill=[
                dict(fill=True, strokeWidth=0, path=[["R", 0, 50, 50, 50]]),
            ])),
        ])
        emitted = list(pcb_layout._pours(records))
        self.assertEqual(emitted[0][1]["path"], [["R", 0, 50, 50, 50]])

    def test_slot_hole_aligned_with_vertical_oval_pad_no_false_broken_ring(self):
        ok_slot = pad(0, 0, shape="OVAL", w=43.307, h=78.74, layer=12, net="GND", ref="USB1",
                      hole_width=59.055, hole_height=23.622,
                      hole={"holeType": "SLOT", "width": 59.055, "height": 23.622})
        self.assertEqual(run_pcb_deep_checks(board(pads=[ok_slot]))["counts"]["drill_ring_risk"], 0)
        bad_slot = pad(0, 0, shape="OVAL", w=43.307, h=78.74, layer=12, net="GND", ref="USB1",
                       hole_width=80.0, hole_height=23.622,
                       hole={"holeType": "SLOT", "width": 80.0, "height": 23.622})
        hit, = run_pcb_deep_checks(board(pads=[bad_slot]))["issues"]
        self.assertEqual((hit["code"], hit["severity"], hit["risk_kind"]),
                         ("PCB_DRILL_RING_RISK", "error", "broken_ring"))
