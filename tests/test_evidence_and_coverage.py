import json
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.cli import _compact_analyze_payload
from pinbridge_eda.eprj3_parser import _parse_log_pages, parse_eprj3_project
from pinbridge_eda.evidence import (
    _workspace, compact_fingerprint, compute_project_fingerprint,
    extract_evidence_fingerprint, verify_evidence_binding,
)
from pinbridge_eda.html_report import build_html_report
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.topology_engine import analyze_project


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        context = _workspace()
        self.tmp = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.root = self.tmp / "board"
        self.sch = self.root / "sch/Main/page.esch2"
        self.sch.parent.mkdir(parents=True)
        self.index = self.root / "board.eprj3"
        self.index.write_text("{}", "utf8")
        self.sch.write_text("", "utf8")
        self.fp = compute_project_fingerprint(self.root)

    def test_roots_and_plain_zip(self):
        path = self.tmp / "board.zip"
        with zipfile.ZipFile(path, "w") as z:
            for f in (self.sch, self.index):
                z.write(f, f.relative_to(self.tmp))
        for target in (self.sch.parent, self.index, path):
            self.assertEqual(compute_project_fingerprint(target), self.fp)
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("second.eprj3", "{}")
        with self.assertRaises(ValueError):
            compute_project_fingerprint(path)
        with self.assertRaises(ValueError):
            compute_project_fingerprint(self.sch)
        with self.assertRaises(FileNotFoundError):
            compute_project_fingerprint(self.tmp / "missing")

    def test_stream_and_archive(self):
        raw = self.tmp / "demo.epru"
        raw.write_text('{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"a"}|\n'
                       '{"type":"META","ticket":2}||{"title":"Main"}|\n', "utf8")
        archive = raw.with_suffix(".epro2")
        with zipfile.ZipFile(archive, "w") as z:
            z.write(raw, raw.name)
        self.assertEqual(compute_project_fingerprint(raw), compute_project_fingerprint(archive))
        self.assertEqual(compute_project_fingerprint(archive), analyze_project(archive)["evidence_fingerprint"])

    def test_extract(self):
        short = compact_fingerprint(self.fp)
        self.assertNotIn("files", short)
        self.assertIsNone(compact_fingerprint(dict(project_digest="x")))
        self.assertEqual(compact_fingerprint(dict(files=[], project_digest="a"*64))["file_count"], 0)
        for key in ("analysis", "compact", "repair_brief"):
            report = {key: dict(evidence_fingerprint=self.fp), "evidence_fingerprint": short}
            self.assertEqual(extract_evidence_fingerprint(report), self.fp)
            report["project_fingerprint"] = "0"*64
            self.assertEqual(verify_evidence_binding(self.root, report)["status"], "STALE_EVIDENCE")
        report = self.tmp / "report.json"
        report.write_text(json.dumps(dict(project_fingerprint=short["project_digest"].upper())), "utf-8-sig")
        self.assertEqual(verify_evidence_binding(self.root, report)["status"], "MATCH")
        report.write_text("[]", "utf8")
        with self.assertRaises(ValueError):
            extract_evidence_fingerprint(report)

    def test_partial_tampering(self):
        self.assertEqual(verify_evidence_binding(self.root, {})["status"], "MISSING_FINGERPRINT")
        for field in ("file_count", "files", "path"):
            fp = deepcopy(self.fp)
            if field == "files":
                fp["files"][0]["sha256"] = "0"*64
            elif field == "path":
                fp["files"][0]["rel_path"] = "../private"
            else:
                fp["file_count"] = True
            result = verify_evidence_binding(self.root, dict(evidence_fingerprint=fp))
            self.assertEqual(result["status"], "STALE_EVIDENCE")
            self.assertNotIn("private", str(result))

    def test_diff(self):
        self.index.write_text('{"name":"v2"}', "utf8")
        self.sch.unlink()
        (self.root / "extra.epcb2").touch()
        for fp in (self.fp, compact_fingerprint(self.fp)):
            result = verify_evidence_binding(self.root, dict(evidence_fingerprint=fp))
            self.assertEqual(result["status"], "STALE_EVIDENCE")
            for key, name in zip(("changed_files", "removed_files", "added_files"),
                                 ("board.eprj3", "sch/Main/page.esch2", "extra.epcb2")):
                self.assertEqual(result[key], [name] if "files" in fp else [])

    def test_container(self):
        self.assertEqual(parse_eprj3_project(self.root)["parse_coverage"]["coverage_ratio"], 1)
        self.sch.write_text('{"type":"DOCHEAD"}||{"docType":"OTHER"}|\n'
                            '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}|\n'
                            '{"type":"ATTR"}|||\nbroken\n'
                            '{"type":"NEW_KIND"}||{}|\n'
                            '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}|\n', "utf8")
        a, b = _parse_log_pages(self.sch)
        self.assertIsNot(a.parse_stats["record_types"], b.parse_stats["record_types"])
        cov = parse_eprj3_project(self.root)["parse_coverage"]
        self.assertEqual([cov[k] for k in ("file_count", "non_empty_lines", "parsed_records",
                                          "empty_placeholder_records", "warning_skipped_lines",
                                          "unhandled_record_count", "unrecognized_embedded_docs",
                                          "coverage_ratio")], [1, 6, 4, 1, 1, 1, 1, 0.6])
        self.assertTrue(cov["has_unhandled_records"])
        self.assertEqual(cov["unhandled_record_types"], ["NEW_KIND"])
        self.sch.write_text('{"type":"DELETE_DOC"}|||', "utf8")
        self.assertEqual(_parse_log_pages(self.sch)[0].parse_stats["parsed_records"], 1)

        self.sch.write_text('{"type":"DOCHEAD"}||{"docType":"UNKNOWN"}|\n'
                            '{"type":"DELETE_DOC"}|||\n'
                            '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}|\n', "utf8")
        self.assertEqual(_parse_log_pages(self.sch)[0].parse_stats["unrecognized_embedded_docs"], 0)

    def test_metadata_in_multi_page_container(self):
        names = """ACTIVE_LAYER BLOB DIMENSION ELE_PLACEHOLDER GROUP IMAGE LAYER_FILL LAYER_PHYS
                   META_PLACEHOLDER NET OBJ PANELIZE PREFERENCE PRIMITIVE RULE RULE_SELECTOR
                   RULE_TEMPLATE SILK_OPTS TABLE TEARDROP""".split()
        page = '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}|\n'
        records = "".join(json.dumps({"type": name}) + "||{}|\n" for name in names)
        self.sch.write_text(page + records + page, "utf8")
        cov = parse_eprj3_project(self.root)["parse_coverage"]
        self.assertEqual(cov["ignored_metadata_count"], 20)
        self.assertEqual(cov["unhandled_record_count"], 0)
        self.assertEqual(cov["unhandled_record_types"], [])
        self.assertFalse(cov["has_unhandled_records"])
        self.assertEqual(cov["coverage_ratio"], 1.0)
        self.assertIn("含非电气元数据 20 条", cov["summary_zh"])
        self.assertIn("未知类型 0 条", cov["summary_zh"])
        self.sch.write_text(page + records + page + '{"type":"FUTURE_UNKNOWN_REC"}||{}|\n', "utf8")
        cov = parse_eprj3_project(self.root)["parse_coverage"]
        self.assertEqual(cov["unhandled_record_types"], ["FUTURE_UNKNOWN_REC"])
        self.assertEqual(cov["unhandled_record_count"], 1)
        self.assertTrue(cov["has_unhandled_records"])

    def test_ch32v_gap_d3_bezier_and_blob_embedded_doc(self):
        self.sch.write_text(
            '{"type":"DOCHEAD"}||{"docType":"BLOB","uuid":"icon"}|\n'
            '{"type":"BLOB"}||{"data":"data:image/svg+xml;base64,PHN2Zy8+"}|\n'
            '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE"}|\n'
            '{"type":"D3_ATTRIBUTE"}||{"boardColor":"green"}|\n'
            '{"type":"BEZIER","id":"a"}||{}|\n'
            '{"type":"BEZIER","id":"b"}||{}|\n'
            '{"type":"FUTURE_UNKNOWN_REC"}||{}|\n', "utf8")
        stats = _parse_log_pages(self.sch)[0].parse_stats
        self.assertIn("D3_ATTRIBUTE", stats["ignored_metadata_types"])
        cov = parse_eprj3_project(self.root)["parse_coverage"]
        self.assertEqual(cov["ignored_metadata_count"], 2)  # BLOB 和 D3_ATTRIBUTE
        self.assertEqual(cov["unhandled_record_types"], ["BEZIER", "FUTURE_UNKNOWN_REC"])
        self.assertEqual(cov["unhandled_record_count"], 3)
        self.assertIs(cov["has_unhandled_records"], True)
        self.assertEqual(cov["unrecognized_embedded_docs"], 1)
        self.assertEqual(cov["unrecognized_embedded_doc_types"], ["BLOB"])

    def test_html_without_optional_evidence(self):
        def legacy_brief(*args, **kwargs):
            brief = build_repair_brief(*args, **kwargs)
            del brief["evidence_fingerprint"], brief["parse_coverage"]
            return brief

        with patch("pinbridge_eda.html_report.build_repair_brief", side_effect=legacy_brief):
            report = build_html_report(next(EXAMPLES.glob("01_*")))
        self.assertIsNone(report["evidence_fingerprint"])
        self.assertIsNone(report["parse_coverage"])
        page = report["html"]
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertTrue(page.strip().endswith("</html>"))
        header = page.split("<header>")[1].split("</header>")[0]
        self.assertNotIn("证据指纹", header)
        self.assertNotIn("解析覆盖率", header)
        self.assertNotIn("<p></p>", header)

    def test_examples_and_contracts(self):
        projects = sorted(EXAMPLES.rglob("*.eprj3"))
        self.assertEqual(len(projects), 7)
        for path in projects:
            data = analyze_project(path)
            self.assertFalse(data["parse_coverage"]["has_unhandled_records"])
            self.assertIn("files", data["evidence_fingerprint"])
            brief = build_repair_brief(data)
            compact = _compact_analyze_payload(data)
            for key in ("evidence_fingerprint", "parse_coverage"):
                self.assertEqual(brief[key], compact[key])
            self.assertNotIn("files", compact["evidence_fingerprint"])
            self.assertNotIn("non_empty_lines", compact["parse_coverage"])
        report = build_html_report(projects[0])
        page = report["html"]
        self.assertEqual(page.count('class="badge '), 6)
        self.assertEqual(page.count("<script>"), 1)
        self.assertIn("Content-Security-Policy", page)
        self.assertIn(report["evidence_fingerprint"]["project_digest"][:12], page)
        self.assertIn("解析覆盖率 100.0%", page)
