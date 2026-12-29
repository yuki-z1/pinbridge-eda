"""双图审板包离线契约。"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.cli import main
from pinbridge_eda.mcp_server import handle_rpc_request
from pinbridge_eda.review_pack import export_review_pack
from pinbridge_eda.topology_engine import analyze_project


ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "examples" / "04_pcb_layout_demo"
SCH = ROOT / "examples" / "01_normal_stm32_board"


def schematic():
    rows = []

    def add(kind, **body):
        n = len(rows) + 1
        header = dict(type=kind, id=str(n), ticket=n)
        rows.append(json.dumps(header) + "||" + json.dumps(body) + "|")

    frame = "Drawing-Symbol_A4"
    add("DOCHEAD", docType="SYMBOL", uuid=frame)
    add("META", title=frame, docType=20)
    add("DOCHEAD", docType="SCH_PAGE", uuid="one")
    add("META", title="First")
    for x, name in ((50, "A"), (55, "B")):
        add("COMPONENT", x=x, y=50, attrs={"Symbol": "port", "Global Net Name": name})
    add("DOCHEAD", docType="SCH_PAGE", uuid="two")
    add("META", title="Second")
    add("COMPONENT", x=0, y=0, yAxisDirection="up", attrs={"Symbol": frame})
    add("COMPONENT", x=1200, y=400, designator="R1", attrs={"Symbol": "resistor"})
    return "\n".join(rows) + "\n"


class ReviewPackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.out = self.base / "pack"

    def project(self):
        folder = self.base / "design"
        sheet = folder / "sch" / "Main" / "pages.esch2"
        sheet.parent.mkdir(parents=True)
        (folder / "design.eprj3").write_text("{}", encoding="utf-8")
        sheet.write_text(schematic(), encoding="utf-8")
        return folder

    def read(self, name):
        return (self.out / name).read_text(encoding="utf-8")

    def assert_private_paths_removed(self, result):
        contents = [json.dumps(result, ensure_ascii=False)]
        for file in self.out.rglob("*"):
            if file.is_file():
                contents.append(file.read_text(encoding="utf-8"))
        for text in contents:
            for path in (ROOT, self.base):
                self.assertNotIn(path.as_posix(), text)
                self.assertNotIn(str(path), text)
            self.assertNotRegex(text, r"(?i)\b[a-z]:[/\\]|file://|pinbridge_epro2_|/(?:home|tmp|users)/")
            self.assertNotRegex(text, r"零[幻]觉|AI\s*增[强]")

    def test_manifest_covers_actual_files_and_bytes(self):
        result = export_review_pack(FULL, self.out)
        manifest = json.loads(self.read("manifest.json"))
        self.assertEqual(result, {"ok": True, **manifest})
        self.assertEqual(manifest["schema_version"], "1.0")
        self.assertFalse(result["visual_review_executed"])
        self.assertEqual(result["visual_review_status"], "not_executed")
        self.assertTrue(result["pinout_preview_available"] and result["has_pcb"])
        summary = result["summary"]
        self.assertEqual((summary["status"], summary["p0_count"], summary["p1_count"]), ("blocked", 1, 2))
        self.assertEqual((summary["component_count"], summary["net_count"]), (10, 9))
        self.assertEqual(summary["pcb_deep_counts"]["clearance_risk"], 1)
        paths = [f["path"] for f in manifest["files"]]
        actual = {p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(paths, sorted(actual - {"manifest.json"}))
        self.assertTrue({"compact.json", "repair_brief.md", "repair_brief.json", "REVIEW_PROMPT.md",
                         "pinout_preview.svg", "sch/sch_overview_p1.svg", "pcb/pcb_overview.svg",
                         "pcb/crop_deep_1_clearance.svg", "pcb/crop_1_overlap.svg"} <= actual)
        for item in manifest["files"]:
            raw = (self.out / item["path"]).read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(item["bytes"], len(raw))
            self.assertEqual(item["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertTrue(item["kind"])
        brief = json.loads(self.read("repair_brief.json"))
        self.assertEqual(self.read("repair_brief.md"), brief["prompt_markdown"] + "\n")
        compact = json.loads(self.read("compact.json"))
        self.assertTrue(compact["review_mode"])
        self.assertIn("power_summary", compact)
        self.assertIn("l4_summary", compact)
        self.assertNotIn("components", compact)

    def test_multi_sheet_crops(self):
        result = export_review_pack(self.project(), self.out)
        self.assertEqual(result["sheet_count"], 2)
        self.assertEqual(result["summary"]["sch_issue_counts"], dict(total=2, overlap=1, label_overlap=0, out_of_frame=1, title_block=0))
        paths = {item["path"] for item in result["files"]}
        for name in ("sch_overview_p1", "sch_overview_p2", "crop_sch_1_overlap", "crop_sch_2_frame"):
            path = f"sch/{name}.svg"
            self.assertIn(path, paths)
            self.assertTrue((self.out / path).is_file())
            self.assertIn(path, self.read("REVIEW_PROMPT.md"))

    def test_no_pcb(self):
        result = export_review_pack(SCH, self.out)
        self.assertTrue(result["pcb_skipped"])
        self.assertFalse(result["has_pcb"])
        self.assertFalse((self.out / "pcb").exists())
        self.assertIn("无 PCB，已跳过", self.read("REVIEW_PROMPT.md"))

    def test_no_mcu(self):
        result = export_review_pack(self.project(), self.out)
        self.assertIsNone(result["mcu"])
        self.assertFalse(result["pinout_preview_available"])
        self.assertFalse((self.out / "pinout_preview.svg").exists())
        self.assertNotIn("pinout_preview.svg", self.read("REVIEW_PROMPT.md"))

    def test_no_images_remains_blocked(self):
        index = self.base / "orphan" / "orphan.eprj3"
        index.parent.mkdir()
        index.write_text("{}", encoding="utf-8")
        result = export_review_pack(index, self.out)
        self.assertEqual(result["visual_review_status"], "skipped")
        self.assertFalse(result["has_schematics"])
        self.assertEqual(result["summary"]["status"], "blocked")
        self.assertFalse(list(self.out.rglob("*.svg")))

    def test_project_must_remain_read_only(self):
        project = self.project()
        with self.assertRaises(PermissionError):
            export_review_pack(project, project / "pack")
        self.assertFalse((project / "pack").exists())

    def test_recursive_redaction(self):
        analysis = analyze_project(FULL, include_layout_preview=False, include_review_summary=True)
        file = self.base / "pinbridge_epro2_sample" / "a.esch2"
        analysis.update(project_name=str(file), schematics=[dict(path=str(file))],
                        parse_warnings=[dict(file=str(file), message=f"异常 {file.as_uri()}")])
        analysis["power_summary"]["nested"] = [str(file), file.as_uri(), file.parent.name,
                                                "共享 " + "//" + "example.invalid/share/a.esch2"]
        with patch("pinbridge_eda.review_pack.analyze_project", return_value=analysis):
            result = export_review_pack(FULL, self.out)
        self.assert_private_paths_removed(result)
        compact = json.loads(self.read("compact.json"))
        self.assertFalse({"project_root", "index_file", "resolved_from_subdir"} & compact.keys())
        self.assertEqual(compact["parse_warnings"][0]["file"], file.name)
        self.assertNotIn("path", compact["schematics"][0])
        self.assertNotIn("example.invalid", self.read("compact.json"))

    def test_prompt_instructions_and_all_paths(self):
        result = export_review_pack(FULL, self.out)
        prompt = self.read("REVIEW_PROMPT.md")
        for path in [item["path"] for item in result["files"]] + ["manifest.json"]:
            self.assertIn(f"`{path}`", prompt)
        for term in ("P0 硬阻断", "L4", "亲眼看", "原理图", "极性接反", "丝印压焊盘", "散热", "铺铜回流",
                     "去耦与晶振布局", "天线净空", "飞线", "焊环", "整改清单", "visual_review_executed=false",
                     "未联网核验原厂数据手册", "原生 ERC/DRC", "人工签核", "不作为打样/通电放行依据"):
            self.assertIn(term, prompt)
        self.assert_private_paths_removed(result)

    def test_hardlinks_rejected_before_any_writes(self):
        source = self.base / "original"
        source.write_bytes(b"keep")
        for name in ("manifest.json", "pinout_preview.svg", "sch/sch_overview_p1.svg",
                     "pcb/pcb_overview.svg", "pcb/crop_deep_1_clearance.svg"):
            with self.subTest(name=name):
                dest = self.out / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.link(source, dest)
                with self.assertRaises(PermissionError):
                    export_review_pack(FULL, self.out)
                self.assertEqual(source.read_bytes(), b"keep")
                self.assertEqual([p for p in self.out.rglob("*") if p.is_file()], [dest])
                dest.unlink()

    def test_directory_link_rejected(self):
        self.out.mkdir()
        target = self.base / "external"
        target.mkdir()
        link = self.out / "pcb"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        with self.assertRaises(PermissionError):
            export_review_pack(FULL, self.out)
        self.assertEqual(list(target.iterdir()), [])
        self.assertFalse((self.out / "sch").exists())

    def test_cli_modes_and_clearance(self):
        def run(*args):
            with redirect_stdout(io.StringIO()) as stream:
                code = main(["review-pack", *args])
            return code, stream.getvalue()

        for bad in ("0.1", "99"):
            code, text = run(str(FULL), "--out", str(self.out), "--clearance-mil", bad, "--json")
            self.assertEqual(code, 2)
            self.assertFalse(json.loads(text)["ok"])
            self.assertFalse(self.out.exists())
        code, text = run("--project", str(FULL), "--out-dir", str(self.out), "--mcu", "U1",
                         "--clearance-mil", "6.5", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["clearance_mil"], 6.5)
        code, text = run(str(FULL), "--out", str(self.out))
        self.assertEqual(code, 0)
        for term in ("PcbLayoutDemo", "P0", "P1", "manifest.json", "未执行", "通电"):
            self.assertIn(term, text)

    def test_archive(self):
        archive = self.base / "export.epro2"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("export.epru", schematic())
        result = export_review_pack(archive, self.out)
        self.assertTrue(result["has_schematics"])
        self.assertTrue((self.out / "sch/sch_overview_p1.svg").is_file())
        self.assert_private_paths_removed(result)

    def test_selected_board(self):
        project = self.project()
        profile = {"boards": {"a": {"title": "Alpha"}, "b": {"title": "Beta"}},
                   "schematics": {"s1": {"board": "a", "name": "Main"}, "s2": {"board": "b", "name": "Aux"}}}
        (project / "design.eprj3").write_text(json.dumps(dict(profile=profile)), encoding="utf-8")
        aux = project / "sch" / "Aux"
        aux.mkdir()
        (aux / "aux.esch2").write_text(schematic().replace("First", "Selected"), encoding="utf-8")
        result = export_review_pack(project, self.out, board="Beta", max_sch_crops=0)
        self.assertEqual(result["sheet_count"], 2)
        self.assertIn("Selected", self.read("sch/sch_overview_p1.svg"))
        self.assertFalse(list((self.out / "sch").glob("crop*")))

    def test_mcp_nullable_directory(self):
        def rpc(method, **params):
            return handle_rpc_request(dict(jsonrpc="2.0", id=1, method=method, params=params))

        tools = rpc("tools/list")["result"]["tools"]
        self.assertEqual(len(tools), 6)
        self.assertEqual(len(rpc("prompts/list")["result"]["prompts"]), 3)
        schema = next(t["inputSchema"] for t in tools if t["name"] == "pinbridge_analyze")
        self.assertEqual(schema["properties"]["sch_view_dir"]["type"], "string")
        args = dict(project_path=str(SCH), sch_view_dir=None)
        response = rpc("tools/call", name="pinbridge_analyze", arguments=args)
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertIn("mcu", payload)
        self.assertNotIn("sch_view", payload)
        args["sch_view_dir"] = ""
        error = rpc("tools/call", name="pinbridge_analyze", arguments=args)["error"]
        self.assertEqual(error["code"], -32602)

    def test_pages_nested_directory_and_lf(self):
        folder = self.base / "nested" / "pages" / "site"
        subprocess.run([sys.executable, str(ROOT / "scripts/build_pages_demo.py"), "--output-dir", str(folder)],
                       cwd=ROOT, check=True, stdout=subprocess.PIPE)
        data = (folder / "index.html").read_bytes()
        self.assertIn(b"\n", data)
        self.assertNotIn(b"\r", data)

    def test_git_line_endings(self):
        lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
        for rule in ("*.bat text eol=crlf", "site/index.html text eol=lf", ".github/workflows/*.yml text eol=lf"):
            self.assertIn(rule, lines)
