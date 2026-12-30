"""Offline ledger and chart contracts."""
import json
import shutil
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from pinbridge_eda.convergence import (
    _MAX_PLAIN_ZIP_ENTRIES, _text_visual_width, _workspace, analyze_convergence,
    render_convergence_markdown, render_convergence_svg, write_convergence_artifacts,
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

    def circuit(self, label, net="LED_R", refs=("U1", "R1", "D1"), peers=("R1", "D1"), **extra):
        pin = dict(pin_num="7", pin_name="PA0", net=net, role="GPIO")
        pins = [dict(pin, designator="U1")] + [dict(designator=r, pin_num="1") for r in peers]
        data = dict(mcu=dict(designator="U1", name="MCU", pins=[pin]),
                    components=[dict(designator=r, x=len(label)) for r in refs],
                    nets={net: dict(pins=pins)}, diagnostics=dict(issues=[]), component_count=len(refs))
        return self.save(label, dict(data, **extra))

    def checked_board(self, name, *codes, **params):
        deep = dict(enabled=True, issues=[], **params)
        return self.save(name, dict(has_pcb=True, layout_check=dict(issues=[], deep_check=deep),
                                    repair_brief=dict(p0_blockers=[], p1_warnings=[dict(code=c) for c in codes])))

    def test_skipped_checks_and_recovery(self):
        # CASE-008: a skipped check provides no evidence of repair.
        first = self.checked_board("first", "PCB_POWER_TRACE_THIN", "PCB_SILKSCREEN_ON_PAD")
        last = self.checked_board("last")
        cases = [
            (dict(layout_check=None), 2),
            (dict(layout_check=dict(pcb_skipped=True, issues=[])), 2),
            (dict(layout_check=dict(issues=[], deep_check=dict(enabled=False, issues=[]))), 1),
        ]
        for state in ("SKIPPED", "UNAVAILABLE", "UNKNOWN"):
            layout = dict(issues=[], deep_check=dict(enabled=True, issues=[]))
            cases.append((dict(check_statuses=dict(pcb_deep_check=state), layout_check=layout), 1))
        for skipped, count in cases:
            with self.subTest(skipped=skipped):
                middle = self.save("skip", dict(has_pcb=True, repair_brief=dict(
                    p0_blockers=[], p1_warnings=[]), **skipped))
                report = analyze_convergence([first, middle])
                t, = report["transitions"]
                self.assertFalse(report["converged"])
                self.assertEqual(len(t["unverified"]), count)
                self.assertEqual(len(t["resolved"]), 2-count)
                self.assertEqual(t["unverified"][0]["code"], "PCB_POWER_TRACE_THIN")
                self.assertEqual(t["check_changes"][0]["kind"], "pcb_deep_check_skipped")
                self.assertEqual(report["summary"]["unverified_rounds"], [2])
                self.assertEqual(report["summary"]["total_unverified"], count)
                self.assertIn("未复核（检查已跳过，禁判已解决）", report["markdown"])
                self.assertIn("R2 · 未复核", report["svg"])
                self.assertIn("UNVERIFIED · P0=0 P1=0", report["svg"])
                ET.fromstring(report["svg"])
                self.assertFalse(analyze_convergence([first, middle, middle])["converged"])
                self.assertTrue(analyze_convergence([first, middle, last])["converged"])

    def test_skip_after_clean_and_legacy_coverage(self):
        # CASE-008
        clean = self.checked_board("ok")
        skip = self.save("skip", dict(has_pcb=True, diagnostics=dict(issues=[])))
        self.assertFalse(analyze_convergence([clean, skip])["converged"])
        r = analyze_convergence([self.empty, EXAMPLES / "01_normal_stm32_board"])
        for row in r["snapshots"]:
            self.assertIsNone(row["pcb_deep_checked"])
            self.assertIsNone(row["pcb_layout_checked"])

    def test_relaxed_widths_require_original_standard(self):
        # CASE-009
        strict = dict(min_power_mil=12, min_signal_mil=6)
        first = self.checked_board("first", "PCB_POWER_TRACE_THIN", "PCB_SIGNAL_TRACE_THIN", **strict)
        weak = self.checked_board("weak", min_power_mil=8, min_signal_mil=None)
        restored = self.checked_board("restored", **strict)
        r = analyze_convergence([first, weak])
        step, = r["transitions"]
        change, = step["check_changes"]
        self.assertEqual(step["resolved"], [])
        self.assertEqual(len(step["unverified"]), 2)
        self.assertEqual(step["relaxed_unverified_count"], 2)
        self.assertEqual(r["summary"]["total_resolved"], 0)
        self.assertEqual(r["summary"]["total_unverified"], 2)
        self.assertEqual(change["kind"], "threshold_relaxed")
        self.assertEqual(change["affected_codes"], ["PCB_POWER_TRACE_THIN", "PCB_SIGNAL_TRACE_THIN"])
        self.assertTrue(step["has_check_standard_change"] and step["has_threshold_relaxation"])
        self.assertEqual(r["summary"]["standard_changed_rounds"], [2])
        self.assertIn("检查范围 / 标准变化提醒", r["markdown"])
        self.assertIn("检查标准已放宽", r["markdown"])
        self.assertIn("R2 · 标准变化", r["svg"])
        self.assertFalse(r["converged"])
        self.assertFalse(analyze_convergence([first, weak, weak])["converged"])
        r = analyze_convergence([first, weak, restored])
        self.assertTrue(r["converged"])
        self.assertFalse(r["transitions"][-1]["has_threshold_relaxation"])
        self.assertEqual(r["transitions"][-1]["check_changes"][0]["kind"], "threshold_tightened")
        self.assertTrue(analyze_convergence([first, restored, weak])["converged"])

    def test_clearance_after_skipped_round(self):
        # CASE-009: compare against unresolved earlier findings, even across a gap.
        skipped = self.save("skip", dict(has_pcb=True, layout_check=None, diagnostics=dict(issues=[])))
        weak = self.checked_board("weak", clearance_mil=3)
        for code in ("PCB_CLEARANCE_RISK", "PCB_NPTH_COPPER_INTRUSION", "PCB_POWER_TRACE_THIN"):
            first = self.checked_board("first", code, clearance_mil=4.5)
            for paths in ([first, weak], [first, skipped, weak]):
                self.assertEqual(analyze_convergence(paths)["converged"], code == "PCB_POWER_TRACE_THIN")

    def test_session_check_metadata(self):
        # CASE-009: preserve the actual web checks when compacting history.
        from pinbridge_eda.web.services.report_convergence import (
            clear_session_snapshots, get_session_convergence, record_analysis_snapshot,
        )
        key = str(self.private)
        self.addCleanup(clear_session_snapshots, key)
        for value in (6, 4):
            data = json.loads(self.checked_board("web", min_signal_mil=value).read_text("utf-8"))
            record_analysis_snapshot(key, data)
        report = get_session_convergence(key)
        self.assertTrue(report["transitions"][0]["has_threshold_relaxation"])
        self.assertTrue(report["converged"])

    def compare_keys(self, old, new):
        return analyze_convergence([self.save(label, dict(diagnostics=dict(issues=[]),
            topology_summary=dict(net_endpoints=nets))) for label, nets in (("old", old), ("new", new))])

    def test_swapped_key_mappings(self):
        # CASE-010
        for a, b in ((["U1.1"], ["U1.3"]), (["U1.1", "SW1.1"], ["U1.3", "SW3.1"])):
            r = self.compare_keys(dict(KEY1=a, KEY3=b), dict(KEY1=b, KEY3=a))
            t, = r["transitions"]
            self.assertTrue(t["has_functional_regression"])
            change, = t["functional_changes"]
            self.assertEqual((change["kind"], change["nets"]), ("net_mapping_swapped", ["KEY1", "KEY3"]))
            self.assertIn("功能变化", r["markdown"])
            self.assertIn("功能变化", r["svg"])
            self.assertTrue(r["converged"])

    def test_rebound_and_merged(self):
        # CASE-010
        a, b = ["U1.1"], ["U1.3"]
        for nets, kind in ((dict(KEY1=["U1.5"], KEY3=b, BTN1=a), "net_mapping_rebound"),
                           (dict(KEY1=a+b), "nets_merged"), (dict(BTN=a+b), "nets_merged")):
            step, = self.compare_keys(dict(KEY1=a, KEY3=b), nets)["transitions"]
            self.assertTrue(step["has_functional_regression"])
            self.assertIn(kind, [c["kind"] for c in step["functional_changes"]])

    def test_pure_key_rename(self):
        # CASE-012
        a, b = ["U1.1", "SW1.1"], ["U1.3", "SW3.1"]
        step, = self.compare_keys(dict(KEY1=a, KEY3=b), dict(BTN1=a, BTN3=b))["transitions"]
        self.assertFalse(step["has_functional_regression"])
        self.assertEqual(step["functional_changes"], [])

    def test_replaced_component_and_mcu_with_unchanged_totals(self):
        a = self.circuit("old")
        b = self.circuit("new", refs=("U1", "R2", "D1"), peers=("R2", "D1"),
                         mcu=dict(designator="U2", name="OTHER"))
        report = analyze_convergence([a, b])
        step, = report["transitions"]
        self.assertTrue(step["has_functional_regression"])
        self.assertFalse(step["has_regression"])
        self.assertEqual((step["p0_delta"], step["p1_delta"]), (0, 0))
        changes = {c["kind"]: c for c in step["functional_changes"]}
        self.assertEqual(changes["removed_components"]["items"], ["R1"])
        self.assertIn("mcu_changed", changes)

    def test_nc_and_disconnected_pin(self):
        for net in ("NC", "DNC", "NC_TEST", "TEST_NC", ""):
            r = analyze_convergence([self.circuit("a"), self.circuit("b", net=net)])
            step, = r["transitions"]
            self.assertTrue(step["has_functional_regression"])
            changes = {c["kind"]: c for c in step["functional_changes"]}
            self.assertEqual(changes["disconnected_mcu_pins"]["items"], ["7"])
            self.assertIn("signal_count_decreased", changes)

    def test_peripheral_loss_with_mcu_still_connected(self):
        for net in ("RENAME", "LED_R"):
            r = analyze_convergence([self.circuit("old"), self.circuit("new", net, peers=("R1",))])
            step, = r["transitions"]
            self.assertTrue(step["has_functional_regression"])
            change, = step["functional_changes"]
            self.assertEqual(change["kind"], "net_endpoint_lost")
            self.assertEqual(change["endpoints"], ["D1.1", "R1.1", "U1.7"])
            self.assertTrue(r["converged"])
        out = self.root / "artifacts"
        write_convergence_artifacts(r, out)
        for filename in ("convergence.md", "convergence.svg"):
            text = (out / filename).read_text("utf-8")
            self.assertIn("功能变化", text)
            self.assertNotRegex(text, "NaN|Infinity")
        ET.parse(out / "convergence.svg")

    def test_rename_protection_and_layout_only(self):
        paths = [self.circuit("a"), self.circuit("move", traces=[1], clearance_mil=8),
                 self.circuit("rename", "RENAMED"),
                 self.circuit("add", "NEW", refs=("U1", "D1", "R1", "C1"), peers=("D1", "C1", "R1")),
                 self.empty]
        for step in analyze_convergence(paths)["transitions"]:
            self.assertFalse(step["has_functional_regression"])
            self.assertEqual(step["functional_changes"], [])

    def test_saved_summary_redaction_and_split_net(self):
        def saved(label, nets):
            return self.save(label, dict(diagnostics=dict(issues=[]), topology_summary=dict(
                mcu_name=str(self.private), net_endpoints=nets)))
        a = saved("a", {"A": ["U1.7", "D1.1"]})
        b = saved("b", {"B": ["D1.1"], "C": ["U1.7"]})
        r = analyze_convergence([a, b])
        self.assertNotIn(str(self.private), str(r["snapshots"][0]["topology_summary"]))
        self.assertEqual(r["transitions"][0]["functional_changes"][0]["kind"], "net_endpoint_lost")

    def test_compact_peers(self):
        def saved(label, peers):
            pin = dict(pin_num=7, net="LED", peers=peers)
            return self.save(label, dict(compact=dict(mcu=dict(designator="U1", pins=[pin]),
                                                      diagnostics=dict(issues=[]))))
        r = analyze_convergence([saved("a", ["R1(4.7k).1:A"]), saved("b", [])])
        change, = r["transitions"][0]["functional_changes"]
        self.assertEqual(change["endpoints"], ["R1.1", "U1.7"])

    def test_project_keeps_non_mcu_endpoints(self):
        p = EXAMPLES / "01_normal_stm32_board"
        r = analyze_convergence([p, p])
        summary = r["snapshots"][0]["topology_summary"]
        self.assertEqual(len(summary["component_designators"]), 21)
        self.assertGreaterEqual(len(summary["net_endpoints"]["LED_KATHODE"]), 2)
        self.assertFalse(r["transitions"][0]["has_functional_regression"])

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

    def _zip_directory(self, src_dir: Path, dst_zip: Path, prefix: str = "") -> Path:
        with zipfile.ZipFile(dst_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(src_dir.rglob("*")):
                if item.is_file():
                    rel = item.relative_to(src_dir).as_posix()
                    arcname = f"{prefix}/{rel}" if prefix else rel
                    zf.write(item, arcname)
        return dst_zip

    def _make_minimal_eprj3_zip(self, dst_zip: Path, extra_entry=None, prefix: str = "") -> Path:
        eprj = json.dumps({"project": {"name": "demo"}, "profile": {}}, ensure_ascii=False)
        with zipfile.ZipFile(dst_zip, "w") as zf:
            idx_name = f"{prefix}/demo.eprj3" if prefix else "demo.eprj3"
            zf.writestr(idx_name, eprj)
            if extra_entry is not None:
                info, payload = extra_entry
                zf.writestr(info, payload)
        return dst_zip

    def test_plain_eprj3_zip_top_level_and_nested(self):
        top_zip = self._zip_directory(
            EXAMPLES / "01_normal_stm32_board", self.private / "normal_top.zip"
        )
        nested_zip = self._zip_directory(
            EXAMPLES / "04_pcb_layout_demo", self.private / "pcb_nested.zip", prefix="wrapped"
        )
        r = analyze_convergence(
            [top_zip, EXAMPLES / "04_pcb_layout_demo", nested_zip, self.empty],
            labels=["顶层包", "原目录", "单层包", "空快照"],
        )
        self.assert_conservation(r)
        self.assertEqual(
            [s["source_kind"] for s in r["snapshots"]],
            ["archive", "project", "archive", "json"],
        )
        self.assertEqual(
            [(s["p0_count"], s["p1_count"]) for s in r["snapshots"]],
            [(0, 0), (1, 2), (1, 2), (0, 0)],
        )
        serialized = json.dumps(r, ensure_ascii=False)
        self.assertNotRegex(serialized, r"(?i)pinbridge_epro2_|pb-[0-9a-f]{32}|隐私|\b[a-z]:[\\/]")

    def test_plain_zip_rejects_zip_slip_and_symlink(self):
        cases = (
            ("slip_parent", zipfile.ZipInfo("../escape.txt"), b"x"),
            ("slip_abs", zipfile.ZipInfo("/etc/passwd"), b"x"),
            ("slip_drive", zipfile.ZipInfo("C:/Windows/evil.txt"), b"x"),
        )
        for name, info, payload in cases:
            bad = self._make_minimal_eprj3_zip(self.private / f"{name}.zip", (info, payload))
            with self.subTest(case=name), self.assertRaises(ValueError):
                analyze_convergence([bad, self.empty])

        sym_info = zipfile.ZipInfo("sch/link.esch2")
        sym_info.create_system = 3
        sym_info.external_attr = 0o120777 << 16
        sym_zip = self._make_minimal_eprj3_zip(
            self.private / "symlink.zip", (sym_info, b"../target")
        )
        with self.subTest(case="symlink"), self.assertRaises(ValueError):
            analyze_convergence([sym_zip, self.empty])

    def test_plain_zip_rejects_misc_and_ambiguous_archives(self):
        misc = self.private / "misc.zip"
        with zipfile.ZipFile(misc, "w") as zf:
            zf.writestr("notes.txt", "hello")
        with self.subTest(case="misc"), self.assertRaises(ValueError):
            analyze_convergence([misc, self.empty])

        dup_idx = self.private / "dup_idx.zip"
        with zipfile.ZipFile(dup_idx, "w") as zf:
            zf.writestr("a.eprj3", "{}")
            zf.writestr("b.eprj3", "{}")
        with self.subTest(case="ambiguous"), self.assertRaises(ValueError):
            analyze_convergence([dup_idx, self.empty])

        deep = self.private / "deep.zip"
        with zipfile.ZipFile(deep, "w") as zf:
            zf.writestr("a/b/demo.eprj3", "{}")
        with self.subTest(case="deep_nested"), self.assertRaises(ValueError):
            analyze_convergence([deep, self.empty])

        too_many = self.private / "too_many.zip"
        with zipfile.ZipFile(too_many, "w") as zf:
            zf.writestr("demo.eprj3", "{}")
            for i in range(_MAX_PLAIN_ZIP_ENTRIES):
                zf.writestr(f"f/{i}.txt", "x")
        with self.subTest(case="too_many_entries"), self.assertRaises(ValueError):
            analyze_convergence([too_many, self.empty])

    def test_svg_long_label_wraps_without_premature_truncation(self):
        labels = ["04 初版布线", "04r1 改焊环回归", "04r3 修复间距", "05 终版签核"]
        r = analyze_convergence([self.empty] * len(labels), labels=labels)
        svg = render_convergence_svg(r, standalone=True)
        root = ET.fromstring(svg)
        vb_x, vb_y, vb_w, vb_h = [int(v) for v in root.get("viewBox").split()]
        self.assertEqual((vb_x, vb_y, vb_h), (0, 0, 382))
        self.assertNotIn("04r1 改焊环…", svg)
        ns = {"s": "http://www.w3.org/2000/svg"}
        wrapped_texts = []
        for elem in root.findall(".//s:text", ns):
            tspans = elem.findall("s:tspan", ns)
            if tspans:
                y_base = int(elem.get("y"))
                dy_total = 0
                lines = []
                for span in tspans:
                    x = int(span.get("x"))
                    dy_total += int(span.get("dy") or 0)
                    y = y_base + dy_total
                    self.assertGreater(x, 0)
                    self.assertLess(x, vb_w)
                    self.assertGreater(y, 0)
                    self.assertLess(y, vb_h)
                    lines.append(span.text or "")
                wrapped_texts.append(lines)
        self.assertIn(["04r1", "改焊环回归"], wrapped_texts)

    def test_svg_very_long_label_ellipsizes_safely(self):
        labels = [
            "这是一个非常非常非常非常非常非常非常非常长的中文阶段名称测试",
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789superlongstage",
            "stage04r9 混排超长标签验证ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        ]
        r = analyze_convergence([self.empty] * len(labels), labels=labels)
        svg = render_convergence_svg(r, standalone=True)
        root = ET.fromstring(svg)
        ns = {"s": "http://www.w3.org/2000/svg"}
        tspan_groups = [elem.findall("s:tspan", ns) for elem in root.findall(".//s:text", ns)]
        tspan_groups = [g for g in tspan_groups if g]
        self.assertEqual(len(tspan_groups), len(labels))
        for spans in tspan_groups:
            self.assertLessEqual(len(spans), 2)
            self.assertTrue((spans[-1].text or "").endswith("…"))
            for span in spans:
                self.assertLessEqual(_text_visual_width(span.text or ""), 13)

    def test_plain_zip_cross_platform_path_consistent(self):
        import inspect
        from pinbridge_eda import convergence as conv_mod
        from pinbridge_eda import epro2_loader as loader_mod

        self.assertNotIn("os.name", inspect.getsource(conv_mod._project))
        ok_zip = self._zip_directory(
            EXAMPLES / "01_normal_stm32_board", self.private / "posix_ok.zip", prefix="proj"
        )
        slip_zip = self._make_minimal_eprj3_zip(
            self.private / "posix_slip.zip", (zipfile.ZipInfo("../bad.txt"), b"x")
        )
        with mock.patch.object(
            loader_mod,
            "open_epro2_as_eprj3_dir",
            side_effect=AssertionError("should use unified _project path"),
        ):
            r = analyze_convergence([ok_zip, self.empty], labels=["跨平台包", "空快照"])
            self.assertEqual(r["snapshots"][0]["source_kind"], "archive")
            self.assertEqual(r["snapshots"][0]["total_issues"], 0)
            with self.assertRaises(ValueError):
                analyze_convergence([slip_zip, self.empty])
