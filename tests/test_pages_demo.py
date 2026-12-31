"""Offline regression tests for the public, self-contained Pages artifact."""
import html
from html.parser import HTMLParser
import importlib.util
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


class DesignWizardTests(unittest.TestCase):
    """Exercise the fragment independently of the other six demos."""
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("build_pages_design", BUILD)
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        with build._workspace() as tmp:
            cls.panel = build.design.panel(tmp, build.EXAMPLES, build.table)
        cls.markup = build.INTRO + cls.panel
        cls.combined = build.JS + build.design.JS
        cls.fragment = cls.markup + build.design.CSS + cls.combined

    def test_design_structure_and_boundaries(self):
        self.assertEqual(re.findall(r'data-design-step="\d"[^>]*>([^<]+)', self.panel), [
            "1 选方向", "2 选功能", "3 选实现方案", "4 看确认摘要", "5 查看对应验收案例"])
        cards = re.findall(r'<label class="design-card">(.*?)</label>', self.panel, re.S)
        self.assertEqual(len(cards), 15)
        for card in cards:
            for label in ("好处", "代价", "适用条件"):
                self.assertIn(label, card)
        for token in ("纯前端教学交互示例，不联网、不调用大模型", "构建期真实运行 PinBridge Core / T2",
                      "温度报警器", "节奏记忆游戏", "先后锁存", "主持人复位", "不可悄悄删掉",
                      "用户确认了选择 ≠ 工程已核实符合；工具通过不授予通电许可。",
                      "待按具体开发板型号、原厂数据手册、实时供应渠道（渠道/数量口径/日期）与实板核实",
                      '<pre id="design-summary-text" tabindex="0">', 'data-copy="design-summary-text"'):
            self.assertIn(token, self.panel)
        self.assertNotRegex(self.fragment, r"(?i)[¥￥]\s*\d|\d+\s*(?:元|mA\b|mW\b)|剩余\s*\d+\s*个?\s*(?:GPIO|IO)")
        self.assertNotRegex(self.fragment, r"(?i)innerHTML|\.on\w+\s*=|<[^>]+\son\w+\s*=|<script|src\s*=|"
                            r"fetch\s*\(|url\s*\((?!#)|XMLHttpRequest|WebSocket|@import|<link\b")
        ids = re.findall(r' id="([^"]+)"', self.panel)
        self.assertEqual(len(ids), len(set(ids)))
        for target in re.findall(r'(?:aria-controls|data-copy)="([^"]+)"', self.panel):
            self.assertIn(target, ids)

    def test_design_real_gate_comparisons(self):
        body = self.panel.split('<div class="scroll"><table class="design-cases">')[1].split("</table>")[0]
        rows = re.findall(r"<tr>(<td>.*?)</tr>", body)
        expected = [
            ("1 ·", "evidence_ref=", "requirements_evidence=PASS", "READY_FOR_NEXT_STAGE"),
            ("2 ·", "REQ_COMPONENT_MISSING", "REQ_BASELINE_SILENT_REPLACED", "FUNCTIONAL_REGRESSION_HOLD"),
            ("3 ·", "KEY1↔KEY3", "p0=0, p1=0", "requirements_check / REQ_INTERFACE_SWAPPED",
             "convergence_transition / net_mapping_swapped", "FUNCTIONAL_REGRESSION_HOLD"),
            ("4a ·", "requirements_evidence=UNAVAILABLE", "BLOCKED_INCOMPLETE"),
            ("4b ·", "STALE_EVIDENCE", "MUST_FIX_P0"),
            ("5 ·", "UPDATED_WITH_APPROVAL", "READY_FOR_NEXT_STAGE", "原决定", "面板转向",
             "同意对调", "其余要求继续有效"),
        ]
        self.assertEqual(len(rows), len(expected))
        for row, tokens in zip(rows, expected):
            for token in tokens:
                self.assertIn(token, row)
        self.assertIn("SKIPPED", self.panel)
        self.assertIn("native_drc", self.panel)

    def _exercise_design(self, exercise):
        # Feed the rendered controls to the real listeners, including radio group semantics.
        controls = []

        class Controls(HTMLParser):
            def handle_starttag(self, tag, attrs):
                item = dict(attrs)
                if ("id" in item or "data-design-step" in item or "data-design-entry" in item
                        or "data-copy" in item or item.get("class") == "quiz-only"):
                    controls.append(item)

        Controls().feed(self.markup)
        syntax = subprocess.run(["node", "--check", "-"], input=self.combined, encoding="utf-8",
                                capture_output=True, timeout=20)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        harness = r"""
const assert = require('node:assert/strict');
controls.push({id:'tab-design','aria-controls':'design'}, {id:'design',hidden:''}, {id:'notice'});
const nodes = controls.map(a => ({
  ...a, value:a.value || '', checked:'checked' in a, hidden:'hidden' in a,
  dataset:{label:a['data-label'], designStep:a['data-design-step'], copy:a['data-copy'],
           jumpTab:a['data-jump-tab'], designEntry:a['data-design-entry']},
  addEventListener(name, fn){this[name]=fn;},
  setAttribute(name, val){this[name]=val;}, getAttribute(name){return this[name];},
  closest(){return this;}, classList:{toggle(name,val){this[name]=val;}},
  parentElement:{scrollIntoView(){}}, focus(){}
}));
const copyButton = nodes.find(n => n.dataset.copy === 'design-summary-text');
const document = {
  getElementById(id){return nodes.find(n => n.id === id);},
  querySelectorAll(s){return s === '[role=tab]' ? [this.getElementById('tab-design')] :
    s === '[data-copy]' ? [copyButton] : [];},
  querySelector(){return null;},
  addEventListener(name, fn){this[name]=fn;}
};
let clipboard;
const navigator = {clipboard:{writeText:async value=>{clipboard=value;}}};
const setTimeout = () => 0;
function enter(entry) {
  const button = nodes.find(n=>n.dataset.designEntry === entry);
  document.click({target:{closest:()=>button}});
}
const get = key => byId('design-'+key);
const text = key => get(key).textContent;
const steps = nodes.filter(n => n.dataset.designStep);
const inputs = nodes.filter(n => n.type);
document.getElementById('design-wizard').querySelectorAll = selector => ({
  'input':inputs, '[data-design-step]':steps, '.quiz-only':nodes.filter(n => n.class === 'quiz-only')
})[selector];
function change(key, value) {
  const input = get(key);
  if (input.type === 'text') { input.value=value; input.input(); return; }
  if (input.type === 'radio') for (const n of inputs) if (n.name===input.name) n.checked=false;
  input.checked=!input.checked;
  input.change();
}
"""
        source = "const controls=" + json.dumps(controls) + ";\n" + harness + self.combined + exercise
        result = subprocess.run(["node", "-"], input=source, encoding="utf-8", capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed to execute the wizard")
    def test_design_conflicts_block_confirmation(self):
        self._exercise_design(r"""
function expectDraft() {
  assert.equal(get('confirm-btn').classList['is-blocked'],true);
  assert.equal(get('confirm-btn').getAttribute('aria-disabled'),'true');
  assert.equal(text('confirm-btn'),'存在冲突，暂不可确认');
  assert.equal(get('confirm-btn').disabled,undefined);
  get('confirm-btn').click();
  assert.notEqual(get('status').dataset.tone,'confirmed');
  assert.doesNotMatch(text('status'),/用户已确认选择/);
  assert.match(text('status'),/存在待解决冲突，当前仅可导出未确认草案，请先解决冲突后再确认/);
  assert.equal(get('conflicts').hidden,false);
  assert.match(text('conflicts'),/确认已拦截.*仅可导出未确认草案/);
  assert.match(text('link'),/未解决冲突.*无法直接对照独立按键基线确认通过/);
  copyButton.click();
  const lines = clipboard.split('\n');
  assert.equal(lines.length,4);
  assert.match(lines[0],/^已确认要求：（含待解决冲突，仅导出草案）.*双人抢答器.*先后锁存/);
  assert.match(lines[1],/^仍待决定项：【待解决冲突】/);
  return lines;
}
enter('constrained');
change('timer');
get('next').click();
change('led');
change('matrix');
get('next').click();
const [requirements, pending] = expectDraft();
assert.doesNotMatch(requirements,/LED|矩阵|复用按键/);
assert.match(pending,/显示冲突：改用现成 LED 指示灯无法直接显示倒计时秒数.*按键基线冲突：改用矩阵\/复用按键.*KEY1\/KEY3.*尚未获批更新基线/);
get('back').click();
change('digit');
assert.match(expectDraft()[0],/复用 51 板载数码管/);
change('direct');
get('next').click();
assert.equal(get('conflicts').hidden,true);
assert.equal(get('confirm-btn').classList['is-blocked'],false);
assert.equal(get('confirm-btn').getAttribute('aria-disabled'),'false');
assert.equal(text('confirm-btn'),'确认当前选择');
assert.notEqual(get('status').dataset.tone,'confirmed');
get('confirm-btn').click();
assert.equal(text('status'),'用户已确认选择');
assert.equal(get('status').dataset.tone,'confirmed');
assert.doesNotMatch(text('summary-text'),/草案|待解决冲突/);
change('pcb');
const [pcb, hardware] = expectDraft();
assert.doesNotMatch(pcb,/板载数码管/);
assert.match(pcb,/两路独立 IO 按键/);
assert.match(hardware,/硬件冲突：独立 PCB 无法直接复用 51 板载数码管/);
change('led');
assert.match(expectDraft()[1],/显示冲突/);
change('timer');
get('confirm-btn').click();
assert.equal(text('status'),'用户已确认选择');
""")

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed to execute the wizard")
    def test_design_interactions(self):
        self._exercise_design(r"""
assert.equal(text('status'), '未确认');
enter('open');
assert.equal(byId('design').hidden,false);
assert.equal(get('step-1').hidden,false);
change('temp');
assert.match(text('summary-text'),/温度报警器/);
assert.doesNotMatch(text('summary-text'),/KEY1/);
change('long');
change('pcb');
enter('constrained');
assert.equal(get('step-2').hidden,false);
assert.match(text('context'),/双人抢答器.*只剩三天.*已有 51 开发板/);
assert.equal(get('risk').hidden,true);
change('timer');
assert.equal(get('risk').hidden,false);
get('next').click();
assert.match(text('context'),/抢答倒计时显示/);
assert.equal(get('digit').classList.recommended,true);
const impact = () => ['parts','checks','debug'].map(text);
const before = impact();
change('screen');
impact().forEach((v,i)=>assert.notEqual(v,before[i]));
get('next').click();
assert.match(text('summary-text'),/OLED/);
get('confirm-btn').click();
assert.equal(get('status').dataset.tone,'confirmed');
steps[4].click();
assert.match(text('link'),/用户已确认选择/);
get('back').click();
steps[0].click();
for (const key of ['pcb','long','beep','foul','led','matrix','game']) {
  get('confirm-btn').click();
  change(key);
  assert.equal(get('status').dataset.tone,'warn');
  assert.match(text('status'),/之前的确认已失效/);
  assert.match(text('link'),/选择已变动，需重新确认/);
  assert.doesNotMatch(text('link'),/用户已确认选择/);
}
assert.equal(get('risk').hidden,true);
assert.equal(get('digit').classList.recommended,false);
assert.match(text('recommend'),/封装、接口与供应链/);
get('return').click();
assert.match(text('summary-text'),/矩阵.*复用/);
assert.match(text('link'),/单独验收/);
change('direct');
change('screen');
for (const key of ['custom-direction','custom-feature','custom-impl']) {
  get('confirm-btn').click();
  change(key,'<b>自定义</b>');
  assert.match(text('status'),/失效.*待验证/);
  assert.match(text('link'),/自定义项状态：待验证/);
  get('confirm-btn').click();
  assert.equal(get('status').dataset.tone,'warn');
  assert.match(text('status'),/用户已确认选择.*待验证/);
  const lines = text('summary-text').split('\n');
  assert.equal(lines.length,4);
  assert.match(lines[0],/待验证.*<b>自定义/);
  assert.deepEqual(lines.map(s=>s.split('：')[0]),['已确认要求','仍待决定项','允许替代的范围','如何验证']);
  copyButton.click();
  assert.equal(clipboard, lines.join('\n'));
  change(key,'');
  assert.match(text('status'),/失效/);
}
""")


class PagesDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Exercise the public entry point from outside the checkout. Do not rewrite site/.
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "site"
            cls.outputs = []
            for seed in ("1", "42"):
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
        self.assertNotIn(b"\r", self.outputs[0])
        self.assertEqual(self.outputs[0], (SITE / "index.html").read_bytes())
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
        self.assertIsNone(re.search(r"(?:零|0)\s*幻觉|AI\s*增强|绝对\s*安全|一键上电|全球\s*首创", self.page, re.I))

    def test_no_cdn_or_runtime_requests(self):
        self.assertIn('content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; '
                      'base-uri \'none\'; form-action \'none\'"', self.page)
        self.assertIsNone(re.search(r"(?i)\bsrc\s*=|@import|url\s*\((?!#)|\bfetch\s*\(|"
                                    r"XMLHttpRequest|WebSocket|<link\b|(?:href|src)=['\x22]//", self.page))
        for url in re.findall(r"https?://[^\s\x22<>]+", self.page):
            if url in {"https://jlc-ext.com/item/eda_wlpvltbk/pinbridge-eda-bridge",
                       "https://www.bilibili.com/video/BV1Cu2KzWENK/"}:
                continue
            self.assertRegex(url, r"^https://github\.com/yuki-z1/pinbridge-eda(?:/|\.git$|$)")

    @unittest.skipUnless(shutil.which("node"), "Node.js is needed to check the inline script")
    def test_node_check(self):
        scripts = re.findall(r"<script>(.*?)</script>", self.page, re.S)
        self.assertEqual(len(scripts), 1)
        result = subprocess.run(["node", "--check", "-"], input=scripts[0], encoding="utf-8",
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_tabs_and_targets(self):
        self.assertEqual(self.page.count("<table"), self.page.count('<div class="scroll"><table'))
        self.assertEqual(self.page.count('role="tab"'), 7)
        self.assertEqual(self.page.count('role="tabpanel"'), 7)
        tabs = re.findall(r'id="tab-([\w-]+)" role="tab" aria-controls="\1"', self.page)
        self.assertEqual(tabs, ["design", "normal", "gate", "fault", "revision", "pcb", "evidence"])
        self.assertRegex(self.page, r'id="tab-design" role="tab" aria-controls="design"\s+aria-selected="true"')
        self.assertIn("nav{display:grid;grid-template-columns:repeat(7, 1fr)", self.page)
        self.assertRegex(self.page, r"(?s)@media\(max-width:600px\).*?nav\{[^}]*repeat\([23], 1fr\)")
        self.assertEqual(re.findall(r'data-jump-tab="([^"]+)"', self.page),
                         ["tab-design", "tab-design", "tab-normal", "tab-gate", "tab-evidence", "tab-normal"])
        self.assertNotIn("innerHTML", self.page)
        self.assertNotRegex(self.page, r"(?i)<[^>]+\son\w+\s*=")
        ids = re.findall(r' id="([^"]+)"', self.page)
        self.assertEqual(len(ids), len(set(ids)))
        for target in re.findall(r'(?:aria-controls|data-copy|data-view|data-jump-tab|data-anchor)="([^"]+)"', self.page):
            self.assertIn(target, ids)
        for label in ("个人独立开源参赛作品（MIT）· 非嘉立创/EasyEDA 官方出品",
                      "在线只读交互展台 · 零安装体验", "11.3 MB", "/releases/latest"):
            self.assertIn(label, self.page)
        commands = self.pre("commands").splitlines()
        self.assertEqual(len(commands), 4)
        self.assertEqual(commands[0], "pip install pinbridge-eda")
        self.assertEqual(self.page.count(commands[0]), 1)
        self.assertIn('href="#quickstart"', self.page)
        self.assertIn('id="quickstart"', self.page)

    def test_intro_roles_and_onboarding_order(self):
        intro = self.page.split("<main>")[1].split("<nav")[0]
        for role in ("PinBridge Core", "Agent Gate", "上游 AI / 编辑器", "用户"):
            self.assertIn(f"<b>{role}</b>", intro)
        first, second, third = [intro.index(label) for label in (
            "① 不配 API 直接查板", "② 编程助手接入 Skill 与 Agent Gate", "③ 多厂商按量 API")]
        self.assertLess(first, second)
        self.assertLess(second, third)
        self.assertIn("本地网页工作台", intro[first:second])
        self.assertIn("stdio MCP", intro[second:third])
        self.assertIn('data-anchor="mcp"', intro)
        self.assertIn("开发者进阶 · MCP 与按量 API 接入", self.page)
        self.assertIn("草稿可生成与检查清零均不代表通电放行", intro)
        self.assertIn('data-jump-tab="tab-design" data-design-entry="open">还没想好做什么', intro)
        self.assertIn('data-jump-tab="tab-design" data-design-entry="constrained">已有明确想法', intro)
        self.assertIn("交互示范：双人抢答器 · 5 步冲突体验 ↓", intro)
        self.assertIn('data-jump-tab="tab-normal">已有工程要检查', intro)
        self.assertIn('本地网页工作台 / CLI <code>analyze</code> / 嘉立创扩展', intro)
        self.assertIn('enterDesign(jump.dataset.designEntry)', self.page)
        self.assertIn('const enterDesign =', self.page)

    def test_agent_gate_badges_and_decisions(self):
        gate = self.page.split('id="gate"')[1].split("</article>")[0]
        for state in ("PASS", "FAIL", "SKIPPED", "UNAVAILABLE", "UNKNOWN"):
            self.assertIn(f'class="chip {state}"', gate)
        self.assertIn("CASE-007", gate)
        ready, rest = gate.split('id="gate-ready"')[1].split('id="gate-missing"')
        missing, native = rest.split('id="gate-native"')
        for token in ("READY_FOR_NEXT_STAGE", "SKIPPED · 未执行", "native_erc", "native_drc",
                      "all_requested_checks_passed=true", "不等于整板签核"):
            self.assertIn(token, ready)
        for view, state in ((missing, "UNAVAILABLE"), (native, "UNKNOWN")):
            self.assertIn("BLOCKED_INCOMPLETE", view)
            self.assertIn(f'class="chip {state}"', view)
            self.assertIn("all_requested_checks_passed=false", view)
        self.assertIn("不归咎于原生 DRC 引擎", native)
        self.assertIn("native_drc · UNKNOWN", native)
        self.assertIn("native_drc UNKNOWN", native)

    def test_agent_gate_swap_vs_rename_and_stale_evidence(self):
        gate = self.page.split('id="gate"')[1].split("</section>")[0]
        for label, tokens in (
            ("KEY1↔KEY3", ("FUNCTIONAL_REGRESSION_HOLD", "REQ_INTERFACE_SWAPPED", "静态问题 0")),
            ("KEY1→KEY_LEFT", ("READY_FOR_NEXT_STAGE", "0 误报", "改名为 KEY_LEFT，端点保持")),
            ("CASE-013", ("STALE_EVIDENCE", "MUST_FIX_P0", "demo.eprj3", "evidence_binding=FAIL",
                          "静态 P0 0 → 有效 P0 1")),
        ):
            card = gate.split(label, 1)[1].split("</article>")[0]
            for token in tokens:
                self.assertIn(token, card)
        digests = re.findall(r"<code>([a-f0-9]{12})</code>", gate)
        self.assertEqual(len(set(digests)), 2)
        spec = importlib.util.spec_from_file_location("build_pages_demo_eol_check", BUILD)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        src_sch = ROOT / "examples/01_normal_stm32_board/sch"
        results = {}
        with tempfile.TemporaryDirectory() as directory:
            tmp_root = Path(directory)
            for mode in ("lf", "crlf"):
                ex_dir = tmp_root / f"examples_{mode}"
                dst_sch = ex_dir / "01_normal_stm32_board/sch"
                for item in sorted(src_sch.rglob("*")):
                    target = dst_sch / item.relative_to(src_sch)
                    if item.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    elif item.is_file():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        raw = item.read_bytes().replace(b"\r\n", b"\n")
                        if mode == "crlf":
                            raw = raw.replace(b"\n", b"\r\n")
                        target.write_bytes(raw)
                orig_examples = module.EXAMPLES
                try:
                    module.EXAMPLES = ex_dir
                    work = tmp_root / f"work_{mode}"
                    work.mkdir()
                    results[mode] = module.stale_case(work)
                finally:
                    module.EXAMPLES = orig_examples
        self.assertEqual(results["lf"], results["crlf"])
        self.assertEqual(re.findall(r"<code>([a-f0-9]{12})</code>", results["lf"][1]), digests)

    def test_requirements_four_states_coverage_and_fault_registry(self):
        gate = self.page.split('id="gate"')[1].split("</section>")[0]
        for token in ("2A", "PASS_WITH_MANUAL_PENDING", "退化 0", "verified", "regressed",
                      "pending_manual", "pending_hardware", "REQ_COMPONENT_MISSING", "parse_coverage",
                      "ignored_metadata_count = 3", "FUTURE_UNKNOWN_REC", "unhandled_record_count = 1",
                      "warning_skipped_lines", "覆盖率 100% 不授予通电许可"):
            self.assertIn(token, gate)
        registry = gate.split('<table class="registry">')[1].split("</table>")[0]
        self.assertEqual(re.findall(r"<td>(CASE-\d+)</td>", registry), [f"CASE-{i:03}" for i in range(1, 14)])
        for token in ("IC_POWER_PIN_UNCONNECTED", "SCH_LABEL_OVERLAP", "PCB_UNROUTED_NET",
                      "PCB_CLEARANCE_RISK", "NET_TYPO_SUSPECT", "PCB_NPTH_COPPER_INTRUSION",
                      "target_compile=UNAVAILABLE", "pcb_deep_check_skipped", "has_threshold_relaxation=true",
                      "REQ_INTERFACE_SWAPPED", "REQ_COMPONENT_MISSING", "READY_FOR_NEXT_STAGE", "STALE_EVIDENCE"):
            self.assertIn(token, registry)

    def test_boundaries_roadmap_and_no_unverified_rankings(self):
        card = self.page.split('id="evidence"')[1].split("</article>")[0]
        for token in ("40%", "30%", "20%", "10%", "冻结清单", "多模型调度平台", "3D/SPICE",
                      "设计层", "编译层", "实测层", "0x3C ACK", "近期新设计均未打样通电",
                      "6 家研发厂商", "9/9", "路径 B", "9 款独立宿主", "含 Grok Build / Grok 4.7",
                      "内置适配模板", "11 家厂商", "12 个提供方 ID"):
            self.assertIn(token, card)
        for token in ("OhmWatch", "EPRJ3 Doctor", "Litz", "ReSpin", "JLC-DFM-Agent", "并列第 1", "排第 4", "88 分"):
            self.assertNotIn(token, html.unescape(self.page))
        self.assertNotIn("待下轮文档同步入档", self.page)
        self.assertIn("v0.4.0 升级版 7 Tab 展台 · 集成方案设计 / Agent Gate / 证据指纹防伪 / 2A 需求核对 / parse_coverage / CASE-001–013 实时展示", self.page)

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

    def test_repair_switcher_and_prompts(self):
        panel = self.page.split('id="fault"')[1].split("</section>")[0]
        self.assertIn('class="switcher repair"', panel)
        self.assertIn("repair_brief", panel)
        for key, p0, p1, codes in (
            ("02", 3, 7, ["PARSE_WARNING", "NET_CASE_MISMATCH", "DUPLICATE_DESIGNATOR", "SINGLE_PIN_NET"]),
            ("04", 1, 2, ["PCB_CLEARANCE_RISK", "PCB_COMPONENT_OVERLAP_SUSPECT", "PCB_SILKSCREEN_ON_PAD"]),
        ):
            self.assertIn(f'data-view="brief-{key}"', panel)
            self.assertIn(f'data-copy="prompt-{key}"', panel)
            view = panel.split(f'id="brief-{key}"')[1].split("<pre")[0]
            self.assertIn(f"P0 · {p0}", view)
            self.assertIn(f"P1 · {p1}", view)
            self.assertEqual(view.count("<li>"), p0 + p1)
            self.assertIn("blocked", view)
            prompt = self.pre("prompt-" + key)
            self.assertTrue(prompt.startswith("# 画板返工单\n"))
            self.assertIn("不替代原厂数据手册核验与原生 ERC/DRC", prompt)
            for code in codes:
                self.assertIn(code, view)
                self.assertIn(f"[{code}]", prompt)

    def test_trio_inline_convergence(self):
        card = self.page.split('<article class="trio">')[1].split("</article>")[0]
        self.assertIn("TRIO 多轮返工收敛实证", card)
        self.assertIn('aria-label="返工收敛趋势"', card)
        self.assertIn("CONVERGED · P0=0 P1=0", card)
        self.assertNotIn("04r1 改焊环…", card)
        self.assertIn("<tspan", card)
        self.assertIn("改焊环回归", card)
        self.assertEqual(re.findall(r"<td>R(\d)</td><td>(.*?)</td><td>(\d)</td><td>(\d)</td>", card), [
            ("1", "04 初版布线", "3", "1"), ("2", "04r1 改焊环回归", "1", "1"),
            ("3", "04r3 修复间距", "0", "0"), ("4", "05 终版签核", "0", "0")])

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
                      "topology/", "web/services/", "firmware/", "web/static/app*.js", "10 模块",
                      "47 个模块", "6 套公开样例", "离线原理图 SVG 渲染", "L4"):
            self.assertIn(token, footer)
        self.assertIn("1091 项单测", footer)
        self.assertIn("v0.4.0", footer)
        self.assertIn("证据绑定", footer)
        self.assertIn("25 个 MCU 家族/子系", footer)
        self.assertNotRegex(footer, r"\b(?:708|732|757)\b")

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

    def test_svg_safety_and_overview_marker_scope(self):
        self.assertEqual(self.page.count("<script"), 1)
        depth = 0
        for token in re.split(r"(<svg\b[^>]*>|</svg>)", self.page):
            if token.startswith("<svg"):
                depth += 1
            if depth:
                self.assertNotRegex(token, r"(?i)<script|\b(?:xmlns|id|on\w+|href|src)\s*=|url\s*\(")
            if token == "</svg>":
                depth -= 1
        self.assertEqual(depth, 0)
        self.assertIn("document.querySelector('#overview svg svg')", self.page)
        self.assertIn("document.querySelectorAll('#pcb .pcb button[data-x]')", self.page)
        self.assertEqual(re.findall(r'data-view="([^"]+)" data-x=', self.page), ["crop1", "crop2"])
        overview = self.page.split('id="overview"')[1].split("</div>")[0]
        self.assertGreaterEqual(overview.count("<svg "), 2)

    def test_deep_rules_and_crop(self):
        panel = self.page.split('id="pcb"')[1].split("</section>")[0]
        body = panel.split('<table class="deep-rules">')[1].split("<tbody>")[1].split("</tbody>")[0]
        self.assertEqual(body.count("<tr>"), 8)
        for rule in ("CLEARANCE_RISK", "UNROUTED_NET", "DRILL_RING_RISK", "NPTH_COPPER_INTRUSION", "EDGE_CLEARANCE",
                     "POWER_TRACE_THIN", "DECOUPLING_TOO_FAR", "CRYSTAL_TOO_FAR"):
            self.assertIn("PCB_" + rule, body)
        self.assertIn("4.5 / 4.0 mil", body)
        self.assertIn("PCB_CLEARANCE_RISK</td><td>P0</td><td>1</td>", body)
        for text in ("C3.1", "NRST", "-3.0 mil", "-0.0762 mm", "<figure><svg ", "DEEP #1"):
            self.assertIn(text, panel)

    def test_schematic_demo_findings(self):
        panel = self.page.split('id="pcb"')[1].split("</section>")[0]
        for text in ("4 项原理图图面检查", "SCH_SYMBOL_OVERLAP", "SCH_LABEL_OVERLAP", "SCH_OUT_OF_FRAME", "KEY_UP",
                     "SCH_IN_TITLE_BLOCK", "1 个器件、0 个端口侵入标题栏",
                     "5.39", "1170 × 825", "1 个器件、1 个端口越界", "0 误报", "不阻断固件草稿生成"):
            self.assertIn(text, panel)

    def test_open_hardware_entries_and_totals(self):
        panel = self.page.split('id="evidence"')[1].split('id="open-hardware"')[1].split("</article>")[0]
        self.assertIn('<div class="scroll"><table class="hardware">', panel)
        self.assertIn(".hardware{min-width:1120px;table-layout:fixed", self.page)
        self.assertIn(".hardware th:nth-child(1){width:7%}", self.page)
        self.assertIn(".hardware th:nth-child(1),.hardware td:nth-child(1),.hardware td:nth-child(3),"
                      ".hardware td:nth-child(n+4):nth-child(-n+7){white-space:nowrap}", self.page)
        body = panel.split("<tbody>")[1].split("</tbody>")[0]
        self.assertNotIn("<a ", body)
        rows = [re.findall(r"<td>(.*?)</td>", row) for row in re.findall(r"<tr>(.*?)</tr>", body)]
        self.assertEqual(len(rows), 17)
        self.assertEqual([r[0] for r in rows[9:11]], ["10 默认", "10 切板"])
        self.assertEqual(len({r[0].split()[0] for r in rows}), 16)
        self.assertEqual({r[2] for r in rows}, {"Apache-2.0", "MIT", "CERN-OHL-P-2.0"})
        for row in rows:
            self.assertRegex(row[8], r"^[\w.-]+/[\w.-]+$")
        self.assertEqual(max(float(v) for row in rows for v in row[3].split("/")), 1921.2)
        totals = [sum(int(r[6].split("/")[i]) for r in rows) for i in (0, 1)]
        self.assertEqual(totals, [318, 61])
        for text in ("16/16", "17 入口", "零崩溃", "1.9212s", "断路误报", "破环误报",
                     "4.5 → 4.0 mil", f"{totals[0]} → {totals[1]}"):
            self.assertIn(text, panel)

    def test_separate_evidence_tables(self):
        for token in ("STM32F103C8T6", "CH32V203C8T6", "L5-compile", "STC89C52RC", "L6",
                      "2026-12-25", "路径 A", "6 厂商 · 9/9", "路径 B", "独立记账"):
            self.assertIn(token, self.page)
        bodies = re.findall(r'<table class="bench">.*?<tbody>(.*?)</tbody>', self.page, re.S)
        self.assertEqual([b.count("<tr>") for b in bodies], [9, 9])
        headers = re.findall(r'<table class="bench"><thead>(.*?)</thead>', self.page, re.S)
        self.assertIn("02 / 门禁阻断", headers[1])
        for model in (
            "GPT-6.3-Astra (Medium)",
            "Claude Opus 5.5 (Medium)",
            "Grok 4.7",
            "MiniMax-M4",
            "腾讯混元 4（Tencent Hunyuan 4）",
        ):
            self.assertIn(model, bodies[1])
        self.assertNotIn("<td>GPT-6</td>", bodies[1])
        self.assertNotIn("Token", bodies[1])


if __name__ == "__main__":
    unittest.main()
