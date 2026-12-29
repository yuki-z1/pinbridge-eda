"""Offline HTML sign-off report contracts."""
import hashlib
import json
import re
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.convergence import _workspace
from pinbridge_eda.html_report import _inline_svg, build_html_report, write_html_report
from pinbridge_eda.topology_engine import analyze_project

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NORMAL = EXAMPLES / "01_normal_stm32_board"
BOARD = EXAMPLES / "04_pcb_layout_demo"


class HtmlReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.normal = build_html_report(NORMAL)
        cls.board = build_html_report(BOARD)

    def test_check_badges_and_gate(self):
        self.assertTrue(self.normal["all_requested_checks_passed"])
        self.assertFalse(self.board["all_requested_checks_passed"])
        self.assertEqual(self.board["check_statuses"]["pcb_deep_check"], "FAIL")
        for r in (self.normal, self.board):
            html = r["html"]
            for state in ("PASS", "FAIL", "SKIPPED", "UNAVAILABLE", "UNKNOWN"):
                self.assertIn(".checks ." + state, html)
            self.assertIn('class="badge SKIPPED">视觉复核 · SKIPPED', html)
            self.assertEqual(html.count('class="badge '), 6)
            self.assertNotIn("全部检查通过", html)
            self.assertNotIn("全部通过", html)

    def test_schematic_only(self):
        result = self.normal
        self.assertTrue(result["ok"])
        self.assertFalse(result["has_pcb"])
        self.assertFalse(result["visual_review_executed"])
        self.assertEqual(result["sheet_count"], 1)
        self.assertEqual((result["component_count"], result["net_count"]), (21, 18))
        self.assertEqual(result["status"], "pass")
        html = result["html"]
        for token in ("无 PCB（纯原理图工程，已跳过 PCB 检查）", "当前静态规则下 0 项问题",
                      "打印 / 导出 PDF", "ready_for_firmware = true", "stm32f1",
                      "STM32F103C8T6", "pb-pinout-svg", 'data-filter="pins"', 'id="pins"',
                      "BOM 器件表", 'data-filter="bom"', "C8734", "基础库", "扩展库",
                      "离线检查与 0 报错 ≠ 可直接打样通电", "非嘉立创 / EasyEDA 官方出品",
                      "未执行实图视觉复核，不替代原厂数据手册核验与原生 ERC/DRC"):
            self.assertIn(token, html)
        bom = html.split('<table id="bom">')[1].split("</table>")[0]
        self.assertEqual(bom.count("<tr>")-1, result["component_count"])
        self.assertIn("VCC_3V3", bom)

    def test_pcb_findings_and_crops(self):
        result = self.board
        self.assertTrue(result["has_pcb"])
        self.assertEqual((result["p0_count"], result["p1_count"], result["status"]), (1, 2, "blocked"))
        html = result["html"]
        for token in ("P0 必改项", "P1 风险提前说明", "PCB_CLEARANCE_RISK",
                      "PCB_COMPONENT_OVERLAP_SUSPECT", "PCB_SILKSCREEN_ON_PAD",
                      "排版初筛 2 项", "深度体检 1 项", "局部裁剪 3 张", "建议",
                      "PCB 2D 总览</figcaption><svg", "ready_for_firmware = false"):
            self.assertIn(token, html)
        self.assertEqual(len(re.findall(r"<figcaption>局部裁剪 [^<]+</figcaption><svg", html)), 3)

    def test_crop_limits_and_thresholds(self):
        r = build_html_report(BOARD, max_pcb_crops=1, clearance_mil=5, min_power_mil=9, min_signal_mil=7)
        self.assertEqual(r["html"].count("<figcaption>局部裁剪"), 1)
        for token in ("clearance_mil 5 mil", "min_power_mil 9 mil", "min_signal_mil 7 mil"):
            self.assertIn(token, r["html"])
        for kw in (dict(min_signal_mil=-1), dict(clearance_mil=51), dict(max_sch_crops=-1),
                   dict(max_pcb_crops=False)):
            with self.assertRaises(ValueError):
                build_html_report(BOARD, **kw)

    def test_no_remote_dependencies(self):
        csp = ('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
               "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
               'base-uri \'none\'; form-action \'none\'">')
        for result in (self.normal, self.board):
            document = result["html"]
            self.assertIn(csp, document)
            self.assertIn("@media print", document)
            self.assertIn(".sheet[hidden]{display:block}", document)
            self.assertIn("tr[hidden]{display:table-row}", document)
            self.assertEqual(document.count("<script>"), 1)
            self.assertNotRegex(document, r"(?i)https?://|fetch\s*\(|XMLHttpRequest|WebSocket|"
                                          r"@import|@font-face|<link\b|<iframe|\bon\w+\s*=|<\?xml")
            self.assertNotRegex(document, r"(?i)file://|pinbridge_epro2_|\b[a-z]:[\\/]")
            self.assertEqual(result["bytes"], len(document.encode("utf-8")))
            self.assertNotIn("\r", document)

    @unittest.skipUnless(shutil.which("node"), "Node 未安装")
    def test_javascript_syntax(self):
        for report in (self.normal, self.board):
            script, = re.findall(r"<script>(.*?)</script>", report["html"], re.S)
            result = subprocess.run(["node", "--check", "-"], input=script, text=True,
                                    capture_output=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_svg_filter_and_local_ids(self):
        svg = """<?xml version="1.0"?>
        <svg xmlns:xlink="http://www.w3.org/1999/xlink" onload="alert(1)">
        <defs><clipPath id="box"><rect width="1"/></clipPath></defs>
        <style>@import 'external'</style><script>alert(1)</script>
        <foreignObject><div>unsafe</div></foreignObject>
        <use href="#box"/><use xlink:href="#box"/><use href="//outside"/>
        <rect clip-path="url(#box)" onclick="bad()" fill="url(//outside)" />
        </svg>"""
        for prefix in ("a", "b"):
            cleaned = _inline_svg(svg, prefix)
            tree = ET.fromstring(cleaned)
            self.assertNotRegex(cleaned, r"script|alert|unsafe|outside|onclick|onload|import|<\?xml")
            key = tree.find(".//clipPath").get("id")
            self.assertTrue(key.startswith(prefix + "-"))
            self.assertIn(f"url(#{key})", cleaned)
            self.assertEqual(cleaned.count(f'href="#{key}"'), 2)

    def test_dynamic_paths_and_untrusted_text(self):
        with _workspace() as temp:
            project = shutil.copytree(NORMAL, temp / "中文 私有项目")
            analysis = analyze_project(project)
            private = project / "pinbridge_epro2_session" / "public"
            analysis["project_name"] = str(private)
            analysis["mcu"]["name"] = private.as_uri()
            analysis["components"][0].update(name='<script>bad()</script>', footprint=str(private))
            with patch("pinbridge_eda.html_report.analyze_project", return_value=analysis):
                result = build_html_report(project)
            document = result["html"]
            self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", document)
            self.assertEqual(result["project_name"], "public")
            self.assertEqual(document.count("<script>"), 1)
            self.assertNotRegex(json.dumps(result, ensure_ascii=False),
                                r"(?i)中文 私有项目|file://|pinbridge_epro2_|\b[a-z]:[\\/]")
            self.assertNotIn(temp.name, document)

    def test_multi_page_passive_project(self):
        with _workspace() as temp:
            raw = temp / "demo.epru"
            records = []
            for title in ("First", "Second"):
                records.extend([("DOCHEAD", dict(docType="SCH_PAGE", uuid=title)),
                                ("META", dict(title=title))])
                for x, net in ((50, "A"), (55, "B")):
                    attrs = {"Symbol": "port", "Global Net Name": net}
                    records.append(("COMPONENT", dict(x=x, y=50, attrs=attrs)))
            raw.write_text("".join(json.dumps(dict(type=k, id=str(i), ticket=i)) + "||" +
                                   json.dumps(v) + "|\n" for i, (k, v) in enumerate(records, 1)), "utf-8")
            result = build_html_report(raw)
            self.assertEqual(result["sheet_count"], 2)
            self.assertEqual(result["html"].count("<button data-page="), 2)
            self.assertIn("暂无主控引脚图", result["html"])
            self.assertIn("局部裁剪", result["html"])
            self.assertNotIn(temp.name, result["html"])
            self.assertEqual(list(temp.iterdir()), [raw])

    def test_incomplete_project_has_no_false_preview(self):
        with _workspace() as root:
            (root / "incomplete.eprj3").write_text('{"name":"incomplete"}', encoding="utf-8")
            result = build_html_report(root)
            self.assertEqual(result["sheet_count"], 0)
            self.assertEqual(result["status"], "blocked")
            self.assertIn("无原理图", result["html"])
            self.assertIn("INCOMPLETE_PROJECT", result["html"])
            self.assertNotIn("纯原理图工程", result["html"])
            self.assertNotIn("<svg", result["html"])

    def test_write_guards_lf_and_digest(self):
        with _workspace() as temp:
            source = shutil.copytree(BOARD, temp / "工程 甲")
            for path in (source, next(source.glob("*.eprj3"))):
                with self.assertRaises(PermissionError):
                    write_html_report(path, source / "out" / "report.html")
            self.assertFalse((source / "out").exists())
            file = temp / "reports" / "签核.html"
            summary = write_html_report(source, file)
            self.assertNotIn("html", summary)
            self.assertNotIn(temp.name, str(summary))
            self.assertEqual(summary["out_file_name"], file.name)
            raw = file.read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(summary["bytes"], len(raw))
            self.assertEqual(summary["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(raw.decode("utf-8"), self.board["html"])
