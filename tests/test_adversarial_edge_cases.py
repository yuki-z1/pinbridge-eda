"""Adversarial regression cases built entirely from synthetic, disposable inputs."""
from __future__ import annotations

import codecs
import json
import os
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import epro2_loader as loader
from pinbridge_eda import verifier
from pinbridge_eda.eprj3_parser import parse_eprj3_project, parse_log_document
from pinbridge_eda.topology_engine import analyze_project, build_project_topology
from pinbridge_eda.web import storage


def row(kind, record_id, **payload):
    return json.dumps({"type": kind, "id": record_id}) + "||" + json.dumps(payload, ensure_ascii=False) + "|"


class TemporaryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class ProjectFormatTests(TemporaryCase):
    def assert_rejected(self, path, code):
        with self.assertRaises(loader.Epro2FormatError) as caught:
            parse_eprj3_project(path)
        self.assertEqual(caught.exception.code, code)

    def archive(self, payload=b"", extra=None):
        path = self.root / "sample.epro2"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("sample.epru", payload)
            if extra:
                zf.writestr(extra, b"x")
        return path

    def test_invalid_index_and_orphan(self):
        index = self.root / "project.eprj3"
        for raw in (b"", b'{"profile":', codecs.BOM_UTF8 + b"{}", b"{}"):
            with self.subTest(raw=raw):
                index.write_bytes(raw)
                result = parse_eprj3_project(index)
                self.assertTrue(result["project_health"]["is_orphan_index"])
                self.assertEqual(result["project_health"]["status"], "incomplete")
                codes = {w["code"] for w in result["warnings"]}
                self.assertEqual("INVALID_INDEX_JSON" in codes, raw in (b"", b'{"profile":'))

    def test_invalid_index_encoding_is_diagnostic(self):
        index = self.root / "project.eprj3"
        index.write_bytes(b'{"name":"\xff"}')
        result = parse_eprj3_project(index)
        self.assertIn("INVALID_INDEX_JSON", {w["code"] for w in result["warnings"]})

    def test_bad_log_rows_keep_line_numbers_and_recover(self):
        document = self.root / "sheet.esch2"
        head = row("DOCHEAD", "head", docType="SCH_PAGE").encode()
        document.write_bytes(b"\n".join([
            b"missing separator", b'{"type":||{}', b'{"type":"DOCHEAD"}||{',
            b"\xff||{}", codecs.BOM_UTF8 + head, head,
        ]))
        parsed = parse_log_document(document)
        self.assertEqual([w.line for w in parsed.warnings], [1, 2, 3, 4, 5])
        self.assertEqual(parsed.doc_type, "SCH_PAGE")

    def test_malformed_standalone_and_archived_streams(self):
        stream = self.root / "sample.epru"
        head = row("DOCHEAD", "head", docType="SCH_PAGE", uuid="page").encode()
        stream.write_bytes(head)
        self.assertEqual(parse_eprj3_project(stream)["source_format"], "epru")
        for raw in (b"", b'{"type":"DOCHEAD"}', b'{"type":"DOCHEAD"}||{"docType":',
                    b'{"type":"DOCHEAD"}||[]|', b'{"type":||{}', codecs.BOM_UTF8 + head, b"\xff\xfe"):
            with self.subTest(raw=raw):
                code = "EPRO2_INVALID_ENCODING" if raw.startswith(b"\xff") else "EPRO2_CORRUPTED"
                stream.write_bytes(raw)
                self.assert_rejected(stream, code)
                self.assert_rejected(self.archive(raw), code)

    def test_legacy_and_corrupt_archives(self):
        legacy = self.root / "old.epro"
        legacy.touch()
        # Current public spelling differs from EPRO_LEGACY_UNSUPPORTED.
        self.assert_rejected(legacy, "LEGACY_EPRO_UNSUPPORTED")
        archive = self.root / "broken.epro2"
        for data in (b"", b"PK\x03\x04truncated"):
            archive.write_bytes(data)
            self.assert_rejected(archive, "EPRO2_CORRUPTED")

    def test_encrypted_zip_flags(self):
        archive = self.archive()
        data = bytearray(archive.read_bytes())
        # General-purpose flag offsets in local and central directory headers.
        data[data.index(b"PK\x03\x04") + 6] |= 1
        data[data.index(b"PK\x01\x02") + 8] |= 1
        archive.write_bytes(data)
        self.assert_rejected(archive, "EPRO2_ENCRYPTED")

    def test_zip_slip_even_in_non_project_entries(self):
        for name in ("../escape", "a/../../b", "/escape", r"..\escape", r"dir\..\escape",
                     r"\root", r"\\server\share", r"Z:\escape", "Z:/escape", "Z:escape"):
            with self.subTest(name=name):
                self.assert_rejected(self.archive(extra=name), "EPRO2_ZIP_SLIP")
        with self.assertRaises(loader.Epro2FormatError) as caught:
            loader._validate_zip_entry_name("data\x00.txt")
        self.assertEqual(caught.exception.code, "EPRO2_ZIP_SLIP")

    def test_nul_in_actual_zip_directory(self):
        head = row("DOCHEAD", "head", docType="SCH_PAGE", uuid="page").encode()
        archive = self.archive(head, extra="safe!hidden")
        data = archive.read_bytes()
        local = data.index(b"safe!hidden")
        central = data.rindex(b"safe!hidden")
        self.assertNotEqual(local, central)
        for offsets in ((local,), (central,), (local, central)):
            with self.subTest(offsets=offsets):
                modified = bytearray(data)
                for offset in offsets:
                    modified[offset + 4] = 0
                archive.write_bytes(modified)
                self.assert_rejected(archive, "EPRO2_ZIP_SLIP")

        # A prefixed Zip64 archive can contain NULs and header signatures outside names.
        with patch.object(zipfile, "ZIP64_LIMIT", 1), zipfile.ZipFile(archive, "w") as zf:
            extra = zipfile.ZipInfo("extra")
            extra.comment = b"PK\x01\x02\x00"
            zf.writestr(extra, b"PK\x03\x04\x00")
            zf.writestr("sample.epru", head)
        archive.write_bytes(b"prefix\x00" + archive.read_bytes())
        self.assertEqual(parse_eprj3_project(archive)["source_format"], "epro2")

    def test_zero_bomb_rejected_before_read(self):
        archive = self.archive(bytes(10 * 1024 * 1024))
        with zipfile.ZipFile(archive) as zf:
            info = zf.getinfo("sample.epru")
            self.assertGreater(info.file_size / info.compress_size, 100)
        with patch.object(loader, "_read_zip_member_bounded", side_effect=AssertionError("read bomb")):
            self.assert_rejected(archive, "EPRO2_TOO_LARGE")

    def test_too_many_entries(self):
        archive = self.archive()
        with zipfile.ZipFile(archive, "a") as zf:
            for i in range(loader.MAX_EPRO2_ENTRIES):
                zf.writestr(str(i), b"")
        self.assert_rejected(archive, "EPRO2_TOO_LARGE")


