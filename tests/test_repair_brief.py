"""上游画板返工单、三端输出与底层写入边界的离线回归。"""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli, mcp_server, pcb_layout
from pinbridge_eda.diff_engine import write_diff_bundle
from pinbridge_eda.firmware.storage_and_gate import translate_drc_violations
from pinbridge_eda.hal_adapters import write_hal_file_protected
from pinbridge_eda.repair_brief import _safe_basename, _sanitize_text, build_repair_brief
from pinbridge_eda.topology.polarity_analyzer import _analyze_pin_polarity
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.web.services.analysis_pcb import run_analyze
from test_web_frontend_structure import node_workbench, read_workbench


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NORMAL = EXAMPLES / "01_normal_stm32_board"
FAULTY = EXAMPLES / "02_faulty_diagnostics_board"
PCB = EXAMPLES / "04_pcb_layout_demo"
ESP = EXAMPLES / "06_esp32_strapping_demo"


class RepairBriefTests(unittest.TestCase):
    def test_interface_overlap_in_project_analysis(self):
        old = [{"code": code, "severity": "warning", "targets": [target], "message": code}
               for code, target in (("I2C_MISSING_PULLUP", "SCL"), ("TYPEC_CC_PULLDOWN_VALUE", "J1"),
                                    ("TYPEC_CC_MISSING_PULLDOWN", "J2"))]
        findings = [dict(code="I2C_PULLUP_MISSING", severity="warning", targets=nets, message="SCL")
                    for nets in (["SCL"], ["SCL", "SDA"])]
        findings.extend(dict(code="USBC_CC_RESISTOR_ISSUE", targets=[ref], severity="warning", message=msg)
                        for ref, msg in (("J1", "缺失"), ("J2", "阻值"), ("J1", "短接"), ("J2", "共用")))
        module = "pinbridge_eda.topology.project_analysis."
        with patch(module + "run_schematic_diagnostics", return_value={"issues": old}), \
             patch(module + "run_interface_checks", return_value=findings):
            result = analyze_project(NORMAL)["diagnostics"]
        self.assertEqual(result["issue_count"], 6)
        self.assertEqual(result["issues"][3]["targets"], ["SDA"])
        self.assertNotIn("SCL", result["issues"][3]["message"])
        self.assertEqual([i["message"] for i in result["issues"][4:]], ["短接", "共用"])

    def test_interface_advice_and_p1(self):
        codes = ("USBC_CC_RESISTOR_ISSUE", "I2C_PULLUP_MISSING", "XTAL_LOAD_CAP_ISSUE",
                 "REGULATOR_DECOUPLING_MISSING")
        issues = [dict(code=c, severity="warning") for c in codes]
        for hint in ("", "按本板配置核对"):
            for issue in issues:
                issue["fix_hint_zh"] = hint
            brief = build_repair_brief({"component_count": 2, "diagnostics": {"issues": issues}})
            self.assertEqual((brief["p0_count"], brief["p1_count"]), (0, 4))
            for item in brief["p1_warnings"]:
                self.assertTrue(item["message_zh"])
                self.assertTrue(item["fix_hint_zh"])
                if hint:
                    self.assertEqual(item["fix_hint_zh"], hint)

    def test_legacy_brief(self):
        brief = build_repair_brief({})
        self.assertNotIn("evidence_fingerprint", brief)
        self.assertNotIn("parse_coverage", brief)

    def test_normal_and_top_level_contract(self):
        rb = build_repair_brief(analyze_project(NORMAL))
        self.assertEqual(set(rb), {"evidence_fingerprint", "parse_coverage", "check_statuses", "all_requested_checks_passed", "status", "ready_for_firmware", "p0_count", "p1_count",
                                   "p0_blockers", "p1_warnings", "disclaimer_zh", "prompt_markdown"})
        self.assertEqual(rb["status"], "pass")
        self.assertTrue(rb["ready_for_firmware"])
        self.assertEqual((rb["p0_count"], rb["p1_count"]), (0, 0))
        for text in ("NormalStm32Board", "U1", "P0", "P1", "重跑体检", rb["disclaimer_zh"]):
            self.assertIn(text, rb["prompt_markdown"])

    def test_faulty_board_localizes_parse_and_diagnostics(self):
        analysis = analyze_project(FAULTY)
        rb = build_repair_brief(analysis)
        self.assertEqual(rb["status"], "blocked")
        self.assertFalse(rb["ready_for_firmware"])
        self.assertEqual(rb["p0_count"], len(rb["p0_blockers"]))
        self.assertEqual(rb["p1_count"], len(rb["p1_warnings"]))
        errors = {item["code"]: item for item in rb["p0_blockers"]}
        self.assertEqual(set(errors), {"PARSE_WARNING", "NET_CASE_MISMATCH", "DUPLICATE_DESIGNATOR"})
        warning = errors["PARSE_WARNING"]
        self.assertEqual((warning["source"], warning["file"], warning["line"]), ("parse", "P1.esch2", 162))
        self.assertIn("P1.esch2:162", rb["prompt_markdown"])
        self.assertNotIn("MainSch", json.dumps(rb))
        issue = errors["NET_CASE_MISMATCH"]
        translated = translate_drc_violations(diagnostics=analysis["diagnostics"])
        expected = next(row for row in translated if row["code"] == issue["code"])
        self.assertEqual(issue["targets"], expected["highlight_targets"])
        self.assertEqual(issue["fix_hint_zh"], expected["fix_hint_zh"])
        self.assertIn("NET_TYPO_SUSPECT", {i["code"] for i in rb["p1_warnings"]})

    def test_reset_net_case_brief_avoids_unrelated_power_example(self):
        issue = {"severity": "error", "code": "NET_CASE_MISMATCH",
                 "targets": ["NRST", "Nrst"], "message": "复位网大小写冲突"}
        brief = build_repair_brief({"component_count": 2, "diagnostics": {"issues": [issue]}})
        self.assertFalse(brief["ready_for_firmware"])
        self.assertEqual(brief["p0_blockers"][0]["targets"], ["NRST", "Nrst"])
        self.assertIn("统一", brief["p0_blockers"][0]["fix_hint_zh"])
        self.assertNotIn("VCC_3V3", brief["prompt_markdown"])

    def test_boot_strap_does_not_inherit_shared_rail_switch_polarity(self):
        pin = {"pin_num": "44", "pin_name": "BOOT0"}
        for rail, other in (("GND", "VCC_3V3"), ("VCC_3V3", "GND"), ("BOOT0_3V3", "GND")):
            with self.subTest(rail=rail):
                switch = {"id": "sw", "designator": "SW1", "pins": [
                    {"pin_num": "1", "net": rail}, {"pin_num": "2", "net": other}]}
                topology = {"components": {"sw": switch},
                            "nets": {rail: {"pins": [{"comp_id": "sw", "pin_num": "1"}]}}}
                summary, hints = _analyze_pin_polarity(pin, rail, "RESET_BOOT", {"u"}, topology, {})
                if rail == "BOOT0_3V3":
                    self.assertIn("SW1", summary)
                    self.assertIn("active_low", hints)
                    continue
                self.assertIn(rail, summary)
                self.assertNotIn("SW1", summary)
                self.assertEqual(hints, [])

    def test_orphan_and_missing_schematic_not_double_counted(self):
        for health in ({"is_orphan_index": True}, {"status": "incomplete", "has_schematics": True},
                       {"has_schematics": False}):
            with self.subTest(health=health):
                rb = build_repair_brief({
                    "project_health": health, "component_count": 2,
                    "parse_warnings": [{"code": c} for c in ("ORPHAN_INDEX_FILE", "MISSING_SCHEMATIC_FILES")],
                })
                self.assertEqual([i["code"] for i in rb["p0_blockers"]], ["INCOMPLETE_PROJECT"])
                self.assertFalse(rb["ready_for_firmware"])

    def test_empty_schematic(self):
        for analysis in ({"project_health": {"status": "no_components", "has_schematics": True}},
                         {"component_count": 0, "schematic_count": 1}):
            rb = build_repair_brief({**analysis, "parse_warnings": [{"code": "EMPTY_SCHEMATIC"}]})
            self.assertEqual([i["code"] for i in rb["p0_blockers"]], ["EMPTY_SCHEMATIC"])
            self.assertFalse(rb["ready_for_firmware"])
        self.assertFalse(build_repair_brief({})["ready_for_firmware"])

    def test_diagnostic_severity_filter(self):
        issues = [{"severity": s, "code": c, "message": c} for s, c in (
            ("info", "INFO"), ("warning", "I2C_MISSING_PULLUP"), ("warning", "POWER_RAIL_NO_DECOUPLING"),
            ("warning", "TYPEC_CC_MISSING_PULLDOWN"))]
        rb = build_repair_brief({"component_count": 2, "diagnostics": {"issues": issues}})
        self.assertEqual(rb["status"], "warning_only")
        self.assertTrue(rb["ready_for_firmware"])
        self.assertEqual([i["code"] for i in rb["p1_warnings"]], [i["code"] for i in issues[1:]])

    def test_pcb_issues_and_pad_locations(self):
        layout = pcb_layout.inspect_and_render_pcb_layout(PCB)
        rb = build_repair_brief(analyze_project(PCB), layout_check=layout)
        self.assertIs(rb["ready_for_firmware"], False)
        self.assertEqual(rb["status"], "blocked")
        self.assertIn("PCB_CLEARANCE_RISK", [i["code"] for i in rb["p0_blockers"]])
        items = {i["code"]: i for i in rb["p1_warnings"] if i["source"] == "pcb_layout"}
        self.assertEqual(items["PCB_COMPONENT_OVERLAP_SUSPECT"]["components"], ["C3", "R2"])
        silk = items["PCB_SILKSCREEN_ON_PAD"]
        self.assertEqual((silk["side"], silk["targets"], silk["pad_nums"]), ("top", ["R3"], ["1"]))
        self.assertIn("焊盘 1", rb["prompt_markdown"])

    def test_render_failure_and_skipped_pcb(self):
        layout = {"has_pcb": True, "render_failed": True, "issues": [{"code": "CHECK", "severity": "error"}]}
        rb = build_repair_brief({"component_count": 1}, layout_check=layout)
        self.assertEqual([i["code"] for i in rb["p1_warnings"]], ["PCB_RENDER_FAILED", "CHECK"])
        self.assertTrue(rb["ready_for_firmware"])
        for override in ({"has_pcb": False}, {"pcb_skipped": True}):
            self.assertEqual(build_repair_brief({}, layout_check={**layout, **override})["p1_count"], 0)

    def test_pcb_present_but_deep_check_skipped_notice(self):
        # Grok Build P1 #4: has_pcb=True without PCB deep check must disclose skipped_checks and warn in markdown.
        notice = "工程含 PCB 但本轮未执行 PCB 深度检查，仅覆盖原理图范围，不可视为全板通过"
        pcb_analysis = analyze_project(PCB)
        for label, layout in (("none", None), ("skipped", {"has_pcb": True, "pcb_skipped": True})):
            with self.subTest(label=label):
                rb = build_repair_brief(pcb_analysis, layout_check=layout)
                self.assertEqual(rb["check_statuses"]["pcb_deep_check"], "SKIPPED")
                self.assertIn("pcb_deep_check", rb["skipped_checks"])
                self.assertIn(notice, rb["prompt_markdown"])
        # No-PCB board and PCB board with deep check executed must stay unchanged (no skipped_checks key).
        normal_rb = build_repair_brief(analyze_project(NORMAL))
        self.assertNotIn("skipped_checks", normal_rb)
        self.assertNotIn(notice, normal_rb["prompt_markdown"])
        pcb_checked_rb = build_repair_brief(pcb_analysis, layout_check=pcb_layout.inspect_and_render_pcb_layout(PCB))
        self.assertNotIn("skipped_checks", pcb_checked_rb)
        self.assertNotIn(notice, pcb_checked_rb["prompt_markdown"])

    def test_cli_pcb_without_view_carries_skipped_notice(self):
        notice = "工程含 PCB 但本轮未执行 PCB 深度检查，仅覆盖原理图范围，不可视为全板通过"
        out_txt = io.StringIO()
        out_json = io.StringIO()
        with redirect_stdout(out_txt):
            self.assertEqual(cli.main(["analyze", str(PCB), "--repair-brief"]), 0)
        with redirect_stdout(out_json):
            self.assertEqual(cli.main(["analyze", str(PCB), "--repair-brief", "--json"]), 0)
        self.assertIn(notice, out_txt.getvalue())
        rb = json.loads(out_json.getvalue())["repair_brief"]
        self.assertIn("pcb_deep_check", rb["skipped_checks"])
        self.assertIn(notice, rb["prompt_markdown"])

    def test_esp32_strapping_and_l4_fallback(self):
        analysis = analyze_project(ESP)
        rb = build_repair_brief({**analysis, "l4_constraints": None})
        self.assertEqual(rb["status"], "warning_only")
        strap = next(i for i in rb["p1_warnings"] if i["pin_name"] == "GPIO12")
        self.assertEqual(strap["code"], "STRAPPING_PIN_BOOT_SENSITIVE")
        self.assertEqual(strap["targets"], ["U1", "U1.14", "AUX_FLAG"])
        self.assertIn("PULL_CONFLICT", strap["rule_id"])

    def test_input_only_output_is_p0(self):
        analysis = analyze_project(ESP)
        pin = next(p for p in analysis["mcu"]["pins"] if p["pin_name"] == "GPIO34")
        pin["role"] = "LED"
        rb = build_repair_brief(analysis)
        self.assertFalse(rb["ready_for_firmware"])
        hit = rb["p0_blockers"][0]
        self.assertEqual(hit["code"], "INPUT_ONLY_OUTPUT_FORBIDDEN")
        self.assertEqual(hit["source"], "l4_constraints")
        self.assertEqual(hit["targets"], ["U1", "U1.6", "KEY_USER"])
        self.assertIn("U1.6", rb["prompt_markdown"])

    def test_precomputed_l4_priority_and_target_deduplication(self):
        hit = {"code": "USB_DATA_GPIO_CONFLICT", "pin_num": "2", "net": "U1",
               "pin_name": "USB_DP", "message_zh": "差分脚误用", "rule_id": "L4_USB_DATA_GPIO_PROTECTED"}
        with patch("pinbridge_eda.repair_brief.evaluate_l4_pin_constraints", side_effect=AssertionError):
            rb = build_repair_brief({"mcu": {"designator": "U1"}, "l4_constraints": {"errors": [hit]}})
        self.assertEqual(rb["status"], "blocked")
        self.assertEqual(rb["p0_blockers"][0]["targets"], ["U1", "U1.2"])
        self.assertIn("USB", rb["p0_blockers"][0]["fix_hint_zh"])

    def test_deterministic_no_mutations_or_shared_output_lists(self):
        analysis = analyze_project(ESP)
        layout = pcb_layout.inspect_and_render_pcb_layout(PCB)
        original = copy.deepcopy((analysis, layout))
        rb = build_repair_brief(analysis, layout_check=layout)
        self.assertEqual(rb, build_repair_brief(analysis, layout_check=layout))
        rb["p1_warnings"][-1]["targets"].append("changed")
        rb["p1_warnings"][-1]["components"].clear()
        self.assertEqual((analysis, layout), original)

    def test_paths_redacted_in_every_source_and_markdown(self):
        drive = "Z" + ":"
        paths = [
            drive + r"\secret folder\job\page.esch2", drive + "/secret/job/page.esch2",
            drive + r"\team's secret, rev (2)\job\page.esch2",
            r"\\server\secret\job\page.esch2", "file:///" + drive + "/secret/job/page.esch2",
            "file://server/secret/page.esch2", "\\\\?\\" + drive + r"\secret\job\page.esch2",
            *["/" + root + "/secret/job/page.esch2" for root in ("home", "Users", "tmp", "var", "private", "mnt")],
        ]
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(_safe_basename(path), "page.esch2")
                self.assertEqual(_sanitize_text("读取 " + path + ":3 失败"), "读取 page.esch2:3 失败")
                issue = {"code": path, "severity": "error", "message": path, "targets": [path]}
                analysis = {
                    "project_name": path, "mcu": {"name": path, "designator": path},
                    "parse_warnings": [{"file": path, "line": 3, "message": path}],
                    "diagnostics": {"issues": [issue]},
                    "l4_constraints": {"warnings": [dict.fromkeys(
                        ("code", "message_zh", "pin_name", "net", "pin_num", "rule_id", "fix_hint_zh"), path)]},
                }
                layout = {"has_pcb": True, "issues": [{**issue, "side": path, "pad_nums": [path], "components": [path]}]}
                rb = build_repair_brief(analysis, layout_check=layout)
                for text in (rb["prompt_markdown"], json.dumps(rb, ensure_ascii=False)):
                    for forbidden in ("secret", "server", "file://", drive, "\\", "job/"):
                        self.assertNotIn(forbidden, text.replace("\\n", ""))
                    self.assertIn("page.esch2", text)

    def test_multiple_paths_preserve_context_and_net_names(self):
        msg = "检查 " + "/tmp" + "/secret/a.svg 与 " + "/home" + "/secret/b.svg"
        self.assertEqual(_sanitize_text(msg), "检查 a.svg 与 b.svg")
        self.assertEqual(_sanitize_text("I/O CC1/CC2 /RESET"), "I/O CC1/CC2 /RESET")
        for name in ("folder/board", r"folder\board", "Z" + ":board"):
            self.assertIn("工程：board", build_repair_brief({"project_name": name})["prompt_markdown"])


