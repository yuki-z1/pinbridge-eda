"""Offline host workflow, using only synthetic snapshots and public fixtures."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.agent_workflow import (
    WorkflowProfile, _diff_requirements, load_workflow_profile, parse_native_check_payload, run_agent_gate,
)
from pinbridge_eda.cli import main
from pinbridge_eda.convergence import _workspace
from pinbridge_eda.requirements import extract_requirements_draft, record_approved_requirement_change

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
READY = "READY_FOR_NEXT_STAGE"
BLOCKED = "BLOCKED_INCOMPLETE"
FIX = "MUST_FIX_P0"
HOLD = "FUNCTIONAL_REGRESSION_HOLD"
ESCALATE = "ESCALATE_TO_HUMAN"


def snapshot(errors=(), warnings=(), **extra):
    def items(codes):
        return [dict(code=c, targets=["U1"], message_zh="风险 " + c) for c in codes]

    return dict(project_name="演示", diagnostics={"issues": []},
                repair_brief=dict(p0_blockers=items(errors), p1_warnings=items(warnings)), **extra)


def keys_board():
    pins = [dict(pin_num=str(i), net=f"KEY{i}", role="GPIO", peers=[dict(designator=f"K{i}")])
            for i in (1, 3)]
    data = snapshot(mcu=dict(designator="U1", name="Chip", pins=pins),
                    components=[dict(designator=k, name="Switch") for k in ("K1", "K3")],
                    power_summary=dict(power_rails=["VCC", "GND"]))
    req = extract_requirements_draft(data)
    req["manual_verify_items"] = [dict(id="trial", description="抢答防误触发", stage="hardware_bench",
                                       status="verified", blocks_gate=True, required_evidence="按键实测记录",
                                       evidence_ref="记录第 3 页")]
    req["user_decisions"] = [dict(id="keys", confirmed_requirement="K1 和 K3 独立触发",
                                  user_quote="两个按键都要保留", linked_manual_ids=["trial"],
                                  linked_component_ids=["component-K1", "component-K3"],
                                  linked_interface_ids=["interface-1", "interface-3"])]
    return data, req


def swap_keys(data):
    a, b = data["mcu"]["pins"]
    a["net"], b["net"] = b["net"], a["net"]


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = _workspace()
        self.root = tmp.__enter__()
        self.addCleanup(tmp.__exit__, None, None, None)
        self.path = self.root / "analysis.json"
        self.run_dir = self.root / "ledger"

    def write(self, value):
        self.path.write_text(json.dumps(value), encoding="utf-8")

    def gate(self, data, stage="S2_SCH", folder="ledger", **options):
        self.write(data)
        return run_agent_gate(self.path, self.root / folder, stage, **options)

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            status = main(["agent-gate", "--json", *map(str, args)])
        return status, json.loads(out.getvalue())

    def test_blocked_keeps_fail_and_lists_missing_evidence(self):
        # Grok Build P1 #1/#2: BLOCKED_INCOMPLETE must not swallow FAIL or claim no pending risk.
        data = snapshot(native_report={"drc": [{"severity": "error", "message": "short"}]},
                        target_compile={"status": "toolchain_missing"})
        row = self.gate(data, stage="S5_FINAL", folder="blocked-with-fail",
                        native_kind="drc", target_compile=True, profile={"require_native_check": True})
        self.assertEqual(row["decision"], BLOCKED)
        self.assertEqual(row["check_statuses"]["native_drc"], "FAIL")
        self.assertEqual(row["check_statuses"]["target_compile"], "UNAVAILABLE")
        self.assertIn("target_compile UNAVAILABLE", row["decision_reasons"])
        self.assertIn("另存在失败项：native_drc FAIL", row["decision_reasons"])
        report = (self.root / "blocked-with-fail" / "workflow_report.md").read_text("utf-8")
        todo = report.split("### 待办 P0 / P1", 1)[1].split("## 已接受的 P1 风险与用户理由", 1)[0]
        self.assertNotIn("无待办风险", todo)
        self.assertIn("- P0 native_drc FAIL", todo)
        self.assertIn("阻断 target_compile UNAVAILABLE", todo)
        self.assertIn("工具链", todo)

        # STALE_EVIDENCE combined with UNKNOWN native check must not swallow missing.
        project = next(EXAMPLES.glob("01*"))
        stale_report = self.root / "stale.json"
        stale_report.write_text(json.dumps({"project_fingerprint": "0" * 64}), "utf-8")
        bad_native = self.root / "bad_native.json"
        bad_native.write_text("{bad", "utf-8")
        stale_row = run_agent_gate(project, self.root / "stale-and-unknown", "S2_SCH",
                                   evidence_report=stale_report, native_report=bad_native)
        self.assertEqual(stale_row["decision"], BLOCKED)
        self.assertIn("native_erc UNKNOWN", stale_row["decision_reasons"])
        self.assertTrue(any("evidence_binding FAIL" in r for r in stale_row["decision_reasons"]))
        self.assertTrue(any("STALE_EVIDENCE" in r for r in stale_row["decision_reasons"]))

        # Pure BLOCKED_INCOMPLETE with effective_total == 0 must never say 无待办风险.
        for label, raw, expect in (("unavail", self.root / "missing.json", "UNAVAILABLE"),
                                   ("unknown", bad_native, "UNKNOWN")):
            pure = self.gate(snapshot(), stage="S2_SCH", folder="pure-" + label, native_report=raw)
            self.assertEqual(pure["decision"], BLOCKED)
            self.assertEqual(pure["effective_total"], 0)
            pure_report = (self.root / ("pure-" + label) / "workflow_report.md").read_text("utf-8")
            pure_todo = pure_report.split("### 待办 P0 / P1", 1)[1].split("## 已接受的 P1 风险与用户理由", 1)[0]
            self.assertNotIn("无待办风险", pure_todo)
            self.assertIn(f"阻断 native_erc {expect}", pure_todo)
            self.assertIn("原生 ERC", pure_todo)

        # Pure FUNCTIONAL_REGRESSION_HOLD with effective_total == 0 must never say 无待办风险.
        for a, b in (("U1.1", "U1.3"), ("U1.3", "U1.1")):
            hold = self.gate(snapshot(topology_summary=dict(net_endpoints={"KEY1": [a], "KEY3": [b]})),
                             stage="S2_SCH", folder="hold-zero")
        self.assertEqual(hold["decision"], HOLD)
        self.assertEqual(hold["effective_total"], 0)
        hold_report = (self.root / "hold-zero" / "workflow_report.md").read_text("utf-8")
        hold_todo = hold_report.rsplit("### 待办 P0 / P1", 1)[1].split("## 已接受的 P1 风险与用户理由", 1)[0]
        self.assertNotIn("无待办风险", hold_todo)
        self.assertIn("功能退化阻断", hold_todo)

    def test_ready_discloses_skipped_checks(self):
        # Grok Build P1 #3: READY_FOR_NEXT_STAGE must disclose SKIPPED checks instead of saying 未决问题为零.
        for stage in ("S2_SCH", "S5_FINAL"):
            row = self.gate(snapshot(), stage=stage, folder="ready-" + stage)
            self.assertEqual(row["decision"], READY)
            self.assertTrue(row["skipped_checks"])
            reason = row["decision_reasons"][0]
            self.assertIn(f"本阶段已请求项通过，仍有 {len(row['skipped_checks'])} 项未执行", reason)
            self.assertIn("SKIPPED：", reason)
            self.assertIn("不构成整板最终签核", reason)
            self.assertNotIn("未决问题为零", reason)

        # When every known check is requested and passes (skipped_checks == []), keep exact original message.
        full_data = snapshot(
            pcb_consistency=dict(checked=True, ok=True),
            deep_check={"issues": []},
            verification=dict(ok=True, errors=[], gpio_mapping={"errors": 0}),
            syntax_check=dict(ok=True, errors=[], verification_level="static_only"),
            target_compile=dict(status="compiled"),
        )
        full_data["visual_review_requested"] = True
        full_data["visual_review_executed"] = True
        full_data["visual_review"] = {"status": "PASS"}
        native_ok = self.root / "native_ok.json"
        native_ok.write_text("[]", "utf-8")
        # Both native_erc and native_drc are in _CHECKS; patch skipped_checks to empty to test the zero-skip branch.
        with patch("pinbridge_eda.agent_workflow._checks", return_value=dict(
            requested_checks=list(("schematic_diagnostics", "l4_constraints", "pcb_consistency",
                                   "pcb_deep_check", "visual_review", "pin_netlist", "gpio_mapping",
                                   "host_syntax", "target_compile", "native_erc", "native_drc")),
            skipped_checks=[], native_report=None,
            check_statuses={k: "PASS" for k in (
                "schematic_diagnostics", "l4_constraints", "pcb_consistency", "pcb_deep_check",
                "visual_review", "pin_netlist", "gpio_mapping", "host_syntax", "target_compile",
                "native_erc", "native_drc")},
            all_requested_checks_passed=True,
        )):
            full_row = self.gate(full_data, stage="S5_FINAL", folder="ready-all")
        self.assertEqual(full_row["decision"], READY)
        self.assertEqual(full_row["skipped_checks"], [])
        self.assertEqual(full_row["decision_reasons"], ["本阶段所请求检查均为 PASS，未决问题为零"])

    def test_optional_checks(self):
        original = self.gate(snapshot())
        self.assertEqual(set(original["check_statuses"]), {
            "schematic_diagnostics", "l4_constraints", "pcb_consistency", "pcb_deep_check",
            "visual_review", "pin_netlist", "gpio_mapping", "host_syntax", "target_compile",
            "native_erc", "native_drc"})
        self.assertNotIn("evidence_binding", original["skipped_checks"] + original["requested_checks"])
        project = next(EXAMPLES.glob("01*"))
        from pinbridge_eda.requirements import extract_requirements_draft
        req = extract_requirements_draft(project)
        first = run_agent_gate(project, self.root / "other", "S2_SCH", requirements=req)
        self.assertFalse(first["requirements_check"]["has_regression"])
        for path in (self.root / "missing.json", self.root / "invalid.json"):
            if path.name == "invalid.json":
                path.write_text("[]", "utf8")
            code, err = self.cli(project, "--stage", "S2_SCH", "--run-dir", self.root / "bad",
                                 "--evidence-report", path)
            self.assertEqual(code, 2)
            self.assertNotIn(self.root.name, str(err))
        for report, state, decision in ((first, "PASS", READY), ({}, "UNKNOWN", BLOCKED)):
            row = run_agent_gate(project, self.root / state, "S2_SCH", evidence_report=report)
            self.assertEqual(row["check_statuses"]["evidence_binding"], state)
            self.assertEqual(row["decision"], decision)

    def test_requirements_lock_and_reuse(self):
        data, req = keys_board()
        req["user_decisions"][0]["notes"] = str(self.root / "private.txt")
        first = self.gate(data, requirements=req)
        self.assertEqual(first["decision"], READY)
        self.assertEqual(first["check_statuses"]["requirements_evidence"], "PASS")
        self.assertIn("requirements_evidence", first["requested_checks"])
        self.assertEqual(first["requirements_baseline_status"], "LOCKED")
        self.assertEqual(len(first["requirements_fingerprint"]), 64)
        self.assertEqual(self.gate(data, requirements=req)["requirements_baseline_status"], "UNCHANGED")
        baseline = self.run_dir / "requirements_baseline.json"
        saved = baseline.read_bytes()
        req["user_decisions"][0]["notes"] = "附注"
        row = self.gate(data, requirements=req)
        self.assertEqual(row["requirements_baseline_status"], "LOCKED_RETAINED_NO_APPROVAL")
        self.assertEqual(row["decision"], READY)
        self.assertEqual(saved, baseline.read_bytes())
        report = (self.run_dir / "workflow_report.md").read_text("utf8")
        for s in ("用户确认了选择 ≠ 工程已核实符合", "| 原要求 | 确认/核实状态 | 实际结果 | 证据位置 | 下一步 |",
                  "记录第 3 页", "两个按键都要保留"):
            self.assertIn(s, report)
        for path in self.run_dir.iterdir():
            self.assertNotIn(self.root.name, path.read_text("utf8"))
            self.assertNotIn(b"\r", path.read_bytes())
        self.write(snapshot())
        code, row = self.cli(self.path, "--stage", "S2_SCH", "--run-dir", self.run_dir)
        self.assertEqual(row["requirements_baseline_status"], "SKIPPED_INCOMPLETE_SNAPSHOT")
        self.assertEqual((code, row["decision"]), (1, BLOCKED))
        self.assertIs(row["all_requested_checks_passed"], False)
        self.assertEqual(row["check_statuses"]["requirements_baseline"], "UNAVAILABLE")
        self.assertEqual(row["check_statuses"]["requirements_evidence"], "UNKNOWN")
        self.assertNotIn("requirements_check", row)
        data["components"].pop()
        row = self.gate(data)
        self.assertEqual(row["requirements_baseline_status"], "REUSED_LOCKED_BASELINE")
        self.assertEqual(row["decision"], HOLD)
        self.assertIn("两个按键都要保留", row["requirements_check"]["acceptance_items"][0]["original_requirement"])
        row = self.gate(data, requirements=extract_requirements_draft(data))
        self.assertEqual(row["decision"], HOLD)
        self.assertEqual(saved, baseline.read_bytes())
        check = row["requirements_check"]
        self.assertEqual(check["status"], "FAIL")
        self.assertEqual(check["counts"]["regressed"], 2)
        self.assertEqual(len(check["impact_summary"]["lines_zh"]), 2)
        self.assertIn("退化 2", check["summary_zh"])
        self.assertEqual({c["code"] for c in check["regressed"]},
                         {"REQ_BASELINE_SILENT_REPLACED", "REQ_COMPONENT_MISSING"})
        self.assertIn("REQ_BASELINE_SILENT_REPLACED", str(check["acceptance_items"]))
        self.assertIn("两个按键都要保留", str(check["acceptance_items"]))

    def test_locked_missing_evidence_on_incomplete_snapshot(self):
        data, req = keys_board()
        item = req["manual_verify_items"][0]
        item["evidence_ref"] = ""
        first = self.gate(data, requirements=req)
        self.assertEqual(first["decision"], BLOCKED)
        self.write(snapshot(components=[]))
        code, row = self.cli(self.path, "--stage", "S2_SCH", "--run-dir", self.run_dir)
        self.assertEqual((code, row["decision"]), (1, BLOCKED))
        self.assertIs(row["all_requested_checks_passed"], False)
        self.assertEqual(row["requirements_fingerprint"], first["requirements_fingerprint"])
        for key in ("requirements_baseline", "requirements_evidence"):
            self.assertIn(key, row["requested_checks"])
            self.assertEqual(row["check_statuses"][key], "UNAVAILABLE")
        self.assertNotIn("requirements_check", row)
        self.assertEqual(row["locked_missing_evidence"], first["requirements_check"]["missing_required_evidence"])
        report = (self.run_dir / "workflow_report.md").read_text("utf8").split("## R2 ·")[-1]
        for field in ("description", "required_evidence"):
            self.assertIn(item[field], str(row["decision_reasons"]))
            self.assertIn(item[field], report)
        self.assertIn("完整 analyze JSON", report)
        item["evidence_ref"] = "记录第 4 页"
        self.assertEqual(self.gate(data, requirements=req)["decision"], READY)

    def test_incomplete_snapshot_respects_budget_and_retry_caps(self):
        data, req = keys_board()
        req["manual_verify_items"][0]["evidence_ref"] = ""
        self.gate(data, folder="skip-budget", requirements=req)
        self.write(snapshot(components=[]))
        decisions = [
            run_agent_gate(self.path, self.root / "skip-budget", "S2_SCH")["decision"]
            for _ in range(7)
        ]
        self.assertEqual(decisions, [BLOCKED] * 6 + [ESCALATE])
        pol = dict(max_rounds_budget=6, max_evidence_retry_rounds=2)
        self.assertEqual(
            self.gate(data, folder="skip-retry", requirements=req, profile=pol)["decision"], BLOCKED
        )
        self.write(snapshot(components=[]))
        self.assertEqual(
            run_agent_gate(self.path, self.root / "skip-retry", "S2_SCH", profile=pol)["decision"], BLOCKED
        )
        r3 = run_agent_gate(self.path, self.root / "skip-retry", "S2_SCH", profile=pol)
        self.assertEqual(r3["decision"], ESCALATE)
        self.assertTrue(any("补证重试次数已超限" in x for x in r3["decision_reasons"]))

    def test_locked_analyze_snapshots_require_full_components(self):
        project = next(EXAMPLES.glob("01_*"))
        req = extract_requirements_draft(project)
        for flag in ("--compact", "--review"):
            with self.subTest(flag=flag):
                folder = self.root / flag[2:]
                first = run_agent_gate(project, folder, "S2_SCH", requirements=req)
                self.assertEqual(first["decision"], READY)
                args = ("--stage", "S2_SCH", "--run-dir", folder)
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(main(["analyze", str(project), flag, "--json"]), 0)
                self.write(json.loads(out.getvalue()))
                code, row = self.cli(self.path, *args)
                self.assertEqual((code, row["decision"]), (1, BLOCKED))
                self.assertIs(row["all_requested_checks_passed"], False)
                self.assertEqual(row["check_statuses"]["requirements_baseline"], "UNAVAILABLE")
                self.assertNotIn("requirements_evidence", row["check_statuses"])
                source = project
                if flag == "--review":
                    with redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(main(["analyze", str(project), "--json"]), 0)
                    self.write(json.loads(out.getvalue()))
                    source = self.path
                code, row = self.cli(source, *args)
                self.assertEqual((code, row["decision"]), (0, READY))
                self.assertEqual(row["requirements_baseline_status"], "REUSED_LOCKED_BASELINE")
                self.assertEqual(row["requirements_fingerprint"], first["requirements_fingerprint"])

    def test_replacement_cannot_hide_either_set_of_findings(self):
        data, req = keys_board()
        self.gate(data, requirements=req)
        data["components"].pop()
        replacement = extract_requirements_draft(data)
        replacement["required_power_rails"].append("VDD")
        replacement["manual_verify_items"][0]["blocks_gate"] = True
        row = self.gate(data, requirements=replacement)
        self.assertEqual(row["decision"], HOLD)
        check = row["requirements_check"]
        self.assertEqual({r["code"] for r in check["regressed"]},
                         {"REQ_BASELINE_SILENT_REPLACED", "REQ_COMPONENT_MISSING", "REQ_POWER_RAIL_MISSING"})
        self.assertEqual(check["blocking_manual_count"], 2)
        self.assertTrue(check["has_missing_evidence"])
        self.assertEqual(row["check_statuses"]["requirements_evidence"], "UNAVAILABLE")
        self.assertIn("器件 K3缺失", str(check["acceptance_items"]))
        self.assertEqual(sum(check["impact_summary"]["counts_by_category"].values()), 3)

    def test_requirements_swap_sources(self):
        data, req = keys_board()
        self.gate(data, requirements=req)
        swap_keys(data)
        row = self.gate(data, requirements=req)
        self.assertEqual((row["p0_count"], row["p1_count"], row["decision"]), (0, 0, HOLD))
        self.assertEqual({(c["source_check"], c["code"]) for c in row["functional_changes"]},
                         {("convergence_transition", "net_mapping_swapped"),
                          ("requirements_check", "REQ_INTERFACE_SWAPPED")})
        self.assertIn("映射互换", str(row["decision_reasons"]))
        todo = (self.run_dir / "workflow_report.md").read_text("utf8").rsplit("### 待办 P0 / P1", 1)[1]
        for s in ("requirements_check", "REQ_INTERFACE_SWAPPED", "convergence_transition",
                  "net_mapping_swapped", "下一步"):
            self.assertIn(s, todo)

    def test_evidence_gate_and_stale_report(self):
        for status in ("pending", "verified"):
            data, req = keys_board()
            manual = req["manual_verify_items"][0]
            manual.update(status=status, evidence_ref="  ")
            row = self.gate(data, folder=status, requirements=req)
            self.assertEqual(row["decision"], BLOCKED)
            self.assertFalse(row["all_requested_checks_passed"])
            self.assertEqual(row["check_statuses"]["requirements_evidence"], "UNAVAILABLE")
            for s in ("抢答防误触发", "按键实测记录"):
                self.assertIn(s, str(row["decision_reasons"]))
            report = (self.root / status / "workflow_report.md").read_text("utf8")
            self.assertIn("缺失的必需网表外证据（暂停放行）", report)
            self.assertEqual(self.gate(data, folder=status, requirements=extract_requirements_draft(data))
                             ["decision"], BLOCKED)
            manual.update(status="verified", evidence_ref="实测报告第 3 页")
            self.assertEqual(self.gate(data, folder=status, requirements=req)["decision"], READY)
        project = next(EXAMPLES.glob("01*"))
        req = extract_requirements_draft(project)
        row = run_agent_gate(project, self.run_dir, "S2_SCH", requirements=req,
                             evidence_report={"project_fingerprint": "0" * 64})
        self.assertEqual(row["decision"], FIX)
        self.assertEqual(row["evidence_binding"]["status"], "STALE_EVIDENCE")
        self.assertNotIn("requirements_evidence", row["check_statuses"])
        self.assertNotIn("requirements_evidence", row["requested_checks"])
        self.assertEqual(run_agent_gate(project, self.run_dir, "S2_SCH")["requirements_baseline_status"],
                         "REUSED_LOCKED_BASELINE")

    def test_requirements_diff_by_id(self):
        _, req = keys_board()
        req["required_components"][0].update(value="10kΩ", lcsc_part="C11702")
        proposal = deepcopy(req)
        proposal["required_components"][0].update(value=" 10 KΩ ", lcsc_part="c11702")
        proposal["required_components"].reverse()
        proposal["required_interfaces"].reverse()
        proposal["required_power_rails"].reverse()
        proposal["manual_verify_items"][0].update(status="pending", evidence_ref="")
        proposal["user_decisions"][0]["notes"] = "附注"
        self.assertEqual(_diff_requirements(req, proposal), [])

        proposal["mcu"]["name"] = "Other"
        proposal["required_power_rails"] = ["GND", "VDD"]
        proposal["required_components"][0]["category"] = "OTHER_CATEGORY"
        proposal["required_components"][1]["lcsc_part"] = "C11703"
        proposal["required_interfaces"][0]["peer_designators"] = ["K1"]
        proposal["required_interfaces"][1]["role"] = "INPUT"
        proposal["manual_verify_items"][0].pop("blocks_gate")
        proposal["user_decisions"][0]["linked_component_ids"] = ["component-K1"]
        self.assertCountEqual([key for key, _ in _diff_requirements(req, proposal)],
                              ["mcu", "rail-VCC", "rail-VDD", "component-K1", "component-K3",
                               "interface-1", "interface-3", "trial", "keys"])
        for group in ("required_components", "required_interfaces", "manual_verify_items", "user_decisions"):
            with self.subTest(group=group):
                proposal = deepcopy(req)
                old_id = proposal[group][0]["id"]
                proposal[group][0]["id"] = "replacement"
                self.assertCountEqual([key for key, _ in _diff_requirements(req, proposal)], [old_id, "replacement"])

    def test_component_approval_scope_and_reuse(self):
        for case in ("only_r3", "also_r1", "no_scope"):
            with self.subTest(case=case):
                folder = self.root / case
                data = snapshot(components=[dict(designator="R3", value="10k", lcsc_part="C11702"),
                                            dict(designator="R1", value="1MΩ")])
                req = extract_requirements_draft(data)
                self.gate(data, folder=case, requirements=req)
                baseline = folder / "requirements_baseline.json"
                saved = baseline.read_bytes()
                data["components"][0]["value"] = "4.7k"
                if case == "also_r1":
                    data["components"][1]["value"] = "1mΩ"
                proposal = record_approved_requirement_change(
                    req, "10k", "调整电阻", "同意改 R3", target_id=None if case == "no_scope" else "component-R3")
                proposal["required_components"] = extract_requirements_draft(data)["required_components"]
                proposal["required_components"][0]["lcsc_part"] = "c11702"
                path = self.root / "proposal.json"
                path.write_text(json.dumps(proposal), "utf8")
                self.write(data)
                args = (self.path, "--stage", "S2_SCH", "--run-dir", folder)
                code, row = self.cli(*args, "--requirements", path)
                if case == "only_r3":
                    self.assertEqual((code, row["decision"]), (0, READY))
                    self.assertEqual(row["requirements_baseline_status"], "UPDATED_WITH_APPROVAL")
                    self.assertEqual(json.loads(baseline.read_bytes()), proposal)
                    expected = READY
                else:
                    self.assertEqual((code, row["decision"]), (1, HOLD))
                    self.assertEqual(row["requirements_baseline_status"], "LOCKED_RETAINED_SCOPE_EXCEEDED")
                    self.assertEqual(saved, baseline.read_bytes())
                    self.assertNotIn("baseline_approved_changes", row)
                    issues = row["requirements_check"]["regressed"]
                    detail = next(i["message"] for i in issues if i["code"] == "REQ_BASELINE_UNAUTHORIZED_CHANGE")
                    self.assertIn("component-R3", detail)
                    if case == "also_r1":
                        self.assertIn("component-R1", detail)
                    expected = HOLD
                code, reused = self.cli(*args)
                self.assertEqual(reused["requirements_baseline_status"], "REUSED_LOCKED_BASELINE")
                self.assertEqual((code, reused["decision"]), (0 if expected == READY else 1, expected))

    def test_approval_cannot_relax_evidence_policy(self):
        for case in ("swap", "policy_only", "unlogged", "description", "required_evidence", "stage"):
            with self.subTest(case=case):
                data, req = keys_board()
                req["manual_verify_items"][0]["status"] = "pending"
                self.gate(data, folder=case, requirements=req)
                baseline = self.root / case / "requirements_baseline.json"
                saved = baseline.read_bytes()
                proposal = record_approved_requirement_change(
                    req, "原键位", "面板转向", "批准换键", target_id="keys",
                    affected_ids=["interface-1", "interface-3"])
                if case == "unlogged":
                    proposal.pop("change_log")
                if case == "swap":
                    swap_keys(data)
                    proposal["required_interfaces"] = extract_requirements_draft(data)["required_interfaces"]
                item = proposal["manual_verify_items"][0]
                item.update(status="verified", evidence_ref="提案记录")
                if case in ("swap", "policy_only", "unlogged"):
                    item["blocks_gate"] = False
                else:
                    item[case] = "manual_review" if case == "stage" else "改写"
                row = self.gate(data, folder=case, requirements=proposal, allow_functional_regression=True)
                self.assertEqual(row["decision"], HOLD)
                self.assertEqual(row["requirements_baseline_status"], "LOCKED_RETAINED_SCOPE_EXCEEDED")
                self.assertEqual(baseline.read_bytes(), saved)
                check = row["requirements_check"]
                self.assertEqual(check["missing_required_evidence"][0]["id"], "trial")
                self.assertIn("trial", str(row["decision_reasons"]))
                self.assertIn("REQ_BASELINE_UNAUTHORIZED_CHANGE", str(check["acceptance_items"]))
                self.assertEqual(check["impact_summary"]["counts_by_category"]["baseline"], 1)
                self.assertEqual(check["counts"]["regressed"], len(check["regressed"]))
                self.assertIn(f"退化 {len(check['regressed'])}", check["summary_zh"])

    def test_old_approval_does_not_authorize_new_decision_change(self):
        data, req = keys_board()
        req = record_approved_requirement_change(req, "原决定", "原因", "初次确认", target_id="keys")
        self.gate(data, requirements=req)
        baseline = self.run_dir / "requirements_baseline.json"
        saved = baseline.read_bytes()
        req["user_decisions"][0]["confirmation_status"] = "superseded"
        row = self.gate(data, requirements=req)
        self.assertEqual(row["decision"], HOLD)
        self.assertEqual(row["requirements_baseline_status"], "LOCKED_RETAINED_SCOPE_EXCEEDED")
        self.assertIn("REQ_BASELINE_UNAUTHORIZED_CHANGE", str(row["functional_changes"]))
        self.assertEqual(saved, baseline.read_bytes())

    def test_history_cannot_be_deleted_or_rewritten(self):
        for case in ("delete", "rewrite"):
            with self.subTest(case=case):
                data, req = keys_board()
                req = record_approved_requirement_change(req, "原决定", "原因", "初次确认", target_id="keys")
                self.gate(data, folder=case, requirements=req)
                baseline = self.root / case / "requirements_baseline.json"
                saved = baseline.read_bytes()
                proposal = record_approved_requirement_change(req, "原决定", "原因", "再次确认", target_id="change-1")
                if case == "delete":
                    proposal["change_log"].pop(0)
                else:
                    proposal["change_log"][0]["reason"] = "改写历史"
                row = self.gate(data, folder=case, requirements=proposal)
                self.assertEqual(row["decision"], HOLD)
                self.assertEqual(row["requirements_baseline_status"], "LOCKED_RETAINED_SCOPE_EXCEEDED")
                self.assertIn("change-1", str(row["decision_reasons"]))
                self.assertEqual(saved, baseline.read_bytes())

    def test_approved_key_swap_preserves_other_requirements(self):
        for case, expected in (("keys", READY), ("power", HOLD), ("button", HOLD),
                               ("p0", FIX), ("p1", "USER_DECISION_P1"), ("missing", BLOCKED),
                               ("unrelated", HOLD)):
            with self.subTest(case=case):
                data, req = keys_board()
                if case == "unrelated":
                    data["components"].append(dict(designator="EXTRA"))
                self.gate(data, folder=case, requirements=req)
                swap_keys(data)
                approved = record_approved_requirement_change(
                    req, "原键位", "面板转向", "同意对调 KEY1 和 KEY3", target_id="keys",
                    affected_ids=["interface-1", "interface-3"],
                    updater=lambda r: r.update(required_interfaces=extract_requirements_draft(data)
                                               ["required_interfaces"]))
                if case == "power":
                    data["power_summary"]["power_rails"].pop()
                elif case == "button":
                    data["components"].pop(0)
                elif case == "unrelated":
                    data["components"].pop()
                elif case == "missing":
                    approved["manual_verify_items"][0]["status"] = "pending"
                elif case in ("p0", "p1"):
                    data["repair_brief"] = snapshot(errors=["X"] if case == "p0" else [],
                                                   warnings=["Y"] if case == "p1" else [])["repair_brief"]
                row = self.gate(data, folder=case, requirements=approved)
                self.assertEqual(row["decision"], expected)
                self.assertEqual(row["requirements_baseline_status"], "UPDATED_WITH_APPROVAL")
                self.assertEqual(row["baseline_approved_changes"], approved["change_log"])
                self.assertTrue(row["transition"]["has_functional_regression"])
                if case == "keys":
                    self.assertFalse(row["has_functional_regression"])
                    self.assertIn("用户批准", str(row["decision_reasons"]))
                    report = (self.root / case / "workflow_report.md").read_text("utf8")
                    for s in ("已确认的需求基线变更记录", "原键位", "面板转向", "同意对调 KEY1 和 KEY3"):
                        self.assertIn(s, report)
                    self.assertEqual(self.gate(data, folder=case)["decision"], READY)

    def test_swapped_keys_hold(self):
        # CASE-010: identical counts and retained pins do not justify advancing.
        for a, b in (("U1.1", "U1.3"), ("U1.3", "U1.1")):
            row = self.gate(snapshot(topology_summary=dict(net_endpoints={"KEY1": [a], "KEY3": [b]})))
        self.assertEqual(row["decision"], HOLD)
        self.assertEqual(row["transition"]["functional_changes"][0]["kind"], "net_mapping_swapped")

    def test_four_rounds(self):
        for n in range(4):
            row = self.gate(snapshot("ABC"[n:]), label=str(self.root / "private"))
            self.assertEqual(row["decision"], FIX if n < 3 else READY)
            if n:
                self.assertEqual(row["transition"]["total_delta"], -1)
                self.assertEqual(len(row["transition"]["resolved"]), 1)
            self.assertEqual(row["check_statuses"]["target_compile"], "SKIPPED")
            self.assertIn("native_erc", row["skipped_checks"])
        names = [f"round_{n:02}_gate.json" for n in range(1, 5)]
        for name in names + ["workflow_state.json", "workflow_report.md"]:
            content = (self.run_dir / name).read_bytes()
            self.assertNotIn(b"\r", content)
            self.assertNotIn(self.root.name, content.decode("utf-8"))
            self.assertNotIn("全部检查通过", content.decode("utf-8"))
            self.assertIn("native_erc", content.decode("utf-8"))
        self.assertIn("SKIPPED", (self.run_dir / "workflow_report.md").read_text("utf-8"))

    def test_failure_formats(self):
        for n, raw in enumerate((["short"], {"value": {"drc": [{}]}}, {"drc": ["x"]},
                                 {"errors": [{}]}, {"passed": False, "totalCount": 2},
                                 {"issues": [], "passed": False, "errorCount": 2},
                                 {"drcViolations": [{}]}, {"violations": [{}]})):
            with self.subTest(raw=raw):
                row = self.gate(snapshot(native_report=raw), "S5_FINAL", folder=str(n),
                                profile={"require_native_check": True})
                self.assertEqual(row["decision"], FIX)
                self.assertEqual(row["check_statuses"]["native_drc"], "FAIL")
                self.assertGreater(row["effective_p0_count"], 0)
                self.assertTrue(row["native_report"]["valid"])

    def test_malformed_blocks(self):
        for n, raw in enumerate(("", "{bad", {}, {"ok": False}, {"detailedDrc": None},
                                 {"passed": True, "totalCount": 1}, {"drc": [None]},
                                 [False], 1, None, [" "], {"ok": False, "value": []},
                                 {"error": "offline", "drc": []}, {"success": False, "value": []},
                                 {"skipped": True, "errors": []}, {"degraded": True, "value": []},
                                 {"passed": False, "totalCount": 0}, {"passed": 1, "totalCount": 0},
                                 {"passed": True, "totalCount": False}, {"errors": [], "warnings": 1},
                                 {"drc": None}, {"erc": [], "totalCount": 1},
                                 {"value": {"data": {"result": []}}}, {"detailedErc": None, "erc": []})):
            with self.subTest(raw=raw):
                row = self.gate(snapshot(native_report=raw), folder=str(n),
                                profile={"require_native_check": True})
                self.assertEqual(row["decision"], BLOCKED)
                self.assertEqual(row["check_statuses"]["native_erc"], "UNKNOWN")
                self.assertFalse(row["native_report"]["valid"])

    def test_native_pass(self):
        for raw in ([], b"[]", {"value": {"drc": []}}, {"passed": True, "totalCount": 0},
                    {"ok": True, "data": {"result": []}}, {"errors": [], "warnings": ["risk"]},
                    {"detailedDrc": None, "passed": True, "totalCount": 0}):
            self.assertEqual(parse_native_check_payload(raw, "DRC")["status"], "PASS")
        result = parse_native_check_payload([{"severity": "warn"}, {"severity": "info"}])
        self.assertEqual((result["status"], result["warning_count"], result["info_count"]), ("PASS", 1, 1))
        with self.assertRaises(ValueError):
            parse_native_check_payload([], "unknown")

    def test_native_unavailable(self):
        for code in ("unavailable", "toolchain_missing", "HOST_UNAVAILABLE", "CLI_NOT_FOUND"):
            result = parse_native_check_payload({"ok": False, "code": code})
            self.assertEqual(result["status"], "UNAVAILABLE")
        row = self.gate(snapshot(), native_report=self.root / "missing")
        self.assertEqual(row["decision"], BLOCKED)
        self.assertEqual(row["check_statuses"]["native_erc"], "UNAVAILABLE")

    def test_target_statuses(self):
        for status, expected in (("toolchain_missing", "UNAVAILABLE"), ("sdk_headers_missing", "UNAVAILABLE"),
                                 ("unavailable", "UNAVAILABLE"), ("compiled", "PASS"), ("skipped", "SKIPPED"),
                                 ("compile_failed", "FAIL"), ([], "UNKNOWN"), (None, "UNKNOWN")):
            row = self.gate(snapshot(target_compile={"status": status}), target_compile=True, folder=str(status))
            self.assertEqual(row["check_statuses"]["target_compile"], expected)
            self.assertEqual(row["decision"], {"PASS": READY, "FAIL": FIX}.get(expected, BLOCKED))

    def test_firmware_checks(self):
        data = snapshot(verification=dict(ok=True, errors=[], gpio_mapping={"errors": 0}),
                        syntax_check=dict(ok=True, errors=[], verification_level="static_only"))
        policy = {"require_firmware_verify": True}
        self.assertEqual(self.gate(data, profile=policy)["decision"], READY)
        data["syntax_check"]["errors"] = ["bad"]
        self.assertEqual(self.gate(data, profile=policy)["decision"], FIX)
        self.assertEqual(self.gate(snapshot(), profile=policy)["decision"], BLOCKED)

    def test_pcb_policy(self):
        for stage in ("S2_SCH", "S3_LAYOUT", "S4_PCB", "S5_FINAL"):
            row = self.gate(snapshot(), stage=stage, folder=stage)
            self.assertEqual(row["decision"], BLOCKED if stage in ("S3_LAYOUT", "S4_PCB") else READY)
        row = self.gate(snapshot(), "S5_FINAL", profile={"require_pcb": True})
        self.assertEqual(row["check_statuses"]["pcb_deep_check"], "UNAVAILABLE")
        self.assertEqual(self.gate(snapshot(), "S3_LAYOUT", profile={"require_pcb": False})["decision"], READY)
        self.assertEqual(self.gate(snapshot(has_pcb=True), "S5_FINAL")["decision"], BLOCKED)
        data = snapshot(pcb_consistency=dict(checked=True, ok=True), deep_check={"issues": []})
        self.assertEqual(self.gate(data, "S4_PCB")["decision"], READY)

    def test_direct_checks(self):
        data = {"check_statuses": dict(schematic_diagnostics="PASS", l4_constraints="PASS",
                                       pcb_consistency="PASS", pcb_deep_check="PASS")}
        self.assertEqual(self.gate(data, "S4_PCB")["decision"], READY)
        data["check_statuses"]["pcb_consistency"] = "FAIL"
        self.assertEqual(self.gate(data, "S4_PCB")["decision"], FIX)

    def test_function_losses(self):
        topology = dict(component_designators=["U1", "R1"], net_endpoints={"A": ["U1.1", "R1.1"]},
                        mcu_name="controller", effective_signal_count=2, mcu_connected_pins=["1", "2"])
        for n, change in enumerate((dict(component_designators=["U1"]), dict(net_endpoints={"A": ["U1.1"]}),
                                    dict(mcu_connected_pins=["2"]), dict(mcu_name="other"),
                                    dict(effective_signal_count=1))):
            for allow in (True, False):
                folder = f"{n}-{allow}"
                self.gate(snapshot("X", topology_summary=topology), folder=folder)
                row = self.gate(snapshot(topology_summary={**topology, **change}), folder=folder,
                                allow_functional_regression=allow)
                self.assertTrue(row["has_functional_regression"])
                self.assertEqual(row["decision"], READY if allow else HOLD)

    def test_raw_nc_and_priority(self):
        pin = dict(pin_num="1", net="LED", role="GPIO")
        data = snapshot("X", mcu={"designator": "U1", "pins": [pin]},
                        l4_constraints=dict(status="pass", errors=[]))
        for folder in ("a", "b"):
            pin["role"] = "GPIO"
            self.gate(data, folder=folder)
            pin["role"] = "NC"
            data["repair_brief"]["p0_blockers"] = []
            row = self.gate(data, folder=folder, profile={"require_native_check": folder == "a"})
            self.assertEqual(row["decision"], BLOCKED if folder == "a" else HOLD)

    def test_stalled(self):
        for expected in (FIX, FIX, ESCALATE):
            self.assertEqual(self.gate(snapshot("A"))["decision"], expected)

    def test_oscillation(self):
        for code in "ABA":
            row = self.gate(snapshot(code), profile={"max_no_progress_rounds": 6})
        self.assertEqual(row["decision"], ESCALATE)
        self.assertIn("震荡", row["decision_reasons"][0])

    def test_stale_evidence_budget(self):
        from pinbridge_eda.evidence import compute_project_fingerprint

        old = compute_project_fingerprint(next(EXAMPLES.glob("02_*")))
        self.write({"evidence_fingerprint": old})
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({"max_rounds_budget": 2}), "utf8")
        for decision in (FIX, ESCALATE):
            code, row = self.cli(next(EXAMPLES.glob("01_*")), "--stage", "S2_SCH",
                                 "--run-dir", self.run_dir, "--profile", policy,
                                 "--evidence-report", self.path)
            self.assertEqual(code, 1)
            self.assertEqual(row["decision"], decision)
            reasons = " ".join(row["decision_reasons"])
            self.assertIn("STALE_EVIDENCE", reasons)
        self.assertIn("轮次预算已耗尽", reasons)

    def test_budget(self):
        for end in ("", "A"):
            for codes in ("AB", end):
                row = self.gate(snapshot(codes), profile={"max_rounds_budget": 2}, folder="budget" + end)
            self.assertEqual(row["decision"], ESCALATE if end else READY)

    def test_persistent_acceptance(self):
        for by in ("code", "p1_id"):
            data = snapshot(warnings=["WARN"])
            row = self.gate(data, folder=by)
            self.assertEqual(row["decision"], "USER_DECISION_P1")
            key = row["p1_items"][0][by]
            row = self.gate(data, folder=by, accept_p1=[key + ":已核对间距"])
            self.assertEqual(row["decision"], READY)
            self.assertEqual(self.gate(snapshot(), folder=by)["decision"], READY)
            for file in ("workflow_state.json", "workflow_report.md", "round_03_gate.json"):
                content = (self.root / by / file).read_text("utf-8")
                self.assertIn("风险 WARN", content)
                self.assertIn("已核对间距", content)
            self.assertEqual(self.gate(data, folder=by)["decision"], READY)

    def test_invalid_acceptance(self):
        for reason in ("BAD", ":test", "WARN: ", "OTHER:reason"):
            with self.assertRaises(ValueError):
                self.gate(snapshot(warnings=["WARN"]), accept_p1=[reason])
        self.assertFalse(self.run_dir.exists())

    def test_project_write_guard(self):
        project = self.root / "project"
        project.mkdir()
        index = project / "test.eprj3"
        index.touch()
        self.write(snapshot())
        for path in (index, project, self.path):
            for out in (project, project / "sub"):
                with self.assertRaises(PermissionError):
                    run_agent_gate(path, out, "S2_SCH")
                self.assertEqual(self.cli(path, "--stage", "S2_SCH", "--run-dir", out)[0], 2)
        self.assertEqual(list(project.iterdir()), [index])

    def test_hardlink_guard(self):
        self.run_dir.mkdir()
        self.write(snapshot())
        os.link(self.path, self.run_dir / "workflow_state.json")
        with self.assertRaises(PermissionError):
            run_agent_gate(self.path, self.run_dir, "S2_SCH")
        self.assertFalse((self.run_dir / "round_01_gate.json").exists())

    def test_profile(self):
        self.write({"min_signal_mil": 5})
        self.assertEqual(load_workflow_profile(self.path), WorkflowProfile(min_signal_mil=5))
        for key, bad in (("unknown", 1), ("min_power_mil", True), ("min_signal_mil", float("nan")),
                         ("clearance_mil", float("inf")), ("clearance_mil", 51), ("min_power_mil", None),
                         ("max_rounds_budget", 0), ("max_no_progress_rounds", True), ("require_pcb", 1),
                         ("require_target_compile", "false"), ("require_native_check", None)):
            with self.assertRaises(ValueError):
                load_workflow_profile({key: bad})

    def test_cli(self):
        self.write(snapshot(warnings=["WARN"]))
        args = ["--stage", "S5_FINAL", "--run-dir", self.run_dir]
        self.assertEqual(self.cli(self.path, *args)[0], 1)
        self.assertEqual(self.cli("--project", self.path, *args, "--accept-p1", "WARN:checked")[0], 0)
        self.assertEqual(self.cli(self.path, *args, "--accept-p1", "WARN")[0], 2)
        self.write({})
        self.assertEqual(self.cli(self.path, *args)[0], 2)

    def test_cli_full(self):
        self.write(snapshot())
        native = self.root / "drc.json"
        native.write_text("[]", "utf-8")
        policy = self.root / "policy.json"
        policy.write_text("{}", "utf-8")
        header = self.root / "board.h"
        header.touch()
        with (patch("pinbridge_eda.verifier.verify_generated_header",
                    return_value=dict(ok=True, errors=[], gpio_mapping={"errors": 0})),
              patch("pinbridge_eda.verifier.check_c_syntax", return_value=dict(ok=True, errors=[])),
              patch("pinbridge_eda.verifier.verify_hal_source", return_value=dict(ok=True)),
              patch("pinbridge_eda.verifier.run_target_cross_compile", return_value=dict(status="compiled"))):
            status, row = self.cli(self.path, "--run-dir", self.run_dir, "--stage", "S5_FINAL",
                                   "--native-kind", "drc", "--native-report", native, "--profile", policy,
                                   "--board", "B", "--mcu", "U1", "--header", header, "--source", header,
                                   "--hal", "stm32", "--hal-source", header, "--target-compile",
                                   "--allow-functional-regression", "--label", "末轮")
        self.assertEqual(status, 0)
        self.assertEqual(row["check_statuses"]["native_drc"], "PASS")
        self.assertTrue(row["allow_functional_regression"])

    def test_examples(self):
        for number, decision in (("01", READY), ("02", FIX), ("04", FIX)):
            project = next(EXAMPLES.glob(number + "_*"))
            before = {f: f.stat().st_mtime_ns for f in project.rglob("*")}
            row = run_agent_gate(project, self.root / number, "S2_SCH")
            self.assertEqual(row["decision"], decision)
            self.assertEqual(before, {f: f.stat().st_mtime_ns for f in project.rglob("*")})


class S3DeferralTests(unittest.TestCase):
    def setUp(self):
        tmp = _workspace()
        self.root = tmp.__enter__()
        self.addCleanup(tmp.__exit__, None, None, None)
        self.policy = dict(require_native_check=True, max_rounds_budget=12)

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def board_snap(self, errors=("PCB_UNROUTED_NET",), warnings=(), *, consistency_ok=True):
        def make(codes):
            return [dict(code=c, targets=["NET_A"], message_zh="风险 " + c) for c in codes]

        return dict(
            project_name="S3Demo", has_pcb=True,
            pcb_consistency=dict(checked=True, ok=consistency_ok),
            deep_check=dict(enabled=True, issues=[dict(code=c, severity="error", targets=["NET_A"]) for c in errors]),
            diagnostics={"issues": []},
            repair_brief=dict(p0_blockers=make(errors), p1_warnings=make(warnings)),
        )

    def no_conn(self, idx=1):
        return {
            "ruleName": "Common", "errorType": "No Connection", "layerIds": [1],
            "position": {"x": 100.0 + idx, "y": -200.0},
            "obj1": f"pad{idx}", "obj1Type": "SMD Pad", "explanation": "Common",
        }

    def spacing(self):
        return {
            "ruleName": "copperThickness1oz", "errorType": "Safe Spacing", "layerIds": [1],
            "position": {"x": 1425.7, "y": -1116.5},
            "obj1": "trk1", "obj1Type": "Track", "obj2": "via1", "obj2Type": "Via",
            "minDistance": 0.1677, "clearance": 0.5984, "explanation": "copperThickness1oz",
        }

    def drc(self, violations, **extra):
        return {"state": "failed", "totalCount": len(violations), "failedItems": 0, "violations": violations, **extra}

    def run_cli_gate(self, snap_path, stage, folder, native_path=None):
        args = ["agent-gate", str(snap_path), "--stage", stage, "--run-dir", str(self.root / folder),
                "--profile", str(self.write("profile.json", self.policy)), "--native-kind", "drc", "--json"]
        if native_path is not None:
            args.extend(["--native-report", str(native_path)])
        with redirect_stdout(io.StringIO()) as out:
            code = main(args)
        return code, json.loads(out.getvalue())

    def test_native_structured_fields_and_completeness(self):
        parsed = parse_native_check_payload(self.drc([self.no_conn(1), self.spacing()]), "drc")
        self.assertEqual(parsed["status"], "FAIL")
        self.assertTrue(parsed["details_complete"])
        self.assertEqual(parsed["error_count"], 2)
        first, second = parsed["issues"]
        self.assertEqual(first["error_type"], "No Connection")
        self.assertEqual(first["code"], "No Connection")
        self.assertIn("SMD Pad(pad1)", first["message_zh"])
        self.assertEqual(second["error_type"], "Safe Spacing")
        self.assertEqual(second["min_distance"], 0.1677)
        self.assertIn("Track(trk1) ↔ Via(via1)", second["message_zh"])

        for bad in (
            {"state": "failed", "totalCount": 5, "violations": [self.no_conn(1)]},
            {"state": "failed", "count": 2, "violations": [self.no_conn(1)]},
            {"state": "failed", "totalCount": 1, "truncated": True, "violations": [self.no_conn(1)]},
            {"state": "failed", "totalCount": 1, "count": 2, "violations": [self.no_conn(1)]},
        ):
            res = parse_native_check_payload(bad, "drc")
            self.assertEqual(res["status"], "UNKNOWN")
            self.assertFalse(res["details_complete"])

        summary_only = parse_native_check_payload({"passed": False, "totalCount": 2}, "drc")
        self.assertEqual(summary_only["status"], "FAIL")
        self.assertFalse(summary_only["details_complete"])

    def test_s3_pure_unrouted_defers_without_washing_fail(self):
        snap = self.write("s3_pure.json", self.board_snap())
        nat = self.write("drc_pure.json", self.drc([self.no_conn(1), self.no_conn(2)]))
        code, row = self.run_cli_gate(snap, "S3_LAYOUT", "s3-pure", nat)
        self.assertEqual(code, 0)
        self.assertEqual(row["decision"], READY)
        self.assertEqual(row["check_statuses"]["native_drc"], "FAIL")
        self.assertEqual(row["check_statuses"]["pcb_deep_check"], "FAIL")
        self.assertFalse(row["all_requested_checks_passed"])
        self.assertEqual(row["p0_count"], 1)
        self.assertEqual(row["native_report"]["error_count"], 2)
        d = row["deferred_to_s4"]
        self.assertTrue(d["active"])
        self.assertEqual((d["core_unrouted_count"], d["native_unrouted_count"]), (1, 2))
        self.assertIn("允许进入 S4 布线", " ".join(row["decision_reasons"]) + d["summary_zh"])
        self.assertIn("不代表整板验收", " ".join(row["decision_reasons"]))
        report = (self.root / "s3-pure" / "workflow_report.md").read_text("utf-8")
        self.assertIn("### 待 S4 复核", report)
        self.assertNotIn("无待办风险", report)
        self.assertIn("No Connection", report)

        # S3 另含未接受 P1 时仍须 USER_DECISION_P1
        snap_p1 = self.write("s3_p1.json", self.board_snap(warnings=("PCB_SILKSCREEN_ON_PAD",)))
        code_p1, row_p1 = self.run_cli_gate(snap_p1, "S3_LAYOUT", "s3-p1", nat)
        self.assertEqual(code_p1, 1)
        self.assertEqual(row_p1["decision"], "USER_DECISION_P1")
        self.assertTrue(row_p1["deferred_to_s4"]["active"])

    def test_s3_mixed_spacing_or_core_error_blocks(self):
        snap_pure = self.write("s3_pure.json", self.board_snap())
        nat_mixed = self.write("drc_mixed.json", self.drc([self.no_conn(1), self.spacing()]))
        code_a, row_a = self.run_cli_gate(snap_pure, "S3_LAYOUT", "mix-native", nat_mixed)
        self.assertEqual((code_a, row_a["decision"], row_a["deferred_to_s4"]), (1, FIX, None))

        snap_clr = self.write("s3_clr.json", self.board_snap(errors=("PCB_UNROUTED_NET", "PCB_CLEARANCE_RISK")))
        nat_pure = self.write("drc_pure.json", self.drc([self.no_conn(1)]))
        code_b, row_b = self.run_cli_gate(snap_clr, "S3_LAYOUT", "mix-core", nat_pure)
        self.assertEqual((code_b, row_b["decision"], row_b["deferred_to_s4"]), (1, FIX, None))

        snap_bad_cons = self.write("s3_cons.json", self.board_snap(consistency_ok=False))
        code_c, row_c = self.run_cli_gate(snap_bad_cons, "S3_LAYOUT", "mix-cons", nat_pure)
        self.assertEqual((code_c, row_c["decision"], row_c["deferred_to_s4"]), (1, FIX, None))

    def test_s3_missing_unknown_or_truncated_native_blocks(self):
        snap = self.write("s3_pure.json", self.board_snap())
        code_m, row_m = self.run_cli_gate(snap, "S3_LAYOUT", "missing-nat", None)
        self.assertEqual((code_m, row_m["decision"], row_m["deferred_to_s4"]), (1, BLOCKED, None))
        code_f, row_f = self.run_cli_gate(snap, "S3_LAYOUT", "missing-file", self.root / "absent.json")
        self.assertEqual((code_f, row_f["decision"], row_f["deferred_to_s4"]), (1, BLOCKED, None))

        for name, payload, expected in (
            ("unknown_env", {"foo": "bar"}, BLOCKED),
            ("missing_type", self.drc([{"obj1": "pad1", "ruleName": "Common"}]), FIX),
            ("unknown_type", self.drc([{"errorType": "Mystery Rule", "obj1": "pad1"}]), FIX),
            ("truncated_count", {"state": "failed", "totalCount": 3, "violations": [self.no_conn(1)]}, BLOCKED),
            ("summary_only", {"passed": False, "totalCount": 2}, FIX),
        ):
            with self.subTest(name=name):
                nat = self.write(name + ".json", payload)
                code, row = self.run_cli_gate(snap, "S3_LAYOUT", "bad-" + name, nat)
                self.assertEqual((code, row["decision"], row["deferred_to_s4"]), (1, expected, None))

    def test_s4_and_s5_still_block_unrouted(self):
        snap = self.write("unrouted.json", self.board_snap())
        nat = self.write("drc_unrouted.json", self.drc([self.no_conn(1), self.no_conn(2)]))
        # 同一账本先 S3 进入布线，紧接着 S4/S5 残留飞线均须硬阻断（各用独立后继账本避开连续无进展升级干扰）
        for stage in ("S4_PCB", "S5_FINAL"):
            with self.subTest(stage=stage):
                folder = "s3-to-" + stage.lower()
                code_s3, row_s3 = self.run_cli_gate(snap, "S3_LAYOUT", folder, nat)
                self.assertEqual((code_s3, row_s3["decision"]), (0, READY))
                code, row = self.run_cli_gate(snap, stage, folder, nat)
                self.assertEqual((code, row["decision"], row["deferred_to_s4"]), (1, FIX, None))
                self.assertEqual(row["effective_p0_count"], 3)

    def test_final_real_clearance_blocks_with_ample_budget(self):
        snap = self.write("clr.json", self.board_snap(errors=("PCB_CLEARANCE_RISK",)))
        nat = self.write("drc_clr.json", self.drc([self.spacing(), self.spacing()]))
        for stage in ("S4_PCB", "S5_FINAL"):
            code, row = self.run_cli_gate(snap, stage, "final-" + stage, nat)
            self.assertEqual((code, row["decision"], row["deferred_to_s4"]), (1, FIX, None))
            self.assertEqual(row["effective_p0_count"], 3)
            report = (self.root / ("final-" + stage) / "workflow_report.md").read_text("utf-8")
            self.assertIn("Safe Spacing", report)
            self.assertIn("Track(trk1) ↔ Via(via1)", report)


class BudgetAndEscalationTests(unittest.TestCase):
    def setUp(self):
        tmp = _workspace()
        self.root = tmp.__enter__()
        self.addCleanup(tmp.__exit__, None, None, None)

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def snap(self, errors=(), warnings=(), *, tag="", pcb=False):
        def make(codes):
            return [dict(code=c, targets=[tag or "U1"], message_zh="风险 " + c) for c in codes]

        data = dict(
            project_name="BudgetDemo",
            diagnostics={"issues": []},
            repair_brief=dict(p0_blockers=make(errors), p1_warnings=make(warnings)),
        )
        if pcb:
            data.update(
                has_pcb=True,
                pcb_consistency=dict(checked=True, ok=True),
                deep_check=dict(enabled=True, issues=[dict(code=c, severity="error", targets=["U1"]) for c in errors]),
            )
        return data

    def test_profile_budget_validation(self):
        p = load_workflow_profile({"max_rounds_budget": 8, "max_stage_rework_rounds": 3, "max_evidence_retry_rounds": 2})
        self.assertEqual((p.max_stage_rework_rounds, p.max_evidence_retry_rounds), (3, 2))
        for bad in (
            {"max_stage_rework_rounds": 0},
            {"max_stage_rework_rounds": True},
            {"max_stage_rework_rounds": 9, "max_rounds_budget": 8},
            {"max_evidence_retry_rounds": -1},
            {"max_evidence_retry_rounds": 5, "max_rounds_budget": 4},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_workflow_profile(bad)

    def test_no_progress_and_same_fingerprint_and_clean_stage_advance(self):
        clean = self.write("clean.json", self.snap())
        err = self.write("err.json", self.snap(("PCB_CLEARANCE_RISK",), pcb=True))
        run_dir = self.root / "advance"
        r1 = run_agent_gate(clean, run_dir, "S2_SCH")
        self.assertEqual(r1["decision"], READY)
        r2 = run_agent_gate(err, run_dir, "S4_PCB")
        self.assertEqual(r2["decision"], FIX)
        self.assertEqual(r2["no_progress_rounds"], 0)
        r3 = run_agent_gate(err, run_dir, "S4_PCB")
        self.assertEqual(r3["decision"], FIX)
        self.assertEqual(r3["budget_summary"]["same_fingerprint_streak"], 2)
        r4 = run_agent_gate(err, run_dir, "S4_PCB")
        self.assertEqual(r4["decision"], ESCALATE)
        self.assertEqual(r4["budget_summary"]["same_fingerprint_streak"], 3)

    def test_evidence_retry_does_not_pollute_oscillation_history(self):
        a = self.write("a.json", self.snap(("ERR_A",)))
        b = self.write("b.json", self.snap(("ERR_B",)))
        bad_nat = self.write("bad.json", {"foo": "bar"})
        good_nat = self.write("good.json", [])
        pol = dict(require_native_check=True, max_rounds_budget=8, max_no_progress_rounds=5)

        run1 = self.root / "no-false-osc"
        self.assertEqual(run_agent_gate(a, run1, "S2_SCH", native_report=good_nat, profile=pol)["decision"], FIX)
        self.assertEqual(run_agent_gate(a, run1, "S2_SCH", native_report=bad_nat, profile=pol)["decision"], BLOCKED)
        r3 = run_agent_gate(a, run1, "S2_SCH", native_report=good_nat, profile=pol)
        self.assertEqual(r3["decision"], FIX)
        self.assertNotIn("震荡", " ".join(r3["decision_reasons"]))

        run2 = self.root / "real-osc"
        run_agent_gate(a, run2, "S2_SCH", native_report=good_nat, profile=pol)
        run_agent_gate(a, run2, "S2_SCH", native_report=bad_nat, profile=pol)
        run_agent_gate(b, run2, "S2_SCH", native_report=good_nat, profile=pol)
        r4 = run_agent_gate(a, run2, "S2_SCH", native_report=good_nat, profile=pol)
        self.assertEqual(r4["decision"], ESCALATE)
        self.assertIn("问题集震荡，回到 R1", r4["decision_reasons"][0])

    def test_cross_stage_switching_cannot_bypass_budgets(self):
        s2_err = self.write("s2.json", self.snap(("ERR_S2",)))
        s3_err = self.write("s3.json", self.snap(("PCB_CLEARANCE_RISK",), pcb=True))
        pol = dict(max_rounds_budget=6, max_stage_rework_rounds=2, max_no_progress_rounds=6)
        run_dir = self.root / "switch"
        self.assertEqual(run_agent_gate(s2_err, run_dir, "S2_SCH", profile=pol)["decision"], FIX)
        self.assertEqual(run_agent_gate(s3_err, run_dir, "S3_LAYOUT", profile=pol)["decision"], FIX)
        r3 = run_agent_gate(s2_err, run_dir, "S2_SCH", profile=pol)
        self.assertEqual(r3["decision"], ESCALATE)
        self.assertEqual(r3["budget_summary"]["stage_rework_rounds"], 2)
        self.assertEqual(r3["budget_summary"]["total_rounds_used"], 3)
        self.assertTrue(any("阶段 S2_SCH 返工已达上限" in x for x in r3["decision_reasons"]))

    def test_evidence_retry_cap_and_process_restart_persistence(self):
        import subprocess
        import sys

        snap = self.write("s2.json", self.snap())
        bad_nat = self.write("bad.json", "{invalid")
        pol = self.write("pol.json", dict(require_native_check=True, max_rounds_budget=5, max_evidence_retry_rounds=2))
        run_dir = self.root / "restart-ledger"

        def invoke_subprocess():
            proc = subprocess.run(
                [sys.executable, "-m", "pinbridge_eda", "agent-gate", str(snap),
                 "--stage", "S2_SCH", "--run-dir", str(run_dir),
                 "--profile", str(pol), "--native-report", str(bad_nat), "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 1)
            return json.loads(proc.stdout)

        r1 = invoke_subprocess()
        r2 = invoke_subprocess()
        r3 = invoke_subprocess()
        self.assertEqual((r1["decision"], r1["budget_summary"]["evidence_retry_rounds"]), (BLOCKED, 1))
        self.assertEqual((r2["decision"], r2["budget_summary"]["evidence_retry_rounds"]), (BLOCKED, 2))
        self.assertEqual((r3["decision"], r3["budget_summary"]["evidence_retry_rounds"]), (ESCALATE, 3))
        self.assertTrue(any("补证重试次数已超限" in x for x in r3["decision_reasons"]))
        self.assertEqual(r3["round_index"], 3)

        pol_total = dict(require_native_check=True, max_rounds_budget=2)
        run2 = self.root / "retry-total-cap"
        self.assertEqual(run_agent_gate(snap, run2, "S2_SCH", native_report=bad_nat, profile=pol_total)["decision"], BLOCKED)
        r_cap = run_agent_gate(snap, run2, "S2_SCH", native_report=bad_nat, profile=pol_total)
        self.assertEqual(r_cap["decision"], ESCALATE)
        self.assertTrue(any("轮次预算已耗尽" in x for x in r_cap["decision_reasons"]))

    def test_legacy_ledger_compatibility(self):
        run_dir = self.root / "legacy"
        run_dir.mkdir()
        old_round = {
            "ok": True, "schema_version": 1, "index": 1, "round_index": 1,
            "stage": "S2_SCH", "label": "R1", "decision": "MUST_FIX_P0",
            "effective_p0_count": 1, "unaccepted_p1_count": 0, "effective_total": 1,
            "project_fingerprint": "a" * 64, "all_requested_checks_passed": False,
            "accepted_p1_records": [], "unresolved_signature": ["P0-legacy"],
            "p0_items": [], "p1_items": [], "p0_count": 1, "p1_count": 0,
            "total_issues": 1, "net_endpoints": {}, "component_designators": [],
            "mcu_name": "", "effective_signal_count": 0, "mcu_connected_pins": [],
            "no_progress_rounds": 0, "decision_reasons": ["仍有 1 项阻断"],
            "check_statuses": {"schematic_diagnostics": "FAIL"},
            "skipped_checks": [], "native_report": None, "transition": None,
            "requested_checks": ["schematic_diagnostics"],
        }
        old_state = {
            "schema_version": 1, "project_name": "Legacy", "project_fingerprint": "a" * 64,
            "profile": {"max_rounds_budget": 8}, "accepted_p1_records": [],
            "skipped_checks": [], "all_requested_checks_passed": False,
            "disclaimer_zh": "old", "latest_round": 1, "latest_stage": "S2_SCH",
            "latest_decision": "MUST_FIX_P0", "rounds": [{"round_index": 1, "file": "round_01_gate.json"}],
        }
        (run_dir / "round_01_gate.json").write_text(json.dumps(old_round), "utf-8")
        (run_dir / "workflow_state.json").write_text(json.dumps(old_state), "utf-8")
        snap = self.write("next.json", self.snap())
        row = run_agent_gate(snap, run_dir, "S2_SCH")
        self.assertEqual((row["round_index"], row["decision"]), (2, READY))
        self.assertEqual(row["budget_summary"]["total_rounds_used"], 2)

    def test_escalate_report_contains_four_sections(self):
        snap = self.write("clr.json", self.snap(("PCB_CLEARANCE_RISK",), pcb=True))
        nat = self.write("drc.json", {
            "state": "failed", "totalCount": 1,
            "violations": [{"ruleName": "1oz", "errorType": "Safe Spacing",
                            "obj1": "trk1", "obj1Type": "Track", "obj2": "via1", "obj2Type": "Via",
                            "minDistance": 0.16, "clearance": 0.59}],
        })
        pol = dict(require_native_check=True, max_rounds_budget=2)
        run_dir = self.root / "esc-four"
        run_agent_gate(snap, run_dir, "S4_PCB", native_report=nat, native_kind="drc", profile=pol)
        r2 = run_agent_gate(snap, run_dir, "S4_PCB", native_report=nat, native_kind="drc", profile=pol)
        self.assertEqual(r2["decision"], ESCALATE)
        esc = r2["escalation_summary"]
        self.assertTrue(esc["escalation_reasons"])
        self.assertIn("Safe Spacing", esc["current_real_issues"]["native_errors"][0]["code"])
        self.assertIn("pcb_deep_check", esc["current_real_issues"]["failed_checks"])
        self.assertEqual(len(esc["improvement_trend"]["rounds"]), 2)
        self.assertTrue(any("不授予打样或通电放行许可" in s for s in esc["human_handover_steps"]))
        report = (run_dir / "workflow_report.md").read_text("utf-8")
        for token in ("### 人工升级复盘（ESCALATE_TO_HUMAN）", "**升级原因**", "**当前真实故障**",
                      "**改善趋势**", "**人工接手步骤**", "Safe Spacing", "不授予打样或通电放行许可"):
            self.assertIn(token, report)
