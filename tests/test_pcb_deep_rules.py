"""Synthetic PCB fixtures only. No client, network or project checkout needed."""
import copy
import json
import math
import os
import shutil
import time
import unittest
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from pinbridge_eda import mcp_server, pcb_layout
from pinbridge_eda.pcb_deep_rules import MIL_PER_MM, run_pcb_deep_checks
from pinbridge_eda.repair_brief import build_repair_brief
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
        self.assertIn("板框外", hits[0]["message"])
        self.assertEqual([h["metric_mil"] for h in hits], [35, 9])

    def test_inner_cut_and_open_outline(self):
        cut = line(points=[(50, 50), (150, 50), (150, 150), (50, 150), (50, 50)])
        hit, = issues(outlines=[cut, self.outline], pads=[pad(160, 80), pad(180, 180, ref="R2")])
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

    def test_render_separate_crops(self):
        result = pcb_layout.inspect_and_render_pcb_layout(self.project, self.out)
        self.assertEqual(result["issue_counts"], dict(total=0, overlap=0, silkscreen_on_pad=0))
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

    def check_guard(self, symbolic):
        original = self.project / "original"
        original.write_bytes(b"keep")
        link = self.out / "crop_deep_4_clearance.svg"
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
