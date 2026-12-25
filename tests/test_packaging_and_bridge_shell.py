"""轻量化交付外壳（Windows 便携包构建脚本与本地桥接骨架）契约单元测试。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestPackagingAndBridgeShell(unittest.TestCase):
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

        # 确保未包含旧版打包后缀或猜测接口名
        legacy_ext = "." + "ee" + "xt"
        for fp in list((ROOT / "packaging").glob("*")) + list(bridge_dir.glob("*")):
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8")
                self.assertNotIn(legacy_ext, txt.lower(), fp.name)


if __name__ == "__main__":
    unittest.main()
