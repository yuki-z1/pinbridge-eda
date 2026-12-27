"""轻量化交付外壳（Windows 便携包构建脚本与本地桥接骨架）契约单元测试。"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None

import pinbridge_eda
from pinbridge_eda import mcp_server

ROOT = Path(__file__).resolve().parent.parent


def _package_settings() -> dict:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if tomllib is not None:
        return tomllib.loads(text)

    # 3.10 只读本项目用到的单行字符串与列表，不尝试实现完整 TOML。
    project, data = {}, {}
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
            continue
        key, _, value = line.partition("=")
        key = key.strip().strip('"')
        if section == "[project]" and key in ("version", "dependencies"):
            project[key] = ast.literal_eval(value.strip())
        elif section == "[tool.setuptools.package-data]" and key == "pinbridge_eda.web":
            data[key] = ast.literal_eval(value.strip())
    return {"project": project, "tool": {"setuptools": {"package-data": data}}}


class TestPackagingAndBridgeShell(unittest.TestCase):
    def test_runtime_dependencies_are_empty(self) -> None:
        self.assertEqual(_package_settings()["project"]["dependencies"], [])

    def test_web_static_package_data(self) -> None:
        data = _package_settings()["tool"]["setuptools"]["package-data"]
        self.assertIn("static/*", data["pinbridge_eda.web"])

    def test_project_and_server_versions_match(self) -> None:
        version = _package_settings()["project"]["version"]
        self.assertEqual(pinbridge_eda.__version__, version)
        self.assertEqual(mcp_server.SERVER_VERSION, version)

    def test_release_workflow_uses_project_version_and_lf(self) -> None:
        rel_path = ".github/workflows/publish-pypi.yml"
        raw = (ROOT / rel_path).read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\t", raw)
        checked_bytes = raw
        if os.name == "nt" and shutil.which("git"):
            status = subprocess.run(
                ["git", "-C", str(ROOT), "status", "--porcelain", "--", rel_path],
                capture_output=True, text=True, check=False,
            )
            if status.returncode == 0 and not status.stdout.strip():
                blob = subprocess.run(
                    ["git", "-C", str(ROOT), "show", f"HEAD:{rel_path}"],
                    capture_output=True, check=False,
                )
                if blob.returncode == 0:
                    checked_bytes = blob.stdout
        self.assertNotIn(b"\r", checked_bytes)
        workflow = raw.decode("utf-8")
        self.assertIn('pathlib.Path("pyproject.toml")', workflow)
        self.assertRegex(workflow, r'expected_version = tomllib\.load\(\w+\)\["project"\]\["version"\]')
        for source in ("pinbridge_eda.__version__", "mcp_server.SERVER_VERSION",
                       'importlib.metadata.version("pinbridge-eda")'):
            self.assertIn(f"assert {source} == expected_version", workflow)
        self.assertNotIn("0.2.1", workflow)

    def test_powershell_script_syntax_and_synthetic_portable_assembly(self) -> None:
        """build_windows_portable.ps1 语法无错，且能基于合成 Embed ZIP 正确产出便携目录与 SHA256SUMS.txt。"""
        ps1 = ROOT / "packaging" / "build_windows_portable.ps1"
        self.assertTrue(ps1.is_file())
        parse_cmd = (
            "$tokens=$null; $errs=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$tokens, [ref]$errs) | Out-Null; "
            "if ($errs.Count -gt 0) { $errs | ForEach-Object { Write-Output $_.Message }; exit 1 }"
        )
        pr = subprocess.run(
            ["powershell", "-NoProfile", "-Command", parse_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        self.assertEqual(pr.returncode, 0, pr.stdout + pr.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            embed_zip = Path(tmp) / "python-embed-synth.zip"
            out_dir = Path(tmp) / "portable_out"
            with zipfile.ZipFile(embed_zip, "w") as zf:
                zf.writestr("python.exe", b"MZ_SYNTH")
                zf.writestr("python311._pth", "python311.zip\n.\n")
            digest = hashlib.sha256(embed_zip.read_bytes()).hexdigest()

            br = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                    "-EmbedZipPath",
                    str(embed_zip),
                    "-ExpectedSha256",
                    digest,
                    "-OutDir",
                    str(out_dir),
                    "-RepoRoot",
                    str(ROOT),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            self.assertEqual(br.returncode, 0, br.stdout + br.stderr)
            pth_txt = (out_dir / "python" / "python311._pth").read_text(encoding="ascii")
            self.assertIn(r"..\app\src", pth_txt)

            mcp_bat = (out_dir / "pinbridge-mcp.bat").read_text(encoding="utf-8")
            self.assertIn("@echo off", mcp_bat)
            self.assertNotRegex(mcp_bat, r"(?im)^\s*echo\s+")
            self.assertIn("-B -m pinbridge_eda mcp", mcp_bat)

            wb_bat = (out_dir / "PinBridge_Workbench.bat").read_text(encoding="utf-8")
            self.assertIn("-B -m pinbridge_eda web", wb_bat)
            self.assertIn("msedge.exe", wb_bat)
            self.assertIn("--app=http://127.0.0.1:8765", wb_bat)
            self.assertIn("PINBRIDGE_NO_BROWSER", wb_bat)

            sums = (out_dir / "SHA256SUMS.txt").read_text(encoding="utf-8")
            self.assertIn("pinbridge-mcp.bat", sums)
            self.assertIn("app/src/pinbridge_eda/cli.py", sums)
            smoke_path = out_dir / "smoke_test_portable.ps1"
            self.assertTrue(smoke_path.is_file())
            smoke_txt = smoke_path.read_text(encoding="utf-8")
            self.assertIn("UTF8Encoding", smoke_txt)
            self.assertIn("PORTABLE_ANALYZE_OK=TRUE", smoke_txt)
            self.assertIn("PORTABLE_MCP_OK=TRUE", smoke_txt)
            self.assertIn("connected_pins", smoke_txt)
            self.assertIn("WithProbe", smoke_txt)

        ps1_txt = ps1.read_text(encoding="utf-8")
        self.assertIn("[string]$Proxy", ps1_txt)
        self.assertIn('if (-not [string]::IsNullOrWhiteSpace($Proxy))', ps1_txt)

    def test_bridge_shell_js_syntax_loopback_guard_and_no_legacy_ext(self) -> None:
        """桥接模块通过 node --check、仅限回环地址、MCP 模板合法 JSON 且无旧版打包后缀。"""
        bridge_dir = ROOT / "extensions" / "easyeda-pro"
        mjs = bridge_dir / "pinbridge_local_bridge.mjs"
        self.assertTrue(mjs.is_file())
        chk = subprocess.run(["node", "--check", str(mjs)], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

        # 验证拒绝非回环远程地址
        node_test = (
            f"import('{mjs.as_uri()}').then(m => {{"
            " const c = new m.PinBridgeLocalClient({ baseUrl: 'http://127.0.0.1:8765', fetchImpl: async () => ({ ok: true, json: async () => ({}) }) });"
            " if (c.baseUrl !== 'http://127.0.0.1:8765') throw new Error('bad baseUrl');"
            " let blocked = false;"
            " try { new m.PinBridgeLocalClient({ baseUrl: 'http://example.com:8765', fetchImpl: async () => ({}) }); } catch (e) { blocked = true; }"
            " if (!blocked) throw new Error('did not block non-loopback');"
            " console.log('BRIDGE_OK');"
            "});"
        )
        run_js = subprocess.run(["node", "--input-type=module", "-e", node_test], capture_output=True, text=True, check=False)
        self.assertEqual(run_js.returncode, 0, run_js.stdout + run_js.stderr)
        self.assertIn("BRIDGE_OK", run_js.stdout)

        tpl = json.loads((bridge_dir / "mcp_config.template.json").read_text(encoding="utf-8"))
        self.assertIn("pinbridge-eda", tpl["mcpServers"])

        # 便携包与原有桥接文本沿用旧契约，扩展目录允许打包说明，禁止残留成品。
        legacy_ext = "." + "ee" + "xt"
        for fp in list((ROOT / "packaging").glob("*")) + [mjs, bridge_dir / "mcp_config.template.json"]:
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8")
                self.assertNotIn(legacy_ext, txt.lower(), fp.name)
        self.assertEqual(list(bridge_dir.rglob("*.eext")), [])


if __name__ == "__main__":
    unittest.main()
