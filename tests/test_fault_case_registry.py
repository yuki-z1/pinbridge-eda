"""Offline fault registry. All fixtures are generated in memory or in isolated scratch space."""
import io
import json
import unittest
from contextlib import redirect_stdout

from pinbridge_eda import pcb_layout
from pinbridge_eda.agent_workflow import run_agent_gate
from pinbridge_eda.cli import main
from pinbridge_eda.convergence import analyze_convergence
from pinbridge_eda.evidence import _workspace, compute_project_fingerprint
from pinbridge_eda.pcb_deep_rules import run_pcb_deep_checks
from pinbridge_eda.requirements import evaluate_requirements, extract_requirements_draft
from pinbridge_eda.sch_layout_rules import check_schematic_layout
from pinbridge_eda.topology_engine import run_schematic_diagnostics
from test_pcb_deep_rules import board, line, pad, pour, rectangle
from test_requirements_guard import circuit


class FaultRegistry(unittest.TestCase):
    def setUp(self):
        ctx = _workspace()
        self.root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def save(self, name, data):
        p = self.root / (name + ".json")
        p.write_text(json.dumps(data), "utf8")
        return p

    def gate(self, path, **kwargs):
        return run_agent_gate(path, self.root / "run", "S2_SCH", **kwargs)

    def error(self, layout, code):
        hit, = [i for i in run_pcb_deep_checks(layout)["issues"] if i["code"] == code]
        self.assertEqual(hit["severity"], "error")
        return hit

    def test_case_001_floating_vcc(self):
        pins = [dict(pin_num=str(i), pin_name=name, net=net, designator="U1")
                for i, (name, net) in enumerate([("VCC", None), ("GND", "GND"), ("VDD", "VDD"),
                                                ("IO1", "A"), ("IO2", "B"), ("IO3", "C")], 1)]
        chip = dict(designator="U1", name="Controller", pins=pins)
        nets = {p["net"]: dict(name=p["net"], pins=[p]) for p in pins[1:]}
        result = run_schematic_diagnostics({}, dict(components=dict(U1=chip), nets=nets), mcu=chip)
        self.assertIn(("IC_POWER_PIN_UNCONNECTED", "error"),
                      [(i["code"], i["severity"]) for i in result["issues"]])

    def test_case_002_label_chain(self):
        records = {f"ATTR:{i}": dict(type="ATTR", id=str(i), ticket=1, data=dict(
            key="NET", value=f"BUS_D{i}", x=100+i*10, y=200, rotation=0, align="LEFT_BOTTOM",
            valueVisible=True)) for i in range(6)}
        hit, = check_schematic_layout(dict(schematics=[dict(records=records, components=[])]))
        self.assertEqual((hit["code"], hit["label_count"], hit["severity"]), ("SCH_LABEL_OVERLAP", 6, "warning"))

    def test_case_003_ground_islands(self):
        copper = dict(pour(rectangle(-20, -20, 20, 20), rectangle(80, -20, 120, 20)), net="GND")
        self.error(board(pads=[pad(net="GND"), pad(100, net="GND", ref="U2")], traces=[copper]),
                   "PCB_UNROUTED_NET")

    def test_case_004_via_clearance(self):
        hit = self.error(board(vias=[pad(layer=12, shape="CIRCLE", hole_width=4)], traces=[line()]),
                         "PCB_CLEARANCE_RISK")
        self.assertLess(hit["metric_mil"], 0)

    def test_case_005_color(self):
        nets = {n: dict(name=n, pins=[dict(designator=r, pin_num="1", net=n) for r in ("U1", "U2")])
                for n in ("LED_R", "LED_G")}
        self.assertNotIn("NET_TYPO_SUSPECT", [i["code"] for i in
                         run_schematic_diagnostics({}, dict(nets=nets))["issues"]])

    def test_case_006_drill(self):
        layout = board(traces=[line()])
        pcb_layout._geometry(layout, {"FILL": [("hole", dict(layerId=12, path=["CIRCLE", 0, 0, 5]))]})
        self.error(layout, "PCB_NPTH_COPPER_INTRUSION")

    def test_case_007_missing_toolchain(self):
        data = dict(diagnostics=dict(issues=[]), target_compile=dict(status="toolchain_missing"))
        row = self.gate(self.save("board", data), target_compile=True)
        self.assertEqual(row["check_statuses"]["target_compile"], "UNAVAILABLE")
        self.assertFalse(row["all_requested_checks_passed"])

    def compare(self, width):
        def snapshot(value, items):
            deep = dict(enabled=True, issues=[], min_power_mil=value)
            return dict(has_pcb=True, layout_check=dict(issues=[], deep_check=deep) if value else None,
                        repair_brief=dict(p0_blockers=[], p1_warnings=items))
        a = self.save("first", snapshot(12, [dict(code="PCB_POWER_TRACE_THIN")]))
        b = self.save("last", snapshot(width, []))
        report = analyze_convergence([a, b])
        self.assertFalse(report["converged"])
        step, = report["transitions"]
        self.assertFalse(step["resolved"])
        self.assertEqual(len(step["unverified"]), 1)
        return step

    def test_case_008_skip(self):
        self.assertEqual(self.compare(None)["check_changes"][0]["kind"], "pcb_deep_check_skipped")

    def test_case_009_relax(self):
        self.assertTrue(self.compare(8)["has_threshold_relaxation"])

    def test_case_010_swap(self):
        data = circuit()
        req = extract_requirements_draft(data)
        self.gate(self.save("before", data))
        a, b = data["mcu"]["pins"][:2]
        a["net"], b["net"] = b["net"], a["net"]
        a["peers"], b["peers"] = b["peers"], a["peers"]
        row = self.gate(self.save("after", data), requirements=req)
        self.assertEqual(row["decision"], "FUNCTIONAL_REGRESSION_HOLD")
        self.assertTrue(row["transition"]["has_functional_regression"])
        self.assertEqual(row["requirements_check"]["regressed"][0]["code"], "REQ_INTERFACE_SWAPPED")

    def test_case_011_delete(self):
        data = circuit()
        req = extract_requirements_draft(data)
        self.gate(self.save("before", data))
        data["components"].pop(0)
        row = self.gate(self.save("after", data), requirements=req)
        self.assertTrue(row["transition"]["has_functional_regression"])
        self.assertEqual(row["requirements_check"]["status"], "FAIL")

    def test_case_012_rename(self):
        data = circuit()
        req = extract_requirements_draft(data)
        self.gate(self.save("before", data))
        data["mcu"]["pins"][0]["net"] = "KEY_LEFT"
        self.assertFalse(evaluate_requirements(req, data)["has_regression"])
        self.assertFalse(self.gate(self.save("after", data))["has_functional_regression"])

    def test_case_013_stale(self):
        project = self.root / "board"
        project.mkdir()
        index = project / "demo.eprj3"
        index.write_text("{}", "utf8")
        report = self.save("old", dict(evidence_fingerprint=compute_project_fingerprint(project)))
        index.write_text('{"name":"changed"}', "utf8")
        run = self.root / "ledger"
        for args in (["check-evidence", str(project), "--report", str(report)],
                     ["agent-gate", str(project), "--stage", "S2_SCH", "--run-dir", str(run),
                      "--evidence-report", str(report)]):
            with redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(main(args + ["--json"]), 1)
            self.assertIn("STALE_EVIDENCE", buf.getvalue())
        row = json.loads(buf.getvalue())
        self.assertEqual(row["decision"], "MUST_FIX_P0")
        self.assertEqual(row["check_statuses"]["evidence_binding"], "FAIL")
        self.assertGreater(row["effective_p0_count"], row["p0_count"])
        self.assertIn("STALE_EVIDENCE", (run / "workflow_report.md").read_text("utf8"))
