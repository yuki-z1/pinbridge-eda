import io
import json
import re
import shutil
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from pinbridge_eda.cli import _compact_analyze_payload, main
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.convergence import _workspace, analyze_convergence
from pinbridge_eda.requirements import (
    evaluate_requirements, extract_requirements_draft, load_requirements, write_requirements_draft,
    record_approved_requirement_change,
)


class RealBoardRequirementsTests(unittest.TestCase):
    def setUp(self):
        workspace = _workspace()
        self.tmp = workspace.__enter__()
        self.addCleanup(workspace.__exit__, None, None, None)
        source = Path(__file__).resolve().parents[1] / "examples/01_normal_stm32_board"
        self.board = shutil.copytree(source, self.tmp / "board")
        self.sheet = self.board / "sch/MainSch/P1.esch2"
        self.path = self.tmp / "requirements.json"

    def test_real_draft(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["req-init", str(self.board), "--out", str(self.path), "--json"]), 0)
        req = load_requirements(self.path)
        self.assertEqual(set(req), {"schema_version", "project_name", "mcu", "required_components",
                                    "required_interfaces", "required_power_rails", "manual_verify_items"})
        for item in req["manual_verify_items"]:
            self.assertEqual(set(item), {"id", "stage", "description", "status"})
        self.assertEqual(req, extract_requirements_draft(self.board))
        parts = {row["designator"]: row for row in req["required_components"]}
        self.assertEqual(parts["R1"]["value"], "1k")
        self.assertEqual(parts["R1"]["lcsc_part"], "C11702")
        self.assertEqual(parts["U1"]["lcsc_part"], "C8734")
        result = evaluate_requirements(self.path, self.board)
        self.assertEqual(result["counts"]["verified"], 38)
        self.assertEqual(result["summary_zh"], "已验 38，退化 0，待人工 2，待实物 1")
        self.assertEqual(result["blocking_manual_count"], 0)
        self.assertEqual(result["acceptance_items"], [])
        self.assertEqual(result["regressed"], [])

    def check_change(self, key, old, new, expected):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["req-init", str(self.board), "--out", str(self.path), "--json"]), 0)
        original = self.sheet.read_bytes()
        attr = f'"parentId": "c_r1", "key": "{key}", "value": "{old}"'.encode()
        self.assertEqual(original.count(attr), 1)
        self.sheet.write_bytes(original.replace(attr, attr.replace(old.encode(), new.encode())))
        result = evaluate_requirements(self.path, self.board)
        self.assertIn(expected, [r["code"] for r in result["regressed"]])
        with redirect_stdout(io.StringIO()) as buf:
            code = main(["agent-gate", str(self.board), "--stage", "S2_SCH",
                         "--run-dir", str(self.tmp / "run"), "--requirements", str(self.path), "--json"])
        self.assertEqual(code, 1)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["decision"], "FUNCTIONAL_REGRESSION_HOLD")
        self.assertIn(expected, [r["code"] for r in report["requirements_check"]["regressed"]])
        return result

    def test_supplier_change(self):
        self.check_change("Supplier Part", "C11702", "C99999", "REQ_COMPONENT_LCSC_CHANGED")

    def test_value_change(self):
        self.check_change("Value", "1k", "4.7k", "REQ_COMPONENT_VALUE_CHANGED")

    def set_manufacturer_part(self):
        with self.sheet.open("ab") as stream:
            stream.write(b'\n{"type":"ATTR","id":"c_r1_mpn","ticket":9999}||'
                         b'{"parentId":"c_r1","key":"Manufacturer Part","value":"R_TEST"}|\n')
        req = extract_requirements_draft(self.board)
        self.assertEqual(next(r["name"] for r in req["required_components"]
                              if r["designator"] == "R1"), "R_TEST")

    def test_value_change_with_manufacturer_part(self):
        self.set_manufacturer_part()
        result = self.check_change("Value", "1k", "4.7k", "REQ_COMPONENT_VALUE_CHANGED")
        self.assertEqual([r["code"] for r in result["regressed"]], ["REQ_COMPONENT_VALUE_CHANGED"])

    def test_real_board_si_prefix_change(self):
        self.set_manufacturer_part()
        attr = b'"parentId": "c_r1", "key": "Value", "value": "1k"'
        self.sheet.write_bytes(self.sheet.read_bytes().replace(attr, attr.replace(b"1k", "1MΩ".encode())))
        result = self.check_change("Value", "1MΩ", "1mΩ", "REQ_COMPONENT_VALUE_CHANGED")
        self.assertEqual([r["code"] for r in result["regressed"]], ["REQ_COMPONENT_VALUE_CHANGED"])
        before = load_requirements(self.path)
        next(r for r in before["required_components"] if r["designator"] == "R1")["value"] = "1mΩ"
        self.assertEqual(before, extract_requirements_draft(self.board))

    def test_manual_parameters(self):
        req = extract_requirements_draft(self.board)
        row = next(r for r in req["required_components"] if r["designator"] == "R1")
        row.update(value="1k", lcsc_part="C11702")
        self.assertEqual(evaluate_requirements(req, self.board)["regressed"], [])

    def test_legacy_file(self):
        req = extract_requirements_draft(self.board)
        for row in req["required_components"]:
            del row["value"], row["lcsc_part"]
        self.path.write_text(json.dumps(req), encoding="utf8")
        self.assertEqual(evaluate_requirements(self.path, self.board)["regressed"], [])


