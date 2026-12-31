"""Exercise the real loopback JSON boundary with isolated, disposable projects."""
import hashlib
import json
import os
from http.client import HTTPConnection
from pathlib import Path
import shutil
import threading
import unittest
from unittest.mock import patch

from pinbridge_eda.evidence import _workspace, compute_project_fingerprint, verify_evidence_binding
from pinbridge_eda.pin_overrides import normalize_project_key
from pinbridge_eda.web import service
from pinbridge_eda.web.server import create_server

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/pinbridge_eda/web/static"


class GateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(port=0)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        workspace = _workspace()
        self.base = workspace.__enter__().resolve()
        self.addCleanup(workspace.__exit__, None, None, None)
        self.project = shutil.copytree(ROOT / "examples/01_normal_stm32_board", self.base / "board")
        self.home = self.base / "private"
        env = patch.dict(os.environ, PINBRIDGE_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.key = hashlib.sha256(normalize_project_key(self.project).encode()).hexdigest()[:16]

    def post(self, route, status=200, **body):
        conn = HTTPConnection(*self.server.server_address, timeout=15)
        try:
            payload = json.dumps({"project_path": str(self.project), **body})
            conn.request("POST", "/api/gate/" + route, payload, {"Content-Type": "application/json"})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, result)
            if status != 200:
                self.assertFalse(result["ok"])
                self.assertIn("error", result)
            else:
                self.assertIn("disclaimer_zh", result)
            self.assertNotIn(self.base.name, str(result))
            self.assertNotIn("sk-private123", str(result))
            return result
        finally:
            conn.close()

    def test_overview(self):
        data = self.post("overview")
        self.assertEqual(data["check_statuses"]["pcb_deep_check"], "SKIPPED")
        self.assertIs(data["all_requested_checks_passed"], True)
        self.assertEqual(len(data["prompt_templates"]), 3)
        self.assertTrue(all(len(t) > 30 for t in data["prompt_templates"]))
        self.assertEqual(data["status_options"], ["PASS", "FAIL", "SKIPPED", "UNAVAILABLE", "UNKNOWN"])
        self.assertTrue(set(data["check_statuses"].values()) <= set(data["status_options"]))
        self.assertTrue(data["parse_coverage"]["parsed_records"])
        self.assertIsNone(data["saved_requirements"])
        self.assertEqual(data["project_fingerprint"], compute_project_fingerprint(self.project))

    def test_pcb_overview(self):
        board = shutil.copytree(ROOT / "examples/04_pcb_layout_demo", self.base / "pcb")
        before = sorted(board.rglob("*"))
        fingerprint = compute_project_fingerprint(board)
        data = self.post("overview", project_path=str(board))
        self.assertEqual(data["check_statuses"]["pcb_deep_check"], "FAIL")
        self.assertIs(data["all_requested_checks_passed"], False)
        self.assertEqual(sorted(board.rglob("*")), before)
        self.assertEqual(compute_project_fingerprint(board), fingerprint)

    def test_offline_overview_binding(self):
        report = self.post("overview")
        self.assertNotIn("evidence_fingerprint", report)
        self.assertEqual(verify_evidence_binding(self.project, report)["status"], "MATCH")
        entry = report["project_fingerprint"]["files"][0]
        original = entry["sha256"]
        entry["sha256"] = "0" * 64
        stale = verify_evidence_binding(self.project, report)
        self.assertEqual(stale["status"], "STALE_EVIDENCE")
        self.assertIn(entry["rel_path"], stale["changed_files"])
        entry["sha256"] = original
        sheet = next(self.project.rglob("*.esch2"))
        with sheet.open("ab") as stream:
            stream.write(b"\n")
        stale = verify_evidence_binding(self.project, report)
        self.assertEqual(stale["status"], "STALE_EVIDENCE")
        self.assertIn(sheet.relative_to(self.project).as_posix(), stale["changed_files"])

    def test_requirements_lifecycle(self):
        other = shutil.copytree(self.project, self.base / "other")
        draft = self.post("requirements", action="init")
        self.assertTrue(draft["saved"])
        path = self.home / "requirements_store" / self.key / "requirements.json"
        req = draft["requirements"]
        self.assertEqual(json.loads(path.read_bytes()), req)
        req["manual_verify_items"][0]["status"] = "verified"
        saved = self.post("requirements", action="save", requirements=req)
        self.assertEqual(saved["evaluation"]["counts"]["pending_manual"],
                         draft["evaluation"]["counts"]["pending_manual"] - 1)
        self.assertIsNone(self.post("overview", project_path=str(other))["saved_requirements"])
        self.assertEqual(self.post("overview")["saved_requirements"], req)
        req["required_power_rails"].append("ABSENT_RAIL")
        self.assertTrue(self.post("requirements", action="evaluate", requirements=req)["evaluation"]["has_regression"])
        self.assertFalse(self.post("requirements", action="evaluate")["evaluation"]["has_regression"])
        req["manual_verify_items"][0]["status"] = "pass"
        self.post("requirements", 400, action="save", requirements=req)
        self.assertFalse(self.post("requirements", action="reset")["saved"])
        self.assertFalse(path.exists())
        self.post("requirements", 400, action="evaluate")

    def test_binding(self):
        report = self.post("overview")
        match = self.post("verify-evidence", report_json=json.dumps(report))
        self.assertEqual(match["status"], "VALID")
        self.assertEqual(match["expected_digest"], match["actual_digest"])
        entry = report["project_fingerprint"]["files"][0]
        entry["sha256"] = "0" * 64
        stale = self.post("verify-evidence", report_json=report)
        self.assertEqual(stale["status"], "STALE_EVIDENCE")
        self.assertIn(entry["rel_path"], stale["changed_files"])
        self.assertEqual(self.post("verify-evidence", report_json={})["status"], "MISSING_FINGERPRINT")

    def test_stages(self):
        before = sorted(self.project.rglob("*"))
        self.post("requirements", action="init")
        report = self.post("overview")
        result = self.post("run-stage", stage="S2_SCH", use_saved_requirements=True,
                           native_report_json={"errors": ["sk-private123"]}, evidence_report_json=report)
        self.assertEqual(result["check_statuses"]["native_erc"], "FAIL")
        self.assertFalse(result["all_requested_checks_passed"])
        self.assertTrue(result["decision_reasons"])
        self.assertEqual(result["evidence_binding"]["status"], "VALID")
        self.assertTrue(result["requirements_check"])
        self.assertIn("effective_p1_count", result)
        for stage in ("S4_PCB", "S5_FINAL"):
            data = self.post("run-stage", stage=stage, native_report_json='{"errors":[]}', min_power_mil=9)
            self.assertEqual(data["stage"], stage)
            self.assertEqual(set(data["skipped_checks"]), {k for k,v in data["check_statuses"].items() if v == "SKIPPED"})
        directory = self.home / "gate_runs" / self.key
        self.assertEqual(len(list(directory.glob("round_*_gate.json"))), 3)
        self.assertFalse(list(directory.glob("tmp*.json")))
        self.assertEqual(before, sorted(self.project.rglob("*")))
        self.assertEqual(report["project_fingerprint"], compute_project_fingerprint(self.project))

    def test_invalid_requests(self):
        self.post("overview", 400, project_path=str(self.base / "missing"))
        self.post("requirements", 400, action="delete")
        self.post("requirements", 400, action="save", requirements=str(self.project))
        self.post("run-stage", 400, stage="S0")
        self.post("run-stage", 400, stage="S2_SCH", use_saved_requirements=True)
        self.post("run-stage", 400, stage="S4_PCB", min_power_mil=-1)
        self.post("run-stage", 400, stage="S5_FINAL", native_report_json="oops")
        self.post("verify-evidence", 400, report_json=json.dumps(str(self.project)))
        for status, error in [(422, PermissionError), (500, RuntimeError)]:
            with patch.object(service, "gate_overview", side_effect=error(str(self.base))):
                self.post("overview", status)

    def test_no_project_writes(self):
        unsafe = self.project / "private"
        with patch.dict(os.environ, PINBRIDGE_HOME=str(unsafe)):
            self.post("requirements", 400, action="init")
            self.post("run-stage", 400, stage="S2_SCH")
        self.assertFalse(unsafe.exists())

    def test_frontend(self):
        html = (STATIC / "index.html").read_text("utf-8")
        self.assertEqual(html.count('data-page="gate"'), 2)
        self.assertLess(html.index("./app_report.js"), html.index("./app_gate.js"))
        self.assertLess(html.index("./app_gate.js"), html.index("./app.js"))
        script = (STATIC / "app_gate.js").read_text("utf-8")
        self.assertNotIn("innerHTML", script)
        for stage, label in (("S2_SCH", "原理图阶段检查"), ("S4_PCB", "PCB 布线阶段检查"),
                             ("S5_FINAL", "整板终审检查")):
            self.assertIn(f'<option value="{stage}">{label}（{stage}）</option>', html)
        for label in ("先看总览", "锁定核心需求（防改版删改）", "核对旧体检报告是否过期"):
            self.assertIn(label, html)
        for label in ("原理图网表检查", "主控引脚防坑检查", "PCB 物理间距与安全深检",
                      "已识别图纸核心图元", "已跳过", "请暂停复核", "报告已过期"):
            self.assertIn(label, script)
        for hook in ("gateChecks", "gateManual", "gateFile", "gateCopy"):
            self.assertIn('id="' + hook + '"', html)
        self.assertIn("PB.bindGateEvents();", (STATIC / "app.js").read_text("utf-8"))
        self.assertIn("PB.copyText", script)
