"""Offline contracts for the EasyEDA Pro extension, its artwork and its store archive."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import unittest
import uuid
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extensions" / "easyeda-pro"
PROJECT = ROOT / "pyproject.toml"
ENTRY = EXT / "dist/index.js"
PACKER = EXT / "pack_eext.py"
FILES = ["BRIDGE_CONTRACT.md", "README.md", "dist/index.js", "extension.json",
         "images/logo.png", "images/logo.svg"]
ACTIONS = {"openLocalWorkbench", "inspectCurrentProject", "copyRepairBrief",
           "highlightConflictComponents", "showAboutPinBridge"}

spec = importlib.util.spec_from_file_location("pack_eext", PACKER)
packer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packer)


def manifest():
    return json.loads((EXT / "extension.json").read_bytes())


def node(test):
    code = r"""
        const assert = require("node:assert/strict");
        globalThis.fetch = undefined;
        const bridge = require("./dist/index.js");
        const reply = data => ({ok: true, json: async () => data});
        const url = "http://127.0.0.1:8765";
        function degraded(result, code) {
          assert.equal(result.ok, false);
          assert.equal(result.degraded, true);
          assert.equal(result.code, code);
          assert.match(result.messageZh, /[\u4e00-\u9fff]/);
          assert.ok(result.nextSteps.length);
          assert.equal(result.workbenchUrl, url);
        }
        (async () => {
    """ + test + """
        })().then(() => console.log("OK"), error => { console.error(error); process.exitCode = 1; });
    """
    run = subprocess.run(["node", "--input-type=commonjs", "-"], cwd=EXT, input=code,
                         capture_output=True, encoding="utf-8", timeout=15)
    if run.returncode or run.stdout.strip() != "OK":
        raise AssertionError(run.stdout + run.stderr)


class TestExtension(unittest.TestCase):
    def test_metadata_and_license(self):
        data = manifest()
        self.assertEqual(data["name"], "pinbridge-eda-bridge")
        self.assertEqual(data["displayName"], "PinBridge-EDA 嵌入式硬件验收与代码桥接")
        self.assertIn("个人开源参赛作品（非嘉立创 / EasyEDA 官方出品）", data["description"])
        self.assertEqual(data["publisher"], "yuki-z1")
        self.assertEqual(data["license"], "MIT")
        homepage = "https://github.com/yuki-z1/pinbridge-eda"
        self.assertEqual(data["homepage"], homepage)
        self.assertEqual(data["repository"], {"type": "git", "url": homepage + ".git"})
        self.assertEqual(data["bugs"], homepage + "/issues")
        self.assertEqual(data["engines"], {"eda": "^3.2.0"})
        self.assertEqual(data["categories"], "Project")
        self.assertEqual(data["keywords"], ["PinBridge-EDA", "嵌入式", "硬件验收", "引脚映射", "PCB体检", "MCP"])
        self.assertEqual(data["activationEvents"], {})
        self.assertEqual(data["dependentExtensions"], {})
        self.assertEqual(data["entry"], "./dist/index.js")
        self.assertEqual(data["images"]["logo"], "./images/logo.png")

    def test_project_version_including_python310_fallback(self):
        version = manifest()["version"]
        self.assertEqual(packer.validate_extension_dir(EXT)["version"], version)
        with patch.object(packer, "tomllib", None):
            self.assertEqual(packer.validate_extension_dir(EXT, PROJECT)["version"], version)

    def test_menu_ids_actions_and_contexts(self):
        menus = manifest()["headerMenus"]
        self.assertEqual(set(menus), {"home", "sch", "pcb"})
        ids = set()
        for context, roots in menus.items():
            self.assertEqual(len(roots), 1)
            self.assertNotIn("registerFn", roots[0])
            items = roots[0]["menuItems"]
            for item in [roots[0], *items]:
                self.assertTrue(item["title"].strip())
                self.assertTrue(item["id"].strip())
                self.assertNotIn(item["id"], ids)
                ids.add(item["id"])
            for item in items:
                self.assertNotIn("menuItems", item)
            expected = ACTIONS - {"highlightConflictComponents"} if context == "home" else ACTIONS
            self.assertCountEqual([item["registerFn"] for item in items], expected)

    def test_entry_syntax_and_exports(self):
        subprocess.run(["node", "--check", str(ENTRY)], check=True, timeout=15)
        script = ENTRY.read_text(encoding="utf-8")
        self.assertRegex(script, r"var edaEsbuildExportName = \(function \(\) \{")
        for name in ACTIONS:
            self.assertRegex(script, rf"\bfunction {name}\(")
        node("""
          const m = require("./extension.json");
          const actions = new Set(Object.values(m.headerMenus).flat()
            .flatMap(parent => parent.menuItems.map(item => item.registerFn)));
          const fns = [...actions, "activate", "assertLoopbackUrl", "detectHostCapabilities", "createBridgeClient"];
          assert.deepEqual(Object.keys(bridge).sort(), [...fns, "EXTENSION_METADATA"].sort());
          for (const name of fns) assert.equal(typeof bridge[name], "function");
          for (const key of ["name", "displayName", "version", "publisher", "license"])
            assert.equal(bridge.EXTENSION_METADATA[key], m[key]);
          assert.equal(globalThis.edaEsbuildExportName, bridge);
          const sandbox = {};
          require("node:vm").runInNewContext(require("node:fs").readFileSync(m.entry, "utf8"), sandbox);
          assert.deepEqual(Object.keys(sandbox.edaEsbuildExportName), Object.keys(bridge));
        """)

    def test_loopback_only(self):
        node(r"""
          assert.equal(bridge.assertLoopbackUrl(), url);
          for (const host of ["127.0.0.1", "localhost", "[::1]"]) {
            const baseUrl = "http://" + host + ":9000";
            assert.equal(bridge.createBridgeClient({baseUrl: baseUrl + "/"}).baseUrl, baseUrl);
          }
          for (const baseUrl of ["https://localhost", "file:" + "///board", "http://example.org",
              "http://127.0.0.2", "http://127.1", "http://2130706433", "http://user@localhost",
              "http://localhost.example.org", "http://[::]", url + "/other", "http://localhost:65536"]) {
            assert.throws(() => bridge.createBridgeClient({baseUrl}), /回环/);
          }
        """)

    def test_no_host_or_unbound_host(self):
        node("""
          assert.equal(bridge.detectHostCapabilities(null).hasHost, false);
          for (const action of ["activate", "inspectCurrentProject", "openLocalWorkbench",
                                "copyRepairBrief", "highlightConflictComponents", "showAboutPinBridge"])
            degraded(await bridge[action](), "HOST_UNAVAILABLE");
          globalThis.eda = new Proxy({}, { get: () => { throw Error("private API accessed"); } });
          assert.equal(bridge.detectHostCapabilities().hasHost, true);
          degraded(bridge.activate(), "ADAPTER_REQUIRED");
          degraded(await bridge.inspectCurrentProject({projectPath: "   "}), "PROJECT_PATH_REQUIRED");
          degraded(await bridge.inspectCurrentProject({hostAdapter: {
            getCurrentProjectPath() { throw Error(); }
          }}), "PROJECT_READ_FAILED");
        """)

    def test_workbench_failures_and_offline_highlight(self):
        node("""
          const projectPath = "board";
          const inspect = fetchImpl => bridge.inspectCurrentProject({projectPath, fetchImpl});
          degraded(await inspect(), "FETCH_UNAVAILABLE");
          degraded(await inspect(async () => { throw Error("offline"); }), "WORKBENCH_UNAVAILABLE");
          degraded(await inspect(async () => ({ok: false, status: 500})), "HTTP_ERROR");
          degraded(await inspect(async () => ({...reply({ok: true}), redirected: true})), "HTTP_ERROR");
          degraded(await inspect(async () => ({ok: true, json: () => { throw Error(); }})), "INVALID_RESPONSE");
          degraded(await inspect(async () => reply({ok: false})), "WORKBENCH_REJECTED");
          degraded(await inspect(async () => reply({ok: true})), "ANALYSIS_MISSING");
          const options = { projectPath, fetchImpl: async () => reply({ok: false, offline: true}) };
          degraded(await bridge.highlightConflictComponents(options), "TARGETS_REQUIRED");
          degraded(await bridge.highlightConflictComponents({...options, components: ["U1"]}), "WORKBENCH_REJECTED");
        """)

    def test_status_open_and_about(self):
        node("""
          const seen = [];
          const hostAdapter = {
            fetchImpl: async (path, init) => {
              seen.push([path, init.method, init.redirect, init.credentials]);
              return reply({ok: true, service_ready: true});
            },
            openUrl(value) { seen.push(value); },
            showAbout(info) { seen.push(info.name); }
          };
          assert.equal((await bridge.openLocalWorkbench({hostAdapter})).ok, true);
          assert.equal((await bridge.showAboutPinBridge({hostAdapter})).ok, true);
          hostAdapter.fetchImpl = async () => reply({ok: true, service_ready: false});
          degraded(await bridge.openLocalWorkbench({hostAdapter}), "WORKBENCH_REJECTED");
          assert.deepEqual(seen, [[url + "/api/status", "GET", "error", "omit"], url, "pinbridge-eda-bridge"]);
        """)

    def test_inspect_copy_and_highlight_requests(self):
        node("""
          const calls = [], copied = [];
          const hostAdapter = {
            getCurrentProjectPath: async () => "board",
            writeClipboard: async text => { copied.push(text); },
            getConflictComponents: path => path === "board" ? ["U1", "U2"] : []
          };
          const fetchImpl = async (path, init) => {
            calls.push([path, init.method, JSON.parse(init.body), init.redirect]);
            if (path.endsWith("/highlight")) return reply({ok: true, offline: false});
            return reply({ok: true, analysis: {private: "local"}, repair_brief: {prompt_markdown: "# 返工单"}});
          };
          const opts = {hostAdapter, fetchImpl};
          const inspected = await bridge.inspectCurrentProject(opts);
          assert.equal(inspected.ok, true);
          assert.equal(inspected.analysis.private, "local");
          assert.equal((await bridge.copyRepairBrief(opts)).ok, true);
          assert.deepEqual(copied, ["# 返工单"]);
          assert.equal((await bridge.highlightConflictComponents({...opts, sessionId: "session"})).ok, true);
          const analyze = [url + "/api/analyze", "POST", {project_path: "board", live: false}, "error"];
          assert.deepEqual(calls, [analyze, analyze, [url + "/api/highlight", "POST",
            {project_path: "board", components: ["U1", "U2"], session_id: "session"}, "error"]]);
        """)

    def test_clipboard_and_manual_fallback(self):
        node("""
          const opts = {projectPath: "board", fetchImpl: async () =>
            reply({ok: true, repair_brief: {prompt_markdown: "P0"}, analysis: {private: "local"}})};
          const manual = await bridge.copyRepairBrief(opts);
          degraded(manual, "CLIPBOARD_UNAVAILABLE");
          assert.equal(manual.markdown, "P0");
          assert.ok(!("analysis" in manual));
          let copied;
          const clipboard = {writeText(text) { copied = text; }};
          assert.equal((await bridge.copyRepairBrief({...opts, clipboard})).ok, true);
          assert.equal(copied, "P0");
          for (const writeText of [async () => { throw Error(); }, () => false]) {
            const result = await bridge.copyRepairBrief({...opts, clipboard: {writeText}});
            degraded(result, "CLIPBOARD_FAILED");
            assert.equal(result.markdown, "P0");
          }
          opts.fetchImpl = async () => reply({ok: true, analysis: {}});
          degraded(await bridge.copyRepairBrief(opts), "BRIEF_MISSING");
        """)

    def test_png_and_svg_are_self_contained(self):
        png = (EXT / "images/logo.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">I4sIIBB", png, 8), (13, b"IHDR", 128, 128, 8, 6))
        self.assertLess(len(png), 5 * 1024**2)
        self.assertEqual(png[-12:], b"\0\0\0\0IEND\xaeB\x60\x82")
        self.assertEqual(png[37:41], b"IDAT")
        self.assertEqual(len(zlib.decompress(png[41:-16])), 128 * (1 + 128 * 4))
        svg = (EXT / "images/logo.svg").read_text(encoding="utf-8")
        self.assertEqual(ET.fromstring(svg).get("viewBox"), "0 0 128 128")
        plain = svg.replace('xmlns="http://www.w3.org/2000/svg"', "")
        self.assertNotRegex(plain, r"(?i)<(?:script|text|image)|https?:|href=|url\((?!#)|\bon\w+=")
        for raw in (png, svg.encode()):
            self.assertNotRegex(raw.lower(), b"easyeda|lceda|" + "嘉立创".encode())

    def test_clean_tree_and_disclaimer(self):
        self.assertEqual(list(EXT.rglob("*.eext")), [])
        for name in ("README.md", "BRIDGE_CONTRACT.md"):
            text = (EXT / name).read_text(encoding="utf-8")
            for term in ("个人开源参赛作品，非嘉立创 / EasyEDA 官方出品", "hostAdapter", "--check-only", "--out"):
                self.assertIn(term, text)


class TestPackage(unittest.TestCase):
    def setUp(self):
        # Use a private worktree fixture. Inherit the worktree ACL on Windows.
        self.temp = ROOT / ("tmp_eext_verify_" + uuid.uuid4().hex)
        self.temp.mkdir()
        self.addCleanup(shutil.rmtree, self.temp)
        self.ext = self.temp / "extension"
        shutil.copytree(EXT, self.ext, ignore=shutil.ignore_patterns("__pycache__"))

    def save_manifest(self, data):
        (self.ext / "extension.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def reject_manifest(self, data, error):
        self.save_manifest(data)
        with self.assertRaisesRegex(ValueError, error):
            packer.validate_extension_dir(self.ext)

    def test_required_fields_and_types(self):
        for key in manifest():
            with self.subTest(key=key):
                data = manifest()
                del data[key]
                self.reject_manifest(data, key)
                self.reject_manifest({**manifest(), key: None}, key)
        for key, invalid in (("engines", {"eda": []}), ("images", {}), ("repository", {"type": "git"}),
                             ("keywords", ["", 2])):
            with self.subTest(key=key):
                self.reject_manifest({**manifest(), key: invalid}, "eda|logo|url|keywords")

    def test_uuid_development_and_store(self):
        data = manifest()
        self.assertEqual(data["uuid"], "")
        warning = "正式提审前需回填扩展商店分配的 32 位 UUID"
        self.assertEqual(packer.validate_extension_dir(self.ext)["warnings"], [warning])
        for value in (" ", "z" * 32, "f" * 31, "a" * 33):
            self.reject_manifest({**data, "uuid": value}, "uuid")
        self.save_manifest({**data, "uuid": "ab01" * 8})
        self.assertEqual(packer.validate_extension_dir(self.ext)["warnings"], [])

    def test_mismatched_project_version_is_blocked(self):
        project = self.temp / "pyproject.toml"
        project.write_text("[tool.example]\nversion = '0.2.1'\n[project]\nversion = '9.9.9'\n", encoding="utf-8")
        for parser in (packer.tomllib, None):
            with patch.object(packer, "tomllib", parser), self.assertRaisesRegex(ValueError, "version"):
                packer.pack_extension(self.ext, self.temp / "mismatch.eext", project)
        self.assertFalse((self.temp / "mismatch.eext").exists())

    def test_invalid_menu_nodes(self):
        for key, value in (("registerFn", ""), ("registerFn", "ghost"), ("menuItems", []),
                           ("id", manifest()["headerMenus"]["home"][0]["id"])):
            data = manifest()
            data["headerMenus"]["sch"][0]["menuItems"][0][key] = value
            self.reject_manifest(data, "registerFn|id")
        data = manifest()
        del data["headerMenus"]["home"][0]["menuItems"][0]["registerFn"]
        self.reject_manifest(data, "registerFn")
        data = manifest()
        del data["headerMenus"]["pcb"]
        self.reject_manifest(data, "pcb")

    def test_missing_declaration_or_wrong_export(self):
        source = ENTRY.read_text(encoding="utf-8")
        for before, after in (
            ("function copyRepairBrief(", "/* function copyRepairBrief(options) { */ function missing("),
            ("copyRepairBrief,", "/* copyRepairBrief, */"),
            ("copyRepairBrief,", "copyRepairBrief, ghost,"),
        ):
            with self.subTest(after=after):
                changed = source.replace(before, after)
                self.assertNotEqual(source, changed)
                (self.ext / "dist/index.js").write_text(changed, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "registerFn"):
                    packer.validate_extension_dir(self.ext)

    def test_paths_and_missing_files(self):
        self.reject_manifest({**manifest(), "entry": "./../dist/index.js"}, "entry")
        self.reject_manifest({**manifest(), "images": {"logo": "..\\logo.png"}}, "logo")
        self.save_manifest(manifest())
        (self.ext / "images/logo.svg").unlink()
        with self.assertRaisesRegex(ValueError, "logo.svg"):
            packer.validate_extension_dir(self.ext)

    def test_invalid_png(self):
        logo = self.ext / "images/logo.png"
        png = logo.read_bytes()
        for dims in ((64, 128), (32, 32)):
            ihdr = b"IHDR" + struct.pack(">II", *dims) + png[24:29]
            logo.write_bytes(png[:12] + ihdr + struct.pack(">I", zlib.crc32(ihdr)) + png[33:])
            with self.assertRaisesRegex(ValueError, "PNG"):
                packer.validate_extension_dir(self.ext)
        for invalid in (b"not a png", png[:-1], png[:-12], png[:33] + png[-12:], png + bytes(5 * 1024**2)):
            logo.write_bytes(invalid)
            with self.assertRaisesRegex(ValueError, "PNG"):
                packer.validate_extension_dir(self.ext)

    def test_generator_reproduces_artwork(self):
        script = self.ext / "images/generate_logo.py"
        subprocess.run([sys.executable, str(script)], check=True, timeout=30)
        self.assertEqual((self.ext / "images/logo.svg").read_text(encoding="utf-8"),
                         (EXT / "images/logo.svg").read_text(encoding="utf-8"))
        # PNG compressors can differ between platforms. Compare uncompressed scanlines.
        def pixels(root):
            return zlib.decompress((root / "images/logo.png").read_bytes()[41:-16])
        self.assertEqual(pixels(self.ext), pixels(EXT))
        subprocess.run([sys.executable, str(script), "--size", "64"], check=True, timeout=30)
        self.assertEqual(struct.unpack_from(">II", (self.ext / "images/logo.png").read_bytes(), 16), (64, 64))
        packer.validate_extension_dir(self.ext)

    def test_privacy_scan_in_memory(self):
        # Synthetic markers only, never persist even the negative cases.
        read = Path.read_text
        samples = ["/".join(("", name, "sample")) for name in ("home", "Users")]
        samples += ["X:" + "\\test", "App" + "Data", "file:" + "//", "sk-" + "x" * 24,
                    "-----BEGIN " + "PRIVATE KEY-----", "api_key=" + "x" * 15]
        for sample in samples:
            def inject(path, **kwargs):
                return read(path, **kwargs) + (sample if path.name == "README.md" else "")
            with self.subTest(), patch.object(Path, "read_text", inject):
                with self.assertRaisesRegex(ValueError, "本机路径|凭据"):
                    packer.validate_extension_dir(self.ext)

    def test_outside_extension_and_suffix_required(self):
        for out in (self.ext / "invalid.eext", self.ext / "nested/invalid.eext",
                    self.temp / "invalid.zip", self.temp / "invalid.eext.zip"):
            with self.subTest(name=out.name), self.assertRaisesRegex(ValueError, "--out"):
                packer.pack_extension(self.ext, out)
            self.assertFalse(out.exists())
        (self.ext / "dist/leftover.eext").touch()
        with self.assertRaisesRegex(ValueError, "残留"):
            packer.validate_extension_dir(self.ext)

    def test_deterministic_whitelist_only(self):
        (self.ext / "extra.txt").write_text("exclude", encoding="utf-8")
        out = self.temp / "release/first.eext"
        first = packer.pack_extension(self.ext, out)
        second = packer.pack_extension(self.ext, self.temp / "second.eext")
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(first["sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(first["archive_path"], str(out))
        self.assertEqual(first["size_bytes"], out.stat().st_size)
        self.assertEqual(first["files"], FILES)
        self.assertTrue(first["warnings"])
        with zipfile.ZipFile(out) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), FILES)
            for item in archive.infolist():
                self.assertEqual(item.date_time, (2026, 1, 1, 0, 0, 0))
                self.assertEqual(item.compress_type, zipfile.ZIP_DEFLATED)
                content = archive.read(item)
                if item.filename.endswith(".png"):
                    self.assertEqual(content, (EXT / item.filename).read_bytes())
                    continue
                text = content.decode("utf-8")
                self.assertNotIn("\r", text)
                self.assertNotRegex(text, r"(?i)\b[a-z]:[\\/]|[\\/](home|users)[\\/]|app[d]ata|file:[/]{2}")
                self.assertNotRegex(text, r"(?i)BEGIN .*PRIVATE KEY|sk-[\w-]{12,}|api_key\s*=")

    def test_cli_json_and_failures(self):
        args = [sys.executable, str(PACKER), "--ext-dir", str(self.ext), "--pyproject", str(PROJECT), "--json"]
        for options, code in [(["--check-only"], 0), (["--out", str(self.temp / "cli.eext")], 0),
                              (["--out", str(self.ext / "forbidden.eext")], 1)]:
            run = subprocess.run(args + options, capture_output=True, timeout=15)
            self.assertEqual(run.returncode, code, run.stderr)
            report = json.loads(run.stdout)
            self.assertEqual(report["ok"], code == 0)
            self.assertEqual("sha256" in report, "--out" in options and code == 0)


if __name__ == "__main__":
    unittest.main()
