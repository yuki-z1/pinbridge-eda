"""针对公开 examples/ 样例集与 benchmarks/ 分层跑分脚本的端到端验收测试。"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.diff_engine import diff_projects
from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_board_pins_h
from pinbridge_eda.llm_client import chat_completion
from pinbridge_eda.topology_engine import analyze_project

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BENCH_DIR = _REPO_ROOT / "benchmarks"
if str(_BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCH_DIR))

import run_benchmark  # noqa: E402

_ABS_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/]")


class TestExamplesAndBenchmark(unittest.TestCase):
    def test_merge_rejects_before_evaluation_and_preserves_trace(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(run_benchmark, "run_offline_examples_baseline", return_value={}),
            patch.object(run_benchmark, "analyze_project", return_value={"project_name": "new"}),
            patch.object(run_benchmark, "_measure_raw_esch_chars", return_value=10),
            patch.object(run_benchmark, "_evaluate_single_model") as evaluate,
        ):
            root = Path(tmp)
            config = root / "config.json"
            config.write_text('{"models":[{"id":"demo","model":"demo"}]}', encoding="utf-8")
            trace = root / "traces" / "demo_trace.json"
            trace.parent.mkdir()
            original = b'{"old":true}\r\n'
            trace.write_bytes(original)
            summary = root / "benchmark_summary.json"
            for previous in (
                {"project_fingerprint": "different"},
                {"target_project": "old", "target_raw_esch_chars": 10},
                {"target_project": "new", "target_raw_esch_chars": 11},
                {"target_raw_esch_chars": []},
                {"models": {}},
            ):
                summary.write_text(json.dumps(previous), encoding="utf-8")
                with self.assertRaises(ValueError):
                    run_benchmark.run_benchmark_suite(
                        config_path=config, examples_root=root, out_dir=root, merge=True, dry_run=False
                    )
                evaluate.assert_not_called()
                self.assertEqual(trace.read_bytes(), original)

    def test_public_examples_normal_faulty_and_revision(self) -> None:
        examples_root = _REPO_ROOT / "examples"
        ex01 = examples_root / "01_normal_stm32_board"
        ex02 = examples_root / "02_faulty_diagnostics_board"
        ex03_v1 = examples_root / "03_revision_v1_v2" / "v1"
        ex03_v2 = examples_root / "03_revision_v1_v2" / "v2"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            res01 = generate_firmware_bundle(ex01, tmp_path / "ex01")
            self.assertTrue(res01["ok"], res01)
            self.assertFalse(res01["blocked"])
            self.assertEqual(res01["analysis"]["component_count"], 21)
            self.assertEqual(res01["analysis"]["net_count"], 18)
            self.assertEqual(len(res01["analysis"]["parse_warnings"]), 0)
            issues01 = res01["analysis"]["diagnostics"]["issues"]
            self.assertEqual(issues01, [])
            self.assertEqual(res01["verification"]["signal_coverage"], 1.0)
            self.assertEqual(res01["verification"]["checked_pins"], 14)
            self.assertTrue(res01["syntax_check"]["ok"])
            hdr01 = (tmp_path / "ex01" / "board_pins.h").read_text(encoding="utf-8")
            self.assertIn("PIN_LED_STATUS_PACKAGE_PIN 10", hdr01)
            self.assertIn('PIN_LED_STATUS_GPIO_PORT "GPIOA"', hdr01)
            self.assertIn("PIN_LED_STATUS_GPIO_MASK (1U << 0)", hdr01)
            self.assertNotIn("PIN_NRST_GPIO_MASK", hdr01)
            src01 = (tmp_path / "ex01" / "bringup_test.c").read_text(encoding="utf-8")
            self.assertIn("PINBRIDGE_STATUS_MANUAL_CHECK", src01)
            report01 = (tmp_path / "ex01" / "report.md").read_text(encoding="utf-8")
            self.assertIn("Basic Part", report01)
            self.assertIn("Extended Part", report01)
            self.assertIn("能力边界声明", report01)

            res02 = generate_firmware_bundle(ex02, tmp_path / "ex02")
            self.assertFalse(res02["ok"])
            self.assertTrue(res02["blocked"])
            self.assertEqual(len(res02["analysis"]["parse_warnings"]), 1)
            codes02 = {it["code"] for it in res02["analysis"]["diagnostics"]["issues"]}
            self.assertTrue(
                {
                    "NET_CASE_MISMATCH",
                    "NET_TYPO_SUSPECT",
                    "SINGLE_PIN_NET",
                    "DUPLICATE_DESIGNATOR",
                    "MISSING_FOOTPRINT",
                    "MISSING_LCSC_ID",
                    "PIN_COUNT_MISMATCH",
                }.issubset(codes02)
            )

        diff03 = diff_projects(ex03_v1, ex03_v2)
        self.assertTrue(diff03["has_semantic_changes"])
        self.assertEqual(len(diff03["remapped_signals"]), 1)
        self.assertEqual(diff03["remapped_signals"][0]["net"], "LED_STATUS")
        self.assertEqual(diff03["remapped_signals"][0]["from_pin"], "10")
        self.assertEqual(diff03["remapped_signals"][0]["to_pin"], "11")
        diff_warn_codes = {w["code"] for w in diff03.get("warnings") or []}
        self.assertIn("FOOTPRINT_LCSC_MISMATCH", diff_warn_codes)

    def test_benchmark_dry_run_and_tiered_mock_evaluation(self) -> None:
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"
        ex01 = examples_root / "01_normal_stm32_board"
        valid_header = render_board_pins_h(analyze_project(ex01))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. dry-run 模式：验证 3 套样例基线与拓扑剪枝压缩率
            dry_out = tmp_path / "dry_res"
            dry_summary = run_benchmark.run_benchmark_suite(
                config_path=config_path,
                examples_root=examples_root,
                out_dir=dry_out,
                dry_run=True,
            )
            b01 = dry_summary["baseline"]["01_normal_stm32_board"]
            self.assertTrue(b01["ok"])
            self.assertGreater(b01["compression_reduction_pct"], 50.0)
            self.assertEqual(dry_summary["target_project"], "NormalStm32Board")
            self.assertTrue((dry_out / "benchmark_report.md").is_file())

            # 2. 分层 Mock 评测：模拟旗舰模型首轮过 + 平价模型裁判自修复后 100% 通过
            def _mock_factory(entry):
                calls = {"n": 0}
                is_economy = entry.get("tier") == "economy"

                def _client(_messages):
                    calls["n"] += 1
                    if is_economy and calls["n"] == 1:
                        body = "```c\n#ifndef E_H\n#define E_H\n#define PIN_BAD 99 /* @pinbridge pin=99 net=BAD */\n#endif\n```"
                    else:
                        body = f"```c\n{valid_header}\n```"
                    return {
                        "content": body,
                        "model": entry["model"],
                        "usage": {"total_tokens": 420},
                        "latency_ms": 25.0,
                    }

                return _client

            live_out = tmp_path / "live_res"
            live_summary = run_benchmark.run_benchmark_suite(
                config_path=config_path,
                examples_root=examples_root,
                out_dir=live_out,
                provider_filter={"minimax_m4_flagship", "deepseek_economy"},
                dry_run=False,
                client_factory=_mock_factory,
            )

            rows = {r["id"]: r for r in live_summary["models"]}
            self.assertTrue(rows["minimax_m4_flagship"]["pass_at_1"])
            self.assertTrue(rows["minimax_m4_flagship"]["passed_final"])
            self.assertFalse(rows["deepseek_economy"]["pass_at_1"])
            self.assertTrue(rows["deepseek_economy"]["passed_final"])
            self.assertTrue(rows["deepseek_economy"]["repaired_on_retry"])
            self.assertTrue(rows["deepseek_economy"]["c_syntax_ok"])
            self.assertEqual(live_summary["passed_vendor_count"], 2)

            rel_trace = rows["deepseek_economy"]["trace_file"]
            self.assertEqual(rel_trace, "traces/deepseek_economy_trace.json")
            self.assertFalse(Path(rel_trace).is_absolute())
            trace_file = live_out / rel_trace
            self.assertTrue(trace_file.is_file())
            trace_data = json.loads(trace_file.read_text(encoding="utf-8"))
            self.assertEqual(len(trace_data["trace"]["rounds"]), 2)
            self.assertIsNotNone(trace_data["trace"]["rounds"][0]["feedback_sent"])

            report_md = (live_out / "benchmark_report.md").read_text(encoding="utf-8")
            self.assertIn("MiniMax-M4", report_md)
            self.assertIn("deepseek-v4.1-flash-1214", report_md)
            self.assertIn("自修复", report_md)

            # 合规拦截：run_benchmark_suite 遇到 sk-sp- 订阅密钥或订阅端点返回 blocked_policy 且不发请求
            policy_out = tmp_path / "policy_res"
            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-sp-forbidden-bench-key"}):
                policy_summary = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=policy_out,
                    provider_filter={"aliyun_qwen_flagship"},
                    dry_run=False,
                )
            self.assertEqual(policy_summary["models"][0]["status"], "blocked_policy")
            self.assertIn("合规拦截", policy_summary["models"][0]["reason"])

            with patch.dict(os.environ, {"TEST_PAYG_KEY": "sk-payg-but-sub-url"}):
                sub_url_summary = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=policy_out,
                    provider_filter={"aliyun_qwen_flagship"},
                    base_url_override="https://coding.dashscope.aliyuncs.com/v1",
                    api_key_env_override="TEST_PAYG_KEY",
                    dry_run=False,
                )
            self.assertEqual(sub_url_summary["models"][0]["status"], "blocked_policy")

    def test_benchmark_redacts_local_paths_and_compiler_temp_paths(self) -> None:
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"
        ex01 = examples_root / "01_normal_stm32_board"
        valid_header = render_board_pins_h(analyze_project(ex01))

        def _mock_factory(entry):
            def _client(_messages):
                return {
                    "content": f"```c\n{valid_header}\n```",
                    "model": entry["model"],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                    "latency_ms": 15.0,
                }

            return _client

        fake_syntax = {
            "ok": True,
            "verification_level": "compiled",
            "compiler": "sdcc",
            "compiler_checked": True,
            "compiler_output": r"C:\Users\FakeUser\AppData\Local\Temp\tmp9999\bringup_test.c:12: warning 85: unused",
            "errors": [r"mock path C:\Users\FakeUser\secret\board_pins.h"],
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "redaction_res"
            with patch.object(run_benchmark, "check_c_syntax", return_value=fake_syntax):
                summary = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=out_dir,
                    provider_filter={"deepseek_economy"},
                    dry_run=False,
                    client_factory=_mock_factory,
                )

            self.assertEqual(summary["models"][0]["total_tokens"], 200)
            self.assertEqual(summary["models"][0]["trace_file"], "traces/deepseek_economy_trace.json")

            summary_raw = (out_dir / "benchmark_summary.json").read_text(encoding="utf-8")
            report_raw = (out_dir / "benchmark_report.md").read_text(encoding="utf-8")
            trace_raw = (out_dir / "traces" / "deepseek_economy_trace.json").read_text(encoding="utf-8")

            for payload_name, text in (
                ("benchmark_summary.json", summary_raw),
                ("benchmark_report.md", report_raw),
                ("deepseek_economy_trace.json", trace_raw),
            ):
                self.assertIsNone(
                    _ABS_WIN_PATH_RE.search(text),
                    f"{payload_name} 不应包含任何盘符绝对路径: {text[:300]}",
                )
                self.assertNotIn("FakeUser", text, f"{payload_name} 不应泄露用户名")

            trace_obj = json.loads(trace_raw)
            self.assertIn("<tmp>/bringup_test.c", trace_obj["syntax_check"]["compiler_output"])

    def test_benchmark_merge_mode_and_vendor_dedupe_and_project_override(self) -> None:
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"
        ex03_v2 = examples_root / "03_revision_v1_v2" / "v2"
        valid_header_v2 = render_board_pins_h(analyze_project(ex03_v2))

        def _mock_factory(entry):
            def _client(_messages):
                return {
                    "content": f"```c\n{valid_header_v2}\n```",
                    "model": entry["model"],
                    "usage": {"total_tokens": 300},
                    "latency_ms": 10.0,
                }

            return _client

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "merge_res"
            # 第一批：阿里云旗舰 + DeepSeek
            first = run_benchmark.run_benchmark_suite(
                config_path=config_path,
                examples_root=examples_root,
                out_dir=out_dir,
                project_path=ex03_v2,
                provider_filter={"aliyun_qwen_flagship", "deepseek_economy"},
                dry_run=False,
                client_factory=_mock_factory,
            )
            self.assertEqual(first["target_project"], "RevBoard")
            self.assertEqual(first["passed_vendor_count"], 2)

            # 第二批：--merge 增量合并阿里云轻量 + Google 双档
            second = run_benchmark.run_benchmark_suite(
                config_path=config_path,
                examples_root=examples_root,
                out_dir=out_dir,
                project_path=ex03_v2,
                provider_filter={"aliyun_qwen_economy", "google_gemini_flagship", "google_gemini_economy"},
                proxy_url="http://127.0.0.1:7897",
                dry_run=False,
                merge=True,
                client_factory=_mock_factory,
            )
            ids = [r["id"] for r in second["models"]]
            self.assertEqual(
                ids,
                [
                    "aliyun_qwen_flagship",
                    "deepseek_economy",
                    "google_gemini_flagship",
                    "google_gemini_economy",
                    "aliyun_qwen_economy",
                ],
            )
            # 阿里云(2条) + DeepSeek(1条) + Google(2条) -> 去重后恰好 3 家厂商
            self.assertEqual(second["passed_vendor_count"], 3)
            self.assertEqual(
                second["passed_vendors"],
                ["阿里云（通义千问）", "DeepSeek（深度求索）", "Google（Gemini）"],
            )
            report_md = (out_dir / "benchmark_report.md").read_text(encoding="utf-8")
            self.assertIn("已全量通过厂商数**：`3` 家", report_md)
            self.assertIn("RevBoard", report_md)

    def test_benchmark_dry_run_blocks_subscription_keys_and_endpoints(self) -> None:
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dry_policy"
            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-sp-test-sub-key"}, clear=False):
                dry_res = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=out_dir,
                    provider_filter={"aliyun_qwen_flagship"},
                    dry_run=True,
                )
            self.assertEqual(dry_res["models"][0]["status"], "blocked_policy")

            with patch.dict(os.environ, {"TEST_ARK_KEY": "normal-ark-key"}, clear=False):
                dry_ark_sub = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=out_dir,
                    provider_filter={"bytedance_doubao_flagship"},
                    base_url_override="https://ark.cn-beijing.volces.com/api/coding/v3",
                    api_key_env_override="TEST_ARK_KEY",
                    dry_run=True,
                )
            self.assertEqual(dry_ark_sub["models"][0]["status"], "blocked_policy")

    def test_benchmark_per_entry_proxy_isolation_and_direct_client(self) -> None:
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"
        ex01 = examples_root / "01_normal_stm32_board"
        valid_header = render_board_pins_h(analyze_project(ex01))

        captured_entries: dict[str, dict[str, object]] = {}

        def _mock_factory(entry):
            captured_entries[entry["id"]] = dict(entry)

            def _client(_messages):
                return {
                    "content": f"```c\n{valid_header}\n```",
                    "model": entry["model"],
                    "usage": {"total_tokens": 111},
                    "latency_ms": 5.0,
                }

            return _client

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "proxy_iso"
            summary = run_benchmark.run_benchmark_suite(
                config_path=config_path,
                examples_root=examples_root,
                out_dir=out_dir,
                provider_filter={"deepseek_economy", "google_gemini_flagship"},
                proxy_url="http://127.0.0.1:7897",
                dry_run=False,
                client_factory=_mock_factory,
            )

        self.assertEqual(captured_entries["deepseek_economy"]["_resolved_proxy"], "")
        self.assertFalse(captured_entries["deepseek_economy"]["_resolved_stream"])
        self.assertEqual(captured_entries["google_gemini_flagship"]["_resolved_proxy"], "http://127.0.0.1:7897")
        self.assertFalse(captured_entries["google_gemini_flagship"]["_resolved_stream"])
        rows = {r["id"]: r for r in summary["models"]}
        self.assertEqual(rows["deepseek_economy"]["proxy_mode"], "direct")
        self.assertEqual(rows["google_gemini_flagship"]["proxy_mode"], "proxy")

        # 验证 llm_client.chat_completion 在 proxy_url="" 时显式传入空 ProxyHandler({}) 绕过系统代理
        class _FakeResp:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"model": "deepseek-chat", "choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 10}}
                ).encode("utf-8")

        built_handlers = []

        class _FakeOpener:
            def open(self, req, timeout=120):
                return _FakeResp()

        def _fake_build_opener(*handlers):
            built_handlers.extend(handlers)
            return _FakeOpener()

        with patch.object(urllib.request, "build_opener", side_effect=_fake_build_opener):
            chat_completion(
                base_url="https://api.deepseek.com/v1",
                api_key="test-key",
                model="deepseek-chat",
                messages=[{"role": "user", "content": "hi"}],
                proxy_url="",
                stream=False,
            )
        self.assertEqual(len(built_handlers), 1)
        self.assertIsInstance(built_handlers[0], urllib.request.ProxyHandler)
        self.assertEqual(built_handlers[0].proxies, {})


    def test_public_example_04_pcb_layout_demo(self) -> None:
        import subprocess
        import xml.etree.ElementTree as ET

        from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout

        project = _REPO_ROOT / "examples" / "04_pcb_layout_demo"
        analysis = analyze_project(project)
        self.assertEqual(analysis["parse_warnings"], [])
        self.assertEqual(analysis["diagnostics"]["issues"], [])
        self.assertEqual(analysis["diagnostics"]["issue_count"], 0)
        self.assertEqual(analysis["unconnected_pin_count"], 0)
        self.assertIs(analysis["pcb_skipped"], False)
        consistency = analysis["pcb_consistency"]
        self.assertIs(consistency["checked"], True)
        self.assertEqual(consistency["matched_pins"], 28)
        self.assertEqual(consistency["mismatch_count"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("api", "cli"):
                with self.subTest(mode=mode):
                    out = Path(tmp) / mode
                    if mode == "api":
                        result = inspect_and_render_pcb_layout(project, out)
                    else:
                        result = json.loads(subprocess.check_output(
                            [sys.executable, "-m", "pinbridge_eda", "pcb-view",
                             str(project), "--out-dir", str(out), "--json"],
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                            encoding="utf-8",
                        ))
                    self.assertIs(result["has_pcb"], True)
                    self.assertEqual(result["issue_counts"], {
                        "total": 2, "overlap": 1, "silkscreen_on_pad": 1, "silkscreen_overlap": 0,
                    })
                    overlap, silk = result["issues"]
                    self.assertEqual(overlap["code"], "PCB_COMPONENT_OVERLAP_SUSPECT")
                    self.assertCountEqual(overlap["targets"], ["R2", "C3"])
                    self.assertEqual(silk["code"], "PCB_SILKSCREEN_ON_PAD")
                    self.assertEqual(silk["targets"], ["R3"])
                    self.assertEqual(silk["silk_samples"], ["R3"])
                    for name in ("pcb_overview.svg", "crop_1_overlap.svg", "crop_2_silk.svg"):
                        svg = ET.parse(out / name).getroot()
                        self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
                        self.assertTrue(any("stroke-dasharray" in e.attrib for e in svg.iter()))
                        self.assertRegex(" ".join(svg.itertext()), r"\d+(?:\.\d+)? mm\b")

    def test_llm_malformed_json_truncated_sse_and_code_fence_extraction(self) -> None:
        """蓝图 #11：非对象 JSON、空 choices、无 [DONE] 截断流统一抛 LlmClientError；围栏提取容忍嵌套反引号与拦截未闭合截断。"""
        import io as _io

        from pinbridge_eda.llm_client import LlmClientError, _extract_code_block

        class _BytesResp:
            def __init__(self, body: bytes, ctype: str = "application/json") -> None:
                self._body = body
                self.headers = {"Content-Type": ctype}
                self._lines = _io.BytesIO(body)

            def read(self) -> bytes:
                return self._body

            def readline(self) -> bytes:
                return self._lines.readline()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _Opener:
            def __init__(self, resp: _BytesResp) -> None:
                self._resp = resp

            def open(self, _req, timeout=120):
                return self._resp

        for bad_body in (b"[]", b"{}", b'{"choices": []}', b'{"choices":[{"finish_reason":"length","message":{"content":"half"}}]}'):
            with patch("pinbridge_eda.llm_client.urllib.request.build_opener", return_value=_Opener(_BytesResp(bad_body))):
                with self.assertRaises(LlmClientError):
                    chat_completion(
                        "https://api.openai.com/v1",
                        "sk-test-12345678",
                        "gpt-test",
                        [{"role": "user", "content": "hi"}],
                        retry_policy="none",
                    )

        # 缺失 [DONE] 且无 finish_reason="stop" 的中断 SSE 流
        trunc_sse = b'data: {"model":"m","choices":[{"delta":{"content":"int x;"}}]}\n'
        with patch(
            "pinbridge_eda.llm_client.urllib.request.build_opener",
            return_value=_Opener(_BytesResp(trunc_sse, "text/event-stream")),
        ):
            with self.assertRaises(LlmClientError):
                chat_completion(
                    "https://api.openai.com/v1",
                    "sk-test-12345678",
                    "gpt-test",
                    [{"role": "user", "content": "hi"}],
                    retry_policy="none",
                )

        # 代码块内注释含 ``` 且存在未闭合半截围栏时的提取行为
        nested_md = "说明：\n```c\n#ifndef H\n/* 示例 ``` */\n#define A 1\n#endif\n```"
        self.assertIn("#define A 1", _extract_code_block(nested_md))
        self.assertEqual(_extract_code_block("```c\n#ifndef UNCLOSED\n#define X 1"), "")

    def test_peripheral_driver_prompt_preserves_software_gpio_false(self) -> None:
        """蓝图 #12（Prompt 侧）：peripheral_driver 必须保留 software_gpio=False 并在 dedicated_non_gpio_pins 列出。"""
        from pinbridge_eda.llm_client import build_advanced_feature_prompt

        ex01 = _REPO_ROOT / "examples" / "01_normal_stm32_board"
        ana = analyze_project(ex01)
        msgs = build_advanced_feature_prompt("peripheral_driver", ana, board_pins_h=render_board_pins_h(ana))
        ctx_json = json.loads(msgs[1]["content"].split("`peripherals_summary`）：\n", 1)[1])
        self.assertTrue(ctx_json["dedicated_non_gpio_pins"], "应当识别出 NRST/BOOT0/SWD 等专用脚")
        all_grouped = [item for grp in ctx_json["peripherals_summary"].values() for item in grp]
        self.assertTrue(any(item.get("software_gpio") is False for item in all_grouped))

    def test_benchmark_static_only_not_counted_as_compiled_and_merge_blocks_mismatch(self) -> None:
        """蓝图 #13：无编译器时 static_only 不计入编译通过厂商数；--merge 拒绝跨工程混并；大写 SK-SP- 仍被拦截且脱敏密钥。"""
        config_path = _REPO_ROOT / "benchmarks" / "models_matrix.example.json"
        examples_root = _REPO_ROOT / "examples"
        ex01 = examples_root / "01_normal_stm32_board"
        ex03_v2 = examples_root / "03_revision_v1_v2" / "v2"
        valid_header = render_board_pins_h(analyze_project(ex01))

        def _mock_factory(entry):
            def _client(_messages):
                return {
                    "content": f"```c\n{valid_header}\n```",
                    "model": entry["model"],
                    "usage": {"total_tokens": 100},
                    "latency_ms": 10.0,
                }

            return _client

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1) 无编译器环境下，static_only 不计入 passed_vendor_count
            with patch("pinbridge_eda.verifier._detect_c_compiler", return_value=None):
                no_cc_summary = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=tmp_path / "no_cc",
                    provider_filter={"deepseek_economy"},
                    dry_run=False,
                    client_factory=_mock_factory,
                )
            self.assertTrue(no_cc_summary["models"][0]["c_syntax_ok"])
            self.assertFalse(no_cc_summary["models"][0]["compiler_checked"])
            self.assertEqual(no_cc_summary["passed_vendor_count"], 0)
            self.assertEqual(no_cc_summary["tier_summary"]["economy"]["compiled_ok"], 0)
            self.assertEqual(no_cc_summary["tier_summary"]["economy"]["static_only"], 1)

            # 2) 对不同工程启用 --merge 必须抛 ValueError 阻止混并
            with self.assertRaises(ValueError):
                run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=tmp_path / "no_cc",
                    project_path=ex03_v2,
                    provider_filter={"deepseek_economy"},
                    dry_run=True,
                    merge=True,
                )

            # 3) 大写 SK-SP- 仍触发合规拦截；异常场景不泄露密钥
            with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "  SK-SP-UPPERCASE-KEY  "}):
                upper_policy = run_benchmark.run_benchmark_suite(
                    config_path=config_path,
                    examples_root=examples_root,
                    out_dir=tmp_path / "upper_policy",
                    provider_filter={"aliyun_qwen_flagship"},
                    dry_run=False,
                )
            self.assertEqual(upper_policy["models"][0]["status"], "blocked_policy")

            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-secret-leak-check-9999"}):
                with patch("pinbridge_eda.llm_client.make_openai_client", side_effect=RuntimeError("boom sk-secret-leak-check-9999")):
                    err_sum = run_benchmark.run_benchmark_suite(
                        config_path=config_path,
                        examples_root=examples_root,
                        out_dir=tmp_path / "err_leak",
                        provider_filter={"deepseek_economy"},
                        dry_run=False,
                    )
            self.assertEqual(err_sum["models"][0]["status"], "error")
            self.assertNotIn("sk-secret-leak-check-9999", err_sum["models"][0]["error"])


if __name__ == "__main__":
    unittest.main()
