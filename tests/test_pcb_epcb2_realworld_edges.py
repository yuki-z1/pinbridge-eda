"""Synthetic multi-layer PCB logs. All coordinates are in mil."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document
from pinbridge_eda.pcb_layout import check_pcb_layout, extract_pcb_layout, render_pcb_views


def row(kind, key, **data):
    return json.dumps(dict(type=kind, ticket=1, id=key)) + "||" + json.dumps(data) + "|"


def head(kind="PCB", key="page"):
    return row("DOCHEAD", key, docType=kind, uuid=key)


def pad(key, x, y, angle=0, height=8):
    return row("PAD", key, layerId=1, centerX=x, centerY=y, padAngle=angle,
               defaultPad=dict(width=12, height=height))


def part(key, fp, x, y, angle=0, layer=2):
    return row("COMPONENT", key, layerId=layer, angle=angle, x=x, y=y, footprintUuid=fp)


class RealWorldEdges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = self.root / "index.eprj3"
        self.index.write_text("{}", encoding="utf-8")
        self.file = self.root / "pcb" / "sheet.epcb2"
        self.file.parent.mkdir()

    def layout(self, *rows, library=()):
        self.file.write_text("\n".join([*library, head(), *rows]), encoding="utf-8")
        return extract_pcb_layout(self.root)

    def test_mirror_before_oblique_rotation(self):
        library = [head("FOOTPRINT", "f"), row("CANVAS", "c", originX=-30, originY=15),
                   pad("p", -22, 9, -25), row("LINE", "s", layerId=3, startX=-22, startY=9,
                                             endX=-30, endY=15)]
        for layer, sign in ((1, 1), (2, -1)):
            with self.subTest(layer=layer):
                layout = self.layout(part("a", "f", -80, -10, 45, layer), library=library)
                p, = layout["pads"]
                silk, = layout["silk_lines"]
                self.assertAlmostEqual(p["cx"], -80 + (8 + sign*6)/math.sqrt(2))
                self.assertAlmostEqual(p["cy"], -10 + (8 - sign*6)/math.sqrt(2))
                self.assertEqual((p["angle"], p["layer"]), (45 - sign*25, layer))
                self.assertEqual(silk["layer"], layer+2)
                self.assertEqual(silk["points"], [(p["cx"], p["cy"]), (-80, -10)])

    def test_canvas_text_and_custom_pad_on_bottom(self):
        library = [head("FOOTPRINT", "f"), row("CANVAS", "c", originX=23, originY=-17),
                   row("PAD", "p", centerX=25, centerY=-20, layerId=1, padAngle=90,
                       defaultPad=dict(points=[[1, 2], [1, -2], [-1, 2]])),
                   row("STRING", "s", layerId=3, x=25, y=-20, angle=20, text="A")]
        layout = self.layout(part("a", "f", -10, -20, 90), library=library)
        p, = layout["pads"]
        text, = layout["silk_texts"]
        self.assertEqual((p["cx"], p["cy"], p["angle"]), (-13, -18, 0))
        self.assertEqual(p["points"], [(-12, -20), (-12, -16), (-14, -20)])
        self.assertEqual((text["cx"], text["cy"], text["angle"], text["mirror"]), (-13, -18, 70, True))

    def test_rectangle_origin_and_rounded_corners(self):
        for radius in (0, 5):
            layout = self.layout(row("POLY", "r", layerId=11, path=["R", -100, -10, 80, 30, 0, radius]))
            outline, = layout["outlines"]
            self.assertEqual(layout["board_bbox"], dict(x1=-100, x2=-20, y1=-40, y2=-10))
            self.assertEqual(outline["points"][0], outline["points"][-1])
            self.assertEqual(len(outline["points"]) > 5, radius > 0)

    def test_unordered_reversed_lines_and_arc_close(self):
        layout = self.layout(
            row("LINE", "a", layerId=11, startX=0, startY=0, endX=-20, endY=0),
            row("ARC", "b", layerId=11, startX=0, startY=0, endX=0, endY=20, angle=180),
            row("LINE", "c", layerId=11, startX=-20, startY=20, endX=-20, endY=0),
            row("PATH", "d", layerId=11, path=[-20, 20, "L", 0, 20.0001]),
            row("LINE", "open", layerId=11, startX=60, startY=0, endX=80, endY=0))
        contour, stray = layout["outlines"]
        self.assertEqual(contour["points"][0], contour["points"][-1])
        self.assertNotEqual(stray["points"][0], stray["points"][-1])
        self.assertAlmostEqual(layout["board_bbox"]["x2"], 10)
        self.assertEqual(layout["board_bbox"]["x1"], -20)

    def test_open_paths_are_not_artificially_closed(self):
        layout = self.layout(row("LINE", "a", layerId=11, startX=0, startY=0, endX=0, endY=40),
                             row("POLY", "b", layerId=11, path=[-1, 40, "L", -10, 0]))
        self.assertEqual(len(layout["outlines"]), 2)
        self.assertEqual(layout["board_bbox"], dict(x1=-10, y1=0, x2=0, y2=40))

    def test_mixed_sweeps_and_close(self):
        for kind in ("POLY", "PATH"):
            layout = self.layout(row(kind, "p", layerId=11,
                                     path=["M", -30, -10, "CARC", 180, -10, -10,
                                           "ARC", -180, 10, -10, "L", 10, -30, "Z"]))
            points = layout["outlines"][0]["points"]
            self.assertEqual(points[0], points[-1])
            self.assertIn((-10, -10), points)
            self.assertIn((10, -10), points)
            self.assertEqual(layout["board_bbox"], dict(x1=-30, x2=10, y1=-30, y2=0))

    def test_incomplete_sweep_never_becomes_a_coordinate(self):
        layout = self.layout(row("PATH", "a", layerId=11, path=[-5, -6, -2, -3, "CARC", 275, 999]))
        self.assertEqual(layout["outlines"][0]["points"], [(-5, -6), (-2, -3)])

    def test_copper_only_and_prohibited_region(self):
        rect = [["R", -20, -10, 10, 5]]
        layout = self.layout(*(row(kind, kind, layerId=layer, path=rect)
                               for kind, layer in (("POUR", 1), ("POURED", 2), ("FILL", 46))),
                             row("REGION", "keepout", layerId=1, regionType="PROHIBIT",
                                 path=[["R", 0, 0, 900, 900]]))
        self.assertEqual({t["layer"] for t in layout["traces"] if t["fill"]}, {1, 2, 46})
        self.assertEqual(layout["board_bbox"]["x2"], -10)
        self.assertFalse(check_pcb_layout(layout)["issues"])

    def test_resolved_pour_keeps_voids_and_skips_stale_results(self):
        outer = ["R", 0, 50, 50, 50]
        void = ["CIRCLE", 25, 25, 4]
        layout = self.layout(
            row("POUR", "a", layerId=31, path=[["R", 0, 100, 100, 100]]),
            row("POURED", json.dumps(["POURED", "a"]), pourFill=[
                dict(path=[outer, void], fill=True, strokeWidth=0),
                dict(path=[[1, 1, "L", 5, 1]], fill=False, strokeWidth=2)]),
            row("POURED", ["POURED", "orphan"], pourFill=[dict(path=[outer], fill=True)]))
        copper, trace = layout["traces"]
        self.assertEqual((copper["layer"], copper["bbox"]["x2"], len(copper["contours"])), (31, 50, 2))
        self.assertEqual((trace["layer"], trace["width"], trace["fill"]), (31, 2, False))
        views = render_pcb_views(layout, check_pcb_layout(layout), self.root / "views")
        svg = ET.parse(views["overview_svg"])
        self.assertIsNotNone(svg.find(".//{*}path[@fill-rule='evenodd']"))
        self.assertIsNotNone(svg.find(".//{*}polyline"))

    def test_orphan_pour_and_keepout_only_are_skipped(self):
        layout = self.layout(row("POURED", ["POURED", "gone"], pourFill=[dict(path=[["R", 0, 0, 9, 9]])]),
                             row("REGION", "k", regionType="PROHIBIT", layerId=1, path=["R", 1, 2, 3, 4]))
        self.assertFalse(layout["has_pcb"])
        self.assertIsNone(layout["board_bbox"])
        self.assertIsNone(render_pcb_views(layout, check_pcb_layout(layout), self.root)["overview_svg"])

    def test_all_inner_layers_and_no_adjacent_non_copper(self):
        layout = self.layout(*(row("PATH", str(n), layerId=n, path=[-5, 0, "L", 0, 0])
                               for n in range(14, 48)))
        self.assertEqual([t["layer"] for t in layout["traces"]], list(range(15, 47)))

    def test_nested_pages_and_direct_filename(self):
        self.layout(pad("a", 7, 0))
        other = self.file.parent / "group" / "alternate.epcb2"
        other.parent.mkdir()
        other.write_text("\n".join([head("PCB", "second"), pad("b", -17, 0)]), encoding="utf-8-sig")
        self.assertEqual(len(parse_eprj3_project(self.root)["pcbs"]), 2)
        for layout in (extract_pcb_layout(other), extract_pcb_layout(self.root, "second")):
            self.assertEqual([p["cx"] for p in layout["pads"]], [-17])

    def test_multiple_pages_with_duplicate_titles_and_deleted_page(self):
        self.index.write_text(json.dumps(dict(profile=dict(
            boards={"a": dict(title="First"), "b": dict(title="Second")},
            pcbs={"right": dict(board="b", title="shared"), "left": dict(board="a", title="shared")}
        ))), encoding="utf-8")
        rows = [head("FOOTPRINT", "f"), pad("pin", 0, 0), head("PCB", "old"), row("DELETE_DOC", "x")]
        for uid, x in (("left", 15), ("right", -25)):
            rows.extend([head("PCB", uid), row("META", "m", title="shared"), part("a", "f", x, 0)])
        self.file.write_text("\n".join(rows), encoding="utf-8")
        self.assertEqual(parse_log_document(self.file).records["COMPONENT:a"]["data"]["x"], -25)
        for board, x in (("First", 15), ("Second", -25)):
            with self.subTest(board=board):
                page, = parse_eprj3_project(self.root, board)["pcbs"]
                self.assertEqual(page["records"]["COMPONENT:a"]["data"]["x"], x)
                p, = extract_pcb_layout(self.root, board)["pads"]
                self.assertEqual(p["cx"], x)
        self.index.write_text("{}", encoding="utf-8")
        pages = parse_eprj3_project(self.root)["pcbs"]
        self.assertEqual(len(pages), 2)
        self.assertTrue(all("f" in page["embedded_footprints"] for page in pages))

    def test_sparse_bottom_footprint_corner_and_true_collisions(self):
        library = [head("FOOTPRINT", "wide"), pad("p", -80, 60), pad("q", 80, 60), pad("r", 0, -60),
                   head("FOOTPRINT", "small"), pad("p", -10, 0, height=26), pad("q", 10, 0, height=26)]
        for x, y, expected in ((75, 48, []), (0, 0, ["body_overlap"]), (10, 60, ["pad_overlap"])):
            with self.subTest(x=x, y=y):
                layout = self.layout(part("a", "wide", 0, 0), part("b", "small", x, y), library=library)
                self.assertEqual([i["reason"] for i in check_pcb_layout(layout)["issues"]], expected)
