import unittest

from pinbridge_eda.check_status import (
    CHECK_STATUSES, analysis_checks, summarize_checks, summary_zh, verification_checks,
)


class CheckStatusTests(unittest.TestCase):
    def setUp(self):
        self.analysis = dict(diagnostics=dict(issues=[]), l4_constraints=dict(errors=[]), has_pcb=False)
        self.ver = dict(ok=True, errors=[], gpio_mapping=dict(errors=0))
        self.syntax = dict(ok=True, errors=[], verification_level="static_only")

    def test_strict_gate(self):
        self.assertEqual(CHECK_STATUSES, ("PASS", "FAIL", "SKIPPED", "UNAVAILABLE", "UNKNOWN"))
        for status in CHECK_STATUSES:
            result = summarize_checks({"a": status}, ["a"])
            self.assertEqual(result["all_requested_checks_passed"], status == "PASS")
            self.assertEqual("全部检查通过" in summary_zh(result), status == "PASS")
        for invalid in (None, [], {}, {"a": "ok"}, {"a": []}):
            result = summarize_checks(invalid, ["a"])
            self.assertEqual(result["check_statuses"], {"a": "UNKNOWN"})
            self.assertFalse(result["all_requested_checks_passed"])

    def test_optional_vs_requested_visual(self):
        result = analysis_checks(self.analysis)
        self.assertTrue(result["all_requested_checks_passed"])
        self.assertEqual(result["check_statuses"]["visual_review"], "SKIPPED")
        self.assertNotIn("全部检查通过", summary_zh(result))
        self.assertFalse(analysis_checks(self.analysis, visual_requested=True)["all_requested_checks_passed"])

    def test_pcb_and_deep_require_real_results(self):
        self.analysis.update(has_pcb=True, pcb_consistency=dict(checked=True, ok=True))
        self.assertTrue(analysis_checks(self.analysis)["all_requested_checks_passed"])
        for deep, expected in ((None, "UNKNOWN"), ([], "UNKNOWN"), (dict(issues=[{}]), "UNKNOWN"),
                               (dict(enabled=False, issues=[]), "SKIPPED"),
                               (dict(issues=[dict(severity="error")]), "FAIL"),
                               (dict(issues=[dict(severity="warning")]), "PASS")):
            result = analysis_checks(self.analysis, dict(has_pcb=True, deep_check=deep))
            self.assertEqual(result["check_statuses"]["pcb_deep_check"], expected)
            self.assertEqual(result["all_requested_checks_passed"], expected == "PASS")
        self.analysis["pcb_consistency"]["ok"] = False
        self.assertEqual(analysis_checks(self.analysis)["check_statuses"]["pcb_consistency"], "FAIL")
        self.analysis["pcb_skipped"] = True
        self.assertTrue(analysis_checks(self.analysis)["all_requested_checks_passed"])

    def test_malformed_analysis(self):
        for key in ("diagnostics", "l4_constraints"):
            result = analysis_checks(dict(self.analysis, **{key: ["ok"]}))
            self.assertFalse(result["all_requested_checks_passed"])
            self.assertIn("UNKNOWN", result["check_statuses"].values())

    def test_malformed_deep_response_survives_brief(self):
        from pinbridge_eda.repair_brief import build_repair_brief
        self.analysis.update(has_pcb=True, pcb_consistency=dict(checked=True, ok=True))
        for response in (["invalid"], {"issues": 1}, {"issues": [], "enabled": "no"}):
            brief = build_repair_brief(self.analysis, layout_check=dict(has_pcb=True, deep_check=response))
            self.assertEqual(brief["check_statuses"]["pcb_deep_check"], "UNKNOWN")
            self.assertFalse(brief["all_requested_checks_passed"])

    def test_target_status_and_static_host(self):
        for target, status in ((None, "UNKNOWN"), ([], "UNKNOWN"), (dict(status=[]), "UNKNOWN"),
                               (dict(status="invalid"), "UNKNOWN"), (dict(status="skipped"), "SKIPPED"),
                               (dict(status="sdk_headers_missing"), "UNAVAILABLE"),
                               (dict(status="compile_failed"), "FAIL"), (dict(status="compiled"), "PASS")):
            result = verification_checks(self.ver, self.syntax, target, requested=True)
            self.assertEqual(result["check_statuses"]["target_compile"], status)
            self.assertEqual(result["check_statuses"]["host_syntax"], "PASS")
            self.assertEqual(result["all_requested_checks_passed"], status == "PASS")

    def test_mapping_failure_is_separate_from_netlist(self):
        self.ver.update(ok=False, errors=["GPIO_PORT_MISMATCH: port"], gpio_mapping=dict(errors=1))
        result = verification_checks(self.ver, self.syntax)
        self.assertEqual(result["check_statuses"], dict(pin_netlist="PASS", gpio_mapping="FAIL",
                                                         host_syntax="PASS", target_compile="SKIPPED"))
        self.assertFalse(result["all_requested_checks_passed"])
