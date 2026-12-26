"""Synthetic V3 corner cases. All project data lives in temporary directories."""

import json
import math
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from xml.etree import ElementTree as ET

from pinbridge_eda import epro2_loader as loader
from pinbridge_eda import pcb_layout as pcb
from pinbridge_eda import diff_engine as diff
from pinbridge_eda.topology import diagnostics_rules as diag, mcu_classifier as mc
from pinbridge_eda.topology import netlist_builder as nets, polarity_analyzer as polarity
from pinbridge_eda.topology import project_analysis as review, signal_rules as rules
from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document


def row(kind, rid="", **data):
    return json.dumps({"type": kind, "id": rid}) + "||" + json.dumps(data, ensure_ascii=False) + "|\n"


def head(kind, uuid):
    return row("DOCHEAD", docType=kind, uuid=uuid)


class ParserCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = self.root / "test.eprj3"
        self.index.write_text("{}", encoding="utf-8")
        self.page = self.root / "sch" / "main" / "p.esch2"
        self.page.parent.mkdir(parents=True)
        self.archive = self.root / "packed.epro2"

    def test_log_numeric_and_id_limits(self):
        bad = ['{"type":"WIRE","id":' + "[" * 160 + "0" + "]" * 160 + '}||{}|']
        for val in ("NaN", "Infinity", "-Infinity", "1e9999", "9" * 5000):
            bad.append('{"type":"COMPONENT"}||{"x":' + val + '}|')
        self.page.write_text(head("SCH_PAGE", "p") + "\n".join(bad) + "\n" +
                             row("COMPONENT", "ok", designator="R1"), encoding="utf-8")
        doc = parse_log_document(self.page)
        self.assertEqual([w.line for w in doc.warnings], list(range(2, 2 + len(bad))))
        self.assertEqual([c.designator for c in doc.components], ["R1"])
        json.dumps(doc.to_dict(), allow_nan=False)

    def test_index_depth_and_zindex_overflow(self):
        self.page.write_text(head("SCH_PAGE", "p") + row("COMPONENT", "c"), encoding="utf-8")
        self.index.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
        self.assertEqual(parse_eprj3_project(self.root)["warnings"][0]["code"], "INVALID_INDEX_JSON")
        profile = {"boards": {"b": {"zIndex": 10**400}}, "schematics": {"s": {"board": "b", "name": "main"}}}
        self.index.write_text(json.dumps({"profile": profile}), encoding="utf-8")
        self.assertEqual(parse_eprj3_project(self.root)["selected_board"], "b")

    def test_numeric_zero_pin_and_malformed_pin_attributes(self):
        data = head("SYMBOL", "s") + row("PIN", "p", x=0, y=0)
        data += row("ATTR", "a", parentId="p", key="Pin Number", value=0)
        data += row("ATTR", "b", parentId="p", key="Pin Name", value={"bad": 1})
        data += head("SCH_PAGE", "page") + row("COMPONENT", "c", designator="J1", attrs={"Symbol": "s"})
        self.page.write_text(data, encoding="utf-8")
        doc = parse_log_document(self.page)
        pin, = doc.embedded_symbols["s"]["pins"]
        self.assertEqual((pin["num"], pin["name"]), ("0", "0"))
        self.assertEqual([w.line for w in doc.warnings], [4])

    def test_nested_footprint_falls_back_to_supplier(self):
        deep = '{"x":' + "[" * 2000 + "]" * 2000 + "}"
        text = head("SCH_PAGE", "p")
        for i, fp in enumerate((deep, ["bad"], {"name": ["bad"]}, {"name": {"x": 1}})):
            text += row("COMPONENT", str(i), footprint=fp, attrs={"Supplier Footprint": "0603", "DeviceName": deep})
        self.page.write_text(text, encoding="utf-8")
        self.assertEqual([c.footprint for c in parse_log_document(self.page).components], ["0603"] * 4)

    def test_two_pages_in_one_container(self):
        text = "".join(head("SCH_PAGE", n) + row("COMPONENT", "c", designator=n)
                       + row("NETLABEL", "n", text="信号") for n in ("R1", "R2"))
        self.page.write_text(text, encoding="utf-8")
        pages = parse_eprj3_project(self.root)["schematics"]
        self.assertEqual([p["components"][0]["designator"] for p in pages], ["R1", "R2"])
        self.assertEqual([p["net_labels"] for p in pages], [["信号"], ["信号"]])
        self.assertEqual(parse_log_document(self.page).components[0].designator, "R2")

    def test_structured_footprint_refs_in_archive(self):
        data = "".join(head("FOOTPRINT", u) + row("META", title="Q" + u) + row("PAD", "p", width=10, layerId=1)
                       for u in ("f", "g", "h"))
        data += head("SCH_PAGE", "s") + row("COMPONENT", "a", designator="R1", footprint={"uuid": "f"})
        data += row("COMPONENT", "a2", designator="R2", footprintUuid="g")
        data += row("COMPONENT", "a3", designator="R3", attrs={"Footprint": "h"})
        data += head("PCB", "b") + row("COMPONENT", "b", attrs={"Footprint": {"uuid": "f"}})
        path = self.root / "p.epru"
        path.write_text(data, encoding="utf-8")
        parts = parse_eprj3_project(path)["schematics"][0]["components"]
        self.assertEqual([c["footprint"] for c in parts], ["Qf", "Qg", "Qh"])
        self.assertEqual(len(pcb.extract_pcb_layout(path)["pads"]), 1)

    def test_nested_archive_page_dependencies(self):
        data = head("SYMBOL", "s") + row("PIN", "p", x=0, y=0)
        for n in ("1", "2"):
            data += head("SCH_PAGE", "p" + n) + row("META", title="同名页", schematic="main")
            data += row("COMPONENT", "c", designator="R" + n)
            data += row("ATTR", "a", parentId="c", name="Symbol", val="s")
            data += row("COMPONENT", "f", attrs={"Global Net Name": "信号_甲"})
        with zipfile.ZipFile(self.archive, "w") as zf:
            zf.writestr("other/project2.json", json.dumps({"title": "Other"}))
            zf.writestr("outer/inner/p.epru", data)
            zf.writestr("outer/inner/project2.json", json.dumps({"title": "Main"}))
        parsed = parse_eprj3_project(self.archive)
        self.assertEqual(parsed["project_meta"]["name"], "Main")
        self.assertEqual(len(parsed["schematics"]), 2)
        topo = nets.build_project_topology(parsed)
        self.assertEqual(len(topo["nets"]["信号_甲"]["pins"]), 2)

    def test_epru_rejects_broken_header_between_pages(self):
        data = head("SCH_PAGE", "p") + row("COMPONENT", "a")
        data += '{"type":"DOCHEAD"}||["invalid"]|\n' + row("COMPONENT", "b")
        with self.assertRaises(loader.Epro2FormatError):
            loader.unpack_epru_text_to_eprj3_dir(data, self.root)

    def test_surrogate_is_not_exported_in_log(self):
        self.page.write_text(head("SCH_PAGE", "p") + '{"type":"META"}||{"title":"\\ud800"}|\n', encoding="utf-8")
        doc = parse_log_document(self.page)
        self.assertTrue(doc.warnings)
        json.dumps(doc.to_dict(), ensure_ascii=False).encode("utf-8")

    def test_duplicate_document_uuid(self):
        for kind in ("SCH_PAGE", "SYMBOL", "FOOTPRINT"):
            with self.subTest(kind=kind), self.assertRaises(loader.Epro2FormatError):
                loader.unpack_epru_text_to_eprj3_dir(head(kind, "dup") * 2, self.root)

    def test_epru_limits_and_warning_paths(self):
        nested = "[" * 2000 + "]" * 2000
        stream = self.root / "p.epru"
        stream.write_text(head("SCH_PAGE", "p") + '{"type":"ATTR"}||' + nested + "|\n", encoding="utf-8")
        parsed = parse_eprj3_project(stream)
        warnings = parsed["schematics"][0]["warnings"]
        self.assertTrue(warnings[0]["file"].startswith("p.epru::"))
        with zipfile.ZipFile(self.archive, "w") as zf:
            zf.writestr("x/y/p.epru", head("SCH_PAGE", "p"))
            zf.writestr("x/y/project2.json", nested)
        self.assert_rejected("EPRO2_CORRUPTED")

    def assert_rejected(self, code):
        with self.assertRaises(loader.Epro2FormatError) as error:
            parse_eprj3_project(self.archive)
        self.assertEqual(error.exception.code, code)

    def test_zip_duplicate_alias_and_link(self):
        link = zipfile.ZipInfo("link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for extra, code in (("dir/./p.epru", "EPRO2_CORRUPTED"), (link, "EPRO2_ZIP_SLIP")):
            with self.subTest(extra=extra):
                with zipfile.ZipFile(self.archive, "w") as zf:
                    zf.writestr("dir/p.epru", head("SCH_PAGE", "p"))
                    zf.writestr(extra, "other")
                self.assert_rejected(code)

    def test_zip_inconsistent_headers(self):
        with zipfile.ZipFile(self.archive, "w") as zf:
            zf.writestr("p.epru", head("SCH_PAGE", "p"))
            zf.writestr("extra", b"abc")
        data = self.archive.read_bytes()
        offset = data.rindex(b"PK\x03\x04")
        for pos, value in ((offset + 8, 8), (offset + 30, 120), (offset + 22, 5),
                           (data.index(b"PK\x01\x02") + 6, 250)):
            with self.subTest(pos=pos):
                modified = bytearray(data)
                modified[pos] = value
                self.archive.write_bytes(modified)
                self.assert_rejected("EPRO2_CORRUPTED")

    def test_epru_repeated_dependency_budget(self):
        data = head("SYMBOL", "s") + row("META", title="x" * 512)
        for uid in ("a", "b"):
            data += head("SCH_PAGE", uid) + row("COMPONENT", "c", attrs={"Symbol": "s"})
        with patch.object(loader, "MAX_EPRO2_TOTAL_UNCOMPRESSED_BYTES", len(data) + 1):
            with self.assertRaises(loader.Epro2FormatError) as error:
                loader.unpack_epru_text_to_eprj3_dir(data, self.root)
        self.assertEqual(error.exception.code, "EPRO2_TOO_LARGE")


class GeometryCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def layout(self, *rows, library=""):
        path = self.root / "p.epcb2"
        path.write_text(library + head("PCB", "p") + "".join(rows), encoding="utf-8")
        return pcb.extract_pcb_layout(path)

    def svg(self, layout):
        views = pcb.render_pcb_views(layout, pcb.check_pcb_layout(layout), self.root)
        return ET.parse(views["overview_svg"])

    def test_finite_svg_and_positive_viewport(self):
        for edge in (1e308, float("inf"), float("nan"), 10**400):
            with self.subTest(edge=edge):
                layout = self.layout(row("LINE", "a", layerId=1, endX=20))
                layout["board_bbox"] = dict(x1=-edge, x2=edge, y1=0, y2=10)
                layout["traces"].append(dict(layout["traces"][0], bbox=layout["board_bbox"],
                                             points=[(-edge, 0), (edge, 10)]))
                svg = self.svg(layout)
                for el in svg.iter():
                    for val in el.attrib.values():
                        self.assertNotRegex(val.lower(), r"\b(?:nan|inf|infinity)\b")
                    if "viewBox" in el.attrib:
                        self.assertTrue(all(float(s) > 0 for s in el.attrib["viewBox"].split()[2:]))
                self.assertEqual(len(svg.findall(".//{*}polyline")), 1)

    def test_render_dirty_fields_with_valid_bounds(self):
        layout = self.layout(row("PAD", "p", layerId=1, width=10), row("LINE", "l", layerId=1, endX=20))
        layout["pads"][0]["angle"] = math.nan
        layout["traces"][0]["points"][-1] = (math.inf, 0)
        svg = self.svg(layout)
        self.assertNotRegex(ET.tostring(svg.getroot(), encoding="unicode").lower(), r"\b(?:inf|nan|infinity)\b")
        layout["pads"][0].update(angle=0, cx=10**400)
        self.svg(layout)

    def test_silk_fill_hole_and_island(self):
        rings = [["R", -50, 50, 100, 100], ["R", -30, 30, 60, 60], ["R", -15, 15, 30, 30]]
        for count in (1, 2, 3):
            layout = self.layout(row("PAD", "p", layerId=1, width=10),
                                 row("FILL", "f", layerId=3, path=rings[:count]))
            self.assertEqual(pcb.check_pcb_layout(layout)["issue_counts"]["silkscreen_on_pad"], count % 2)

    def test_arc_controls_and_overflow(self):
        for sweep in (0, 180, -180, 360, -360, 400, -721, math.inf, 10**400):
            pts = pcb._arc((0, 0), (10, 0), sweep)
            self.assertEqual(pts[-1], (10, 0))
            self.assertTrue(all(math.isfinite(v) for pt in pts for v in pt))
        self.assertFalse(pcb._arc((0, 0), (math.nan, 0), 90))
        self.assertEqual(pcb._arc((1, 1), (1, 1), 180), [(1, 1)])
        layout = self.layout(row("ARC", "a", layerId=1, startX="Inf", endX=20, angle=90),
                             row("PATH", "b", layerId=1, path=[1, 2, "CARC", 180, "NaN", 10]),
                             row("LINE", "c", layerId=1, startX=-1e308, endX=1e308))
        self.assertFalse(layout["traces"])

    def test_rotation_period_and_invalid_input(self):
        for angle in (.1, 37, 89.9, 135, 270, -45, 810, 360 * 10**12 + 37):
            for actual, expected in zip(pcb._rotate(100, 20, angle), pcb._rotate(100, 20, angle % 360)):
                self.assertAlmostEqual(actual, expected)
        self.assertEqual(pcb._rotate(1, 0, 10**400), (0, 0))
        self.assertEqual(pcb._rotate(1, 0, math.nan), (0, 0))

    def test_nested_rings_and_degenerate_fill(self):
        rings = [[["R", 0, 40, 40, 40], ["CIRCLE", 20, 20, 10]], [["CIRCLE", 20, 20, 2]]]
        for kind in ("POUR", "POURED", "FILL"):
            with self.subTest(kind=kind):
                layout = self.layout(row(kind, "a", layerId=1, path=rings),
                                     row("FILL", "short", layerId=1, path=[0, 0, 5, 5]),
                                     row("FILL", "flat", layerId=1, path=[0, 0, 1, 1, 2, 2]),
                                     row("FILL", "cross", layerId=1, path=[0, 0, 5, 5, 0, 5, 5, 0]))
                traces = {t["id"]: t for t in layout["traces"]}
                self.assertEqual(set(traces), {"a", "cross"})
                self.assertEqual(len(traces["a"]["contours"]), 3)
                path = self.svg(layout).find(".//{*}path[@fill-rule='evenodd']")
                self.assertEqual(path.get("d").count("M "), 3)

    def test_malformed_pcb_types_and_empty_page(self):
        lib = (head("FOOTPRINT", "f") + row("META", title=123) +
               row("PAD", "a", defaultPad=["bad"], hole=True, width=10) +
               row("PAD", "b", defaultPad={"width": 10}) +
               head("DEVICE", "d") + row("META", attributes=["bad"]) +
               head("PCB", "empty") + row("PATH", "empty", path=[]))
        layout = self.layout(row("COMPONENT", "c", attrs=["x"], footprintUuid="f", designator=42),
                             row("COMPONENT", "z", attrs={"Footprint": ["f"]}),
                             row("POURED", "x", pourId=["a"], pourFill=1, layerId=1), library=lib)
        self.assertEqual(len(layout["pads"]), 2)
        self.assertEqual(layout["components"][0]["designator"], "42")
        self.svg(layout)

    def test_round_pads_near_corner(self):
        lib = head("FOOTPRINT", "f") + row("PAD", "a", layerId=1, defaultPad={"width": 40, "padType": "CIRCLE"})
        lib += row("PAD", "b", centerX=100, layerId=1, defaultPad={"width": 5})
        for delta, expected in ((40 / math.sqrt(2), 0), (30, 0), (15, 1)):
            layout = self.layout(row("COMPONENT", "R1", footprintUuid="f"),
                                 row("COMPONENT", "R2", footprintUuid="f", x=delta, y=delta), library=lib)
            self.assertEqual(pcb.check_pcb_layout(layout)["issue_counts"]["overlap"], expected)

    def test_rotated_silk_text_corner(self):
        for angle in (37, 135):
            layout = self.layout(row("PAD", "p", layerId=1, defaultPad={"width": 20}),
                                 row("STRING", "t", layerId=3, x=20, y=20 if angle == 37 else -20,
                                     text="ABCDEFGHIJKLMNO", fontSize=10, angle=-angle))
            self.assertFalse(pcb.check_pcb_layout(layout)["issues"])

    def test_placeholder_and_invalid_pad_coordinates(self):
        layout = self.layout(row("PAD", "kept", centerX=4, width=10),
                             '{"type":"PAD","id":"kept","ticket":9}|||\n',
                             row("PAD", "bad", centerX="NaN", width=10),
                             row("PAD", "huge", centerX=1e308, width=1e308),
                             row("STRING", "bad", layerId=3, x=0, y=0, text="long", fontSize=1e308))
        self.assertEqual([p["id"] for p in layout["pads"]], ["kept"])
        self.assertFalse(layout["silk_texts"])
        json.dumps(layout, allow_nan=False)

    def test_invalid_pcb_profile(self):
        (self.root / "p.eprj3").write_text("[]", encoding="utf-8")
        self.assertTrue(pcb.extract_pcb_layout(self.root)["warnings"])


class DiffCases(unittest.TestCase):
    def test_equivalent_values_and_real_changes(self):
        for des, specs in (("R1", ("10k", "10K", "10000", "10kΩ", "10kOhm", "10 k Ω")),
                           ("R2", ("4700", "4k7", "4K7 Ω")), ("R3", ("0.47", "R47")),
                           ("C1", ("0.1uF", "100nF", "100000pF", "0u1")),
                           ("C2", ("4u7", "4.7µF", "4700nF"))):
            for spec in specs[1:]:
                with self.subTest(spec=spec):
                    self.assertEqual(diff._passive_value(des, specs[0]), diff._passive_value(des, spec))
        for a, b in (("4K7", "47k"), ("4M7", "4m7"), ("4k7 1%", "4k7 5%")):
            self.assertNotEqual(diff._passive_value("R2", a), diff._passive_value("R2", b))

    def test_page_regroup_with_value_only_in_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.epru", Path(tmp) / "b.epru"
            units = [row("COMPONENT", u, designator=u, name="Dual") for u in ("U1.1", "U1.2", "U2A", "U2B")]
            a.write_text(head("SCH_PAGE", "a") + "".join(units) + row("COMPONENT", "r", designator="R1", name="4k7"),
                         encoding="utf-8")
            b.write_text(head("SCH_PAGE", "a") + "".join(units[::2]) + head("SCH_PAGE", "b") +
                         "".join(units[1::2]) + row("COMPONENT", "r", designator="R1", name="4700"), encoding="utf-8")
            self.assertFalse(diff.diff_projects(a, b, report_only=True)["has_semantic_changes"])

    def test_multisheet_mpn_and_movement(self):
        def revision(refs, moved, mpn):
            comps = {}
            for des in refs:
                attrs = {"Manufacturer Part": mpn} if des == "U1.2" else {"MPN": "S1"}
                comps[des] = dict(designator=des, name="Dual", attributes=attrs, x=moved, y=1)
            return {"components": comps, "nets": {}}

        refs = ["U1.1", "U1.2", "U2A", "U2B"]
        before, after = revision(refs, 0, "A1"), revision(reversed(refs), 10, "A2")
        changes = diff._diff_components(*(diff._aggregate_components_by_designator(t) for t in (before, after)))
        self.assertEqual([c["designator"] for c in changes], ["U1.2"])
        self.assertEqual(changes[0]["fields"]["mpn"], {"before": "A1", "after": "A2"})
        self.assertEqual(diff._count_movements(before, after, {"U1.2"}), 3)

    def test_multiunit_highlight_and_swapped_references(self):
        refs = ["U1.1", "U1.2"] + [f"U{i}A" for i in range(2, 102)]
        topo = {"components": {d: {"designator": d} for d in refs}, "nets": {}}
        snap = {"analysis": {}, "topology": topo}
        targets = diff._collect_highlight_targets(snap, [], [{"after_peers": ["U1.2.7"]}], [], [])
        self.assertEqual(targets["components"], ["U1.2"])
        old = {d: dict(c, lcsc_id=f"C{i}") for i, (d, c) in enumerate(topo["components"].items())}
        new = {d: dict(old[d], lcsc_id=old[refs[i-1]]["lcsc_id"]) for i, d in enumerate(refs)}
        first, last = (diff._aggregate_components_by_designator({"components": v}) for v in (old, new))
        self.assertEqual([c["designator"] for c in diff._diff_components(first, last)], sorted(refs))

    def test_pin_order_and_ambiguous_remap(self):
        def snap(numbers):
            pins = [dict(pin_num=n, pin_name="IO", net="SIG", role="GPIO") for n in numbers]
            return {"analysis": {"mcu": {"name": "CPU", "designator": "U1", "pins": pins}},
                    "topology": {"nets": {"SIG": {}}}}

        numbers = ["²", "01", "1", "9" * 5000]
        for after in (numbers, numbers[::-1]):
            _, pins, remaps = diff._diff_mcu_and_pins(snap(["2"]), snap(after))
            self.assertEqual([p["pin_num"] for p in pins], ["01", "1", "2", numbers[-1], "²"])
            self.assertEqual(remaps, [])
        for old, new in ((["3", "2"], ["4"]), (["1", "2"], ["4", "3"])):
            self.assertEqual(diff._diff_mcu_and_pins(snap(old), snap(new))[2], [])

    def test_diff_uses_mcu_error_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.epru"
            data = head("SYMBOL", "s") + "".join(row("PIN", str(i), x=i * 10, y=0) for i in range(16))
            data += head("SCH_PAGE", "p") + row("COMPONENT", "c", designator="U1",
                                                attrs={"CPU Core": "CPU", "Symbol": "s"})
            path.write_text(data, encoding="utf-8")
            result = diff.diff_projects(path, path, report_only=True)
            codes = {w["code"] for w in result["warnings"]}
            self.assertIn("MCU_UNCONNECTED_SUSPECT", codes)
            self.assertIn("PATCH_BLOCKED", codes)


def sheet(des, net, title="p"):
    return dict(title=title, components=[dict(id="c", designator=des, symbol_uuid="s")],
                embedded_symbols={"s": dict(pins=[dict(id="a", num="1", name="IO2", x=0, y=0)])},
                wire_segments=[dict(start_x=0, end_x=10, start_y=0, end_y=0, net=net)])


class NetworkCases(unittest.TestCase):
    def test_bus_tee_order_independent(self):
        main = dict(start_x=0, end_x=20, start_y=10, end_y=10, net="DATA")
        branch = dict(start_x=10, end_x=10, start_y=10, end_y=0)
        page = sheet("R1", "")
        page.update(wire_segments=[], bus_entries=[dict(start_x=10, start_y=0, end_x=0, end_y=0)])
        for segments in ([main, branch], [branch, main]):
            page["bus_segments"] = segments
            self.assertEqual([n["name"] for n in nets.extract_sheet_netlist(page)["nets"]], ["DATA"])

    def test_scoped_auto_name_does_not_short_explicit(self):
        page = sheet("R1", "", "")
        page["components"].append(dict(id="b", designator="R2", symbol_uuid="s", x=10))
        topo = nets.build_project_topology({"schematics": [page, sheet("R3", "s0:N$1")]})
        self.assertEqual(len(topo["nets"]), 2)
        self.assertFalse(topo["nets"]["s0:N$1"]["auto"])

    def test_cross_sheet_alias_without_local_pins(self):
        bridge = sheet("J1", "SENSE_A")
        bridge["components"] = []
        bridge["net_flag_nodes"] = [dict(x=10, y=0, net="SENSE_B")]
        topo = nets.build_project_topology({"schematics": [sheet("J1", "SENSE_A"), bridge, sheet("J2", "SENSE_B")]})
        self.assertEqual(len(topo["nets"]), 1)
        self.assertEqual(len(topo["nets"]["SENSE_B"]["pins"]), 2)

    def test_ground_supply_alias_conflict(self):
        page = sheet("J1", "VDD")
        page["net_flag_nodes"] = [dict(x=10, y=0, net="GND")]
        project = {"schematics": [page, sheet("J2", "VDD")]}
        issues = diag.run_schematic_diagnostics(project, nets.build_project_topology(project))["issues"]
        self.assertTrue(any(i["severity"] == "error" and {"VDD", "GND"} <= set(i["targets"]) for i in issues))

    def test_cross_sheet_component_conflicts(self):
        for key, left, right in (("lcsc_id", "C1", "C2"), ("footprint", "A", "B"),
                                 ("attributes", {"Manufacturer Part": "A"}, {"Manufacturer Part": "B"})):
            pages = [sheet("U1", "SIG"), sheet("U1", "SIG")]
            for page, part, val in zip(pages, ("A", "B"), (left, right)):
                page["embedded_symbols"]["s"].update(multipart=True, pins=[dict(part_id=p) for p in ("A", "B")])
                page["components"][0].update(part_id=part, **{key: val})
            issues = diag.run_schematic_diagnostics({"schematics": pages}, {})["issues"]
            self.assertTrue(any(i["severity"] == "error" and "U1" in i["targets"] for i in issues), key)
        pages = [sheet("U1", "SIG"), sheet("u1", "SIG")]
        issues = diag.run_schematic_diagnostics({"schematics": pages}, {})["issues"]
        self.assertIn("DUPLICATE_DESIGNATOR", {i["code"] for i in issues})

    def test_bad_unit_cannot_inherit_every_pin(self):
        page = sheet("U1", "SIG")
        page["components"][0]["part_id"] = "missing"
        sym = page["embedded_symbols"]["s"]
        sym.update(multipart=True, pins=[dict(x=0, y=0, num=n, part_id=n) for n in ("A", "B")])
        project = {"schematics": [page]}
        topo = nets.build_project_topology(project)
        self.assertFalse(topo["components"]["s0:c"]["pins"])
        self.assertTrue(any(i["severity"] == "error" for i in diag.run_schematic_diagnostics(project, topo)["issues"]))

    def test_invalid_coordinates_do_not_snap_to_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.epru"
            data = head("SYMBOL", "s") + row("PIN", "p", x=1e308, y=0)
            data += head("SCH_PAGE", "p") + row("COMPONENT", "a", x=1e308, attrs={"Symbol": "s"})
            data += row("COMPONENT", "b", x="NaN") + row("COMPONENT", "c", x=10**400)
            path.write_text(data, encoding="utf-8")
            res = review.analyze_project(path)
            self.assertTrue(res["parse_warnings"])
            self.assertEqual(res["component_count"], 0)
            json.dumps(res, allow_nan=False)

    def test_preview_scopes_by_page_not_title(self):
        project = {"schematics": [sheet("R1", "A"), sheet("R2", "B")]}
        preview = review._build_layout_preview(project, nets.build_project_topology(project), None)
        self.assertEqual([w["from_part"] for w in preview["wires"]], ["R1", "R2"])

    def test_pcb_conflicting_records_and_pin_sort(self):
        for num in ("1", "²", "2" * 5000):
            records = {n: dict(type="PAD_NET", id=["PAD_NET", "c", num, n], data={"padNet": n})
                       for n in ("SIG", "WRONG")}
            board = dict(components=[dict(id="c", designator="U1")], records=records)
            comp = dict(designator="U1", pins=[dict(pin_num=num, net="SIG")])
            result = review._check_pcb_net_consistency({"pcbs": [board]}, {"components": {"u": comp}})
            self.assertFalse(result["ok"])
            self.assertEqual(result["matched_pins"], 0)
            self.assertEqual(result["mismatch_count"], 1)
            records.pop("WRONG")
            comp["pins"].insert(0, dict(pin_num=num, net="WRONG"))
            self.assertFalse(review._check_pcb_net_consistency({"pcbs": [board]}, {"components": {"u": comp}})["ok"])


class SignalCases(unittest.TestCase):
    def test_dedicated_aliases_override_other_functions(self):
        for expected, cases in {
            "RESET_BOOT": [("PA1/RESET", "LED"), ("P0.1/RSTN", "I2C_SDA"), ("GPIO0/BOOT0", "KEY"),
                           ("IO5", "RESET_N"), ("PA0/MCLR", "LED1"), ("GPIO1", "BOOT_0")],
            "USB": [("PA11/USB_DM", "N$1"), ("IO6/SWDIO", "USB_D+"), ("IO2", "USB_FS_D-"),
                    ("GPIO3", "D+"), ("PA1/OSC_IN", "USB_DP"), ("IO5", "USB1_DP")],
            "SWD": [("PA1/I2C_SCL", "SWCLK"), ("PA13/SWDIO", "N$2"), ("GPIO4", "JTCK")],
            "CLOCK": [("GPIO4/SWDIO", "OSC_IN"), ("OSC_OUT/PA2", "N$1"), ("PA3/SPI", "XTAL1")],
            "POWER": [("VSSA_1", "N$1"), ("AVSS", "N$1"), ("GND2/IO2", "LED"), ("VDD-IO1", "N$1"),
                      ("GPIO3", "PVDD1"), ("GPIO3", "VSS_2"), ("GPIO3", "+1V2")],
        }.items():
            for pin, net in cases:
                with self.subTest(pin=pin, net=net):
                    role = rules._classify_signal_role(pin, net, [])
                    self.assertEqual(role, expected)
                    self.assertFalse(rules._is_software_gpio(pin, net, role))

    def test_low_active_and_supply_controls(self):
        self.assertEqual(rules._classify_signal_role("PA0/TIM1_CC1", "LED", []), "LED")
        for net, expected in (("nCS", "SPI"), ("FLASH_nCS", "SPI"), ("CS_N", "SPI"),
                              ("BURST", "GPIO"), ("VDDEN_N", "GPIO"), ("VBUSDET", "GPIO"),
                              ("VCC_PGOOD_N", "GPIO"), ("USB_VBUS_DETECT_N", "GPIO")):
            with self.subTest(net=net):
                self.assertEqual(rules._classify_signal_role("PA1", net, []), expected)
                self.assertTrue(rules._is_software_gpio("PA1", net, expected))
        self.assertEqual(rules._classify_signal_role("CMD", "CMD_MODE", []), "GPIO")

    def test_power_pin_type_and_hidden_alias(self):
        for pin_type, alias in (("Power", ""), ("Input", "USB_DP"), ("Input", "SWCLK")):
            page = sheet("U1", "A")
            page["embedded_symbols"]["s"]["pins"][0]["pin_type"] = pin_type
            if alias:
                page["wire_segments"].append(dict(page["wire_segments"][0], net=alias))
            topo = nets.build_project_topology({"schematics": [page]})
            pin, = mc.extract_mcu_pinmap(topo, "U1")["pins"]
            self.assertEqual(pin["net"], "A")
            self.assertFalse(pin["software_gpio"], (pin_type, alias))

    @staticmethod
    def chip(des, start=1, size=8, **kw):
        pins = [dict(pin_num=str(i), pin_name=f"IO{i}", net=None) for i in range(start, start + size)]
        return dict(id=des + str(start), designator=des, pins=pins, **kw)

    def test_auto_manual_candidate_agree_across_units(self):
        units = [self.chip("U1", size=4), self.chip("U1", start=5, size=4, name="CPU", footprint="Q",
                                              attributes={"CPU Core": "Core"})]
        topo = {"components": {c["id"]: c for c in units}, "nets": {}}
        candidate, = mc.list_mcu_candidates(topo)
        auto = mc.extract_mcu_pinmap(topo)
        manual = mc.extract_mcu_pinmap(topo, "u1")
        for item in (candidate, auto, manual):
            self.assertEqual((item["name"], item["footprint"], item["total_pins"]), ("CPU", "Q", 8))
        self.assertEqual(candidate["score"], mc._score_mcu_component(dict(auto, attributes={"CPU Core": "Core"})))

    def test_mcu_tie_break_and_manual_fallback(self):
        chips = [self.chip("U2"), self.chip("U1"), self.chip("J1", size=60, name="HEADER")]
        for order in (chips, chips[::-1]):
            topo = {"components": {c["id"]: c for c in order}}
            self.assertEqual(mc.list_mcu_candidates(topo)[0]["designator"], "U1")
            self.assertEqual(mc.extract_mcu_pinmap(topo)["designator"], "U1")
            self.assertEqual(mc.extract_mcu_pinmap(topo, "J1")["total_pins"], 60)

    def test_passive_connector_not_mcu(self):
        connector = self.chip("J1", name="ESP32 HEADER")
        passive = self.chip("RN1", attributes={"CPU Core": ""})
        for comp in (connector, passive):
            self.assertIsNone(mc.extract_mcu_pinmap({"components": {"p": comp}}))

    def test_dirty_pin_numbers(self):
        comp = self.chip("U1")
        for i, number in enumerate(("²", "7" * 5000, "01")):
            comp["pins"][i]["pin_num"] = number
        pinmap = mc.extract_mcu_pinmap({"components": {"u": comp}})
        self.assertEqual(pinmap["pins"][-1]["pin_num"], "²")

    def test_reverse_led_has_no_active_hint(self):
        for rail, names in (("GND", ("K", "A")), ("VDD", ("A", "K"))):
            led = dict(id="d", designator="LED1", pins=[
                dict(pin_num="1", pin_name=names[0], net="LED"), dict(pin_num="2", pin_name=names[1], net=rail)])
            member = dict(comp_id="d", pin_num="1", pin_name=names[0])
            topo = {"nets": {"LED": {"pins": [member]}}, "components": {"d": led}}
            _, hints = polarity._analyze_pin_polarity({}, "LED", "LED", set(), topo, {})
            self.assertFalse({"active_low", "active_high"} & set(hints))

    def test_resistance_prefix_and_overflow(self):
        self.assertAlmostEqual(polarity._parse_resistance_ohms("5m1"), .0051)
        self.assertEqual(polarity._parse_resistance_ohms("5M1"), 5100000)
        self.assertIsNone(polarity._parse_resistance_ohms("9" * 400))

    def test_real_and_dnp_capacitors_agree_with_summary(self):
        for dnp in (False, True):
            cap = dict(designator="C1", name="100 nF", attributes={"DNP": dnp},
                       pins=[{"net": "VDD"}, {"net": "GND"}])
            rail = {"name": "VDD", "pins": [{"designator": "C1"}] * 10}
            topo = {"nets": {"VDD": rail}, "components": {"c": cap}}
            summary = review._build_review_summaries(topo, None)["power_summary"]
            self.assertEqual(summary["decoupling_capacitors"]["count"], int(not dnp))
            codes = {i["code"] for i in diag.run_schematic_diagnostics({}, topo)["issues"]}
            self.assertEqual("POWER_RAIL_NO_DECOUPLING" in codes, dnp)

    def test_unconnected_supply_and_dedicated_boot(self):
        for name, net in (("VDD/IO2", None), ("GND/PA0", None), ("VEE", "N$1"), ("BOOT1", "N$1"),
                          ("BOOT1", None), ("SWCLK/PA14", "CLK"), ("PA0", "USB_D-")):
            with self.subTest(name=name, net=net):
                role = rules._classify_signal_role(name, net, [])
                self.assertFalse(rules._is_software_gpio(name, net, role))
        self.assertTrue(rules._is_software_gpio("PB2/BOOT1", "BOOT1", rules._classify_signal_role("PB2/BOOT1", "BOOT1", [])))
        self.assertTrue(rules._is_software_gpio("IO2", "LCD_RESET_N", rules._classify_signal_role("IO2", "LCD_RESET_N", [])))

    def test_divider_does_not_decide_led_polarity_by_order(self):
        comps = {des: dict(id=des, designator=des, pins=[dict(pin_num="1", net="MID"), dict(pin_num="2", net=rail)])
                 for des, rail in (("R1", "VDD"), ("R2", "GND"))}
        for order in (["R1", "R2"], ["R2", "R1"]):
            members = [dict(comp_id=d, pin_num="1") for d in order]
            topo = {"components": comps, "nets": {"MID": {"pins": members}}}
            self.assertEqual(polarity._resolve_two_hop_termination("MID", set(), topo)[0], "OTHER")

    def test_multipart_pin_conflict_without_pcb(self):
        pages = [sheet("U1", "TX"), sheet("U1", "RX")]
        for i, page in enumerate(pages):
            page["components"][0]["part_id"] = str(i)
            page["embedded_symbols"]["s"] = dict(multipart=True, pins=[
                dict(id=n, num="1", x=0, y=0, part_id=n) for n in ("0", "1")])
        project = {"schematics": pages}
        for value, expected in (("RX", True), ("TX", False)):
            pages[1]["wire_segments"][0]["net"] = value
            issues = diag.run_schematic_diagnostics(project, nets.build_project_topology(project))["issues"]
            self.assertEqual(any(i["severity"] == "error" for i in issues), expected)