def circuit():
    pins = [dict(pin_num=str(i), net=f"KEY{i}", role="GPIO", peers=[dict(designator=f"K{i}")])
            for i in (1, 3)]
    pins.append(dict(pin_num="2", net="GND", role="POWER"))
    parts = [dict(designator=r, name="Switch", footprint="S") for r in ("K1", "K3", "TP1")]
    parts.append(dict(designator="R1", name="DNP"))
    return dict(project_name="Demo", mcu=dict(designator="U1", name="Chip", pins=pins),
                components=parts, diagnostics=dict(issues=[]),
                power_summary=dict(power_rails=[dict(net="GND"), dict(net="VCC")]))


class RequirementTests(unittest.TestCase):
    def setUp(self):
        self.data = circuit()
        self.req = extract_requirements_draft(self.data)
        self.pins = self.data["mcu"]["pins"]

    def check(self, *codes):
        result = evaluate_requirements(self.req, self.data)
        self.assertEqual({r["code"] for r in result["regressed"]}, set(codes))
        self.assertEqual(result["has_regression"], bool(codes))
        self.assertEqual(result["status"], "FAIL" if codes else "PASS_WITH_MANUAL_PENDING")
        return result

    def test_defaults(self):
        self.assertEqual(len(self.req["required_components"]), 2)
        self.assertEqual(len(self.req["required_interfaces"]), 2)
        result = self.check()
        self.assertEqual(result["impact_summary"], dict(
            has_impact=False, affected_designators=[], lines_zh=[],
            counts_by_category=dict(mcu=0, component_missing=0, component_param_changed=0,
                                    power_rail=0, interface=0)))
        self.assertEqual(len(result["pending_manual"]), 2)
        self.assertEqual(len(result["pending_hardware"]), 1)
        for item in self.req["manual_verify_items"]:
            item["status"] = "verified"
        self.assertEqual(evaluate_requirements(self.req, self.data)["status"], "PASS")

    def test_skill_doc_requirements_example_is_valid(self):
        path = Path(__file__).resolve().parents[1] / "skills/pinbridge-eda/SKILL.md"
        title = "#### 从选择摘要到 `requirements.json` 与 `agent-gate` 最小完整示例"
        section = path.read_text(encoding="utf-8").split(title, 1)[1]
        section = re.split(r"^#{1,4} ", section, maxsplit=1, flags=re.M)[0]
        baseline, approval = [json.loads(block) for block in
                              re.findall(r"^```json\n(.*?)^```$", section, re.M | re.S)]
        req = load_requirements(baseline)
        result = evaluate_requirements(req, self.data)
        self.assertEqual(result["status"], "PASS")
        decision, = result["user_decision_results"]
        self.assertTrue(decision["user_confirmed"])
        self.assertEqual(decision["engineering_status"], "verified")
        self.assertEqual(decision["linked_component_ids"], ["component-K1", "component-K3"])
        self.assertEqual(decision["linked_interface_ids"], ["interface-1", "interface-3"])
        manual, = req["manual_verify_items"]
        self.assertEqual(decision["linked_manual_ids"], [manual["id"]])
        self.assertEqual(decision["evidence_refs"], [manual["evidence_ref"]])
        missing = deepcopy(req)
        del missing["manual_verify_items"][0]["evidence_ref"]
        self.assertEqual(evaluate_requirements(missing, self.data)["status"], "BLOCKED_MISSING_EVIDENCE")

        self.assertEqual(set(approval), {"change_log"})
        updated = load_requirements({**deepcopy(req), **approval})
        change, = updated["change_log"]
        first, third = updated["required_interfaces"]
        self.assertEqual(change["target_id"], first["id"])
        self.assertEqual(change["affected_ids"], [third["id"]])
        for field, pin_field in (("net", "net"), ("peer_designators", "peers")):
            first[field], third[field] = third[field], first[field]
            a, b = self.pins[:2]
            a[pin_field], b[pin_field] = b[pin_field], a[pin_field]
        self.assertTrue(evaluate_requirements(req, self.data)["has_regression"])
        self.assertEqual(evaluate_requirements(updated, self.data)["status"], "PASS")

    def test_user_confirmation_and_evidence(self):
        manual = dict(id="trial", stage="hardware_bench", description="抢答防误触发",
                      required_evidence="两键单独触发实测", blocks_gate=True, status="verified",
                      evidence_ref="实测记录第 2 页")
        decision = dict(id="keys", confirmed_requirement="K1 与 K3 保持独立功能",
                        user_quote="两个按键都要保留", evidence_required="防误触发记录",
                        linked_component_ids=["component-K1", "component-K3"],
                        linked_interface_ids=["interface-1", "interface-3"], linked_manual_ids=["trial"])
        self.req.update(user_decisions=[decision], manual_verify_items=[manual])
        result = evaluate_requirements(self.req, self.data)
        self.assertEqual(result["status"], "PASS")
        self.assertFalse(result["has_missing_evidence"])
        d, = result["user_decision_results"]
        self.assertTrue(d["user_confirmed"])
        self.assertEqual(d["confirmation_status"], "confirmed")
        self.assertEqual(d["engineering_status"], "verified")
        self.assertEqual(d["evidence_refs"], [manual["evidence_ref"]])
        a, = result["acceptance_items"]
        self.assertEqual(set(a), {"requirement_id", "original_requirement", "user_confirmed",
                                  "engineering_status", "actual_result", "evidence_location",
                                  "source_check", "next_step"})
        self.assertIn(decision["user_quote"], a["original_requirement"])
        self.assertIn(manual["evidence_ref"], a["evidence_location"])
        self.assertIn("KEY3", a["actual_result"])
        manual["evidence_ref"] = "  "
        result = evaluate_requirements(self.req, self.data)
        self.assertEqual(result["status"], "BLOCKED_MISSING_EVIDENCE")
        self.assertIn("，缺必需证据 1", result["summary_zh"])
        self.assertEqual(result["user_decision_results"][0]["engineering_status"], "pending_evidence")
        self.data["components"].pop(1)
        result = evaluate_requirements(self.req, self.data)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(len(result["acceptance_items"]), 1)
        d, = result["user_decision_results"]
        self.assertEqual(d["engineering_status"], "regressed")
        self.assertEqual(d["regressed_items"][0]["code"], "REQ_COMPONENT_MISSING")
        self.assertEqual(d["missing_evidence_items"][0]["id"], "trial")

    def test_decision_states_and_unlinked_items(self):
        self.req["user_decisions"] = [
            dict(id="old", confirmed_requirement="旧决定", confirmation_status="superseded"),
            dict(id="a", confirmed_requirement="待测", linked_manual_ids=["manual-1"]),
            dict(id="b", confirmed_requirement="预算", evidence_required="清单"),
            dict(id="c", confirmed_requirement="按键", linked_component_ids=["component-K1"],
                 linked_manual_ids=["manual-2"]),
            dict(id="d", confirmed_requirement="参数", linked_interface_ids=["interface-1"],
                 evidence_required="波形")]
        self.req["manual_verify_items"][2]["blocks_gate"] = True
        self.data["components"].pop(1)
        result = evaluate_requirements(self.req, self.data)
        self.assertFalse(result["user_decision_results"][0]["user_confirmed"])
        self.assertEqual([d["engineering_status"] for d in result["user_decision_results"]],
                         ["unlinked", "pending_manual", "pending_manual", "verified_with_manual_pending",
                          "verified_with_manual_pending"])
        self.assertEqual([a["requirement_id"] for a in result["acceptance_items"][-2:]],
                         ["component-K3", "manual-3"])

    def test_optional_schema_validation(self):
        self.req.update(user_decisions=[dict(id="d", confirmed_requirement="独立按键")],
                        change_log=[dict(id="c", previous_decision="旧", reason="布局", new_confirmation="新")])
        for group, field, invalid in (
                (None, "user_decisions", [None, {}, [False]]), (None, "change_log", [0, {}, [None]]),
                ("user_decisions", "id", ["", "component-K1", 1]),
                ("user_decisions", "confirmed_requirement", [" ", None]),
                ("user_decisions", "confirmation_status", ["unknown", [], None]),
                ("user_decisions", "linked_component_ids", [["manual-1"], ["component-K1"] * 2, "x"]),
                ("user_decisions", "linked_interface_ids", [["component-K1"], [None]]),
                ("user_decisions", "linked_manual_ids", [["interface-1"], [""]]),
                ("change_log", "id", ["d", "manual-1"]), ("change_log", "affected_ids", [["a", "a"], [1]]),
                ("manual_verify_items", "blocks_gate", [1, 0, "true", None]),
                ("manual_verify_items", "required_evidence", [" ", False]),
                ("manual_verify_items", "evidence_ref", [1, None]),
                *(("user_decisions", k, [1, None]) for k in ("user_quote", "notes", "evidence_required")),
                *(("change_log", k, [" ", 1]) for k in ("previous_decision", "reason", "new_confirmation",
                                                        "target_id", "confirmed_by", "confirmed_at"))):
            for v in invalid:
                req = deepcopy(self.req)
                (req[group][0] if group else req)[field] = v
                with self.subTest(field=field, value=v), self.assertRaises(ValueError):
                    load_requirements(req)

    def test_approved_change_copy_history_and_guard(self):
        req = deepcopy(self.req)
        with _workspace() as tmp:
            path = tmp / "requirements.json"
            first = record_approved_requirement_change(
                self.req, "原决定", "调整", "用户确认", target_id="interface-1",
                confirmed_by="用户", confirmed_at="本轮", affected_ids=["interface-1"],
                updater=lambda r: r["required_interfaces"][0].update(net="KEY_LEFT"), out_path=path)
            self.assertEqual(self.req, req)
            self.assertEqual(load_requirements(path), first)
            second = record_approved_requirement_change(
                path, "调整后", "布局修改", "同意", updater=lambda r: dict(change_log=[], project_name="新版"))
            self.assertEqual(second["change_log"][:1], first["change_log"])
            self.assertEqual(len({c["id"] for c in second["change_log"]}), 2)
            self.assertEqual(second["required_interfaces"][0]["net"], "KEY_LEFT")
            with self.assertRaises(ValueError):
                record_approved_requirement_change(first, "旧", "原因", "新", change_id="component-K1")
            with self.assertRaises(PermissionError):
                record_approved_requirement_change(first, "旧", "原因", "新", out_path=tmp / "x.eprj3/req.json")

    def test_legacy_and_nullable_parameters(self):
        self.assertEqual(self.req["schema_version"], "1.0")
        self.data["components"][0].update(value="10k", lcsc="C12345")
        for row in self.req["required_components"]:
            for key in ("value", "lcsc_part"):
                self.assertEqual(row.pop(key), "")
        with _workspace() as tmp:
            path = tmp / "requirements.json"
            path.write_text(json.dumps(self.req), "utf8")
            self.assertEqual(load_requirements(path), self.req)
            self.assertFalse(evaluate_requirements(path, self.data)["has_regression"])
        for key in ("value", "lcsc_part"):
            row = self.req["required_components"][0]
            for bad in (False, 0, [], {}):
                row[key] = bad
                with self.subTest(key=key, bad=bad), self.assertRaisesRegex(ValueError, key):
                    load_requirements(self.req)
            row[key] = None
        self.check()

    def test_component_parameters(self):
        part = self.data["components"][0]
        part.update(value=" 10k ", lcsc_part=" C12345 ", lcsc="C2", supplier_part="C3")
        self.req = extract_requirements_draft(self.data)
        row = self.req["required_components"][0]
        self.assertEqual((row["value"], row["lcsc_part"]), ("10k", "C12345"))
        part.update(value="  10K ", lcsc_part=" ", lcsc=" c12345 ")
        self.check()
        part.update(value="4.7k", lcsc=None, supplier_part="C99999", name="Other")
        result = self.check("REQ_COMPONENT_VALUE_CHANGED", "REQ_COMPONENT_LCSC_CHANGED",
                            "REQ_COMPONENT_SPEC_CHANGED")
        messages = [item["message"] for item in result["regressed"]]
        self.assertIn("器件 K1 阻值/参数值变化：10k → 4.7k", messages)
        self.assertIn("器件 K1 立创料号变化：C12345 → C99999", messages)
        self.assertEqual(result["counts"]["verified"], 6)
        impact = result["impact_summary"]
        self.assertEqual(impact["counts_by_category"]["component_param_changed"], 3)
        self.assertEqual(impact["affected_designators"], ["K1"])
        part.update(name="Switch", value=None, supplier_part=None)
        self.check("REQ_COMPONENT_VALUE_CHANGED", "REQ_COMPONENT_LCSC_CHANGED")

    def test_si_prefix_and_part_number_comparison(self):
        part = self.data["components"][0]
        row = self.req["required_components"][0]
        row["lcsc_part"] = "C11702"
        part["lcsc_part"] = " c11702 "
        for before, after in (("1MΩ", "1mΩ"), ("10M", "10m"), ("1uF", "1UF"),
                              ("1pF", "1PF"), ("100nF", "100NF"), ("TypeA", "typea"), ("1kV", "1KV")):
            with self.subTest(before=before):
                row["value"], part["value"] = before, after
                self.check("REQ_COMPONENT_VALUE_CHANGED")
        for before, after in ((" 10k ", "10k"), ("1  MΩ", "1 MΩ"), ("10kΩ", "10KΩ"),
                              ("-2.2 KΩ", "-2.2kΩ"), ("+5 k", "+5K")):
            with self.subTest(before=before):
                row["value"], part["value"] = before, after
                self.check()
        part["lcsc_part"] = "C11703"
        self.check("REQ_COMPONENT_LCSC_CHANGED")

    def test_invalid(self):
        for key, field, bad in (
            (None, "schema_version", 1), (None, "mcu", False), (None, "required_components", None),
            (None, "required_power_rails", [True]), ("required_interfaces", "net", "NC"),
            ("required_interfaces", "role", "POWER"), ("required_interfaces", "mcu_pin", True),
            ("required_interfaces", "peer_designators", ["X", 1]),
            ("manual_verify_items", "status", "oops"), ("manual_verify_items", "stage", "auto"),
            ("required_components", "id", "component-K3"), ("required_components", "name", False)):
            data = deepcopy(self.req)
            row = data[key][0] if key else data
            row[field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                load_requirements(data)
            del row[field]
            with self.assertRaises(ValueError):
                load_requirements(data)

    def test_parts_power_controller(self):
        self.data["components"].pop(0)
        self.data["components"][0]["footprint"] = "T"
        self.data["power_summary"]["power_rails"].pop()
        self.data["mcu"]["name"] = "Other"
        self.pins[0]["peers"] = []
        result = self.check("REQ_MCU_CHANGED", "REQ_COMPONENT_MISSING", "REQ_COMPONENT_SPEC_CHANGED",
                            "REQ_POWER_RAIL_MISSING", "REQ_INTERFACE_ENDPOINT_LOST")
        impact = result["impact_summary"]
        self.assertIs(impact["has_impact"], True)
        self.assertEqual(impact["counts_by_category"], dict(
            mcu=1, component_missing=1, component_param_changed=1, power_rail=1, interface=1))
        self.assertEqual(impact["affected_designators"], ["K1", "K3", "U1"])
        self.assertEqual(len(impact["lines_zh"]), 5)

    def test_interfaces(self):
        a, b = self.pins[:2]
        a["net"] = "KEY_LEFT"
        self.assertIn("改名", str(self.check()["verified"]))
        a["peers"] = []
        self.check("REQ_INTERFACE_ENDPOINT_LOST")
        a["net"] = b["net"]
        self.check("REQ_INTERFACE_MISSING")
        a["net"], b["net"] = "KEY3", "KEY1"
        self.check("REQ_INTERFACE_SWAPPED")
        a["net"], b["net"] = "A", "B"
        a["peers"], b["peers"] = b["peers"], [dict(designator="K1")]
        self.check("REQ_INTERFACE_SWAPPED")
        self.data["mcu"] = None
        self.check("REQ_MCU_CHANGED", "REQ_INTERFACE_MISSING")

    def test_write_and_check(self):
        project = next((Path(__file__).resolve().parents[1] / "examples").glob("01*"))
        with _workspace() as tmp:
            out = tmp / "req.json"
            draft = write_requirements_draft(project, out)
            self.assertNotIn(b"\r", out.read_bytes())
            self.assertEqual(load_requirements(out), draft)
            result = evaluate_requirements(out, project)
            self.assertFalse(result["has_regression"])
            self.assertEqual(result["counts"]["verified"], 38)
            self.assertFalse(result["impact_summary"]["has_impact"])
            with self.assertRaises(PermissionError):
                write_requirements_draft(project, project / "sub/blocked.json")
            archive = tmp / "demo.epro2"
            archive.touch()
            with self.assertRaises(PermissionError):
                write_requirements_draft(archive, archive)

    def test_incomplete_snapshots(self):
        project = next((Path(__file__).resolve().parents[1] / "examples").glob("01_*"))
        full = analyze_project(project)
        req = extract_requirements_draft(project)
        self.assertTrue(req["required_components"])
        for source in (project, full):
            self.assertFalse(evaluate_requirements(req, source)["has_regression"])
        message = "快照缺少完整器件列表"
        with _workspace() as tmp:
            baseline = tmp / "req.json"
            baseline.write_text(json.dumps(req), "utf8")
            for i, data in enumerate((_compact_analyze_payload(full),
                                      analyze_project(project, include_layout_preview=False),
                                      dict(full, components=None))):
                with self.subTest(i=i):
                    with self.assertRaisesRegex(ValueError, message):
                        evaluate_requirements(req, data)
                    with self.assertRaisesRegex(ValueError, message):
                        extract_requirements_draft(data)
                    path = tmp / "snapshot.json"
                    path.write_text(json.dumps(data), "utf8")
                    with redirect_stdout(io.StringIO()) as buf:
                        code = main(["agent-gate", str(path), "--stage", "S2_SCH", "--run-dir",
                                     str(tmp / f"run{i}"), "--requirements", str(baseline), "--json"])
                    self.assertEqual(code, 2)
                    self.assertIn(message, json.loads(buf.getvalue())["error"])

    def test_gate_and_convergence(self):
        with _workspace() as tmp:
            path, req = tmp / "board.json", tmp / "req.json"
            req.write_text(json.dumps(self.req), "utf-8-sig")
            self.data["components"].pop(0)
            path.write_text(json.dumps(self.data), "utf8")
            report = analyze_convergence([path, path], requirements=req)
            self.assertTrue(report["requirements_check"]["has_regression"])
            last = report["snapshots"][-1]
            self.assertEqual((last["p0_count"], last["p1_count"]), (0, 0))
            self.assertIs(report["converged"], False)
            top = report["markdown"].split("| 轮次")[0]
            self.assertIn("**未收敛 · 需求未满足（存在功能退化）**", top)
            self.assertIn("> ⚠ **需求核对未通过", top)
            self.assertIn("## 需求核对", report["markdown"])
            ET.fromstring(report["svg"])
            self.assertIn("REQ_FAIL(需求未满足) · P0=0 P1=0", report["svg"])
            self.assertNotIn("CONVERGED", report["svg"])
            with redirect_stdout(io.StringIO()) as buf:
                code = main(["agent-gate", str(path), "--stage", "S2_SCH", "--run-dir", str(tmp / "run"),
                             "--requirements", str(req), "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(buf.getvalue())["decision"], "FUNCTIONAL_REGRESSION_HOLD")
