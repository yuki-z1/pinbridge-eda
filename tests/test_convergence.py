"""Offline ledger and chart contracts."""
import json
import shutil
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import ExitStack
from pathlib import Path

from pinbridge_eda.convergence import (
    _workspace, analyze_convergence, render_convergence_markdown, render_convergence_svg,
    write_convergence_artifacts,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ConvergenceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(_workspace())
        self.private = self.root / "隐私 测试"
        self.private.mkdir()
        self.old = dict(code="RISK", targets=["U2", "U1", "U2"], sheet="Main",
                        message_zh="待确认", fix_hint_zh="重新检查")
        self.empty = self.snapshot("empty")

    def save(self, name, payload):
        path = self.private / (name + ".json")
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def snapshot(self, name, p0=(), p1=()):
        return self.save(name, dict(project_name="样机", repair_brief=dict(
            p0_blockers=p0, p1_warnings=p1, ready_for_firmware=not p0)))

    def test_invalid_inputs(self):
        for paths in ([], [self.empty], None, str(self.empty), [self.empty, 3],
                      [self.empty, self.root / "missing"]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                analyze_convergence(paths)
        for params in (dict(labels=["a"]), dict(labels="ab"), dict(min_power_mil=True),
                       dict(clearance_mil=float("nan")), dict(min_signal_mil=101)):
            with self.subTest(params=params), self.assertRaises(ValueError):
                analyze_convergence([self.empty]*2, **params)

    def test_invalid_json(self):
        for bad in (None, [], {}, {"diagnostics": True}, {"repair_brief": {"p0_blockers": []}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                analyze_convergence([self.empty, self.save("bad", bad)])
        self.empty.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            analyze_convergence([self.empty]*2)

    def assert_conservation(self, report):
        rows = report["snapshots"]
        self.assertEqual(len(report["transitions"]), len(rows)-1)
        for a, b, t in zip(rows, rows[1:], report["transitions"]):
            self.assertEqual(a["total_issues"], len(t["persisted"]) + len(t["resolved"]))
            self.assertEqual(b["total_issues"], len(t["persisted"]) + len(t["introduced"]))
            self.assertEqual(t["total_delta"], t["p0_delta"] + t["p1_delta"])
            self.assertEqual(t["has_regression"], bool(t["introduced"]))

    def test_regression_then_convergence(self):
        first = self.snapshot("first", p1=[self.old])
        edited = dict(self.old, message_zh="更新描述", targets=["U1", "U2"])
        second = self.snapshot("second", [dict(code="BLOCK", side="top")], [edited])
        r = analyze_convergence([first, second, self.empty], labels=["初版", "复查", "修订"])
        self.assert_conservation(r)
        self.assertEqual(r["schema_version"], "1.0")
        self.assertEqual(r["snapshot_count"], 3)
        self.assertTrue(r["converged"])
        self.assertEqual(r["summary"]["regression_rounds"], [2])
        self.assertEqual(r["summary"]["total_resolved"], 2)
        self.assertEqual(r["summary"]["total_introduced"], 1)
        t, last = r["transitions"]
        self.assertEqual(t["introduced"][0]["severity"], "P0")
        self.assertEqual(t["persisted"][0]["message_zh"], "更新描述")
        self.assertEqual(t["persisted"][0]["targets"], ["U1", "U2"])
        self.assertEqual(t["resolved"], [])
        self.assertFalse(last["has_regression"])
        self.assertEqual(last["total_delta"], -2)
        self.assertIn("+1 回归", r["svg"])
        self.assertIn("CONVERGED · P0=0 P1=0", r["svg"])
        self.assertEqual(r["markdown"], render_convergence_markdown(r))
        self.assertIn("复查", r["markdown"])

    def test_occurrences_and_replacements(self):
        series = [self.snapshot(str(n), p1=[self.old]*n) for n in (2, 4, 1)]
        series.append(self.snapshot("swap", p1=[dict(self.old, sheet="Other")]))
        r = analyze_convergence(series)
        self.assert_conservation(r)
        self.assertFalse(r["converged"])
        self.assertEqual(r["summary"]["regression_rounds"], [2, 4])
        self.assertEqual(r["summary"]["peak_p1"], 4)
        a, b, c = r["transitions"]
        self.assertEqual(len(a["introduced"]), 2)
        self.assertEqual(len(b["resolved"]), 3)
        self.assertEqual((c["total_delta"], len(c["persisted"])), (0, 0))
        self.assertIn("OPEN · P0=0 P1=1", r["svg"])

    def test_rebuild_review_and_measure_compact(self):
        compact = {"test": "中文"}
        review = self.save("review", dict(project_health={"status": "incomplete"}, compact=compact))
        pcb = self.save("board", dict(layout_check=dict(has_pcb=True, deep_check=dict(
            issues=[dict(code="PCB_CLEARANCE_RISK", severity="error", targets=["A"])]))))
        clean = self.save("diag", dict(diagnostics={"issues": []}))
        r = analyze_convergence([review, pcb, clean])
        a, b, c = r["snapshots"]
        self.assertEqual(a["compact_bytes"], len('{"test":"中文"}'.encode()))
        self.assertEqual(a["p0_items"][0]["code"], "INCOMPLETE_PROJECT")
        self.assertEqual(b["p0_items"][0]["code"], "PCB_CLEARANCE_RISK")
        self.assertEqual(c["total_issues"], 0)
        self.assert_conservation(r)

    def test_real_projects_and_guard(self):
        normal = shutil.copytree(EXAMPLES / "01_normal_stm32_board", self.private / "one")
        broken = EXAMPLES / "02_faulty_diagnostics_board"
        board = EXAMPLES / "04_pcb_layout_demo"
        r = analyze_convergence([next(normal.glob("*.eprj3")), broken, board, normal])
        self.assert_conservation(r)
        self.assertEqual([(s["p0_count"], s["p1_count"]) for s in r["snapshots"]],
                         [(0, 0), (3, 7), (1, 2), (0, 0)])
        for s in r["snapshots"]:
            self.assertEqual(s["source_kind"], "project")
            self.assertGreater(s["compact_bytes"], 0)
            self.assertGreaterEqual(s["elapsed_ms"], 0)
        with self.assertRaises(PermissionError):
            write_convergence_artifacts(json.loads(json.dumps(r)), normal / "subdir")
        self.assertFalse((normal / "subdir").exists())

    def test_archive_stream_and_zip(self):
        raw = self.private / "stream.epru"
        records = [("DOCHEAD", dict(docType="SCH_PAGE", uuid="one")),
                   ("META", dict(title="Main")),
                   ("COMPONENT", dict(x=100, y=100, designator="R1", attrs={"Symbol": "R"}))]
        raw.write_text("".join(json.dumps(dict(type=k, id=str(i), ticket=i)) + "||" +
                               json.dumps(v) + "|\n" for i, (k, v) in enumerate(records, 1)), "utf-8")
        package = raw.with_suffix(".epro2")
        with zipfile.ZipFile(package, "w") as z:
            z.write(raw, raw.name)
        other = raw.with_suffix(".zip")
        shutil.copyfile(package, other)
        r = analyze_convergence([raw, package, other])
        self.assertTrue(all(s["source_kind"] == "archive" for s in r["snapshots"]))
        self.assertTrue(all(not t["introduced"] and not t["resolved"] for t in r["transitions"]))
        self.assertNotIn("pinbridge_epro2_", json.dumps(r))

    def test_chart_is_passive_and_scales(self):
        labels = ["长标签"*90, 'NaN Infinity <script> onload="x" url(x)'] * 8
        r = analyze_convergence([self.empty]*len(labels), labels=labels)
        for standalone in (False, True):
            svg = render_convergence_svg(r, standalone=standalone)
            root = ET.fromstring(svg)
            self.assertEqual(root.get("role"), "img")
            self.assertGreater(int(root.get("viewBox").split()[2]), 860)
            self.assertEqual("xmlns=" in svg, standalone)
            self.assertNotRegex(svg, r"(?i)NaN|Infinity|<script|\bon\w+=|url\(|\b(?:id|src|href)=")
            self.assertNotIn("长标签"*4, svg)
            for color in ("#ff5d6c", "#f5a623", "#38bdf8"):
                self.assertIn(color, svg)

    def test_foreign_path_formats(self):
        sep = chr(92)
        paths = [sep * 2 + sep.join(("host", "private", "share", "item")),
                 "Z:" + sep + sep.join(("private", "dir name", "item")),
                 *("/" + "/".join((base, "private", "dir name", "item")) for base in ("Users", "home"))]
        source = self.snapshot("foreign", p1=[dict(self.old, targets=paths, nets=paths)])
        r = analyze_convergence([source, self.empty], labels=paths[:2])
        self.assertNotIn("private", json.dumps(r))
        self.assertEqual(r["snapshots"][0]["p1_items"][0]["targets"], ["item"])

    def test_all_fields_sanitized_and_atomic_files(self):
        secret = str(self.private / "pinbridge_epro2_secret" / "file.txt")
        item = dict(code=secret, targets=[secret], components=[secret], sheet=secret,
                    side=secret, nets=[secret], message_zh=self.private.as_uri()+"/x", fix_hint_zh=secret)
        path = self.save("badpath", dict(project_name=secret, repair_brief=dict(
            p0_blockers=[item], p1_warnings=[], extra=secret)))
        report = analyze_convergence([self.empty, path], labels=[secret, secret])
        output = self.root / "artifacts"
        meta = write_convergence_artifacts(report, output)
        self.assertEqual(set(meta["files"]), {"convergence.json", "convergence.md", "convergence.svg"})
        for file in output.iterdir():
            data = file.read_bytes()
            self.assertNotIn(b"\r", data)
            self.assertNotRegex(data.decode(), r"(?i)file://|pinbridge_epro2_|隐私|\b[a-z]:[\\/]")
        self.assertEqual(json.loads((output / "convergence.json").read_bytes()), report)
