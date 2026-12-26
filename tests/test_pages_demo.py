"""Offline regression tests for the public, self-contained Pages artifact."""
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts/build_pages_demo.py"
SITE = ROOT / "site"


class PagesDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Exercise the public entry point from outside the checkout. Do not rewrite site/.
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "site"
            cls.outputs = []
            for seed in ("1", "97"):
                result = subprocess.run(
                    [sys.executable, str(BUILD), "--output-dir", str(target)],
                    cwd=directory, capture_output=True, encoding="utf-8", timeout=90,
                    env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": ""},
                )
                if result.returncode:
                    raise AssertionError(f"build RC={result.returncode}\n{result.stderr}")
                cls.outputs.append((target / "index.html").read_bytes())
        cls.page = cls.outputs[0].decode("utf-8")

    def pre(self, name):
        match = re.search(fr'<pre id="{name}"[^>]*>(.*?)</pre>', self.page, re.S)
        self.assertIsNotNone(match, name)
        return html.unescape(match[1])

    def test_repeat_build_matches_committed_site(self):
        self.assertEqual(self.outputs[0], self.outputs[1])
        self.assertEqual([p.name for p in SITE.iterdir()], ["index.html"])
        self.assertEqual(self.page, (SITE / "index.html").read_text(encoding="utf-8"))

    def test_no_private_paths_or_secrets(self):
        public = html.unescape(self.page)
        for pattern in (r"\b[a-z]:[\\/]|file:/{2}|appdata|pinbridge_archive|\.pinbridge_stage_",
                        r"/(?:home|users|tmp|private/var|var/folders|mnt)/|\\\\[^\\\s]+\\",
                        r"\b(?:sk-|gh[pousr]_|github_pat_|AIza)[\w-]{12,}",
                        r"(?:api[_-]?key|access[_-]?token|authorization)['\x22\s]*[:=]\s*['\x22]?\S+",
                        r"bearer\s+[\w.-]{10,}|-----BEGIN .*PRIVATE KEY"):
            self.assertIsNone(re.search(pattern, public, re.I), pattern)

    def test_no_marketing_claims(self):
        self.assertIsNone(re.search(r"(?:零|0)\s*幻觉|AI\s*增强|绝对安全|一键上电|全球首创", self.page, re.I))

    def test_no_cdn_or_runtime_requests(self):
        self.assertIn("default-src 'none'", self.page)
        self.assertIsNone(re.search(r"(?i)\bsrc\s*=|@import|url\s*\((?!#)|\bfetch\s*\(|"
                                    r"XMLHttpRequest|WebSocket|<link\b|(?:href|src)=['\x22]//", self.page))
        for url in re.findall(r"https?://[^\s\x22<>]+", self.page):
            self.assertRegex(url, r"^https://github\.com/yuki-z1/pinbridge-eda(?:/|\.git$|$)")

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed to check the inline script")
    def test_node_check(self):
        scripts = re.findall(r"<script>(.*?)</script>", self.page, re.S)
        self.assertEqual(len(scripts), 1)
        result = subprocess.run(["node", "--check", "-"], input=scripts[0], encoding="utf-8",
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_tabs_and_targets(self):
        self.assertEqual(self.page.count('role="tab"'), 5)
        self.assertEqual(self.page.count('role="tabpanel"'), 5)
        ids = re.findall(r' id="([^"]+)"', self.page)
        self.assertEqual(len(ids), len(set(ids)))
        for target in re.findall(r'(?:aria-controls|data-copy|data-view)="([^"]+)"', self.page):
            self.assertIn(target, ids)
        for label in ("个人独立开源参赛作品（MIT）· 非嘉立创/EasyEDA 官方出品",
                      "在线只读交互展台 · 零安装体验", "11.3 MB", "/releases/latest"):
            self.assertIn(label, self.page)
        self.assertEqual(len(self.pre("commands").splitlines()), 3)

    def test_normal_board_and_five_adapters(self):
        self.assertIn("14/14", self.page)
        for name, count in (("pins", 14), ("matrix", 7)):
            body = self.page.split(f'<table class="{name}">')[1].split("<tbody>")[1].split("</tbody>")[0]
            self.assertEqual(body.count("<tr>"), count)
        sources = [self.pre(name + "-c") for name in ("generic", "stm32", "ch32", "stc51", "esp32")]
        self.assertEqual(len(set(sources)), 5)
        for source in sources:
            self.assertIn("pinbridge_gpio_init", source)
        self.assertIn("PINBRIDGE_ERR_NOT_IMPLEMENTED", sources[0])

    def test_pinout_showcase_views_and_safety(self):
        article = self.page.split('<article class="switcher pinout-showcase" id="pinout-showcase">')[1].split("</article>")[0]
        self.assertIn("基于当前图纸网表的逻辑连接预演 · 非物理/SPICE 仿真，不替代人工上电核验", article)
        for key, name, count in (("stm32", "STM32F103C8T6", 14), ("esp32", "ESP32-WROOM-32E", 8)):
            self.assertIn(f'data-view="pinout-{key}"', article)
            self.assertIn(f'>{name}</button>', article)
            view = article.split(f'id="pinout-{key}"')[1].split("</ul>")[0]
            self.assertIn(f"已连信号 {count}", view)
            self.assertEqual(view.count('data-pin-num="'), count)
            self.assertEqual(view.count('data-behavior="'), count)
            self.assertEqual(view.count('data-macro="'), count)
            self.assertIn('data-field="action"', view)
        drawings = re.findall(r'<svg class="pb-pinout-svg".*?</svg>', article, re.S)
        self.assertEqual(len(drawings), 2)
        for drawing in drawings:
            self.assertNotRegex(drawing, r'(?i)\b(?:xmlns|id|on\w+|href|src)\s*=|<script|url\(')

    def test_pinout_interactive_details(self):
        article = self.page.split('id="pinout-showcase"')[1].split("</article>")[0]
        self.assertIn("高有效驱动 LED1", article)
        self.assertIn("GPIO34", article)
        self.assertIn("ESP32 纯输入脚（禁止输出驱动）", article)
        self.assertIn("can_output=0", article)
        self.assertIn('data-pin-num="6" data-category="forbidden"', article)
        self.assertIn("Strapping 启动敏感脚", article)
        # Pin numbers are unique within each view, but can repeat between chips.
        for view in article.split('<div class="pinout-view"')[1:]:
            pins = re.findall(r'data-pin-num="([^"]+)"', view)
            self.assertEqual(pins, re.findall(r'<li data-pin="([^"]+)"', view))
            self.assertEqual(len(set(pins)), len(pins))
            for field in ("name", "behavior", "macro", "detail", "action"):
                self.assertIn(f'data-field="{field}"', view)
                self.assertEqual(view.count(f'data-{field}="'), len(pins))

    def test_mcp_request_response_and_config(self):
        config = json.loads(self.pre("config"))["mcpServers"]["pinbridge-eda"]
        self.assertEqual(config["args"][-1], "mcp")
        self.assertEqual(json.loads(self.pre("request"))["method"], "tools/list")
        tools = json.loads(self.pre("response"))["result"]["tools"]
        self.assertEqual(len(tools), 6)
        self.assertIn("pinbridge_analyze", [t["name"] for t in tools])
        self.assertTrue(all("inputSchema" in t for t in tools))

    def test_fault_gate_report(self):
        for token in ("NET_CASE_MISMATCH", "DUPLICATE_DESIGNATOR", "安全阻断", "建议操作"):
            self.assertIn(token, self.pre("report"))
        self.assertIn("仅输出 report.md", self.page)

    def test_revision_patch(self):
        for token in ("FOOTPRINT_LCSC_MISMATCH", "C2286", "PA0 → PA1", "ticket", "Unified Diff",
                      'class="del">--- a/board_pins.h', 'class="add">+++ b/board_pins.h', "@@"):
            self.assertIn(token, self.page)

    def test_cross_chip_samples_and_l4(self):
        self.assertIn("纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电", self.page)
        body = self.page.split('<table class="samples">')[1].split("</tbody>")[0]
        ch32, esp32 = re.findall(r"<tr><td>(.*?)</td></tr>", body)
        for token in ("05_riscv_ch32v203_board", "10/10", "ch32v", "冲突 0 · 提醒 0", "ch32_hal.c"):
            self.assertIn(token, ch32)
        for token in ("06_esp32_strapping_demo", "8/8", "esp32_classic", "冲突 0 · 提醒 3",
                      "GPIO12", "GPIO2", "GPIO0", "esp32_hal.c", "GPIO34", "can_output=0"):
            self.assertIn(token, esp32)
        self.assertIn("L4 规则集", body)

    def test_offline_doctor_and_snapshot(self):
        self.assertEqual(self.pre("doctor-cmd"), "python -m pinbridge_eda doctor --json")
        self.assertIn('data-copy="doctor-cmd"', self.page)
        footer = self.page.split("<footer>")[1].split("</footer>")[0]
        for token in ("pinbridge doctor", "零弹窗", "不拉起 lceda-pro", "MCP stdio",
                      "topology/", "web/services/", "firmware/", "6 套公开样例", "L4"):
            self.assertIn(token, footer)
        self.assertRegex(footer, r"\d+\s*项单测")

    def test_diff_summary_buckets(self):
        panel = self.page.split('id="revision"')[1].split("</section>")[0]
        self.assertEqual(re.findall(r"<dt>(.*?)</dt><dd>(\d+)</dd>", panel), [
            ("高风险换脚", "1"), ("料号失配", "1"), ("立创 C 码变更", "0"),
            ("封装变更", "1"), ("阻容值变更", "0"), ("已忽略平移", "1"),
        ])

    def test_pcb_views_and_disclosures(self):
        for token in ("纯手写 MIT 合成演示，禁止打样或上电", "未执行 AI 实图复核", "#1", "#2",
                      "(1330.5, 668.5)", "(1304.0, 302.0)"):
            self.assertIn(token, self.page)
        for view in ("overview", "crop1", "crop2"):
            self.assertIn("<svg ", self.page.split(f'id="{view}"')[1].split("</div>")[0])

    def test_separate_evidence_tables(self):
        for token in ("STM32F103C8T6", "CH32V203C8T6", "L5-compile", "STC89C52RC", "L6",
                      "2026-12-25", "路径 A", "6 厂商 · 9/9", "路径 B", "独立记账"):
            self.assertIn(token, self.page)
        bodies = re.findall(r'<table class="bench">.*?<tbody>(.*?)</tbody>', self.page, re.S)
        self.assertEqual([b.count("<tr>") for b in bodies], [9, 8])
        for model in (
            "GPT-6.3-Astra (Medium)",
            "Claude Opus 5.5 (Medium)",
            "MiniMax-M4",
            "腾讯混元 4（Tencent Hunyuan 4）",
        ):
            self.assertIn(model, bodies[1])
        self.assertNotIn("<td>GPT-6</td>", bodies[1])
        self.assertNotIn("Token", bodies[1])


if __name__ == "__main__":
    unittest.main()
