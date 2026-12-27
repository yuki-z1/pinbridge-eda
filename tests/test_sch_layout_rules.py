"""Offline schematic geometry, parser and service contracts."""
import json
from pathlib import Path
import tempfile
import unittest

from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document
from pinbridge_eda.firmware_gen import translate_drc_violations
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.sch_layout_rules import (
    SCH_OUT_OF_FRAME_CODE as OUTSIDE,
    SCH_SYMBOL_OVERLAP_CODE as OVERLAP,
    check_schematic_layout,
    resolve_sheet_frame_bounds,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.web.services.analysis_pcb import _enrich_diagnostics, run_layout_check


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
A4 = {"device_name": "Drawing-Symbol_A4", "size": "A3", "width": 1675, "height": 865}


def sheet(ports=(), parts=(), frame=None):
    return {
        "title": "接口",
        "net_flag_nodes": [dict(net=name, x=x, y=y) for name, x, y in ports],
        "components": [dict(designator=name, x=x, y=y) for name, x, y in parts],
        "drawing_frames": [frame] if frame else [],
    }


def issues(*pages):
    return check_schematic_layout({"schematics": list(pages)})


def write_page(path, bbox=(10, 10, 1160.5, 815), width="1675", height=865):
    rows = []

    def record(kind, ident, **data):
        outer = dict(type=kind, id=ident, ticket=len(rows) + 1)
        rows.append(json.dumps(outer) + "||" + json.dumps(data) + "|")

    record("DOCHEAD", "sym", docType="SYMBOL", uuid="frame")
    record("META", "meta", docType=20, title="Drawing-Symbol_A4")
    record("PART", "part", BBOX=bbox)
    record("DOCHEAD", "page", docType="SCH_PAGE", uuid="page")
    record("META", "meta", title="接口")
    record("COMPONENT", "border", x=0, y=0, rotation=0, isMirror=False,
           attrs={"Symbol": "frame", "DeviceName": {"name": "Drawing-Symbol_A4"}, "Blade Width": 10})
    for key, value in (("Width", width), ("Height", height), ("Size", "A3"), ("Page Size", "A3")):
        record("ATTR", key, parentId="border", key=key, value=value)
    record("COMPONENT", "r", x=1520, y=450, designator="R1", name="1k", attrs={"Footprint": "R0603"})
    for name, x, y in (("RST", 385, 570), ("KEY_UP", 390, 568), ("OUT", 1615, 540)):
        record("COMPONENT", name, x=x, y=y, attrs={"Global Net Name": name})
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


class SchematicGeometryTests(unittest.TestCase):
    def test_port_distance_and_sorted_endpoints(self):
        ports = [("RST", 385, 570), ("KEY_UP", 390, 568)]
        hit, = issues(sheet(ports))
        self.assertEqual(hit, issues(sheet(reversed(ports)))[0])
        self.assertEqual((hit["code"], hit["kind"], hit["distance"]), (OVERLAP, "net_flag", 5.39))
        self.assertEqual(hit["targets"], ["KEY_UP", "RST"])
        self.assertEqual(hit["coords"], dict(x=387.5, y=569, a=dict(name="KEY_UP", x=390, y=568),
                                             b=dict(name="RST", x=385, y=570)))
        for text in ("接口", "KEY_UP", "RST", "5.39", "385", "568"):
            self.assertIn(text, hit["message"])

    def test_same_net_exempt(self):
        self.assertEqual(issues(sheet([("GND", 0, 0), ("GND", 0, 0)])), [])

    def test_port_threshold_is_strict(self):
        for dx in (8.5, 10, 24):
            self.assertEqual(issues(sheet([("A", 0, 0), ("B", dx, 0)])), [])
        self.assertEqual(len(issues(sheet([("A", -0.01, 0), ("B", 8.489, 0)]))), 1)

    def test_component_pair_and_euclidean_boundary(self):
        parts = [("R1", 4, 4), ("C1", 5, 5)]
        hit, = issues(sheet(parts=parts))
        self.assertEqual((hit["kind"], hit["distance"], hit["targets"]), ("component", 1.41, ["C1", "R1"]))
        self.assertFalse(issues(sheet(parts=[("R1", 0, 0), ("C1", 3, 4)])))
        self.assertEqual(len(issues(sheet(parts=[("R1", 0, 0), ("C1", 0, 0), ("D1", 0, 0)]))), 3)

    def test_same_designator_and_unnamed_exempt(self):
        self.assertFalse(issues(sheet(parts=[("U1", 5, 5), ("U1", 5, 5), ("", 5, 5)])))

    def test_same_title_and_different_kinds_do_not_cross(self):
        self.assertFalse(issues(sheet([("A", 1, 2)], [("U1", 1, 2)]), sheet([("B", 1, 2)])))

    def test_a4_overrides_inflated_attrs(self):
        hit, = issues(sheet([("OUT", 1615, 540)], [("R1", 1520, 450)], A4))
        self.assertEqual((hit["code"], hit["component_count"], hit["net_flag_count"]), (OUTSIDE, 1, 1))
        self.assertEqual(hit["frame"], dict(label="A4", min_x=0, min_y=0, max_x=1170, max_y=825,
                                             width=1170, height=825))
        self.assertEqual(hit["coords"], {"x": 1520, "y": 450})
        self.assertEqual(hit["targets"], ["R1", "OUT"])

    def test_a4_inside_and_inclusive_tolerance(self):
        self.assertFalse(issues(sheet([("A", -2, 0)], [("R1", 1172, 827)], A4)))
        self.assertEqual(len(issues(sheet([("A", 1172.01, 0)], frame=A4))), 1)

    def test_a3_offset_and_outside(self):
        frame = dict(symbol_title="Drawing-Symbol_A3", x=20, y=30, width=1655, height=1170)
        self.assertFalse(issues(sheet(parts=[("R1", 1675, 1200)], frame=frame)))
        hit, = issues(sheet(parts=[("R1", 17, 1200)], frame=frame))
        self.assertEqual(hit["frame"]["label"], "A3")

    def test_negative_y_requires_every_object_below_origin(self):
        page = sheet([("GND", 300, -800)], [("R1", 20, -830)], A4)
        hit, = issues(page)
        self.assertEqual(hit["targets"], ["R1"])
        self.assertEqual(hit["frame"]["min_y"], -825)
        page["components"][0]["y"] = -1
        self.assertEqual(issues(page)[0]["targets"], ["GND"])
        self.assertEqual(resolve_sheet_frame_bounds(sheet(frame=A4))["min_y"], 0)
        self.assertEqual(resolve_sheet_frame_bounds(dict(drawing_frames=[A4], components=[{"y": -10}]))["min_y"], -825)

    def test_no_frame_or_invalid_dimensions(self):
        for frame in (None, dict(width="inf", height=2), dict(width=3, height=-1), dict(width=True, height=5)):
            self.assertFalse(issues(sheet([("A", 5000, 5000)], frame=frame)))

    def test_portrait_and_custom_dimensions(self):
        for frame, expected in [
            (dict(A4, width=840, height=1160), (840, 1160)),
            (dict(A4, width=1030, height=900), (1030, 825)),
            (dict(A4, width=None), (1170, 825)),
            (dict(size="A3", width="901", height=431), (901, 431)),
            (dict(page_size="Letter"), (1100, 850)),
            (dict(size="Tabloid"), (1700, 1100)),
        ]:
            bounds = resolve_sheet_frame_bounds(sheet(frame=frame))
            self.assertEqual((bounds["width"], bounds["height"]), expected)

    def test_samples_capped_counts_and_unique_targets(self):
        page = sheet([("GND", 1200, 20), ("GND", 1200, 20)] +
                     [(f"N{i}", 1300 + i * 20, 20) for i in range(7)], frame=A4)
        hit, = issues(page)
        self.assertEqual((hit["out_of_frame_count"], len(hit["samples"])), (9, 6))
        self.assertEqual(hit["targets"], ["GND", "N0", "N1", "N2", "N3", "N4"])
        self.assertEqual(hit["samples"][0], dict(kind="net_flag", name="GND", x=1200, y=20))

    def test_public_samples_no_layout_warnings(self):
        paths = sorted(EXAMPLES.glob("0[12456]_*")) + sorted((EXAMPLES / "03_revision_v1_v2").glob("v[12]"))
        self.assertEqual(len(paths), 7)
        for path in paths:
            with self.subTest(sample=path.name):
                parsed = parse_eprj3_project(path)
                self.assertTrue(parsed["schematics"])
                self.assertEqual(check_schematic_layout(parsed), [])


class SchematicIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "demo.eprj3").write_text("{}", encoding="utf-8")
        self.page = self.root / "sch" / "main" / "page.esch2"
        self.page.parent.mkdir(parents=True)
        write_page(self.page)

    def test_parser_frame_metadata_preserves_net_flag_shape(self):
        doc = parse_log_document(self.page)
        self.assertEqual(doc.drawing_frames, [dict(
            A4, id="border", symbol_title="Drawing-Symbol_A4", symbol_uuid="frame", x=0, y=0, rotation=0,
            is_mirror=False, y_axis_direction="down", page_size="A3", blade_width=10, part_bbox=[10, 10, 1160.5, 815],
        )])
        self.assertIsInstance(doc.drawing_frames[0]["width"], float)
        self.assertEqual(doc.net_flag_nodes[0], dict(id="RST", net="RST", x=385, y=570))
        self.assertEqual([c.designator for c in doc.components], ["R1"])

    def test_invalid_frame_metadata_not_exposed_as_dimensions(self):
        for bbox in ([0, 0, 1], [0, False, 1, 2], [0, 0, "1", 2], [0, 0, float("inf"), 2]):
            write_page(self.page, bbox, "NaN", -3)
            doc = parse_log_document(self.page)
            self.assertNotIn("part_bbox", doc.embedded_symbols["frame"])
            for key in ("width", "height", "part_bbox"):
                self.assertIsNone(doc.drawing_frames[0][key])

    def test_legacy_records_from_symbol_or_device(self):
        page = parse_log_document(self.page).to_dict()
        expected = resolve_sheet_frame_bounds(page)
        page["drawing_frames"] = []
        attrs = page["records"]["COMPONENT:border"]["data"]["attrs"]
        name = attrs.pop("DeviceName")
        self.assertEqual(resolve_sheet_frame_bounds(page), expected)
        page["embedded_symbols"].clear()
        self.assertIsNone(resolve_sheet_frame_bounds(page))
        attrs["DeviceName"] = json.dumps(name)
        self.assertEqual(resolve_sheet_frame_bounds(page), expected)
        page["records"]["COMPONENT:border"].pop("id")
        page["records"]["ATTR:Width"]["data"]["value"] = "1100"
        self.assertEqual(resolve_sheet_frame_bounds(page)["width"], 1100)

    def test_p1_brief_and_diagnostic_cards(self):
        analysis = analyze_project(self.root)
        brief = build_repair_brief(analysis)
        self.assertEqual(brief["p0_blockers"], [])
        self.assertTrue(brief["ready_for_firmware"])
        diag = analysis["diagnostics"]
        cards = _enrich_diagnostics(analysis, translate_drc_violations(diagnostics=diag))
        for rule in (OVERLAP, OUTSIDE):
            issue, = [i for i in diag["issues"] if i["code"] == rule]
            item, = [i for i in brief["p1_warnings"] if i["code"] == rule]
            self.assertEqual(item["sheet"], "接口")
            self.assertEqual(item["fix_hint_zh"], issue["fix_hint_zh"])
            self.assertIn(f"[{rule}]（图页 接口", brief["prompt_markdown"])
            card, = [c for c in cards if c["code"] == rule]
            self.assertNotEqual(card["title"], card["why"])
            self.assertEqual(card["why"], issue["message"])

    def test_web_layout_hits_and_crop_markers(self):
        result = run_layout_check(str(self.root), kind="sch")
        self.assertTrue(result["ok"])
        for key, rule, hits, ref, kind, x, y in (
            ("sch_overlap", OVERLAP, 1, "KEY_UP", "net", 387.5, 569),
            ("sch_out_of_frame", OUTSIDE, 2, "R1", "component", 1520, 450),
        ):
            item, = [i for i in result["items"] if i["id"] == key]
            self.assertEqual((item["rule"], item["hits"], item["severity"]), (rule, hits, "warn"))
            self.assertEqual((item["target_ref"], item["target_type"]), (ref, kind))
            self.assertEqual(item["crop_region"]["marker"], dict(label=ref, x=x, y=y))
            self.assertIn("接口", item["crop_layer"])
            self.assertTrue(item["crop_coord"])
            self.assertRegex(item["crop_image_url"], r"^/api/sch-svg/[A-Za-z0-9_-]{24}/crop_sch_\d+_[a-z]+\.svg$")
            self.assertIsNone(item["crop_svg"])


if __name__ == "__main__":
    unittest.main()
