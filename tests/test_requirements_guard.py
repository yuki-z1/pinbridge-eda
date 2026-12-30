import io
import json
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
)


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
        self.assertEqual(len(result["pending_manual"]), 2)
        self.assertEqual(len(result["pending_hardware"]), 1)
        for item in self.req["manual_verify_items"]:
            item["status"] = "verified"
        self.assertEqual(evaluate_requirements(self.req, self.data)["status"], "PASS")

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
        self.check("REQ_MCU_CHANGED", "REQ_COMPONENT_MISSING", "REQ_COMPONENT_SPEC_CHANGED",
                   "REQ_POWER_RAIL_MISSING")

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
            self.assertFalse(evaluate_requirements(out, project)["has_regression"])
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
