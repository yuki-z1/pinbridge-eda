"""离线 doctor 输出契约及零进程启动回归。"""

from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda import cli, cli_probe


class TestCliDoctor(unittest.TestCase):
    def _run_doctor(self, *args: str, tools: dict[str, str], client: Path | None) -> tuple[int, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(stdout),
            redirect_stderr(stderr),
            patch("shutil.which", side_effect=tools.get),
            patch.object(cli_probe, "find_lceda_cli", return_value=client) as find,
            patch("subprocess.Popen") as popen,
            patch("subprocess.run") as run,
            patch.object(cli_probe, "run_cli_command") as command,
            patch.object(cli_probe, "probe_environment") as probe,
            patch.object(cli, "probe_environment") as cli_probe_alias,
        ):
            code = cli.main(["doctor", *args])
        find.assert_called_once_with()
        for forbidden in (popen, run, command, probe, cli_probe_alias):
            forbidden.assert_not_called()
        self.assertEqual(stderr.getvalue(), "")
        return code, stdout.getvalue()

    def test_json_and_text_with_optional_tools_present_or_missing(self) -> None:
        for tools, client in (
            ({"sdcc": "bin/sdcc", "node": "bin/node"}, Path("bin/lceda-pro")),
            ({}, None),
        ):
            with self.subTest(tools=tools, client=client):
                code, raw = self._run_doctor("--json", tools=tools, client=client)
                self.assertEqual(code, 0)
                report = json.loads(raw)
                self.assertIs(report["ok"], True)
                self.assertIs(report["offline_ready"], True)
                py = report["python"]
                self.assertIs(py["ok"], True)
                self.assertEqual(py["version_info"], list(sys.version_info[:3]))
                self.assertEqual(py["version"], ".".join(map(str, sys.version_info[:3])))
                self.assertEqual(py["executable_name"], Path(sys.executable).name)
                core = report["core_zero_dependencies"]
                self.assertIs(core["ok"], True)
                self.assertIs(core["offline_ready"], True)
                self.assertEqual(core["third_party_dependencies"], [])
                self.assertIn("零第三方依赖", core["note"])
                eda = report["lceda_pro"]
                self.assertIs(eda["found"], client is not None)
                self.assertEqual(eda["path"], str(client) if client else None)
                self.assertIs(eda["probed_live"], False)
                self.assertIn("静态路径检查", eda["note"])
                self.assertIn("未拉起客户端", eda["note"])
                self.assertEqual(report["mcp_stdio"], {
                    "command": "python -m pinbridge_eda mcp",
                    "framing_options": ["auto", "ndjson", "content-length"],
                    "tools_count": 6,
                    "prompts_count": 3,
                })
                boundary = report["engineering_boundary"]
                self.assertIn("离线体检与草稿生成 ≠ 硬件安全上电放行", boundary)
                self.assertIn("未联网核验原厂数据手册", boundary)
                self.assertIn("打样与通电前须完成原生 DRC 与人工签核", boundary)

                code, output = self._run_doctor(tools=tools, client=client)
                self.assertEqual(code, 0)
                for fragment in (
                    "离线体检 通过", f"Python {py['version']}", py["executable_name"], core["note"],
                    f"lceda-pro  {eda['path'] or '未找到'}", eda["note"], report["mcp_stdio"]["command"],
                    "auto, ndjson, content-length", "6 个工具", "3 个 Prompt", boundary,
                ):
                    self.assertIn(fragment, output)
                chains = report["toolchains"]
                self.assertTrue({"sdcc", "arm-none-eabi-gcc", "riscv-none-elf-gcc", "node"} <= chains.keys())
                for name, item in chains.items():
                    self.assertIs(item["available"], name in tools)
                    self.assertEqual(item["path"], tools.get(name))
                    self.assertIn(f"{name}  {tools.get(name, '未找到')}", output)

    def test_python_before_310_fails(self) -> None:
        with patch.object(sys, "version_info", (3, 9, 18, "final", 0)):
            code, raw = self._run_doctor("--json", tools={}, client=None)
            self.assertEqual(code, 1)
            report = json.loads(raw)
            self.assertIs(report["ok"], False)
            self.assertIs(report["python"]["ok"], False)
            self.assertEqual(report["python"]["version_info"], [3, 9, 18])
            code, output = self._run_doctor(tools={}, client=None)
            self.assertEqual(code, 1)
            self.assertIn("Python 3.9.18", output)
            self.assertIn("需要 3.10", output)


if __name__ == "__main__":
    unittest.main()