class RepairBriefInterfaceTests(unittest.TestCase):
    def cli_output(self, project, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["analyze", str(project), *args]), 0)
        return out.getvalue()

    def test_cli_default_compact_unchanged(self):
        with patch.object(cli, "build_repair_brief", side_effect=AssertionError):
            default = json.loads(self.cli_output(ESP, "--compact", "--json"))
        self.assertNotIn("repair_brief", default)
        enabled = json.loads(self.cli_output(ESP, "--compact", "--repair-brief", "--json"))
        self.assertEqual(enabled.pop("repair_brief"), build_repair_brief(analyze_project(ESP)))
        self.assertEqual(default, enabled)

    def test_cli_plain_review_and_json_agree(self):
        expected = build_repair_brief(analyze_project(FAULTY))
        self.assertEqual(self.cli_output(FAULTY, "--repair-brief", "--review"), expected["prompt_markdown"] + "\n")
        self.assertEqual(json.loads(self.cli_output(FAULTY, "--repair-brief", "--json"))["repair_brief"], expected)

    def test_cli_pcb_view_does_not_print_paths_with_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = ("--repair-brief", "--pcb-view-dir", tmp)
            result = json.loads(self.cli_output(PCB, *args, "--json"))
            expected = build_repair_brief(analyze_project(PCB), layout_check=result["layout_check"])
            self.assertEqual(result["repair_brief"], expected)
            self.assertEqual(self.cli_output(PCB, *args), expected["prompt_markdown"] + "\n")

    def test_mcp_schema_and_counts(self):
        tools = mcp_server._tool_definitions()
        self.assertEqual((len(tools), len(mcp_server._prompt_definitions())), (6, 3))
        schema = next(t["inputSchema"] for t in tools if t["name"] == "pinbridge_analyze")
        self.assertNotIn("include_repair_brief", schema["required"])
        option = schema["properties"]["include_repair_brief"]
        self.assertEqual(option["type"], "boolean")
        self.assertIs(option["default"], False)

    def test_mcp_optional_brief_all_modes(self):
        for mode in ("compact", "review", "full"):
            args = {"project_path": str(ESP), "mode": mode}
            normal = mcp_server._execute_tool("pinbridge_analyze", args)
            self.assertNotIn("repair_brief", normal)
            enabled = mcp_server._execute_tool("pinbridge_analyze", {**args, "include_repair_brief": True})
            self.assertEqual(enabled.pop("repair_brief"), build_repair_brief(analyze_project(ESP)))
            self.assertEqual(normal, enabled)

    def test_mcp_rejects_non_boolean(self):
        for value in (1, None, "true"):
            with self.assertRaises(mcp_server.McpProtocolError) as error:
                mcp_server._execute_tool("pinbridge_analyze", {"project_path": str(ESP), "include_repair_brief": value})
            self.assertEqual(error.exception.code, mcp_server.JSONRPC_INVALID_PARAMS)

    def test_web_friendly_name_and_layout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, PINBRIDGE_HOME=tmp):
            data = run_analyze(str(PCB))
        name = data["analysis"]["project_name"]
        self.assertIn("示例4", name)
        self.assertIn(name, data["repair_brief"]["prompt_markdown"])
        self.assertIn("PCB_SILKSCREEN_ON_PAD", data["repair_brief"]["prompt_markdown"])
        self.assertEqual(data["repair_brief"], build_repair_brief(data["analysis"], layout_check=data["layout_check"]))

    def test_workbench_copy_feedback_and_legacy_payload(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable")
        static = EXAMPLES.parent / "src" / "pinbridge_eda" / "web" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="btnCopyRepairBrief" data-role="copy-repair-brief"', html)
        js = read_workbench(static)
        self.assertIn("  init();", js)
        checks = r"""
const assert = require("node:assert/strict");
const nodes = {}, timers = [], copied = [], notices = [];
globalThis.document = {getElementById(id) {
  return nodes[id] ||= {classList:{toggle(k,v){this[k]=v;}},setAttribute(k,v){this[k]=v;}};
}};
globalThis.setTimeout = fn => timers.push(fn);
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: {clipboard:{writeText(text){copied.push(text);return {then(ok){ok();}};}}}
});
toast = msg => notices.push(msg);
const btn = $("btnCopyRepairBrief");
for (const status of ["blocked", "warning_only", "pass"]) {
  const rb = {status, prompt_markdown:"正文 " + status, disclaimer_zh:"声明",
              p0_count:Number(status === "blocked"),p1_count:Number(status !== "pass")};
  renderRepairBrief(rb);
  assert.equal(btn.classList.hidden, false);
  assert.equal(btn["data-status"], status);
  assert.equal(btn.title, rb.disclaimer_zh);
  assert.equal($("repairBriefCounts").textContent, "P0 " + rb.p0_count + " · P1 " + rb.p1_count);
  btn.onclick();
  assert.equal(copied.pop(), rb.prompt_markdown);
  assert.match(notices.pop(), /已复制/);
  assert.equal($("repairBriefLabel").textContent, "已复制 ✓");
  timers.pop()();
  assert.equal($("repairBriefLabel").textContent, "复制画板返工单");
}
renderRepairBrief(undefined);
assert.equal(btn.classList.hidden, true);
assert.equal(btn.onclick, null);
"""
        subprocess.run([node, "-"], input=node_workbench(js, checks), encoding="utf-8", check=True, timeout=10)


class LinkedOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layout = pcb_layout.extract_pcb_layout(PCB)
        cls.check = pcb_layout.check_pcb_layout(cls.layout)

    def assert_protected(self, name, action, *, user_file=False, first_output=None):
        for kind in ("hardlink", "symlink"):
            with self.subTest(kind=kind, name=name), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "original"
                target.write_text("untouched", encoding="utf-8")
                out = Path(tmp) / "output"
                out.mkdir()
                if user_file:
                    (out / "hal.c").write_text("manual", encoding="utf-8")
                link = out / name
                if kind == "hardlink":
                    os.link(target, link)
                else:
                    try:
                        link.symlink_to(target)
                    except (OSError, NotImplementedError):
                        # 无创建符号链接权限时，模拟文件系统的链接判定，仍验证调用路径。
                        link.touch()
                        original = Path.is_symlink
                        with patch.object(Path, "is_symlink", lambda p: p == link or original(p)):
                            with self.assertRaises(PermissionError):
                                action(out)
                        continue
                with self.assertRaises(PermissionError):
                    action(out)
                self.assertEqual(target.read_text(encoding="utf-8"), "untouched")
                if first_output:
                    self.assertFalse((out / first_output).exists())
                if user_file:
                    self.assertEqual((out / "hal.c").read_text(encoding="utf-8"), "manual")

    def test_diff_preflights_all_outputs(self):
        revisions = EXAMPLES / "03_revision_v1_v2"
        for name in ("diff_report.md", "diff_summary.json", "board_pins.patch"):
            self.assert_protected(name, lambda out: write_diff_bundle(revisions / "v1", revisions / "v2", out),
                                  first_output="diff_report.md" if name != "diff_report.md" else None)

    def test_overview_and_crops_preflight(self):
        for name in ("pcb_overview.svg", "crop_1_overlap.svg", "crop_2_silk.svg"):
            self.assert_protected(name, lambda out: pcb_layout.render_pcb_views(self.layout, self.check, out),
                                  first_output="pcb_overview.svg" if name.startswith("crop") else None)

    def test_direct_draw(self):
        view = pcb_layout._viewport(self.layout["board_bbox"], False)
        self.assert_protected("view.svg", lambda out: pcb_layout._draw(out / "view.svg", self.layout, view, [], "test"))

    def test_hal_target_and_new_file(self):
        def write(out):
            write_hal_file_protected(out / "hal.c", "draft")

        self.assert_protected("hal.c", write)
        self.assert_protected("hal.c.new", write, user_file=True)

    def test_parent_link_rejected_before_mkdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "linked"
            child = link / "new"
            original = Path.is_symlink
            with patch.object(Path, "is_symlink", lambda p: p == link or original(p)):
                with self.assertRaises(PermissionError):
                    write_hal_file_protected(child / "hal.c", "draft")
                with self.assertRaises(PermissionError):
                    pcb_layout.render_pcb_views(self.layout, self.check, child)
                with self.assertRaises(PermissionError):
                    write_diff_bundle(NORMAL, NORMAL, child, report_only=True)
            self.assertFalse(link.exists())
