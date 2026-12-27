"""Pinout data, standalone SVG and workbench integration contracts."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request
import xml.etree.ElementTree as ET

from pinbridge_eda.pin_overrides import sanitize_override_entries
from pinbridge_eda.pinout_preview import PINOUT_DISCLAIMER_ZH, build_pinout_preview
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.web import service
from pinbridge_eda.web.server import create_server
from test_web_frontend_structure import node_workbench, read_workbench

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "pinbridge_eda"
EXAMPLES = ROOT / "examples"
STM = EXAMPLES / "01_normal_stm32_board"
ESP = EXAMPLES / "06_esp32_strapping_demo"
DISCLAIMER = "基于当前图纸网表的逻辑连接预演 · 非物理/SPICE 仿真，不替代人工上电核验"


def by_net(preview, name):
    return next(p for p in preview["items"] if p["net_name"] == name)


class PinoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stm = analyze_project(STM)
        cls.esp = analyze_project(ESP)
        cls.normal = build_pinout_preview(cls.stm)

    def assertEmpty(self, data):
        result = build_pinout_preview(data)
        self.assertIs(result["available"], False)
        self.assertRegex(result["reason_zh"], "[一-鿿]")
        self.assertEqual(result["disclaimer_zh"], DISCLAIMER)
        self.assertEqual(result["svg"], "")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["stats"], dict.fromkeys(self.normal["stats"], 0))
        return result

    def test_stm32_signal_contract(self):
        preview = self.normal
        self.assertIs(preview["available"], True)
        self.assertEqual(PINOUT_DISCLAIMER_ZH, DISCLAIMER)
        self.assertEqual(preview["disclaimer_zh"], DISCLAIMER)
        self.assertIn("STM32F103C8T6", preview["mcu_label"])
        self.assertEqual(preview["stats"], dict(total_signals=14, peripheral_count=2,
                                               bus_count=8, protected_count=4, l4_risk_count=0))
        self.assertEqual(len(preview["items"]), 14)
        for item in preview["items"]:
            self.assertEqual(set(item), set("pin_num pin_name net_name category role role_zh behavior_zh "
                                            "detail_zh action_hint_zh macro_hint severity target_part peers software_gpio".split()))
            self.assertNotEqual(item["role"], "POWER")

    def test_ch32v203(self):
        preview = build_pinout_preview(analyze_project(EXAMPLES / "05_riscv_ch32v203_board"))
        self.assertTrue(preview["available"])
        self.assertEqual(len(preview["items"]), 10)
        self.assertEqual(preview["stats"]["l4_risk_count"], 0)
        self.assertEqual(by_net(preview, "KEY_USER")["behavior_zh"], "上拉输入按键 SW1")

    def test_esp32_input_only_and_strapping(self):
        preview = build_pinout_preview(self.esp)
        self.assertTrue(preview["available"])
        self.assertEqual(preview["stats"], dict(total_signals=8, peripheral_count=1,
                                               bus_count=2, protected_count=1, l4_risk_count=4))
        items = {p["pin_name"]: p for p in preview["items"]}
        key = items["GPIO34"]
        self.assertEqual((key["category"], key["severity"]), ("forbidden", "warning"))
        self.assertTrue(key["behavior_zh"].startswith("ESP32 纯输入脚（禁止输出驱动）"))
        self.assertIn("上拉输入按键 SW1", key["behavior_zh"])
        self.assertIn("can_output=0", key["macro_hint"])
        for name in ("GPIO12", "GPIO2", "GPIO0"):
            self.assertEqual(items[name]["category"], "warning")
            self.assertIn("Strapping", items[name]["behavior_zh"])
        self.assertIn("SW_BOOT", items["GPIO0"]["behavior_zh"])

    def test_no_mcu(self):
        self.assertEqual(self.assertEmpty({"mcu": None})["mcu_label"], "")

    def test_missing_schematics(self):
        for health in ({"is_orphan_index": True}, {"has_schematics": False}):
            empty = self.assertEmpty({**self.stm, "project_health": health})
            self.assertEqual(empty["mcu_label"], self.normal["mcu_label"])

    def test_no_signals(self):
        self.assertEmpty({"mcu": {"pins": [{"role": "power", "net": "VCC"}, {"net": None}, {}]}})

    def test_malformed_input(self):
        for data in (None, {}, [], {"mcu": "U1"}, {"mcu": {"pins": 3}}, {"mcu": {"pins": [None, 1, []]}}):
            self.assertEmpty(data)
        pin = {"pin_num": "2", "net": "X", "drive_hints": 5, "peers": [None]}
        preview = build_pinout_preview({"mcu": {"pins": [pin, None, "bad"]}, "diagnostics": 3})
        self.assertEqual(preview["stats"]["total_signals"], 1)
        self.assertEqual(preview["items"][0]["category"], "gpio")

    def test_self_contained_svg(self):
        svg = self.normal["svg"]
        root = ET.fromstring(svg)
        self.assertEqual(root.get("class"), "pb-pinout-svg")
        self.assertRegex(root.get("viewBox"), "^0 0 1040 [0-9]+$")
        self.assertIn(DISCLAIMER, svg)
        self.assertNotRegex(svg, r"(?i)\b(?:id|on\w+|href|src)\s*=|<script|url\(#")
        nodes = root.findall(".//{*}g[@class='pb-pin-node']")
        self.assertEqual([node.get("data-pin-num") for node in nodes],
                         [pin["pin_num"] for pin in self.normal["items"]])
        for node in nodes:
            self.assertEqual((node.get("tabindex"), node.get("role")), ("0", "button"))
            self.assertIsNotNone(node.find("{*}title"))

    def test_xml_escaping_and_invalid_controls(self):
        raw = """<>&"' onload="x"><script>alert(1)</script>"""
        pin = {"pin_num": raw, "net": raw, "pin_name": raw, "polarity_summary": raw + "\0"}
        svg = build_pinout_preview({"mcu": {"name": raw, "footprint": raw, "pins": [pin]}})["svg"]
        self.assertIn("&lt;&gt;&amp;&quot;&apos;", svg)
        self.assertNotRegex(svg, r"(?i)<script|onload\s*=")
        root = ET.fromstring(svg)
        self.assertEqual(root.find(".//{*}g[@data-pin-num]").get("data-pin-num"), raw)
        self.assertIn(raw, root.get("aria-label"))

    def test_output_on_input_only_pin(self):
        analysis = copy.deepcopy(self.esp)
        pin = next(p for p in analysis["mcu"]["pins"] if p["pin_name"] == "GPIO34")
        pin["role"] = "LED"
        preview = build_pinout_preview(analysis)
        risk = by_net(preview, "KEY_USER")
        self.assertIn("INPUT_ONLY_OUTPUT_FORBIDDEN", risk["detail_zh"])
        self.assertEqual((risk["category"], risk["severity"]), ("forbidden", "error"))
        self.assertIn("#ff6b6b", preview["svg"])

    def test_dedicated_locks_and_anchor_only(self):
        nodes = ET.fromstring(self.normal["svg"]).findall(".//{*}g[@data-category='protected']")
        self.assertEqual(len(nodes), 4)
        for node in nodes:
            self.assertIsNotNone(node.find(".//{*}g[@class='pb-lock']/{*}path"))
        for net in ("NRST", "SWDIO", "SWCLK", "BOOT0"):
            item = by_net(self.normal, net)
            self.assertEqual(item["category"], "protected")
            self.assertFalse(item["software_gpio"])
            self.assertIn("禁止生成 GPIO 掩码", item["macro_hint"])
            self.assertNotIn("_GPIO_MASK", item["macro_hint"])

    def test_wiring_summaries(self):
        for net, text, peer in (
            ("LED_STATUS", "高有效驱动 LED1", "LED1"), ("KEY_USER", "按键输入 SW1（建议开内部上拉）", "SW1"),
            ("I2C1_SDA", "I2C 总线（检测到上拉）", "U2"), ("SPI1_CS", "SPI 总线（连至 U3）", "U3"),
            ("UART1_TX", "UART 串口（连至 J1）", "J1"),
        ):
            item = by_net(self.normal, net)
            self.assertEqual(item["behavior_zh"], text)
            self.assertEqual(item["target_part"], peer)

    def test_unknown_polarity_and_absent_peer(self):
        led = {"pin_num": "1", "net": "LED", "role": "LED", "active_polarity": "UNKNOWN"}
        item = build_pinout_preview({"mcu": {"pins": [led]}})["items"][0]
        self.assertIn("极性待确认", item["behavior_zh"])
        self.assertNotIn("LED1", item["behavior_zh"])
        self.assertFalse(item["peers"])

    def test_diagnostics_by_net_and_pin(self):
        issues = [{"targets": ["I2C1_SCL"], "code": "I2C_MISSING_PULLUP", "severity": "warning"},
                  {"targets": ["U1.7"], "message": "复核复位", "severity": "warning"}]
        data = copy.deepcopy(self.stm)
        pin = next(p for p in data["mcu"]["pins"] if p.get("net") == "I2C1_SCL")
        pin.update(drive_hints=["missing_external_pullup"], polarity_summary="")
        data["diagnostics"]["issues"] = issues
        result = build_pinout_preview(data)
        self.assertEqual(by_net(result, "NRST")["category"], "warning")
        self.assertIn("复核复位", by_net(result, "NRST")["detail_zh"])
        self.assertIn("未检测到外部上拉", by_net(result, "I2C1_SCL")["behavior_zh"])
        self.assertEqual(by_net(result, "I2C1_SDA")["category"], "bus")
        self.assertEqual(result["stats"]["l4_risk_count"], 2)

    def test_existing_l4_precedence(self):
        finding = {"pin_num": "7", "message_zh": "冲突"}
        data = {**self.stm, "l4_constraints": {"errors": [finding], "warnings": [finding]}}
        with patch("pinbridge_eda.pinout_preview.evaluate_l4_pin_constraints") as evaluate:
            preview = build_pinout_preview(data)
            evaluate.assert_not_called()
        self.assertEqual(by_net(preview, "NRST")["category"], "forbidden")
        self.assertEqual(preview["stats"]["l4_risk_count"], 1)

    def test_determinism_and_colliding_macros(self):
        data = copy.deepcopy(self.stm)
        pins = data["mcu"]["pins"]
        pins.extend([{"pin_num": n, "net": "A-B"} for n in ("B2", "102", "99")])
        first = build_pinout_preview(data)
        random.Random(43).shuffle(pins)
        other = build_pinout_preview(data)
        self.assertEqual(json.dumps(first).encode(), json.dumps(other).encode())
        self.assertEqual(first["svg"].encode(), other["svg"].encode())
        tail = first["items"][-3:]
        self.assertEqual([p["pin_num"] for p in tail], ["99", "102", "B2"])
        self.assertEqual(len({p["macro_hint"].split()[0] for p in tail}), 3)

    def test_source_line_limits(self):
        self.assertLessEqual(len((SRC / "pinout_preview.py").read_text(encoding="utf8").splitlines()), 450)
        self.assertLess(len((SRC / "web/services/analysis_pcb.py").read_text(encoding="utf8").splitlines()), 700)

    def test_http_status_and_analysis(self):
        with (tempfile.TemporaryDirectory() as home, patch.dict(os.environ, PINBRIDGE_HOME=home),
              patch.object(service, "find_lceda_cli", return_value=None),
              patch.object(service, "run_cli_command") as command, patch.object(service, "list_sessions") as sessions,
              create_server("127.0.0.1", 0) as server):
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}/api/"
                with urllib.request.urlopen(base + "status", timeout=10) as response:
                    self.assertFalse(json.load(response)["eda"]["probed"])
                request = urllib.request.Request(base + "analyze", json.dumps({"project_path": str(STM)}).encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=10) as response:
                    result = json.load(response)
                self.assertTrue(result["ok"])
                self.assertTrue({"analysis", "layout_check", "pin_review", "smt_summary", "diagnostics_cards"} <= result.keys())
                self.assertEqual(result["pinout_preview"], self.normal)
                command.assert_not_called()
                sessions.assert_not_called()
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_overrides_read_once_and_original_preserved(self):
        analysis = copy.deepcopy(self.stm)
        saved = sanitize_override_entries(analysis, [{"pin_num": "10", "active_polarity": "ACTIVE_LOW"}])
        with (patch.object(service, "analyze_project", return_value=analysis),
              patch.object(service, "load_pin_overrides", return_value=saved) as load,
              patch.object(service, "_web_layout_result", return_value={}),
              patch.object(service, "record_recent_project"), patch.object(service, "_read_recent_projects", return_value=[])):
            result = service.run_analyze(str(STM))
        load.assert_called_once()
        self.assertIs(result["analysis"], analysis)
        self.assertEqual(analysis["project_name"], "示例1 · 正常开发板（STM32）")
        self.assertEqual(
            {k: v for k, v in analysis.items() if k != "project_name"},
            {k: v for k, v in self.stm.items() if k != "project_name"},
        )
        self.assertIn("低有效驱动 LED1", by_net(result["pinout_preview"], "LED_STATUS")["behavior_zh"])
        self.assertTrue(result["pin_review"]["has_saved_overrides"])

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for workbench interaction")
    def test_workbench_keyboard_selection_and_canvas(self):
        script = read_workbench(SRC / "web/static")
        preview = json.dumps(build_pinout_preview(self.esp))
        checks = r"""
const assert = require('node:assert/strict');
const element = () => ({
  classList: {toggle(k,v){this[k]=v;}},
  setAttribute(k,v){this[k]=v;}, querySelectorAll(){return [];}
});
const nodes = {};
globalThis.document = {getElementById(id){return nodes[id] ||= element();}};
const preview = PREVIEW_JSON;
const pins = preview.items.map(element);
$('pinoutPreviewStage').querySelectorAll = () => pins;
S.analyzeData = {analysis:{project_health:{has_schematics:true}}, pinout_preview:preview};
renderPinoutPreviewPanel();
assert.equal(S.pinoutSelectedPin, '6');
assert.ok($('pinoutPreviewDetail').innerHTML.includes('can_output=0'));
pins[3].onkeydown({key:' ',preventDefault(){}});
assert.equal(S.pinoutSelectedPin, '24');
assert.equal(pins[3].classList['is-selected'], true);
let located = '';
updateCheckLocateVisuals = () => { located = S.locatePart; };
$('btnPinoutLocate').onclick();
assert.equal(located,'LED1');
pins[0].onkeydown({key:'Enter',preventDefault(){}});
assert.equal(S.pinoutSelectedPin,'3');
pins[1].onclick();
assert.equal(S.pinoutSelectedPin,'6');
$('btnPinoutPreviewToggle').onclick();
assert.equal($('btnPinoutPreviewToggle')['aria-expanded'],'false');
S.analyzeData.analysis.project_health.is_orphan_index = true;
renderPinoutPreviewPanel();
assert.equal($('pinoutPreviewPanel').classList.hidden, true);
"""
        self.assertIn("  init();", script)
        subprocess.run(["node", "-"], input=node_workbench(script, checks.replace("PREVIEW_JSON", preview)),
                       encoding="utf8", timeout=10, check=True)
