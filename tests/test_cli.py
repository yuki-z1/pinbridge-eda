"""针对统一入口 CLI（pinbridge / python -m pinbridge_eda）的单元测试。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.cli import _compact_analyze_payload, main
from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints
from pinbridge_eda.mcp_server import _build_l4_summary

if __package__:  # python -m unittest tests/test_cli.py
    from . import test_eprj3_parser
    from .test_diff_engine import _write_eprj3_variant
    from .test_topology_engine import _build_synthetic_board
else:  # unittest discover -s tests
    import test_eprj3_parser
    from test_diff_engine import _write_eprj3_variant
    from test_topology_engine import _build_synthetic_board


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        code = main(argv)
    return code, stdout_buf.getvalue(), stderr_buf.getvalue()


class ReportCliTests(unittest.TestCase):
    project = str(Path(__file__).resolve().parents[1] / "examples/01_normal_stm32_board")

    def test_convergence_artifacts_and_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = _run_cli(["convergence", self.project, self.project, "--label", "初版",
                                     "--label", "复查", "--min-signal-mil", "5", "--out", tmp, "--json"])
            self.assertEqual(code, 0, out)
            self.assertNotIn(str(Path(tmp).name), out)
            report = json.loads(out)
            self.assertEqual(report["parameters"]["min_signal_mil"], 5)
            self.assertEqual(report["snapshots"][1]["label"], "复查")
            self.assertEqual(set(report["written_files"]), {"convergence.json", "convergence.md", "convergence.svg"})
            for name in report["written_files"]:
                data = (Path(tmp) / name).read_text(encoding="utf-8")
                self.assertNotIn(Path(self.project).parents[1].name, data)

    def test_report_metadata_and_digest(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "audit.html"
            code, out, _ = _run_cli(["report", self.project, "--out", str(target), "--json"])
            self.assertEqual(code, 0, out)
            result = json.loads(out)
            self.assertNotIn(Path(tmp).name, out)
            self.assertFalse(result["visual_review_executed"])
            self.assertEqual(result["out_file_name"], target.name)
            self.assertEqual(result["check_statuses"]["visual_review"], "SKIPPED")
            self.assertIsInstance(result["all_requested_checks_passed"], bool)
            self.assertEqual(result["bytes"], target.stat().st_size)
            self.assertEqual(result["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())

    def test_invalid_snapshots_and_parameters(self):
        for args in (["convergence", self.project],
                     ["convergence", self.project, self.project, "--label", "only"],
                     ["convergence", self.project, self.project, "--min-power-mil", "0"],
                     ["report", self.project, "--out", "x.html", "--clearance-mil", "99"],
                     ["report", self.project, "--out", "x.txt"]):
            with self.subTest(args=args):
                code, out, _ = _run_cli(args + ["--json"])
                self.assertEqual(code, 2)
                self.assertFalse(json.loads(out)["ok"])

    def test_reports_protect_original_project(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "convergence.json"
            data = json.dumps({"diagnostics": {"issues": []}})
            snapshot.write_text(data, encoding="utf-8")
            code, _, _ = _run_cli(["convergence", str(snapshot), self.project, "--out", tmp, "--json"])
            self.assertEqual(code, 2)
            self.assertEqual(snapshot.read_text(encoding="utf-8"), data)
            project = shutil.copytree(self.project, Path(tmp) / "copy")
            for args in (["convergence", str(project), self.project, "--out", str(project / "out")],
                         ["report", str(project), "--out", str(project / "out/report.html")]):
                code, out, _ = _run_cli(args + ["--json"])
                self.assertEqual(code, 2, out)
                self.assertNotIn(Path(tmp).name, out)
                self.assertFalse((project / "out").exists())


    def test_baseline_commands(self):
        from pinbridge_eda.evidence import _workspace, compute_project_fingerprint
        with _workspace() as root:
            path = root / "report.json"
            check = ["check-evidence", "--project", self.project, "--report", str(path), "--json"]
            self.assertEqual(_run_cli(check)[0], 2)
            for data, code in (("bad", 2), ("{}", 1), (json.dumps(dict(
                    evidence_fingerprint=compute_project_fingerprint(self.project))), 0)):
                path.write_text(data, "utf8")
                self.assertEqual(_run_cli(check)[0], code)
            init = ["req-init", self.project, "--json", "--out"]
            self.assertEqual(_run_cli(init + [str(path)])[0], 0)
            self.assertEqual(json.loads(path.read_text("utf8"))["schema_version"], "1.0")
            self.assertEqual(_run_cli(init + [self.project + "/blocked.json"])[0], 2)


class TestUnifiedCli(unittest.TestCase):
    def test_public_payload_paths(self):
        from pinbridge_eda.cli import _public_payload
        from pinbridge_eda.convergence import _clean

        public = ["https://www.st.com/resource/en/datasheet/stm32f103c8.pdf",
                  "http://example.com/doc/pinout.html", "/RESET"]
        paths = [r"C:\Users\demo\secret\board.eprj3", "file:///C:/Users/demo/board.eprj3"]
        result = _public_payload(public + paths)
        self.assertEqual(result[:3], public)
        self.assertEqual(result[3:], ["board.eprj3"] * 2)
        for value in public:
            self.assertEqual(_clean(value), value)

    def test_invalid_widths(self):
        for command in ("analyze", "pcb-view"):
            extra = ["--out-dir", "outputs"] if command == "pcb-view" else []
            for flag in ("--min-power-mil", "--min-signal-mil"):
                code, out, _ = _run_cli([command, ".", *extra, flag, "101", "--json"])
                self.assertEqual(code, 2)
                self.assertIn(flag[2:].replace("-", "_"), json.loads(out)["error"])


    def test_generate_json_storage_errors(self):
        from pinbridge_eda.firmware_gen import FirmwareStorageError

        failure = FirmwareStorageError("OUTPUT_WRITE_FAILED", "write", "report.md",
                                       PermissionError(13, "denied", "private/report.md"))
        for error, expected in ((failure, failure.code), (OSError("busy"), "IO_ERROR"),
                                (FileNotFoundError("missing"), "IO_ERROR")):
            with patch("pinbridge_eda.cli.generate_firmware_bundle", side_effect=error):
                code, out, err = _run_cli(["generate", "fake", "--out", "out", "--json"])
            self.assertEqual((code, err), (2, ""))
            self.assertEqual(json.loads(out), {"ok": False, "code": expected, "error": str(error)})
            self.assertNotIn("private", out)

    def test_generate_suspect_hint_uses_analyze_live(self):
        result = {
            "ok": False, "blocked": True, "files": {"report": "report.md"},
            "analysis": {"diagnostics": {"issues": [{"code": "MCU_UNCONNECTED_SUSPECT"}]}},
        }
        args = ["generate", "fake", "--out", "out"]
        with patch("pinbridge_eda.cli.generate_firmware_bundle", return_value=result):
            code, out, err = _run_cli([*args, "--json"])
            self.assertEqual((code, err), (1, ""))
            hint = json.loads(out)["live_fallback_hint"]
            self.assertIn('analyze "<工程路径>" --live', hint)
            self.assertNotIn("追加 --live", hint)
            code, out, err = _run_cli(args)
            self.assertEqual((code, err), (1, ""))
            self.assertIn(hint, out)
            self.assertNotIn("追加 --live", out)

    def test_session_requires_match_when_project_specified(self):
        from pinbridge_eda import cli

        sessions = [{"sessionId": "home", "path": None},
                    {"sessionId": "other", "path": "other/board.eprj3"},
                    {"sessionId": "target", "path": "target/board.eprj3"}]
        with patch.object(cli, "list_sessions", return_value=sessions) as listed:
            self.assertEqual(cli._resolve_active_session("explicit", "missing"), "explicit")
            listed.assert_not_called()
            self.assertEqual(cli._resolve_active_session(None, "target"), "target")
            with self.assertRaisesRegex(cli.LcedaBridgeError, "目标工程.*--session"):
                cli._resolve_active_session(None, "missing")
            self.assertEqual(cli._resolve_active_session(), "other")

    def test_diff_highlight_skipped_preserves_offline_result(self):
        args = ["diff", "old", "new", "--highlight"]
        sessions = [{"sessionId": "other", "path": "old/board.eprj3"}]
        for targets, field, reason in (
            ({"components": ["U1"]}, "error", "未找到与目标工程匹配的活跃会话"),
            ({}, "reason", "无受影响器件或网络"),
        ):
            with (
                self.subTest(targets=targets),
                patch("pinbridge_eda.cli.diff_projects", return_value={"highlight_targets": targets}),
                patch("pinbridge_eda.cli.render_diff_markdown", return_value="V1 → V2"),
                patch("pinbridge_eda.cli.list_sessions", return_value=sessions),
                patch("pinbridge_eda.cli.ensure_schematic_open") as open_page,
                patch("pinbridge_eda.cli.highlight_targets") as highlight,
            ):
                code, out, err = _run_cli([*args, "--json"])
                self.assertEqual((code, err), (0, ""))
                payload = json.loads(out)
                self.assertEqual(payload["highlight_targets"], targets)
                live = payload["live_highlight"]
                self.assertIs(live["ok"], False)
                self.assertIs(live["skipped"], True)
                self.assertIn(reason, live[field])
                code, out, err = _run_cli(args)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("V1 → V2", out)
                self.assertIn("编辑器联动高亮已跳过（离线 Diff 结果已保留）", out)
                self.assertIn(reason, out)
                open_page.assert_not_called()
                highlight.assert_not_called()

    def test_text_analysis_modes_and_live_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = _build_synthetic_board(Path(tmp), include_faults=False)
            for mode in ("--compact", "--review"):
                code, out, err = _run_cli(["analyze", str(board), mode])
                self.assertEqual(code, 0, err)
                self.assertIn("PA0", out)
            fetched = {"errors": ["fetch failed"], "drcViolations": [{"severity": "error"}]}
            with patch("pinbridge_eda.cli.ensure_schematic_open"), patch(
                "pinbridge_eda.cli.fetch_netlist_and_drc", return_value=fetched
            ):
                code, out, err = _run_cli(["analyze", str(board), "--live", "--session", "fake"])
            self.assertEqual(code, 0, err)
            self.assertIn("fetch failed", out)
            self.assertIn("[ERROR] EDA_DRC_1", out)

    def test_highlight_cleanup_failure_is_one_json_document(self):
        with (
            patch("pinbridge_eda.cli.open_project", return_value={"sessionId": "fake"}),
            patch("pinbridge_eda.cli.ensure_schematic_open", return_value={}),
            patch("pinbridge_eda.cli.highlight_targets", return_value={"selected": True}),
            patch("pinbridge_eda.cli.close_session", side_effect=RuntimeError("cleanup failed")),
        ):
            code, out, err = _run_cli(["highlight", "--project", "fake", "--close-after", "--nets", "A", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["cleanup_error"], "cleanup failed")

    def test_generate_model_and_visual_notice(self):
        from pinbridge_eda.llm_client import PROVIDER_PRESETS

        result = {"ok": True, "analysis": {}, "files": {}, "layout_check": {
            "pcb_skipped": False, "overview_svg": "overview.svg", "crops": [],
            "issue_counts": {"overlap": 0, "silkscreen_on_pad": 0},
            "visual_review": {"notice_zh": "未执行视觉复核"},
        }}
        args = ["generate", "fake", "--out", "out", "--provider", "deepseek"]
        with patch("pinbridge_eda.cli.make_openai_client"), patch(
            "pinbridge_eda.cli.generate_firmware_bundle", return_value=result
        ) as generate:
            for extra, expected in [([], PROVIDER_PRESETS["deepseek"]["default_model"]), (["--model", "custom"], "custom")]:
                code, out, err = _run_cli(args + extra + ["--json"])
                self.assertEqual(code, 0, err)
                self.assertEqual(generate.call_args.kwargs["llm_model_name"], expected)
            code, out, err = _run_cli(args + ["--pcb-view-dir", "views"])
            self.assertEqual(code, 0, err)
            self.assertIn("未执行视觉复核", out)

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
            code, out, _ = _run_cli(["generate", str(faulty_proj), "--out", str(gen_bad_dir), "--allow-warnings", "--json"])
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out)["blocked"])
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
            self.assertEqual(len(providers_data["providers"]), 12)
            by_pid = {item["id"]: item for item in providers_data["providers"]}
            self.assertIn("minimax", by_pid)
            self.assertIn("openai", by_pid)
            self.assertEqual(by_pid["openai"]["default_model"], "gpt-6.3-astra")
            self.assertTrue(by_pid["google_gemini"]["default_model"].startswith("gemini-4-"))
            self.assertEqual(by_pid["anthropic_claude"]["default_model"], "claude-sonnet-5-5")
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

    def test_verify_command_and_mcu_project_aliases_and_live_hint(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        ex01 = repo_root / "examples" / "01_normal_stm32_board"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "gen"

            # --project 与 --mcu 别名
            code, out, _ = _run_cli(["generate", "--project", str(ex01), "--mcu", "U1", "--out", str(out_dir), "--json"])
            self.assertEqual(code, 0, out)
            gen_data = json.loads(out)
            self.assertTrue(gen_data["ok"])
            self.assertIn(gen_data["verification_level"], {"compiled", "static_only"})
            self.assertEqual(gen_data["power_on_review"]["status"], "manual_review_required")

            # verify 子命令通过
            code, out, _ = _run_cli(
                [
                    "verify",
                    "--project",
                    str(ex01),
                    "--header",
                    str(out_dir / "board_pins.h"),
                    "--source",
                    str(out_dir / "bringup_test.c"),
                    "--mcu",
                    "U1",
                    "--json",
                ]
            )
            self.assertEqual(code, 0, out)
            vdata = json.loads(out)
            self.assertTrue(vdata["ok"])
            self.assertEqual(len(vdata["evidence_fingerprint"]["project_digest"]), 64)
            self.assertNotIn("files", vdata["evidence_fingerprint"])
            self.assertIn(vdata["verification_level"], {"compiled", "static_only"})
            self.assertEqual(vdata["verification_level"], vdata["syntax_check"]["verification_level"])

            # 无编译器时 verify 文本输出明确标识 static_only
            with patch("pinbridge_eda.verifier._detect_c_compiler", return_value=None):
                code_st, out_st, _ = _run_cli(
                    [
                        "verify",
                        "--project",
                        str(ex01),
                        "--header",
                        str(out_dir / "board_pins.h"),
                        "--source",
                        str(out_dir / "bringup_test.c"),
                    ]
                )
            self.assertEqual(code_st, 0)
            self.assertIn("static_only", out_st)
            self.assertIn("仅静态语法通过", out_st)

            # 篡改头文件后 verify 应拦住
            bad_h = tmp_path / "bad_pins.h"
            bad_h.write_text(
                "#ifndef X_H\n#define X_H\n#define PIN_FAKE_NUM 99 /* @pinbridge pin=99 net=FAKE */\n#endif\n",
                encoding="utf-8",
            )
            code, out, _ = _run_cli(["verify", str(ex01), "--header", str(bad_h), "--json"])
            self.assertEqual(code, 1)
            bad_v = json.loads(out)
            self.assertFalse(bad_v["ok"])
            self.assertEqual(bad_v["verification_level"], "failed")

            # 解析告警 >= 3 条时主动给出 --live 兜底提示
            noisy = tmp_path / "noisy"
            (noisy / "sch" / "Main").mkdir(parents=True)
            (noisy / "Noisy.eprj3").write_text('{"name":"Noisy"}', encoding="utf-8")
            (noisy / "sch" / "Main" / "P1.esch2").write_text(
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|\nBAD1\nBAD2\nBAD3\n',
                encoding="utf-8",
            )
            code, out, _ = _run_cli(["analyze", str(noisy), "--json"])
            self.assertEqual(code, 0)
            adata = json.loads(out)
            self.assertIn("--live", adata.get("live_fallback_hint", ""))

            # bench 拦截 sk-sp- 订阅密钥与订阅专属端点
            ex01 = Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board"
            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-sp-policy-test-1234"}):
                code, out, _ = _run_cli(["bench", str(ex01), "--provider", "aliyun_qwen", "--json"])
                self.assertEqual(code, 2)
                self.assertIn("合规拦截", json.loads(out)["error"])

            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-normal-payg-test"}):
                code, out, _ = _run_cli(
                    [
                        "bench",
                        str(ex01),
                        "--provider",
                        "aliyun_qwen",
                        "--base-url",
                        "https://coding.dashscope.aliyuncs.com/v1",
                        "--json",
                    ]
                )
                self.assertEqual(code, 2)
                self.assertIn("合规拦截", json.loads(out)["error"])

    def test_statuses_match_brief_in_all_modes(self):
        project = Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board"
        for flags in ([], ["--compact"], ["--review"]):
            code, output, err = _run_cli(["analyze", str(project), "--json", "--repair-brief", *flags])
            self.assertEqual(code, 0, err)
            data = json.loads(output)
            self.assertEqual(data["check_statuses"], dict(schematic_diagnostics="PASS", l4_constraints="PASS",
                             pcb_consistency="SKIPPED", pcb_deep_check="SKIPPED", visual_review="SKIPPED"))
            self.assertTrue(data["all_requested_checks_passed"])
            for key in ("check_statuses", "all_requested_checks_passed"):
                self.assertEqual(data[key], data["repair_brief"][key])

    def test_analyze_l4_summary_matches_mcp_in_all_modes(self) -> None:
        examples = Path(__file__).resolve().parents[1] / "examples"
        for name, profile, checked, warnings in (
            ("01_normal_stm32_board", "stm32f1", 14, 0),
            ("06_esp32_strapping_demo", "esp32_classic", 8, 3),
        ):
            argv = ["analyze", str(examples / name), "--json"]
            code, full, err = _run_cli(argv)
            self.assertEqual(code, 0, err)
            data = json.loads(full)
            expected = _build_l4_summary(evaluate_l4_pin_constraints(data["mcu"]))
            self.assertEqual(data["l4_summary"], expected)
            self.assertEqual(expected["profile_id"], profile)
            self.assertEqual(expected["checked_pins"], checked)
            self.assertEqual(expected["warning_count"], warnings)
            self.assertEqual(expected["total_hits"], warnings)
            self.assertEqual(sum(rule["count"] for rule in expected["rules"]), warnings)
            for mode in ("--compact", "--review"):
                with self.subTest(project=name, mode=mode):
                    code, output, err = _run_cli([*argv, mode])
                    self.assertEqual(code, 0, err)
                    slim = json.loads(output)
                    self.assertNotIn("l4_constraints", slim)
                    self.assertEqual(slim.pop("l4_summary"), expected)
                    if mode == "--compact" and profile == "stm32f1":
                        size = len(output.strip().encode("utf-8"))
                        # 同路径、同序列化参数，仅扣除新增字段，避免绝对路径长度影响增量。
                        previous = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
                        self.assertLessEqual(size - len(previous.encode("utf-8")), 160)
                        self.assertLess(size * 10, len(full.encode("utf-8")))

    def test_l4_summary_before_peer_compression_and_passthrough(self) -> None:
        mcu = {"name": "ESP32-S2", "pins": [
            {"pin_name": "GPIO0", "net": "BOOT", "role": "RESET_BOOT", "peers": [{"pin_name": "DOUT"}]},
            {"pin_name": "GPIO45", "net": "SIG", "role": "LED"},
            {"pin_name": "USB_DM", "net": "USB_DM", "role": "GPIO", "software_gpio": True},
        ]}
        expected = _build_l4_summary(evaluate_l4_pin_constraints(mcu))
        self.assertEqual([(r["severity"], r["count"]) for r in expected["rules"]], [("error", 1), ("warning", 2)])
        for mode in ("--compact", "--review"):
            with patch("pinbridge_eda.cli.analyze_project", return_value={"mcu": mcu}):
                code, output, err = _run_cli(["analyze", ".", mode, "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(output)["l4_summary"], expected)
            supplied = {"custom": ["keep"]}
            slim = _compact_analyze_payload({"l4_summary": supplied}, keep_review=mode == "--review")
            self.assertEqual(slim["l4_summary"], {"custom": ["keep"]})

    def test_analyze_compact_mode_and_multi_project_parent_prompt(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        ex01 = repo_root / "examples" / "01_normal_stm32_board"
        examples_parent = repo_root / "examples"

        # 1. --compact --json 跳过 layout_preview 并输出极性摘要，体积严格小于全量模式
        code_full, out_full, _ = _run_cli(["analyze", str(ex01), "--json"])
        code_cmp, out_cmp, _ = _run_cli(["analyze", str(ex01), "--compact", "--json"])
        self.assertEqual(code_full, 0)
        self.assertEqual(code_cmp, 0)
        full_data = json.loads(out_full)
        cmp_data = json.loads(out_cmp)
        self.assertIn("layout_preview", full_data)
        self.assertNotIn("layout_preview", cmp_data)
        self.assertTrue(cmp_data["compact"])
        self.assertLess(len(out_cmp), len(out_full))
        cmp_pins = {p["pin_name"]: p for p in cmp_data["mcu"]["pins"]}
        self.assertIn("polarity_summary", cmp_pins["PA0"])
        self.assertIn("高电平有效", cmp_pins["PA0"]["polarity_summary"])

        # 2. 电源脚 peers > 6 在 --compact 下会被截断，而信号脚保持完整
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            many_dir = root / "many_pwr"
            many_dir.mkdir(parents=True, exist_ok=True)
            proj = _build_synthetic_board(many_dir, include_faults=False)
            p1_file = proj / "sch" / "Schematic1" / "P1.esch2"
            extra_lines: list[str] = []
            for idx in range(1, 9):
                x_pos = 400 + idx * 20
                extra_lines.extend(
                    [
                        f'{{"type":"COMPONENT","ticket":{200 + idx * 4},"id":"c_cap{idx}"}}||{{"x":{x_pos},"y":100}}|',
                        f'{{"type":"ATTR","ticket":{201 + idx * 4},"id":"ca{idx}_1"}}||{{"parentId":"c_cap{idx}","key":"Designator","value":"C{idx}"}}|',
                        f'{{"type":"ATTR","ticket":{202 + idx * 4},"id":"ca{idx}_2"}}||{{"parentId":"c_cap{idx}","key":"Symbol","value":"sym_2pin"}}|',
                        f'{{"type":"WIRE","ticket":{203 + idx * 4},"id":"w_cap{idx}"}}||{{"zIndex":1}}|',
                        f'{{"type":"LINE","ticket":{204 + idx * 4},"id":"l_cap{idx}"}}||{{"startX":{x_pos - 20},"startY":100,"endX":{x_pos - 20},"endY":100,"lineGroup":"w_cap{idx}"}}|',
                        f'{{"type":"ATTR","ticket":{205 + idx * 4},"id":"wa_cap{idx}"}}||{{"parentId":"w_cap{idx}","key":"NET","value":"VCC_3V3"}}|',
                    ]
                )
            p1_file.write_text(p1_file.read_text(encoding="utf-8") + "\n".join(extra_lines) + "\n", encoding="utf-8")

            code_p, out_p, _ = _run_cli(["analyze", str(proj), "--compact", "--json"])
            self.assertEqual(code_p, 0)
            pdata = json.loads(out_p)
            ppins = {p["pin_name"]: p for p in pdata["mcu"]["pins"]}
            self.assertEqual(
                set(ppins["VCC"].keys()),
                {"pin_num", "pin_name", "net", "role", "software_gpio"},
            )
            self.assertFalse(ppins["VCC"]["software_gpio"])
            self.assertNotIn("peers", ppins["VCC"])
            self.assertIn("peers", ppins["PA0"])
            self.assertTrue(ppins["PA0"]["software_gpio"])
            self.assertIsInstance(pdata["mcu"].get("unconnected_pins"), list)
            self.assertIn("unconnected_pin_count", pdata["mcu"])

        # 3. 传入多工程父目录（examples/）时友好列出子工程、提示 v1/v2 改版对并返回 exit code 2
        code_multi, out_multi, _ = _run_cli(["analyze", str(examples_parent), "--json"])
        self.assertEqual(code_multi, 2)
        mdata = json.loads(out_multi)
        self.assertFalse(mdata["ok"])
        self.assertEqual(mdata["code"], "MULTI_PROJECT_PARENT_DIR")
        rel_paths = {item["rel_path"].replace("\\", "/") for item in mdata["discovered_projects"]}
        self.assertIn("01_normal_stm32_board", rel_paths)
        self.assertIn("02_faulty_diagnostics_board", rel_paths)
        self.assertIn("03_revision_v1_v2/v1", rel_paths)
        self.assertIn("suggested_diff_pairs", mdata)
        self.assertTrue(
            any(
                pair["v1_rel_path"].replace("\\", "/") == "03_revision_v1_v2/v1"
                and pair["v2_rel_path"].replace("\\", "/") == "03_revision_v1_v2/v2"
                for pair in mdata["suggested_diff_pairs"]
            )
        )

        # 3b. 同名 .eprj3 工程对也应自动生成 suggested_diff_pairs
        with tempfile.TemporaryDirectory() as tmp:
            pair_root = Path(tmp)
            _write_eprj3_variant(pair_root / "alpha_old_copy", name="SameProj", led_pin="PA0")
            _write_eprj3_variant(pair_root / "beta_new_copy", name="SameProj", led_pin="PA1")
            code_same, out_same, _ = _run_cli(["analyze", str(pair_root), "--json"])
            self.assertEqual(code_same, 2)
            same_data = json.loads(out_same)
            self.assertEqual(len(same_data.get("suggested_diff_pairs") or []), 1)
            self.assertEqual(same_data["suggested_diff_pairs"][0]["v1_rel_path"], "alpha_old_copy")
            self.assertEqual(same_data["suggested_diff_pairs"][0]["v2_rel_path"], "beta_new_copy")

        code_multi_txt, _, err_multi_txt = _run_cli(["analyze", str(examples_parent)])
        self.assertEqual(code_multi_txt, 2)
        self.assertIn("多工程父目录", err_multi_txt)
        self.assertIn("01_normal_stm32_board", err_multi_txt)
        self.assertIn("diff", err_multi_txt)

    def test_orphan_eprj3_and_no_mcu_board_cli_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. 孤立 .eprj3 文件
            orphan_dir = root / "lonely_desk"
            orphan_dir.mkdir(parents=True, exist_ok=True)
            orphan_file = orphan_dir / "Lonely.eprj3"
            orphan_file.write_text('{"name":"LonelyBoard"}', encoding="utf-8")

            code_oa, out_oa, _ = _run_cli(["analyze", str(orphan_file)])
            self.assertEqual(code_oa, 0)
            self.assertIn("缺少同目录配套原理图文件", out_oa)

            code_og, out_og, _ = _run_cli(["generate", str(orphan_file), "--out", str(root / "out_orphan")])
            self.assertEqual(code_og, 1)
            self.assertIn("缺少同目录配套原理图文件", out_og)
            self.assertNotIn("未检测到主控 MCU", out_og)

            # 2. 无主控纯无源板
            passive_dir = root / "passive_power"
            (passive_dir / "sch" / "Main").mkdir(parents=True)
            (passive_dir / "Passive.eprj3").write_text('{"name":"PassivePower"}', encoding="utf-8")
            (passive_dir / "sch" / "Main" / "P1.esch2").write_text(
                "\n".join(
                    [
                        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
                        '{"type":"COMPONENT","ticket":2,"id":"r1"}||{"x":10,"y":10}|',
                        '{"type":"ATTR","ticket":3,"id":"ra1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                        '{"type":"ATTR","ticket":4,"id":"ra2"}||{"parentId":"r1","key":"Value","value":"10k"}|',
                        '{"type":"ATTR","ticket":5,"id":"ra3"}||{"parentId":"r1","key":"Footprint","value":"0603"}|',
                        '{"type":"ATTR","ticket":6,"id":"ra4"}||{"parentId":"r1","key":"Supplier Part","value":"C25804"}|',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            code_pa, out_pa, _ = _run_cli(["analyze", str(passive_dir)])
            self.assertEqual(code_pa, 0)
            self.assertIn("未检测到主控 MCU", out_pa)
            self.assertIn("--mcu", out_pa)
            for mode in ("--compact", "--review"):
                code, output, err = _run_cli(["analyze", str(passive_dir), mode, "--json"])
                self.assertEqual(code, 0, err)
                passive = json.loads(output)
                self.assertIsNone(passive["mcu"])
                self.assertEqual(passive["l4_summary"], _build_l4_summary(None))
                self.assertNotIn("l4_constraints", passive)

            code_pg, out_pg, _ = _run_cli(["generate", str(passive_dir), "--out", str(root / "out_passive")])
            self.assertEqual(code_pg, 1)
            self.assertIn("自动跳过固件生成", out_pg)
            self.assertIn("--mcu", out_pg)
            self.assertTrue((root / "out_passive" / "report.md").is_file())

    def test_probe_json_includes_c_compiler_when_cli_missing_or_present(self) -> None:
        with patch("pinbridge_eda.cli_probe.find_lceda_cli", return_value=None), patch(
            "pinbridge_eda.cli_probe.detect_c_compiler_info",
            return_value={"available": False, "compiler": None, "path": None},
        ):
            code, out, _ = _run_cli(["probe", "--json"])
            self.assertEqual(code, 1)
            data = json.loads(out)
            self.assertTrue(data["offline_ready"])
            self.assertEqual(data["c_compiler"], {"available": False, "compiler": None, "path": None})

        with patch("pinbridge_eda.cli_probe.find_lceda_cli", return_value=Path("C:/mock/lceda-pro.exe")), patch(
            "pinbridge_eda.cli_probe.run_cli_command",
            side_effect=[
                {"ok": True, "stdout_preview": ["4.1.123"], "json": None},
                {"ok": True, "stdout_preview": [], "json": {"ok": True, "value": {"connected": True}}},
                {"ok": True, "stdout_preview": [], "json": {"ok": True, "value": {}}},
            ],
        ), patch(
            "pinbridge_eda.cli_probe.detect_c_compiler_info",
            return_value={"available": True, "compiler": "sdcc", "path": "C:/Program Files/SDCC/bin/sdcc.exe"},
        ):
            code, out, _ = _run_cli(["probe", "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertTrue(data["ok"])
            self.assertTrue(data["offline_ready"])
            self.assertEqual(
                data["c_compiler"],
                {"available": True, "compiler": "sdcc", "path": "C:/Program Files/SDCC/bin/sdcc.exe"},
            )

    def test_analyze_full_vs_compact_and_diff_report_only_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proj").mkdir()
            proj = _build_synthetic_board(root / "proj", include_faults=False)

            code_full, out_full, _ = _run_cli(["analyze", str(proj), "--json"])
            self.assertEqual(code_full, 0)
            full_data = json.loads(out_full)
            for k in ("components", "key_components", "power_summary", "wires", "bounds", "layout_preview"):
                self.assertIsNotNone(full_data.get(k))

            code_cmp, out_cmp, _ = _run_cli(["analyze", str(proj), "--compact", "--json"])
            self.assertEqual(code_cmp, 0)
            cmp_data = json.loads(out_cmp)
            for k in ("components", "key_components", "power_summary", "wires", "bounds", "layout_preview"):
                self.assertNotIn(k, cmp_data)
            self.assertEqual(cmp_data["power_on_review"]["status"], "manual_review_required")

            # --review 中档供电审查模式：保留 power_summary、key_components 与 power_on_review，剔除庞大坐标与导线
            code_rev, out_rev, _ = _run_cli(["analyze", str(proj), "--review", "--json"])
            self.assertEqual(code_rev, 0)
            rev_data = json.loads(out_rev)
            self.assertTrue(rev_data["review_mode"])
            self.assertIsNotNone(rev_data.get("power_summary"))
            self.assertIsNotNone(rev_data.get("key_components"))
            self.assertEqual(rev_data["power_on_review"]["status"], "manual_review_required")
            for k in ("components", "wires", "bounds", "layout_preview"):
                self.assertNotIn(k, rev_data)
            self.assertLess(len(out_rev), len(out_full))

            # diff --report-only CLI 参数不写出 board_pins.patch
            v1 = _write_eprj3_variant(root / "v1", name="CliRo", led_pin="PA0")
            v2 = _write_eprj3_variant(root / "v2", name="CliRo", led_pin="PA1")
            ro_out = root / "ro_out"
            code_ro, out_ro, _ = _run_cli(["diff", str(v1), str(v2), "--out", str(ro_out), "--report-only", "--json"])
            self.assertEqual(code_ro, 0)
            ro_data = json.loads(out_ro)
            self.assertTrue(ro_data["report_only"])
            self.assertNotIn("patch", ro_data["files"])
            self.assertFalse((ro_out / "board_pins.patch").exists())

    def test_cli_full_pipeline_with_epro2_archive_and_error_handling(self) -> None:
        helper = test_eprj3_parser.TestEprj3Parser()
        v1_epru = helper._build_synthetic_epru_text("CliEpro2")
        v2_epru = v1_epru.replace('"value":"PA0"', '"value":"PA1"').replace('"value":"LED_STATUS"', '"value":"LED_V2"')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v1_epro2 = root / "CliEpro2_v1.epro2"
            v2_epro2 = root / "CliEpro2_v2.epro2"
            with zipfile.ZipFile(v1_epro2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project2.json", json.dumps({"title": "CliEpro2"}))
                zf.writestr("CliEpro2.epru", v1_epru)
            with zipfile.ZipFile(v2_epro2, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("project2.json", json.dumps({"title": "CliEpro2"}))
                zf.writestr("CliEpro2.epru", v2_epru)

            # analyze --compact / --review
            c_cmp, out_cmp, _ = _run_cli(["analyze", str(v1_epro2), "--compact", "--json"])
            self.assertEqual(c_cmp, 0, out_cmp)
            cmp_data = json.loads(out_cmp)
            self.assertEqual(cmp_data["component_count"], 2)
            self.assertEqual(cmp_data["mcu"]["designator"], "U1")

            c_rev, out_rev, _ = _run_cli(["analyze", str(v1_epro2), "--review", "--json"])
            self.assertEqual(c_rev, 0, out_rev)
            self.assertTrue(json.loads(out_rev)["review_mode"])

            # generate + verify
            out_dir = root / "gen_out"
            c_gen, out_gen, _ = _run_cli(["generate", str(v1_epro2), "--out", str(out_dir), "--json"])
            self.assertEqual(c_gen, 0, out_gen)
            gen_data = json.loads(out_gen)
            self.assertTrue(gen_data["ok"])
            self.assertEqual(gen_data["verification"]["signal_coverage"], 1.0)

            c_ver, out_ver, _ = _run_cli(
                [
                    "verify",
                    str(v1_epro2),
                    "--header",
                    str(out_dir / "board_pins.h"),
                    "--source",
                    str(out_dir / "bringup_test.c"),
                    "--json",
                ]
            )
            self.assertEqual(c_ver, 0, out_ver)
            self.assertTrue(json.loads(out_ver)["ok"])

            # diff 两个 .epro2 文件
            c_diff, out_diff, _ = _run_cli(["diff", str(v1_epro2), str(v2_epro2), "--json"])
            self.assertEqual(c_diff, 0, out_diff)
            diff_data = json.loads(out_diff)
            self.assertTrue(diff_data["has_semantic_changes"])

            # 损坏 .epro2 返回 exit code 2 与结构化中文错误，不抛裸 traceback
            bad_epro2 = root / "bad.epro2"
            bad_epro2.write_bytes(b"corrupted")
            c_bad, out_bad, _ = _run_cli(["analyze", str(bad_epro2), "--json"])
            self.assertEqual(c_bad, 2)
            bad_json = json.loads(out_bad)
            self.assertFalse(bad_json["ok"])
            self.assertEqual(bad_json["code"], "EPRO2_CORRUPTED")

    def test_cli_board_option_switches_and_rejects_unknown_board(self) -> None:
        """验证 CLI analyze --board 切换板卡以及无效板卡返回退出码 2。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cli_multiboard"
            (root / "sch" / "S1").mkdir(parents=True, exist_ok=True)
            (root / "sch" / "S2").mkdir(parents=True, exist_ok=True)
            index_obj = {
                "name": "CliBoardTest",
                "profile": {
                    "boards": {
                        "b1": {"uuid": "b1", "title": "BoardAlpha", "zIndex": 1},
                        "b2": {"uuid": "b2", "title": "BoardBeta", "zIndex": 2},
                    },
                    "schematics": {
                        "s1": {"uuid": "s1", "name": "S1", "board": "b1"},
                        "s2": {"uuid": "s2", "name": "S2", "board": "b2"},
                    },
                    "pcbs": {},
                },
            }
            (root / "CliBoardTest.eprj3").write_text(json.dumps(index_obj), encoding="utf-8")
            base_sym = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym1"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
            ]
            for i in range(1, 9):
                base_sym.extend([
                    f'{{"type":"PIN","ticket":{10 + i * 3},"id":"p{i}"}}||{{"x":-20,"y":{i * 10}}}|',
                    f'{{"type":"ATTR","ticket":{11 + i * 3},"id":"pa{i}"}}||{{"parentId":"p{i}","key":"Pin Number","value":"{i}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + i * 3},"id":"pb{i}"}}||{{"parentId":"p{i}","key":"Pin Name","value":"GPIO{i}"}}|',
                ])
            for sch_name, mcu_name in (("S1", "STM32F103C8T6"), ("S2", "ESP32-S3")):
                lines = base_sym + [
                    '{"type":"DOCHEAD","ticket":100}||{"docType":"SCH_PAGE"}|',
                    '{"type":"META","ticket":101,"id":"META"}||{"title":"P1"}|',
                    '{"type":"COMPONENT","ticket":102,"id":"u1"}||{"x":100,"y":100}|',
                    '{"type":"ATTR","ticket":103,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                    f'{{"type":"ATTR","ticket":104,"id":"ua2"}}||{{"parentId":"u1","key":"Manufacturer Part","value":"{mcu_name}"}}|',
                    '{"type":"ATTR","ticket":105,"id":"ua3"}||{"parentId":"u1","key":"Symbol","value":"sym1"}|',
                ]
                (root / "sch" / sch_name / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            c1, o1, _ = _run_cli(["analyze", str(root), "--compact", "--board", "BoardBeta", "--json"])
            self.assertEqual(c1, 0, o1)
            d1 = json.loads(o1)
            self.assertEqual(d1["selected_board"], "BoardBeta")
            self.assertEqual(d1["mcu"]["name"], "ESP32-S3")

            c2, o2, _ = _run_cli(["analyze", str(root), "--board", "MissingBoard", "--json"])
            self.assertEqual(c2, 2)
            self.assertFalse(json.loads(o2)["ok"])

            # 旧版 .epro 文件返回 exit code 2 与明确指引
            legacy_epro = root / "legacy_v2.epro"
            legacy_epro.write_bytes(b"PK\x03\x04legacy")
            c_leg, o_leg, _ = _run_cli(["analyze", str(legacy_epro), "--json"])
            self.assertEqual(c_leg, 2)
            leg_json = json.loads(o_leg)
            self.assertFalse(leg_json["ok"])
            self.assertEqual(leg_json["code"], "LEGACY_EPRO_UNSUPPORTED")
            self.assertIn(".epro2", leg_json["error"])

            # 旧版 .eprj2 SQLite 单文件在 analyze / pcb-view / sch-view / review-pack 下均返回 exit code 2 与明确指引
            legacy_eprj2 = root / "legacy_local.eprj2"
            legacy_eprj2.write_bytes(b"SQLite format 3\x00dummy")
            out_dir = root / "out_eprj2"
            for cmd in (
                ["analyze", str(legacy_eprj2), "--json"],
                ["pcb-view", str(legacy_eprj2), "--out-dir", str(out_dir / "pcb"), "--json"],
                ["sch-view", str(legacy_eprj2), "--out-dir", str(out_dir / "sch"), "--json"],
                ["review-pack", str(legacy_eprj2), "--out-dir", str(out_dir / "pack"), "--json"],
            ):
                with self.subTest(cmd=cmd[0]):
                    rc, out, _ = _run_cli(cmd)
                    self.assertEqual(rc, 2, out)
                    payload = json.loads(out)
                    self.assertFalse(payload["ok"])
                    self.assertEqual(payload["code"], "LEGACY_EPRJ2_UNSUPPORTED")
                    self.assertIn(".epro2", payload["error"])
                    self.assertIn("导出", payload["error"])


if __name__ == "__main__":
    unittest.main()
