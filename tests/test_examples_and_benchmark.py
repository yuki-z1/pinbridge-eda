"""针对公开 examples/ 样例集与 benchmarks/ 分层跑分脚本的端到端验收测试。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.diff_engine import diff_projects
from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_board_pins_h
from pinbridge_eda.topology_engine import analyze_project

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BENCH_DIR = _REPO_ROOT / "benchmarks"
if str(_BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCH_DIR))

import run_benchmark  # noqa: E402


class TestExamplesAndBenchmark(unittest.TestCase):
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

            trace_file = Path(rows["deepseek_economy"]["trace_file"])
            self.assertTrue(trace_file.is_file())
            trace_data = json.loads(trace_file.read_text(encoding="utf-8"))
            self.assertEqual(len(trace_data["trace"]["rounds"]), 2)
            self.assertIsNotNone(trace_data["trace"]["rounds"][0]["feedback_sent"])

            report_md = (live_out / "benchmark_report.md").read_text(encoding="utf-8")
            self.assertIn("MiniMax-M4", report_md)
            self.assertIn("deepseek-chat", report_md)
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


if __name__ == "__main__":
    unittest.main()
