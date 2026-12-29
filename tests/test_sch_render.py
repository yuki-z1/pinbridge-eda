"""Schematic SVG regression tests using only synthetic V3/V4 log containers."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from pinbridge_eda.cli import main
from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.mcp_server import handle_rpc_request
from pinbridge_eda.sch_render import (
    cleanup_sch_view_sessions, inspect_and_render_schematic, render_sch_for_web_session, resolve_sch_svg_file,
)
from pinbridge_eda.web.server import create_server
from pinbridge_eda.web.services.analysis_pcb import run_layout_check

SVG = "{http://www.w3.org/2000/svg}"


def layer(root, name):
    return root.find(f".//{SVG}g[@class='{name}']")


def line_coords(line):
    return tuple(float(line.get(k)) for k in ("x1", "y1", "x2", "y2"))


def points(node):
    return [tuple(map(float, p.split(","))) for p in node.get("points").split()]


def rpc(method, **params):
    return handle_rpc_request(dict(jsonrpc="2.0", id=1, method=method, params=params))


class SchematicRenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(cleanup_sch_view_sessions)
        self.base = Path(tmp.name)
        self.project = self.base / "design"
        self.out = self.base / "svg"
        self.index = self.project / "design.eprj3"
        self.file = self.project / "sch" / "Main" / "all.esch2"
        self.file.parent.mkdir(parents=True)
        self.index.write_text("{}", encoding="utf-8")
        self.rows = []

    def add(self, kind, key_id=None, ticket=None, **data):
        n = len(self.rows) + 1
        outer = dict(type=kind, id=key_id or str(n), ticket=ticket or n)
        self.rows.append(json.dumps(outer) + "||" + json.dumps(data) + "|")

    def attr(self, parent, key, value, **placement):
        self.add("ATTR", parentId=parent, key=key, value=value, **placement)

    def symbol(self, uid="ic", kind=2, **canvas):
        self.add("DOCHEAD", docType="SYMBOL", uuid=uid)
        self.add("META", title=uid, docType=kind)
        self.add("CANVAS", **canvas)

    def pin(self, **geometry):
        self.add("PIN", "p", **geometry)
        self.attr("p", "Pin Name", "DATA")
        self.attr("p", "Pin Number", "17")

    def page(self, uid="page", title="接口", axis=None):
        self.add("DOCHEAD", docType="SCH_PAGE", uuid=uid)
        self.add("META", title=title)
        if axis:
            self.add("CANVAS", yAxisDirection=axis)

    def part(self, ref="U1", x=100, y=60, **opts):
        self.add("COMPONENT", ref, x=x, y=y, designator=ref, attrs={"Symbol": "ic"}, **opts)

    def port(self, name, x=50, y=50, symbol="port", **opts):
        self.add("COMPONENT", name, x=x, y=y, attrs={"Symbol": symbol, "Global Net Name": name}, **opts)

    def write(self):
        self.file.write_text("\n".join(self.rows) + "\n", encoding="utf-8")

    def render(self, **opts):
        self.write()
        result = inspect_and_render_schematic(self.index, self.out, **opts)
        return result, ET.parse(result["overview_svg"]).getroot()

    def test_single_sheet_and_layers(self):
        self.symbol()
        self.add("RECT", dotX1=-10, dotY1=-8, dotX2=10, dotY2=8)
        self.pin(x=-20, y=0, length=10, rotation=0)
        self.page()
        self.part()
        self.attr("U1", "Name", "Demo")
        self.add("WIRE", "net")
        self.add("LINE", lineGroup="net", startX=40, startY=60, endX=80, endY=60)
        self.add("TEXT", text="输入 & 输出", x=3, y=5)
        result, root = self.render(explicit_supports_vision=True)
        self.assertEqual(root.tag, SVG+"svg")
        self.assertEqual(Path(result["overview_svg"]), self.out / "sch_overview_p1.svg")
        self.assertTrue(result["ok"] and result["has_schematics"])
        self.assertEqual(result["sheet_count"], 1)
        self.assertFalse(result["visual_review_executed"])
        self.assertEqual(result["visual_review_status"], "not_executed")
        self.assertIs(result["visual_review"]["supports_vision"], True)
        stats = result["sheets"][0]["stats"]
        self.assertEqual((stats["components"], stats["pins"], stats["wires"]), (1, 1, 1))
        self.assertEqual([g.get("class") for g in root.find(SVG+"svg").findall(SVG+"g")],
                         ["notes", "bodies", "pins", "wires", "ports", "labels", "issues"])
        self.assertTrue({"U1", "Demo", "输入 & 输出", "DATA", "17"} <= set(root.itertext()))
        body = layer(root, "bodies")[0]
        self.assertEqual((body.get("fill"), body.get("fill-opacity"), body.get("stroke")),
                         ("#fef9c3", "0.72", "#7f1d1d"))
        self.assertEqual(line_coords(layer(root, "pins")[0]), (80, 60, 90, 60))
        self.assertEqual(line_coords(layer(root, "wires")[0]), (40, 60, 80, 60))

    def test_shared_library_same_titles_deleted_page_and_tickets(self):
        self.symbol()
        self.add("RECT", "body", ticket=45, x=-5, y=-4, width=10, height=8)
        self.add("RECT", "body", ticket=3, x=99, y=99, width=10, height=8)
        self.page("first")
        self.part()
        self.page("old")
        self.add("DELETE_DOC")
        self.page("second")
        self.part("U2", x=200)
        result, _ = self.render()
        self.assertEqual(result["sheet_count"], 2)
        for n, sheet in enumerate(result["sheets"], start=1):
            self.assertEqual((sheet["sheet_index"], sheet["page_number"], sheet["title"]), (n-1, n, "接口"))
            self.assertEqual(Path(sheet["overview_svg"]).name, f"sch_overview_p{n}.svg")
            root = ET.parse(sheet["overview_svg"]).getroot()
            self.assertEqual(list(layer(root, "labels").itertext())[0], f"U{n}")
            self.assertEqual(points(layer(root, "bodies")[0])[0], (100*n-5, 56))

    def test_origin_rotation_and_mirror_before_rotation(self):
        self.symbol(originX=30, originY=20)
        self.pin(x=40, y=25, length=10, rotation=90)
        self.page(axis="down")
        self.part(rotation=90)
        self.part("U2", 200, rotation=180)
        self.part("U3", 300, rotation=270)
        self.part("U4", 400, rotation=90, isMirror=True)
        self.part("U5", 500, rotation=90, yAxisDirection="up")
        _, root = self.render()
        lines = layer(root, "pins").findall(SVG+"line")
        self.assertEqual([line_coords(line) for line in lines],
                         [(105, 50, 95, 50), (190, 55, 190, 65), (295, 70, 305, 70),
                          (405, 70, 395, 70), (495, 70, 505, 70)])

    def test_port_direction_and_fill(self):
        self.symbol("port", 19)
        self.page()
        self.port("A")
        self.port("B", 100, rotation=180)
        self.port("C", 150, isMirror=True)
        self.port("D", 200, rotation=90)
        _, root = self.render()
        ports = layer(root, "ports").findall(SVG+"polygon")
        self.assertEqual([points(p)[2] for p in ports], [(66, 50), (84, 50), (134, 50), (200, 34)])
        self.assertTrue(all(p.get("fill") == "#dbeafe" and p.get("fill-opacity") == "0.85" for p in ports))
        self.assertEqual(list(layer(root, "ports").itertext()), ["A", "B", "C", "D"])

    def test_embedded_flag_geometry_and_positioned_net(self):
        self.symbol("port", 19, originX=5, originY=5, yAxisDirection="up")
        self.add("POLY", points=[5, 5, 10, 8, 14, 5, 10, 2], closed=True)
        self.page(axis="up")
        self.add("COMPONENT", "flag", x=80, y=60, rotation=90, isMirror=True, symbol_uuid="port")
        self.attr("flag", "Global Net Name", "BUS", x=82, y=36, rotation=90)
        _, root = self.render()
        polygon, label = layer(root, "ports")
        self.assertEqual(points(polygon)[:3], [(80, -60), (77, -55), (80, -51)])
        self.assertEqual((label.text, float(label.get("x")), float(label.get("y"))), ("BUS", 82, -36))
        self.assertTrue(label.get("transform").startswith("rotate(-90"))

    def test_ground_and_supply_page_projection(self):
        self.symbol("power", 18)
        for uid, axis in (("up", "up"), ("down", "down"), ("implicit", None)):
            self.page(uid, axis=axis)
            self.port("GND", symbol="power")
            self.port("VCC", 100, symbol="power")
            self.add("WIRE", yAxisDirection="up")
        result, _ = self.render()
        for sheet, y in zip(result["sheets"], (-50, 50, -50), strict=True):
            root = ET.parse(sheet["overview_svg"]).getroot()
            lines = layer(root, "ports").findall(SVG+"line")
            self.assertEqual(len(lines), 6)
            self.assertEqual(line_coords(lines[0]), (50, y, 50, y+10))
            self.assertEqual(line_coords(lines[4]), (100, y, 100, y-10))
            self.assertTrue(all(line.get("stroke") == "#ea580c" for line in lines))

    def test_fallback_body_pin_and_empty_symbol(self):
        self.symbol(yAxisDirection="up")
        self.pin(x=-20, y=0, length=10, rotation=90)
        self.page()
        self.part()
        self.add("COMPONENT", "other", x=200, y=60, designator="X1")
        _, root = self.render()
        self.assertEqual(line_coords(layer(root, "pins")[0]), (80, 60, 80, 70))
        self.assertIn((80, 70), points(layer(root, "bodies")[0]))
        self.assertEqual(points(layer(root, "bodies")[1])[::2], [(180, 48), (220, 72), (180, 48)])

    def test_real_primitives_and_split_parts(self):
        self.symbol()
        self.add("RECT", x=1, y=2, width=10, height=5)
        self.add("POLY", points=[0, 0, 5, 0, 0, 5], closed=True)
        self.add("POLYGON", points=[dict(x=0, y=0), dict(x=10, y=0), dict(x=0, y=10)])
        self.add("LINE", x1=5, y1=3, x2=9, y2=3)
        self.add("CIRCLE", cx=0, cy=0, r=5)
        self.add("CIRCLE", x=0, y=0, radius=3)
        self.add("ELLIPSE", centerX=3, centerY=0, rx=8, ry=5)
        self.add("ARC", startX=-10, startY=0, endX=10, endY=0, sweepAngle=180)
        self.add("ARC", cx=0, cy=0, r=10, startAngle=90, endAngle=180)
        self.add("PATH", path=["M", 4, 2, "L", 0, 2, "L", 1, 5, "Z"])
        self.add("LINE", x1=0, y1=0, x2=999, y2=999, partId="other")
        self.page()
        self.part(partId="main")
        _, root = self.render()
        body = layer(root, "bodies")
        self.assertEqual(len(body), 10)
        self.assertEqual([points(shape)[0] for shape in body.findall(SVG+"polygon")],
                         [(101, 62), (100, 60), (100, 60), (105, 60), (103, 60), (111, 60), (104, 62)])
        self.assertEqual(line_coords(body.find(SVG+"line")), (105, 63, 109, 63))
        arcs = body.findall(SVG+"polyline")
        self.assertEqual([points(a)[-1] for a in arcs], [(110, 60), (90, 60)])
        self.assertTrue(all(len(points(a)) > 3 for a in arcs))

    def test_device_resolution_and_positioned_attributes(self):
        self.symbol()
        self.add("LINE", startX=2, startY=1, endX=5, endY=1)
        self.add("DOCHEAD", docType="DEVICE", uuid="device")
        self.add("META", attributes={"Symbol": "ic"})
        self.page(axis="up")
        self.add("COMPONENT", "c", x=40, y=50)
        self.attr("c", "Device", "device")
        self.attr("c", "Designator", "U7", x=8, y=23, rotation=90)
        self.attr("c", "Name", "Main", x=5, y=10)
        self.attr("c", "Value", "Custom", x=5, y=5)
        self.attr("w", "_NETLABEL_", "DBG", x=15, y=15)
        self.add("STRING", x=10, y=5, string="note")
        self.add("RECT", x=0, y=0, width=10, height=10)
        self.add("POLY", points=[-1, -2, -3, -4])
        _, root = self.render()
        self.assertEqual(line_coords(layer(root, "bodies")[0]), (42, -51, 45, -51))
        labels = {node.text: node for node in layer(root, "labels")}
        self.assertEqual(set(labels), {"U7", "Main", "Custom", "DBG"})
        self.assertEqual(float(labels["U7"].get("y")), -23)
        self.assertTrue(labels["U7"].get("transform").startswith("rotate(-90"))
        self.assertEqual(len(layer(root, "notes")), 3)

    def test_wire_junctions_t_branch_bus_and_nc(self):
        self.symbol()
        self.pin(x=0, y=0, length=5)
        self.page()
        self.part()
        self.add("WIRE", points=[0, 0, 40, 0, 40, 20])
        self.add("LINE", x1=20, y1=0, x2=20, y2=20)
        self.add("LINE", x1=40, y1=0, x2=50, y2=0)
        self.add("LINE", x1=5, y1=-10, x2=5, y2=10)
        self.add("BUS", "bus")
        self.add("LINE", lineGroup="bus", startX=5, startY=8, endX=12, endY=8)
        self.add("BUSENTRY", x=12, y=8, dx=2, dy=2)
        self.add("NO_CONNECT", x=10, y=30)
        self.attr("U1-p", "NO_CONNECT", True)
        result, root = self.render()
        wires = layer(root, "wires")
        dots = {(float(c.get("cx")), float(c.get("cy"))) for c in wires.findall(SVG+"circle")}
        self.assertEqual(dots, {(20, 0), (40, 0)})
        self.assertEqual(len([c for c in wires if c.get("stroke") == "#1d4ed8"]), 2)
        self.assertEqual(len([c for c in wires if c.get("stroke") == "#dc2626"]), 4)
        self.assertEqual(result["sheets"][0]["stats"]["junctions"], 2)

    def test_frame_axis_and_outside_crop(self):
        self.symbol("Drawing-Symbol_A4", 20)
        self.page()
        self.add("COMPONENT", "frame", x=0, y=0, yAxisDirection="up", attrs={"Symbol": "Drawing-Symbol_A4"})
        self.part(x=1200, y=400)
        result, root = self.render()
        self.assertEqual(result["sheets"][0]["frame_bounds"]["label"], "A4")
        self.assertEqual(result["issue_counts"], {"total": 1, "overlap": 0, "label_overlap": 0, "out_of_frame": 1, "title_block": 0})
        self.assertIn("Y=0", set(root.itertext()))
        self.assertIn("FRAME: A4", " ".join(root.itertext()))
        frame = root.find(f".//{SVG}rect[@stroke='#dc2626']")
        self.assertEqual(float(frame.get("y")), -825)
        issue = layer(root, "issues")[0]
        self.assertEqual((issue.get("data-code"), issue[0].get("stroke")), ("SCH_OUT_OF_FRAME", "#f97316"))
        self.assertIn("#1", set(issue.itertext()))
        self.assertEqual(Path(result["crops"][0]["path"]).name, "crop_sch_1_frame.svg")
        self.assertLess(result["crops"][0]["bbox"]["y2"], 0)

    def test_overlap_zoom_and_global_limit(self):
        self.page()
        self.port("A")
        self.port("B", 55)
        self.part(x=520)
        self.page("next")
        self.port("C")
        self.port("D", 56)
        result, root = self.render(max_crops=1)
        self.assertEqual(result["total_issue_count"], 2)
        self.assertEqual(result["cropped_count"], 1)
        crop, = result["crops"]
        path = self.out / "crop_sch_1_overlap.svg"
        self.assertEqual(Path(crop["path"]), path)
        self.assertEqual(len(list(self.out.glob("crop*.svg"))), 1)
        detail = ET.parse(path).getroot()
        self.assertLess(float(detail.get("viewBox").split()[2]), float(root.get("viewBox").split()[2]))
        marker = layer(detail, "issues")[0]
        self.assertEqual(marker.get("data-code"), "SCH_SYMBOL_OVERLAP")
        self.assertEqual(marker[0].get("stroke"), "#ef4444")
        self.assertTrue(marker[0].get("stroke-dasharray"))
        self.assertEqual([s["issue_count"] for s in result["sheets"]], [1, 1])

    def test_archives_hide_unpack_paths(self):
        self.symbol()
        self.pin(x=20, y=0, rotation=180, length=10)
        self.page()
        self.part()
        stream = self.base / "export.epru"
        stream.write_text("\n".join(self.rows), encoding="utf-8")
        package = self.base / "export.epro2"
        with zipfile.ZipFile(package, "w") as z:
            z.write(stream, stream.name)
        for source in (stream, package):
            with self.subTest(ext=source.suffix):
                result = inspect_and_render_schematic(source, self.out / source.stem)
                svg = Path(result["overview_svg"]).read_text(encoding="utf-8")
                self.assertNotIn("pinbridge_epro2_", str(result)+svg)
                self.assertIn("DATA", svg)
                self.assertEqual(result["sheet_count"], 1)

    def test_default_and_zero_crop_limits_keep_all_findings(self):
        self.page()
        for n in range(4):
            self.port(f"N{n}", 20+n)
        result, root = self.render()
        self.assertEqual(result["issue_counts"]["overlap"], 6)
        self.assertEqual([c["index"] for c in result["crops"]], [1, 2, 3, 4])
        self.assertEqual(len(layer(root, "issues")), 6)
        target = self.base / "overview"
        plain = inspect_and_render_schematic(self.project, target, max_crops=0)
        self.assertEqual(plain["issues"], result["issues"])
        self.assertEqual(plain["crops"], [])
        self.assertEqual(list(target.iterdir()), [target / "sch_overview_p1.svg"])
        self.assertEqual(render_sch_for_web_session(self.project)["cropped_count"], 6)
        limited = render_sch_for_web_session(self.project, max_crops=1, explicit_supports_vision=True)
        self.assertEqual(limited["cropped_count"], 1)
        self.assertIs(limited["visual_review"]["supports_vision"], True)

    def test_board_select_and_read_only_summary(self):
        profile = {"boards": {"a": {"title": "Alpha"}, "b": {"title": "Beta"}},
                   "schematics": {"s1": {"board": "a", "name": "Main"}, "s2": {"board": "b", "name": "Aux"}}}
        self.index.write_text(json.dumps({"profile": profile}), encoding="utf-8")
        self.page("first", "Main page")
        self.part()
        self.write()
        self.rows.clear()
        self.file = self.project / "sch" / "Aux" / "one.esch2"
        self.file.parent.mkdir()
        self.page("second", "Aux page")
        self.part("U2")
        self.write()
        result = inspect_and_render_schematic(self.project, board="Beta")
        self.assertEqual([s["title"] for s in result["sheets"]], ["Aux page"])
        self.assertIsNone(result["overview_svg"])
        self.assertFalse(list(self.project.rglob("*.svg")))
        with self.assertRaises(ValueError):
            inspect_and_render_schematic(self.project, board="unknown")

    def test_orphan_index_and_missing_schematics(self):
        for path in (self.index, self.project):
            result = inspect_and_render_schematic(path, self.out)
            self.assertTrue(result["ok"])
            self.assertFalse(result["has_schematics"])
            self.assertEqual((result["sheet_count"], result["sheets"]), (0, []))
            self.assertEqual(result["visual_review_status"], "skipped")
            self.assertIsNone(result["overview_svg"])
            self.assertTrue(result["warnings"])
            self.assertFalse(self.out.exists())
        self.assertIsNone(run_layout_check(str(self.project))["sch_view"]["overview_url"])

    def test_invalid_numeric_geometry_is_ignored(self):
        self.symbol()
        self.add("CIRCLE", x=0, y=0, radius="Infinity")
        self.add("PIN", x="NaN", y=5)
        self.add("PATH", path=[0, 0, 1e90, 10])
        self.page()
        self.part()
        for idx, bad in enumerate((1e15, float("nan"), float("inf"), "NaN", "-Infinity", "1e200")):
            self.part(f"BAD{idx}", x=bad)
            self.add("LINE", x1=bad, y1=7, x2=5, y2=9)
            self.add("TEXT", x=1, y=bad, text="BAD")
        result, root = self.render()
        svg = Path(result["overview_svg"]).read_text(encoding="utf-8")
        self.assertNotRegex(svg, r"(?i)\b(?:NaN|Infinity)\b|BAD")
        self.assertEqual(len(layer(root, "bodies")), 1)
        self.assertLess(float(root.get("viewBox").split()[2]), 500)
        self.assertEqual(result["sheets"][0]["stats"]["components"], 1)
        self.assertEqual(len(layer(root, "wires")), 0)
        json.dumps(result, allow_nan=False)

    def test_xml_only_no_active_content(self):
        payload = '<script>x</script><foreignObject onload="X" href="foo" src="bar">url(a)\x01safe & text'
        self.page(title=payload)
        self.port(payload)
        self.add("TEXT", x=0, y=0, text=payload)
        result, root = self.render()
        svg = Path(result["overview_svg"]).read_text(encoding="utf-8")
        self.assertNotRegex(svg, r"(?i)<script|foreignObject|\bon\w+\s*=|href\s*=|src\s*=|url\s*\(|\x01")
        self.assertIn("safe & text", " ".join(root.itertext()))
        self.assertTrue(all(n.tag.startswith(SVG) for n in root.iter()))

    def test_preflight_hardlinks_before_any_write(self):
        self.page()
        self.port("A")
        self.port("B", 54)
        self.page("other")
        self.part()
        self.write()
        self.out.mkdir()
        for name in ("crop_sch_1_overlap.svg", "sch_overview_p2.svg", "sch_overview_p1.svg"):
            target = self.out / name
            os.link(self.index, target)
            with self.assertRaises(PermissionError):
                inspect_and_render_schematic(self.project, self.out)
            self.assertEqual(self.index.read_text(encoding="utf-8"), "{}")
            self.assertEqual(list(self.out.iterdir()), [target])
            target.unlink()

    def test_symlink_or_junction_guard(self):
        self.page()
        self.part()
        self.write()
        self.out.mkdir()
        dest = self.out / "sch_overview_p1.svg"
        try:
            dest.symlink_to(self.index)
        except OSError:
            if os.name != "nt":
                raise
            # NTFS junctions can be created without the symbolic link privilege.
            import _winapi
            junction = self.base / "junction"
            _winapi.CreateJunction(str(self.out), str(junction))
            try:
                with self.assertRaises(PermissionError):
                    inspect_and_render_schematic(self.project, junction / "child")
                self.assertFalse((self.out / "child").exists())
            finally:
                junction.rmdir()
        else:
            with self.assertRaises(PermissionError):
                inspect_and_render_schematic(self.project, self.out)
        self.assertEqual(self.index.read_text(encoding="utf-8"), "{}")

    def test_cli_view_aliases_and_analyze_opt_in(self):
        self.page()
        self.part()
        self.write()

        def cli(*argv):
            stream = io.StringIO()
            with redirect_stdout(stream):
                self.assertEqual(main([*argv, "--json"]), 0)
            return json.loads(stream.getvalue())

        for project, flag in (([str(self.index)], "--out"), (["--project", str(self.project)], "--out-dir")):
            result = cli("sch-view", *project, flag, str(self.out), "--provider", "local", "--model", "offline")
            self.assertTrue(Path(result["overview_svg"]).is_file())
            self.assertEqual(result["visual_review"]["model"], "offline")
        self.assertNotIn("sch_view", cli("analyze", str(self.project), "--compact"))
        for mode in ("--compact", "--review"):
            result = cli("analyze", str(self.project), mode, "--sch-view-dir", str(self.out))
            self.assertEqual(result["sch_view"]["sheet_count"], 1)

    def test_mcp_unchanged_counts_isolation_and_link_errors(self):
        self.page()
        self.part()
        self.write()
        tools = rpc("tools/list")["result"]["tools"]
        self.assertEqual(len(tools), 6)
        self.assertEqual(len(rpc("prompts/list")["result"]["prompts"]), 3)
        schema = next(t["inputSchema"] for t in tools if t["name"] == "pinbridge_analyze")
        self.assertEqual(schema["properties"]["sch_view_dir"]["type"], "string")

        def analyze(directory):
            args = dict(project_path=str(self.index), mode="compact", sch_view_dir=str(directory))
            return rpc("tools/call", name="pinbridge_analyze", arguments=args)

        result = json.loads(analyze(self.out)["result"]["content"][0]["text"])
        target = Path(result["sch_view"]["overview_svg"])
        self.assertTrue(target.is_file())
        target.unlink()
        os.link(self.index, target)
        forbidden = self.project / "forbidden"
        for directory in (forbidden, self.out):
            error = analyze(directory)["error"]
            self.assertEqual(error["code"], -32602)
            self.assertEqual(error["data"]["code"], "READONLY_PROJECT_GUARD_VIOLATION")
        self.assertFalse(forbidden.exists())

    def test_web_layout_existing_items_urls_and_http_guards(self):
        self.page()
        self.port("BUS_A")
        self.port("BUS_B", 54)
        self.write()
        response = run_layout_check(str(self.project), kind="sch")
        item, = response["items"]
        self.assertEqual(item["id"], "sch_overlap")
        view = response["sch_view"]
        self.assertEqual(item["crop_image_url"], view["crops"][0]["url"])
        self.assertIsNone(item["crop_svg"])
        self.assertIsNotNone(item["crop_region"])
        self.assertNotIn("pinbridge_sch_", str(view))
        self.assertNotIn(str(self.base), str(view))
        self.assertNotIn("overview_svg", view)
        self.assertNotIn("path", view["crops"][0])
        self.assertEqual(view["sheets"][0]["overview_url"], view["overview_url"])
        token = view["session_token"]
        self.assertRegex(token, r"^[A-Za-z0-9_-]{24}$")
        prefix = f"/api/sch-svg/{token}/"
        self.assertEqual(view["overview_url"], prefix+"sch_overview_p1.svg")
        path, _ = resolve_sch_svg_file(token, "sch_overview_p1.svg")
        with create_server("127.0.0.1", 0) as server:
            server.timeout = 3

            def get(url):
                connection = HTTPConnection(*server.server_address, timeout=3)
                try:
                    connection.request("GET", url)
                    server.handle_request()
                    with connection.getresponse() as resp:
                        return resp.status, resp.headers, resp.read()
                finally:
                    connection.close()

            for url in (view["overview_url"], view["crops"][0]["url"]):
                status, headers, body = get(url)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), "image/svg+xml")
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertIn("sandbox", headers["Content-Security-Policy"])
                self.assertEqual(ET.fromstring(body).tag, SVG+"svg")
            for name in ("../index", "a\\b", "%2E%2e%2f", "%252e", "%00", "a/b"):
                self.assertEqual(get(prefix+name)[0], 400)
            self.assertEqual(get(prefix+"crop_sch_99_frame.svg")[0], 403)
            self.assertEqual(get("/api/sch-svg/bad/sch_overview_p1.svg")[0], 404)
        self.assertFalse(path.parent.exists())

    def test_session_eviction_and_tampering(self):
        self.page()
        self.part()
        self.write()
        parsed = parse_eprj3_project(self.project)
        first = render_sch_for_web_session(self.project, parsed)
        token = first["session_token"]
        path, name = resolve_sch_svg_file(token, "sch_overview_p1.svg")
        other = path.parent / "sch_overview_p2.svg"
        other.write_text("unknown", encoding="utf-8")
        with self.assertRaises(PermissionError):
            resolve_sch_svg_file(token, other.name)
        path.unlink()
        os.link(self.index, path)
        with self.assertRaises(PermissionError):
            resolve_sch_svg_file(token, name)
        for _ in range(8):
            last = render_sch_for_web_session(self.project, parsed)
        with self.assertRaises(FileNotFoundError):
            resolve_sch_svg_file(token, name)
        self.assertFalse(path.parent.exists())
        self.assertTrue(resolve_sch_svg_file(last["session_token"], name)[0].is_file())

    def test_web_rendering_error_keeps_coordinate_result(self):
        self.page()
        self.part()
        self.write()
        with patch("pinbridge_eda.web.services.analysis_pcb.render_sch_for_web_session",
                   side_effect=OSError(str(self.out))):
            response = run_layout_check(str(self.project), "sch")
        self.assertTrue(response["ok"])
        self.assertTrue(response["items"])
        self.assertFalse(response["sch_view"]["ok"])
        self.assertNotIn(str(self.out), str(response))


if __name__ == "__main__":
    unittest.main()
