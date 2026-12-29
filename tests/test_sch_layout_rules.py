"""Offline schematic geometry, parser and service contracts."""
import json
from pathlib import Path
import tempfile
import unittest

from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document
from pinbridge_eda.firmware_gen import translate_drc_violations
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.sch_layout_rules import (
    SCH_IN_TITLE_BLOCK_CODE as TITLE,
    SCH_LABEL_OVERLAP_CODE as LABEL_OVERLAP,
    SCH_OUT_OF_FRAME_CODE as OUTSIDE,
    SCH_SYMBOL_OVERLAP_CODE as OVERLAP,
    _label_bbox,
    check_schematic_layout,
    resolve_sheet_frame_bounds,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.web.services.analysis_pcb import _enrich_diagnostics, run_layout_check


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
A4 = {"device_name": "Drawing-Symbol_A4", "size": "A3", "width": 1675, "height": 865}
TITLE_BBOX = [459.5, 190.5, 1160.5, 7]


def sheet(ports=(), parts=(), frame=None):
    return {
        "title": "接口",
        "net_flag_nodes": [dict(net=name, x=x, y=y) for name, x, y in ports],
        "components": [dict(designator=name, x=x, y=y) for name, x, y in parts],
        "drawing_frames": [frame] if frame else [],
    }


def issues(*pages):
    return check_schematic_layout({"schematics": list(pages)})


def write_page(path, bbox=(10, 10, 1160.5, 815), width="1675", height=865, ports=()):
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
    for name, x, y in (("RST", 385, 570), ("KEY_UP", 390, 568), ("OUT", 1615, 540), *ports):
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

    def test_title_block_components_and_power_flags(self):
        page = sheet([("GND", 460, 190), ("VCC", 1160, 8)], [("U1", 800, 80)],
                     dict(A4, part_bbox=TITLE_BBOX))
        hit, = issues(page)
        self.assertEqual((hit["code"], hit["severity"], hit["title_block_count"]), (TITLE, "warning", 3))
        self.assertEqual((hit["component_count"], hit["net_flag_count"]), (1, 2))
        self.assertEqual(hit["targets"], ["U1", "GND", "VCC"])
        self.assertEqual(hit["coords"], dict(x=800, y=80))
        self.assertEqual(hit["title_block"], dict(min_x=459.5, min_y=7, max_x=1160.5, max_y=190.5))

    def test_title_block_has_no_outward_tolerance(self):
        for x, y in ((459.49, 50), (1160.51, 50), (850, 6.99), (850, 190.51), (459.5, 50), (900, 190.5)):
            with self.subTest(x=x, y=y):
                self.assertFalse(issues(sheet([("GND", x, y)], frame=dict(A4, part_bbox=TITLE_BBOX))))

    def test_title_block_rejects_whole_sheet_invalid_and_misplaced_boxes(self):
        for bbox in ([10, 815, 1160, 10], [100, 410, 1160, 5], [500, 500, 1100, 380],
                     [20, 190, 600, 7], [459, 190, 1170, 7], [459, 190, 1160, 0],
                     [459, 7, 1160, 7], [459, 190, 1160], [False, 190, 1160, 7],
                     [459, float("inf"), 1160, 7], ["459", 190, 1160, 7]):
            with self.subTest(bbox=bbox):
                page = sheet([("GND", 550, 100), ("VCC", 800, 400)], frame=dict(A4, part_bbox=bbox))
                self.assertFalse(issues(page))

    def test_title_block_uses_matching_frame_and_local_origin(self):
        frame = dict(A4, x=100, y=50, part_bbox=TITLE_BBOX)
        page = sheet(parts=[("R1", 500, 90), ("R2", 1200, 200)], frame=frame)
        page["drawing_frames"].insert(0, {"width": -1})
        hit, = issues(page)
        self.assertEqual(hit["targets"], ["R2"])
        for transform in (dict(rotation=90), dict(is_mirror=True)):
            page["drawing_frames"] = [dict(frame, **transform)]
            self.assertFalse(issues(page))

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

    def test_title_block_p1_and_independent_render_and_web_counts(self):
        write_page(self.page, TITLE_BBOX, ports=[("GND", 500, 100), ("VCC", 900, 100)])
        brief = build_repair_brief(analyze_project(self.root))
        self.assertTrue(brief["ready_for_firmware"])
        item, = [i for i in brief["p1_warnings"] if i["code"] == TITLE]
        self.assertEqual(item["sheet"], "接口")
        self.assertIn("标题栏", item["fix_hint_zh"])
        result = run_layout_check(str(self.root), kind="sch")
        self.assertEqual(result["sch_view"]["issue_counts"], dict(total=3, overlap=1, label_overlap=0, out_of_frame=1, title_block=1))
        cards = {i["id"]: i for i in result["items"]}
        self.assertEqual(cards["sch_out_of_frame"]["hits"], 2)
        card = cards["sch_title_block"]
        self.assertEqual((card["rule"], card["hits"], card["target_type"]), (TITLE, 2, "net"))
        self.assertEqual(card["crop_region"]["marker"], dict(label="GND", x=500, y=100))
        self.assertTrue(card["crop_image_url"].endswith("_title.svg"))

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


class SchematicLabelOverlapTests(unittest.TestCase):
    def _rec(self, kind, ident, **data):
        return f"{kind}:{ident}", dict(type=kind, id=ident, ticket=1, data=data)

    def _page(self, records=(), components=(), symbols=None, floating=(), title="标签页"):
        return {
            "title": title,
            "y_axis_direction": "down",
            "records": dict(records),
            "components": list(components),
            "embedded_symbols": symbols or {},
            "net_flag_nodes": [],
            "floating_net_labels": list(floating),
            "drawing_frames": [],
        }

    def test_diff_net_label_pair_threshold_and_order(self):
        r1 = [
            self._rec("ATTR", "a1", key="NET", value="SIG_A", x=100, y=100, valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="SIG_B", x=104, y=103, valueVisible=True),
        ]
        hit, = issues(self._page(records=r1))
        rev_hit, = issues(self._page(records=list(reversed(r1))))
        self.assertEqual(hit, rev_hit)
        self.assertEqual((hit["code"], hit["severity"], hit["subkind"], hit["distance"]),
                         (LABEL_OVERLAP, "warning", "label_pair", 5.0))
        self.assertEqual(hit["targets"], ["SIG_A", "SIG_B"])
        self.assertEqual(hit["coords"]["x"], 102.0)
        self.assertEqual(hit["coords"]["y"], 101.5)
        self.assertIn("SIG_A", hit["message"])
        # 锚点间距 >= 6.5 且文字矩形纵向/斜向错开时豁免
        for dx, dy in ((0.0, 6.5), (0.0, 10.0), (5.0, 5.0)):
            r_ok = [
                self._rec("ATTR", "a1", key="NET", value="SIG_A", x=100, y=100, valueVisible=True),
                self._rec("ATTR", "a2", key="NET", value="SIG_B", x=100 + dx, y=100 + dy, valueVisible=True),
            ]
            self.assertEqual(issues(self._page(records=r_ok)), [], (dx, dy))

    def test_same_net_label_exact_duplicate_exempt_and_offset_hit(self):
        exact = [
            self._rec("ATTR", "a1", key="NET", value="UART_TX", x=50, y=50, valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="UART_TX", x=50, y=50, valueVisible=True),
        ]
        self.assertEqual(issues(self._page(records=exact)), [])
        # 同 X 纵向错开 6.5（大于字高 5.5 且锚点间距 >= 4.5）豁免
        far = [
            self._rec("ATTR", "a1", key="NET", value="UART_TX", x=50, y=50, valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="UART_TX", x=50, y=56.5, valueVisible=True),
        ]
        self.assertEqual(issues(self._page(records=far)), [])
        near = [
            self._rec("ATTR", "a1", key="NET", value="UART_TX", x=50, y=50, valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="UART_TX", x=53, y=50, valueVisible=True),
        ]
        hit, = issues(self._page(records=near))
        self.assertEqual((hit["code"], hit["subkind"], hit["targets"]), (LABEL_OVERLAP, "label_pair", ["UART_TX"]))
        self.assertEqual(hit["distance"], 3.0)

    def test_label_sources_dedup_and_hidden_ignored(self):
        # _NETLABEL_ 同时出现在 records 与 floating_net_labels 中不得重复计数
        recs = [
            self._rec("ATTR", "a1", key="_NETLABEL_", value="CLK", x=10, y=10, valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="HIDDEN", x=11, y=10, valueVisible=False),
            self._rec("NETLABEL", "n1", net="DATA", x=13, y=10),
        ]
        floating = [dict(value="CLK", x=10, y=10)]
        hit, = issues(self._page(records=recs, floating=floating))
        self.assertEqual(hit["targets"], ["CLK", "DATA"])
        # 仅来自 floating_net_labels 的纯合成图页同样可检出
        only_fl = [dict(value="SCL", x=0, y=0), dict(value="SDA", x=4, y=0)]
        hit2, = issues(self._page(floating=only_fl))
        self.assertEqual(hit2["targets"], ["SCL", "SDA"])

    def test_label_on_multipin_ic_body_vs_pin_alignment_exempt(self):
        sym = {
            "ic1": {
                "pins": [
                    dict(x=-40, y=-30, part_id=""), dict(x=-40, y=0, part_id=""), dict(x=-40, y=30, part_id=""),
                    dict(x=40, y=-30, part_id=""), dict(x=40, y=0, part_id=""), dict(x=40, y=30, part_id=""),
                ]
            }
        }
        comp = dict(designator="U1", x=200, y=200, rotation=0, is_mirror=False, symbol_uuid="ic1", part_id="")
        inside = [self._rec("ATTR", "a1", key="NET", value="SPI_SCK", x=200, y=200, valueVisible=True)]
        hit, = issues(self._page(records=inside, components=[comp], symbols=sym))
        self.assertEqual((hit["code"], hit["subkind"], hit["targets"]),
                         (LABEL_OVERLAP, "label_on_component", ["SPI_SCK", "U1"]))
        self.assertEqual(hit["severity"], "warning")
        # 紧贴左侧引脚端点且朝外侧展开（RIGHT_BOTTOM）豁免
        at_pin_out = [self._rec("ATTR", "a1", key="NET", value="SPI_SCK", x=160, y=200,
                                align="RIGHT_BOTTOM", valueVisible=True)]
        self.assertEqual(issues(self._page(records=at_pin_out, components=[comp], symbols=sym)), [])
        # 紧贴左侧引脚端点但长标签向右展开压穿 IC 核心本体时命中
        at_pin_in = [self._rec("ATTR", "a1", key="NET", value="VERY_LONG_SPI_SCK", x=160, y=200,
                               align="LEFT_BOTTOM", valueVisible=True)]
        hit_in, = issues(self._page(records=at_pin_in, components=[comp], symbols=sym))
        self.assertEqual((hit_in["code"], hit_in["subkind"], hit_in["targets"]),
                         (LABEL_OVERLAP, "label_on_component", ["VERY_LONG_SPI_SCK", "U1"]))

    def test_label_on_two_pin_passive_body_vs_pin_tip_exempt(self):
        sym = {"r": {"pins": [dict(x=-20, y=0, part_id=""), dict(x=20, y=0, part_id="")]}}
        comp = dict(designator="R1", x=100, y=100, rotation=0, is_mirror=False, symbol_uuid="r", part_id="")
        center = [self._rec("ATTR", "a1", key="NET", value="LED_CTRL", x=100, y=100, valueVisible=True)]
        hit, = issues(self._page(records=center, components=[comp], symbols=sym))
        self.assertEqual((hit["code"], hit["subkind"], hit["targets"]),
                         (LABEL_OVERLAP, "label_on_component", ["LED_CTRL", "R1"]))
        # 左端朝外（RIGHT_BOTTOM）与右端朝外（LEFT_BOTTOM）均豁免
        tip_left_out = [self._rec("ATTR", "a1", key="NET", value="LED_CTRL", x=80, y=100,
                                  align="RIGHT_BOTTOM", valueVisible=True)]
        tip_right_out = [self._rec("ATTR", "a1", key="NET", value="LED_CTRL", x=120, y=100,
                                   align="LEFT_BOTTOM", valueVisible=True)]
        self.assertEqual(issues(self._page(records=tip_left_out, components=[comp], symbols=sym)), [])
        self.assertEqual(issues(self._page(records=tip_right_out, components=[comp], symbols=sym)), [])
        # 左端却默认向右展开压穿电阻本体时精准命中
        tip_left_in = [self._rec("ATTR", "a1", key="NET", value="LED_CTRL", x=80, y=100,
                                 align="LEFT_BOTTOM", valueVisible=True)]
        hit_in, = issues(self._page(records=tip_left_in, components=[comp], symbols=sym))
        self.assertEqual((hit_in["code"], hit_in["subkind"], hit_in["targets"]),
                         (LABEL_OVERLAP, "label_on_component", ["LED_CTRL", "R1"]))
        self.assertIn("压穿器件核心本体", hit_in["message"])

    def test_horizontal_row_overlap_pair_and_cluster_merge(self):
        pair_recs = [
            self._rec("ATTR", "a1", key="NET", value="LCD_D0", x=100, y=200, rotation=0, align="LEFT_BOTTOM", valueVisible=True),
            self._rec("ATTR", "a2", key="NET", value="LCD_D1", x=110, y=200, rotation=0, align="LEFT_BOTTOM", valueVisible=True),
        ]
        hit, = issues(self._page(records=pair_recs))
        self.assertEqual((hit["code"], hit["subkind"], hit["targets"], hit["distance"]),
                         (LABEL_OVERLAP, "label_pair", ["LCD_D0", "LCD_D1"], 10.0))
        self.assertGreaterEqual(hit["overlap"]["x"], 3.0)
        self.assertGreaterEqual(hit["overlap"]["y"], 2.5)
        self.assertIn("文字展开矩形交叠", hit["message"])

        cluster_recs = [
            self._rec("ATTR", f"c{i}", key="NET", value=f"BUS_D{i}", x=100 + i * 10, y=200,
                      rotation=0, align="LEFT_BOTTOM", valueVisible=True)
            for i in range(6)
        ]
        cl, = issues(self._page(records=cluster_recs))
        self.assertEqual((cl["code"], cl["subkind"], cl["label_count"]), (LABEL_OVERLAP, "label_cluster", 6))
        self.assertEqual(len(cl["samples"]), 6)
        self.assertEqual(cl["coords"]["a"]["name"], "BUS_D0")
        self.assertEqual(cl["coords"]["b"]["name"], "BUS_D5")
        self.assertIn("连环压字", cl["message"])

    def test_vertical_pin_column_spacing_10_zero_false_positive(self):
        recs = [
            self._rec("ATTR", f"v{i}", key="NET", value=f"VERY_LONG_SIGNAL_NAME_{i}", x=100, y=100 + i * 10,
                      rotation=0, align="LEFT_BOTTOM", valueVisible=True)
            for i in range(12)
        ]
        self.assertEqual(issues(self._page(records=recs)), [])

    def test_vertical_rotated_labels_and_yaxis_direction(self):
        # 竖排 90° 同 Y 间隔 10 的标签：横排紧挨时宽 5.5 < 10，不应误报
        ok_rot90 = [
            self._rec("ATTR", f"r{i}", key="NET", value=f"LONG_NET_{i}", x=100 + i * 10, y=200,
                      rotation=90, align="LEFT_BOTTOM", yAxisDirection="up", valueVisible=True)
            for i in range(4)
        ]
        self.assertEqual(issues(self._page(records=ok_rot90)), [])
        # 同 X 竖排 90°（yAxisDirection="up" 向上展开）间距 10 时发生真实叠字
        bad_rot90 = [
            self._rec("ATTR", "r1", key="NET", value="MCU_RST_N", x=100, y=200,
                      rotation=90, align="LEFT_BOTTOM", yAxisDirection="up", valueVisible=True),
            self._rec("ATTR", "r2", key="NET", value="MCU_RST_N", x=100, y=210,
                      rotation=90, align="LEFT_BOTTOM", yAxisDirection="up", valueVisible=True),
        ]
        hit, = issues(self._page(records=bad_rot90))
        self.assertEqual((hit["code"], hit["subkind"]), (LABEL_OVERLAP, "label_pair"))

        # 竖放二极管（两脚在 y=290 与 y=330），up 坐标系下 rot=90 从下端 290 向上展开压穿本体；rot=270 向下展开朝外放行
        sym = {"d": {"pins": [dict(x=-20, y=0, part_id=""), dict(x=20, y=0, part_id="")]}}
        comp = dict(designator="D1", x=200, y=310, rotation=90, is_mirror=False,
                    y_axis_direction="up", symbol_uuid="d", part_id="")
        outward = [self._rec("ATTR", "d_out", key="NET", value="SIG_DRV", x=200, y=290,
                             rotation=270, align="LEFT_BOTTOM", yAxisDirection="up", valueVisible=True)]
        self.assertEqual(issues(self._page(records=outward, components=[comp], symbols=sym)), [])
        inward = [self._rec("ATTR", "d_in", key="NET", value="SIG_DRV", x=200, y=290,
                            rotation=90, align="LEFT_BOTTOM", yAxisDirection="up", valueVisible=True)]
        hit_d, = issues(self._page(records=inward, components=[comp], symbols=sym))
        self.assertEqual((hit_d["code"], hit_d["subkind"], hit_d["targets"]),
                         (LABEL_OVERLAP, "label_on_component", ["SIG_DRV", "D1"]))

    def test_label_bbox_align_modes_and_fontsize_guard(self):
        # CENTER 对齐且 y_axis_direction="down"
        bc = _label_bbox(dict(name="ABCD", x=100, y=100, rotation=0, align="CENTER", font_size=None), "down")
        self.assertAlmostEqual(bc[0], 91.0)
        self.assertAlmostEqual(bc[2], 109.0)
        self.assertAlmostEqual(bc[3] - bc[1], 5.5)
        # RIGHT_TOP 对齐（down 坐标系下顶部在 anchor 上方，+v 向下翻为 -y，TOP 即 -h -> +y）
        brt = _label_bbox(dict(name="AB", x=100, y=100, rotation=0, align="RIGHT_TOP", font_size=100), "down")
        self.assertAlmostEqual(brt[2], 100.0)
        self.assertAlmostEqual(brt[0], 91.0)
        # 超大 fontSize 仍被限幅至 <= 6.2（严格 < 10 保护纵向引脚间距）
        self.assertAlmostEqual(brt[3] - brt[1], 6.2)
        self.assertLess(brt[3] - brt[1], 10.0)
        # rotation=180 翻转水平展开方向
        b180 = _label_bbox(dict(name="ABCD", x=100, y=100, rotation=180, align="LEFT_BOTTOM"), "up")
        self.assertAlmostEqual(b180[2], 100.0)
        self.assertLess(b180[0], 90.0)

    def test_label_on_pinless_component_center_and_sheet_isolation(self):
        comp = dict(designator="U2", x=300, y=300, rotation=0, is_mirror=False, symbol_uuid="", part_id="")
        p1 = self._page(records=[self._rec("ATTR", "a1", key="NET", value="RST_N", x=302, y=300, valueVisible=True)],
                        components=[comp], title="主控")
        p2 = self._page(records=[self._rec("ATTR", "a2", key="NET", value="BTN", x=302, y=301, valueVisible=True)],
                        title="按键")
        hit, = issues(p1, p2)
        self.assertEqual((hit["sheet"], hit["sheet_index"], hit["targets"]), ("主控", 0, ["RST_N", "U2"]))

    def test_label_overlap_p1_render_crop_and_web_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.eprj3").write_text("{}", encoding="utf-8")
            page = root / "sch" / "main" / "page.esch2"
            page.parent.mkdir(parents=True)
            rows = []

            def rec(kind, ident, **data):
                outer = dict(type=kind, id=ident, ticket=len(rows) + 1)
                rows.append(json.dumps(outer) + "||" + json.dumps(data) + "|")

            rec("DOCHEAD", "page", docType="SCH_PAGE", uuid="page")
            rec("META", "meta", title="标签演示页")
            rec("COMPONENT", "r", x=200, y=200, designator="R1", name="1k", attrs={"Footprint": "R0603"})
            rec("ATTR", "l1", key="_NETLABEL_", value="SDA", x=100, y=100, valueVisible=True)
            rec("ATTR", "l2", key="_NETLABEL_", value="SCL", x=103, y=102, valueVisible=True)
            page.write_text("\n".join(rows) + "\n", encoding="utf-8")

            analysis = analyze_project(root)
            brief = build_repair_brief(analysis)
            self.assertEqual(brief["p0_blockers"], [])
            self.assertTrue(brief["ready_for_firmware"])
            p1, = [i for i in brief["p1_warnings"] if i["code"] == LABEL_OVERLAP]
            self.assertEqual(p1["sheet"], "标签演示页")

            result = run_layout_check(str(root), kind="sch")
            self.assertEqual(result["sch_view"]["issue_counts"]["label_overlap"], 1)
            card, = [i for i in result["items"] if i["id"] == "sch_label_overlap"]
            self.assertEqual((card["rule"], card["severity"], card["target_type"]),
                             (LABEL_OVERLAP, "warn", "net"))
            self.assertRegex(card["crop_image_url"], r"^/api/sch-svg/[A-Za-z0-9_-]{24}/crop_sch_\d+_label\.svg$")
            from pinbridge_eda.sch_render import inspect_and_render_schematic
            rendered = inspect_and_render_schematic(root, root / "out_svg")
            crop_svg = Path(rendered["crops"][0]["path"]).read_text(encoding="utf-8")
            self.assertIn("#ef4444", crop_svg)
            self.assertIn(LABEL_OVERLAP, crop_svg)


if __name__ == "__main__":
    unittest.main()