class PreprocessorTests(TemporaryCase):
    good = "#define SIGNAL_NUM 10u /* @pinbridge pin=10 net=DATA */"
    bad = "#define SIGNAL_NUM 12 /* @pinbridge pin=10 net=WRONG */"

    def verify(self, body):
        header = "#ifndef BOARD_H\n#define BOARD_H\n" + body + "\n#endif\n"
        return verifier.verify_generated_header(header, {"pins": [{"pin_num": "10", "net": "DATA"}]})

    def test_nested_dead_branches_and_unsigned_literals(self):
        result = self.verify(f"""#if 0
#if 0
{self.bad}
#elif 1
{self.bad}
#endif
#elif 1
#if 0
{self.bad}
#else
{self.good}
#define SIGNAL_PACKAGE_PIN ((10UL))
#endif
#else
{self.bad}
#endif""")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["checked_pins"], 1)
        self.assertEqual(result["signal_coverage"], 1.0)
        wrong = self.verify(self.good + "\n#define SIGNAL_PACKAGE_PIN 11UL")
        self.assertIn("MACRO_PIN_MISMATCH", str(wrong["errors"]))

    def test_true_and_false_are_unknown_identifiers(self):
        for identifier in ("true", "false"):
            with self.subTest(identifier=identifier):
                self.assertEqual(verifier._inactive_lines(
                    [f"#if {identifier}", "A", "#else", "B", "#endif"]), set())

    def test_multiline_comment_hides_old_macros(self):
        result = self.verify("/* old revision\n" + self.bad + "\n*/\n" + self.good)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["checked_pins"], 1)

    def test_quoted_annotation_is_not_an_anchor(self):
        fake = "/* @pinbridge pin=42 net=FAKE */"
        for literal in (f'"{fake}"', rf'"\"{fake}\\"', rf"'\'{fake}'", f"// {fake}"):
            with self.subTest(literal=literal):
                result = self.verify(f"#define TEXT {literal}\n" + self.good)
                self.assertEqual(result["errors"], [])
                self.assertEqual(result["checked_pins"], 1)
        self.assertEqual(self.verify(f'#define TEXT "{fake}"')["checked_pins"], 0)

    def test_continued_pin_definition(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                body = newline.join(["#if \\", "0", self.bad, "#elif 1", "// old \\", self.bad,
                                     self.good.replace(" 10u", " \\" + newline + " 10u"), "#endif"])
                result = self.verify(body)
                self.assertEqual(result["errors"], [])
                self.assertEqual(result["signal_coverage"], 1.0)
                duplicate = self.verify(body + newline + self.good)
                self.assertIn("第 12 行重复定义宏", str(duplicate["errors"]))

    def static_errors(self, source):
        header = self.root / "test.h"
        header.write_text(source, encoding="utf-8")
        with patch.object(verifier, "_detect_c_compiler", return_value=None):
            return verifier.check_c_syntax(header)["errors"]

    def test_unbalanced_delimiters(self):
        self.assertEqual(self.static_errors('const char *s = "{"; /* ( */'), [])
        for source in ("int f(", "void f(void) {", "void f(void) { ( }"):
            with self.subTest(source=source):
                self.assertTrue(self.static_errors(source))

    def test_unterminated_comment(self):
        self.assertIn("未闭合的块注释", str(self.static_errors("int n; /* missing end")))
        self.assertTrue(self.static_errors("int n; /\\\n* missing end"))
        self.assertEqual(self.static_errors(r'''char *s = "\"/*"; int c = '/*'; // /*'''), [])


class BoardTests(TemporaryCase):
    def sheet(self, name, designators, nets):
        folder = self.root / "sch" / name
        folder.mkdir(parents=True)
        rows = [row("DOCHEAD", "symbol", docType="SYMBOL", uuid="array")]
        rows.extend(row("PIN", f"pin{i}", x=0, y=i * 20) for i in range(len(nets)))
        rows.append(row("PIN", "unused", x=42, y=13))
        rows.append(row("DOCHEAD", name, docType="SCH_PAGE"))
        for i, designator in enumerate(designators):
            rows.append(row("COMPONENT", f"r{i}", designator=designator, name="Resistor array",
                            attrs={"Symbol": "array"}, x=i * 20, y=0))
        for i, net in enumerate(nets):
            wire = f"w{i}"
            rows.extend([
                row("WIRE", wire),
                row("ATTR", f"a{i}", parentId=wire, key="NET", value=net),
                row("LINE", f"l{i}", lineGroup=wire, startX=0, endX=30, startY=i * 20, endY=i * 20),
            ])
        rows.extend([
            row("BUS", "bus"),
            row("ATTR", "range", parentId="bus", key="NET", value="D[7:0]"),
            row("LINE", "segment", lineGroup="bus", startX=0, endX=100, startY=200, endY=200),
            row("NO_CONNECT", "nc", x=42, y=13),
        ])
        (folder / "page.esch2").write_text("\n".join(rows), encoding="utf-8")

    def test_board_selection_isolates_nets_components_and_errors(self):
        profile = {"boards": {"a": {"title": "First"}, "b": {"title": "Second"}},
                   "schematics": {"s1": {"name": "one", "board": "a"}, "s2": {"name": "two", "board": "b"}}}
        (self.root / "main.eprj3").write_text(json.dumps({"profile": profile}), encoding="utf-8")
        names = {"中文 信号/OUT+", "IRQ#(A)", "D[0]"}
        self.sheet("one", ["R1"], sorted(names))
        self.sheet("two", ["R1", "R1"], ["Clock", "CLOCK"])
        parsed = parse_eprj3_project(self.root, board="First")
        self.assertEqual(len(parsed["schematics"]), 1)
        sheet = parsed["schematics"][0]
        self.assertEqual(sheet["bus_segments"][0]["net"], "D[7:0]")
        self.assertEqual(sheet["no_connect_nodes"][0]["x"], 42)
        topology = build_project_topology(parsed)
        self.assertEqual({net["name"] for net in topology["nets"].values()}, names)
        first = analyze_project(self.root, board="a")
        self.assertEqual(first["component_count"], 1)
        self.assertEqual(first["no_connect_pin_count"], 1)
        self.assertIsNone(first["mcu"])
        self.assertFalse([i for i in first["diagnostics"]["issues"] if i["severity"] == "error"])
        second = analyze_project(self.root, board="Second")
        self.assertEqual(second["selected_board"], "Second")
        self.assertEqual(second["component_count"], 2)
        errors = {i["code"]: i["targets"] for i in second["diagnostics"]["issues"] if i["severity"] == "error"}
        self.assertCountEqual(errors["NET_CASE_MISMATCH"], ["Clock", "CLOCK"])
        self.assertEqual(errors["DUPLICATE_DESIGNATOR"], ["R1"])
        with self.assertRaises(ValueError):
            parse_eprj3_project(self.root, board="unknown")


class StorageTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        home = patch.dict(os.environ, PINBRIDGE_HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.models = self.root / "web_models.json"
        self.recent = self.root / "recent_projects.json"

    def test_concurrent_atomic_writes(self):
        start = threading.Barrier(6, timeout=10)

        def write(index):
            start.wait()
            key = f"model-{index}"
            saved = storage.save_models_store({"active": {"id": key, "data": key * 1000}})
            storage.record_recent_project({"path": key, "components": index})
            return saved

        with ThreadPoolExecutor(max_workers=start.parties) as pool:
            candidates = list(pool.map(write, range(start.parties)))
        self.assertIn(json.loads(self.models.read_text("utf-8")), candidates)
        recent = json.loads(self.recent.read_text("utf-8"))
        self.assertEqual(len({item["path"] for item in recent}), storage.MAX_RECENT_PROJECTS)
        for item in recent:
            self.assertEqual(item["path"], f"model-{item['components']}")
        self.assertEqual(set(self.root.iterdir()), {self.models, self.recent})

    def test_bad_json_uses_defaults(self):
        for raw in ("", "{", "null", "false", '"wrong type"'):
            with self.subTest(raw=raw):
                self.models.write_text(raw, encoding="utf-8")
                self.recent.write_text(raw, encoding="utf-8")
                self.assertEqual(storage.load_models_store(), {"active": None, "configured": []})
                self.assertEqual(storage.load_recent_projects(), [])

    def test_replace_failure_preserves_originals_and_cleans_all_temps(self):
        storage.save_models_store({"active": {"id": "old"}})
        storage.record_recent_project({"path": "old"})
        original = {path: path.read_bytes() for path in (self.models, self.recent)}
        with patch.object(storage.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaisesRegex(OSError, "replace failed"):
                storage.save_models_store({"active": {"id": "new"}})
            with self.assertRaisesRegex(OSError, "replace failed"):
                storage.record_recent_project({"path": "new"})
        self.assertEqual({path: path.read_bytes() for path in self.root.iterdir()}, original)
