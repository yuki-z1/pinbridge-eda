"""针对统一入口 CLI（pinbridge / python -m pinbridge_eda）的单元测试。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.cli import main
from test_diff_engine import _write_eprj3_variant
from test_topology_engine import _build_synthetic_board


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        code = main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class TestUnifiedCli(unittest.TestCase):
    def test_analyze_and_generate_normal_and_faulty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "normal").mkdir()
            (root / "faulty").mkdir()
            normal_proj = _build_synthetic_board(root / "normal", include_faults=False)
            faulty_proj = _build_synthetic_board(root / "faulty", include_faults=True)

            code, out, _ = _run_cli(["analyze", str(normal_proj), "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["component_count"], 3)
            self.assertEqual(data["mcu"]["designator"], "U1")

            gen_ok_dir = root / "out_ok"
            code, out, _ = _run_cli(["generate", str(normal_proj), "--out", str(gen_ok_dir), "--json"])
            self.assertEqual(code, 0)
            gen_data = json.loads(out)
            self.assertTrue(gen_data["ok"])
            self.assertEqual(gen_data["verification"]["signal_coverage"], 1.0)

            gen_bad_dir = root / "out_bad"
            code, out, _ = _run_cli(["generate", str(faulty_proj), "--out", str(gen_bad_dir), "--json"])
            self.assertEqual(code, 1)
            bad_data = json.loads(out)
            self.assertTrue(bad_data["blocked"])
            self.assertGreaterEqual(len(bad_data["blocking_reasons"]), 1)

    def test_diff_and_bench_dry_run_and_list_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v1 = _write_eprj3_variant(root / "v1", name="CliDiff", led_pin="PA0")
            v2 = _write_eprj3_variant(root / "v2", name="CliDiff", led_pin="PA1", add_pullup=True)
            diff_out = root / "diff_out"

            code, out, _ = _run_cli(["diff", str(v1), str(v2), "--out", str(diff_out), "--json"])
            self.assertEqual(code, 0)
            diff_data = json.loads(out)
            self.assertTrue(diff_data["has_semantic_changes"])
            self.assertTrue(Path(diff_data["files"]["patch"]).is_file())

            code, out, _ = _run_cli(["bench", "--list-providers", "--json"])
            self.assertEqual(code, 0)
            providers_data = json.loads(out)
            self.assertEqual(len(providers_data["providers"]), 11)
            provider_ids = {item["id"] for item in providers_data["providers"]}
            self.assertIn("minimax", provider_ids)
            self.assertTrue(all("tier" in item for item in providers_data["providers"]))

            code, out, _ = _run_cli(["bench", str(v2), "--dry-run", "--json"])
            self.assertEqual(code, 0)
            dry_data = json.loads(out)
            self.assertTrue(dry_data["dry_run"])
            self.assertGreater(dry_data["signal_pin_count"], 0)
            self.assertGreater(dry_data["prompt_chars"], 100)

    @patch("pinbridge_eda.cli.make_openai_client")
    def test_generate_with_provider_writes_llm_trace(self, mock_make_client) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        ex01 = repo_root / "examples" / "01_normal_stm32_board"

        def _fake_client(_messages):
            from pinbridge_eda.firmware_gen import render_board_pins_h
            from pinbridge_eda.topology_engine import analyze_project

            header = render_board_pins_h(analyze_project(ex01))
            return {
                "content": f"```c\n{header}\n```",
                "model": "mock-deepseek",
                "usage": {"total_tokens": 350},
                "latency_ms": 18.0,
            }

        mock_make_client.return_value = _fake_client

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "gen_llm"
            code, out, _ = _run_cli(
                ["generate", str(ex01), "--out", str(out_dir), "--provider", "deepseek", "--json"]
            )
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["llm"]["used"])
            self.assertTrue(payload["llm"]["ok"])
            self.assertTrue((out_dir / "llm_trace.json").is_file())
            report_text = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("嘉立创 BOM / SMT 贴片友好度摘要", report_text)

    @patch("pinbridge_eda.cli.highlight_targets", return_value={"crossProbed": True, "selectedCount": 2, "zoomed": True})
    @patch("pinbridge_eda.cli.ensure_schematic_open", return_value={"alreadyOpen": True, "pageName": "P1"})
    def test_highlight_command_with_explicit_session(self, _mock_open, mock_hl) -> None:
        code, out, _ = _run_cli(
            ["highlight", "--session", "sess-42", "--components", "U1,U5", "--nets", "IMU_CS", "--json"]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["session_id"], "sess-42")
        self.assertTrue(payload["highlight"]["crossProbed"])
        mock_hl.assert_called_once_with("sess-42", components=["U1", "U5"], pins=None, nets=["IMU_CS"], zoom=True)


if __name__ == "__main__":
    unittest.main()
