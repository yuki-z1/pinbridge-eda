"""引脚映射确认表与工程外五元组持久化单元测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.firmware_gen import (
    build_verification_breakdown, generate_firmware_bundle, render_board_pins_h,
    render_bringup_test_c, summarize_bringup_topology,
)
from pinbridge_eda.verifier import check_c_syntax, verify_bringup_source_constraints, verify_generated_header
from pinbridge_eda.pin_overrides import (
    apply_pin_overrides_to_analysis,
    build_pin_review_rows,
    normalize_project_key,
    sanitize_override_entries,
)
from pinbridge_eda.web import storage

ROOT = Path(__file__).resolve().parent.parent


def _sample_analysis(
    *,
    mcu_des: str = "U1",
    footprint: str = "LQFP48",
    pin14_name: str = "PA4",
    pin14_net: str = "CTRL_LED",
) -> dict:
    return {
        "project_name": "OverrideDemo",
        "project_root": "/synthetic/override_demo",
        "mcu": {
            "designator": mcu_des,
            "name": "STM32F103C8T6",
            "footprint": footprint,
            "connected_pins": 3,
            "total_pins": 48,
            "pins": [
                {
                    "pin_num": "10",
                    "pin_name": "PA0",
                    "net": "KEY1",
                    "role": "BUTTON",
                    "active_polarity": "ACTIVE_LOW",
                    "software_gpio": True,
                    "peers": [{"designator": "SW1", "pin_num": "1", "name": "KEY"}],
                },
                {
                    "pin_num": "14",
                    "pin_name": pin14_name,
                    "net": pin14_net,
                    "role": "LED",
                    "active_polarity": "UNKNOWN",
                    "software_gpio": True,
                    "peers": [{"designator": "LED1", "pin_num": "1", "name": "LED"}],
                },
                {
                    "pin_num": "21",
                    "pin_name": "PB6",
                    "net": "I2C1_SCL",
                    "role": "I2C",
                    "active_polarity": "UNKNOWN",
                    "software_gpio": True,
                    "peers": [{"designator": "U2", "pin_num": "1", "name": "SENSOR"}],
                },
            ],
        },
    }


class TestPinOverrides(unittest.TestCase):
    def test_five_tuple_exact_match_and_revision_invalidation(self) -> None:
        """五元组完全匹配时复用确认记录；任一关键字段变更自动失效重提示。"""
        base = _sample_analysis()
        rec = sanitize_override_entries(
            base,
            [
                {
                    "pin_num": "14",
                    "role": "LED",
                    "active_polarity": "ACTIVE_LOW",
                    "exclude_bringup": False,
                    "confirmed": True,
                }
            ],
        )
        # 1) 完全匹配复用
        review = build_pin_review_rows(base, rec)
        row14 = next(r for r in review["rows"] if r["pin_num"] == "14")
        self.assertTrue(row14["user_overridden"])
        self.assertEqual(row14["review_status"], "user_confirmed")
        self.assertEqual(row14["active_polarity"], "ACTIVE_LOW")
        self.assertEqual(review["summary"]["unknown_polarity_count"], 0)
        self.assertEqual(review["summary"]["mux_review_count"], 1)

        patched, summary = apply_pin_overrides_to_analysis(base, rec)
        self.assertEqual(summary["applied_count"], 1)
        self.assertEqual(summary["stale_count"], 0)
        # 原 analysis 未被污染
        self.assertEqual(base["mcu"]["pins"][1]["active_polarity"], "UNKNOWN")
        # 确认后生成低有效驱动而非跳过
        c_code = render_bringup_test_c(patched)
        self.assertIn("pinbridge_gpio_write(PIN_CTRL_LED_NUM, 0);", c_code)
        self.assertNotIn("LED polarity unknown", c_code)

        # 2) 分别变更网络、封装、引脚名、MCU 位号 -> 均须失效且标 changed_reconfirm
        mutations = [
            _sample_analysis(pin14_net="CTRL_LED_V2"),
            _sample_analysis(footprint="QFN48"),
            _sample_analysis(pin14_name="PA5"),
            _sample_analysis(mcu_des="U9"),
        ]
        for mutated in mutations:
            m_review = build_pin_review_rows(mutated, rec)
            m_row = next(r for r in m_review["rows"] if r["pin_num"] == "14")
            self.assertFalse(m_row["user_overridden"])
            self.assertEqual(m_row["review_status"], "changed_reconfirm")
            self.assertIn("已变更", m_row["stale_reason_zh"])
            m_patched, m_sum = apply_pin_overrides_to_analysis(mutated, rec)
            self.assertEqual(m_sum["applied_count"], 0)
            self.assertEqual(m_sum["stale_count"], 1)
            self.assertEqual(m_patched["mcu"]["pins"][1]["active_polarity"], "UNKNOWN")

    def test_exclude_bringup_keeps_board_pins_verification_100_percent(self) -> None:
        """勾选排除自检引脚仅从 bringup_test.c 移除，不影响 board_pins.h 100% 校验。"""
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "out"
            pre_bundle = generate_firmware_bundle(ex01, out_dir)
            self.assertTrue(pre_bundle["ok"])
            btn_or_led = next(
                p for p in pre_bundle["analysis"]["mcu"]["pins"]
                if p.get("net") and p.get("role") in {"LED", "BUTTON"}
            )
            rec = sanitize_override_entries(
                pre_bundle["analysis"],
                [
                    {
                        "pin_num": btn_or_led["pin_num"],
                        "role": btn_or_led["role"],
                        "active_polarity": "ACTIVE_LOW",
                        "exclude_bringup": True,
                        "confirmed": True,
                    }
                ],
            )
            out_dir2 = tmp_dir / "out2"
            post_bundle = generate_firmware_bundle(ex01, out_dir2, pin_overrides=rec)
            self.assertTrue(post_bundle["ok"], post_bundle.get("verification"))
            self.assertEqual(post_bundle["verification"]["signal_coverage"], 1.0)
            self.assertEqual(post_bundle["pin_overrides_summary"]["excluded_count"], 1)
            bringup_c = (out_dir2 / "bringup_test.c").read_text(encoding="utf-8")
            self.assertIn("已按用户确认排除自检引脚", bringup_c)
            self.assertIn(f"{btn_or_led['pin_num']}/{btn_or_led['net']}", bringup_c)

    @staticmethod
    def _bus_analysis(nets, excluded):
        analysis = _sample_analysis()
        analysis["mcu"].update(name="Synthetic", footprint="", connected_pins=len(nets), total_pins=len(nets))
        analysis["mcu"]["pins"] = [
            {"pin_num": str(i), "pin_name": f"PA{i}", "net": net, "software_gpio": True,
             "role": "I2C" if net.startswith("I2C") else "SPI", "exclude_from_bringup": net in excluded}
            for i, net in enumerate(nets, 1)
        ]
        return analysis

    def test_llm_excluded_spi_commit_and_repair(self):
        analysis = self._bus_analysis(["SPI1_SCK", "SPI1_CS"], {"SPI1_CS"})
        bad = """#include "board_pins.h"
static int pinbridge_spi_probe(int cs_pin) { return -1; }
int main(void) { return pinbridge_spi_probe(PIN_SPI1_CS_NUM); }
"""
        good = '#include "board_pins.h"\nint main(void) { return 0; }'
        codes = ["EXCLUDED_PIN_USED", "EXCLUDED_BUS_PROBED"]
        result = verify_bringup_source_constraints(bad, analysis)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_codes"], codes)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pinbridge_eda.firmware_gen.analyze_project", return_value=analysis
        ):
            out = Path(tmp)
            source = out / "bringup_test.c"
            for retries, old in [(0, False), (0, True), (1, True)]:
                if old:
                    source.write_text("previous", encoding="utf8")
                prompts = []

                def client(messages):
                    prompts.append(messages[-1]["content"])
                    return {"content": "```c\n" + (bad if len(prompts) == 1 else good) + "\n```"}

                bundle = generate_firmware_bundle(
                    tmp, out, llm_client_fn=client, llm_targets=["bringup"], max_llm_retries=retries,
                )
                syntax = bundle["syntax_check"]
                rounds = json.loads((out / "llm_trace.json").read_text(encoding="utf8"))["source_rounds"]
                self.assertEqual([r["ok"] for r in rounds], [False, True] if retries else [False])
                self.assertFalse(rounds[0]["constraint_ok"])
                self.assertEqual(rounds[0]["errors"], rounds[0]["constraint_errors"])
                self.assertEqual(bundle["ok"], bool(retries), syntax)
                self.assertEqual(bundle["llm"]["source_ok"], bool(retries))
                self.assertEqual(syntax["ok"], bool(retries))
                if retries:
                    for code in codes:
                        self.assertIn(code, prompts[1])
                    self.assertIn(good, source.read_text(encoding="utf8"))
                else:
                    self.assertEqual(syntax["verification_level"], "failed")
                    self.assertEqual(syntax["constraint_check"]["error_codes"], codes)
                    self.assertEqual(syntax["errors"], syntax["constraint_check"]["errors"])
                    if old:
                        self.assertEqual(source.read_text(encoding="utf8"), "previous")
                        self.assertIn("上一次", bundle["guidance_zh"])
                    else:
                        self.assertFalse(source.exists())

    def test_source_bus_constraints(self):
        check = verify_bringup_source_constraints
        board = self._bus_analysis(["I2C1_SCL", "I2C1_SDA", "I2C2_SCL", "I2C2_SDA"], {"I2C1_SCL"})
        for arg in ('"I2C1"', '"I2C1_SCL"', 'PIN_I2C1_SDA_NET', '"I2C1_ALERT"'):
            result = check(f"pinbridge_i2c_probe({arg});", board)
            self.assertEqual(result["error_codes"], ["EXCLUDED_BUS_PROBED"])
        self.assertTrue(check('pinbridge_i2c_probe("I2C2_SCL");', board)["ok"])
        only = self._bus_analysis(["I2C1_SCL"], {"I2C1_SCL"})
        self.assertEqual(check("pinbridge_i2c_probe(bus);", only)["error_codes"], ["EXCLUDED_BUS_PROBED"])
        default = "pinbridge_spi_probe((int) (- 1U));"
        for nets, excluded, allowed in [
            (["SPI1_SCK"], set(), True),
            (["SPI1_SCK", "SPI1_CS"], {"SPI1_CS"}, False),
            (["SPI1_SCK", "SPI1_CS", "SPI2_SCK"], {"SPI1_CS"}, True),
            (["SPI1_SCK", "SPI1_CS", "SPI2_CS"], {"SPI1_CS"}, False),
        ]:
            analysis = self._bus_analysis(nets, excluded)
            self.assertEqual(check(default, analysis)["ok"], allowed)
            self.assertTrue(check(render_bringup_test_c(analysis), analysis)["ok"])
        mixed = self._bus_analysis(["SPI1_SCK", "SPI1_CS", "FLASH_CS"], {"SPI1_CS"})
        self.assertEqual(check("pinbridge_spi_probe(2u);", mixed)["error_codes"],
                         ["EXCLUDED_PIN_USED", "EXCLUDED_BUS_PROBED"])
        self.assertTrue(check("pinbridge_spi_probe(3);", mixed)["ok"])

    def test_template_commit_checks_constraints(self):
        analysis = self._bus_analysis(["SPI1_SCK", "SPI1_CS"], {"SPI1_CS"})
        bad = '#include "board_pins.h"\nint main(void) { return PIN_SPI1_CS_NUM; }'
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pinbridge_eda.firmware_gen.analyze_project", return_value=analysis
        ), patch("pinbridge_eda.firmware_gen.render_bringup_test_c", return_value=bad):
            result = generate_firmware_bundle(tmp, tmp)
            self.assertFalse(result["ok"])
            self.assertEqual(result["syntax_check"]["constraint_check"]["error_codes"], ["EXCLUDED_PIN_USED"])
            self.assertFalse((Path(tmp) / "bringup_test.c").exists())

    def test_multi_spi_shared_signal_blocks_only_own_cs(self):
        nets = ["SPI1_SCK", "SPI1_CS", "SPI2_SCK", "SPI2_CS"]
        cases = [
            ("SPI1_CS", "SPI1_CS", False, "EXCLUDED_BUS_PROBED"),
            ("SPI1_SCK", "SPI1_CS", False, "EXCLUDED_BUS_PROBED"),
            ("SPI1_SCK", "SPI2_CS", True, None),
        ]
        for excluded, target, allowed, expected_code in cases:
            with self.subTest(excluded=excluded, target=target):
                analysis = self._bus_analysis(nets, {excluded})
                call = f"pinbridge_spi_probe(PIN_{target}_NUM)"
                source = '#include "board_pins.h"\nextern int pinbridge_spi_probe(int);\nint main(void) { ' + call + '; return 0; }\n'
                with tempfile.TemporaryDirectory() as tmp, patch(
                    "pinbridge_eda.firmware_gen.analyze_project", return_value=analysis
                ):
                    bundle = generate_firmware_bundle(
                        tmp,
                        tmp,
                        llm_client_fn=lambda _msgs, s=source: {"content": "```c\n" + s + "```"},
                        llm_targets=["bringup"],
                        max_llm_retries=0,
                    )
                    constraint = bundle["syntax_check"]["constraint_check"]
                    out_file = Path(tmp) / "bringup_test.c"
                    written = out_file.exists() and call in out_file.read_text(encoding="utf-8")
                    self.assertEqual((constraint["ok"], bundle["ok"], written), (allowed, allowed, allowed))
                    if expected_code:
                        self.assertIn(expected_code, constraint["error_codes"])

    def test_excluded_bus_pins_keep_header_and_compile(self):
        excluded = {"SPI1_CS", "I2C1_SCL", "I2C1_SDA"}
        analysis = self._bus_analysis(["SPI1_SCK", *sorted(excluded)], excluded)
        header = render_board_pins_h(analysis)
        source = render_bringup_test_c(analysis)
        result = verify_generated_header(header, analysis["mcu"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["signal_coverage"], 1.0)
        for net in excluded:
            self.assertIn(f"PIN_{net}_NUM", header)
            self.assertIn(net, source)
        self.assertNotIn("pinbridge_i2c_probe", source)
        self.assertNotIn("pinbridge_spi_probe", source)
        self.assertIn("全部片选脚已被用户排除自检，禁止回退默认探测", source)
        mode = build_verification_breakdown(analysis)["bringup_mode_summary"]
        for kind in ("I2C", "SPI"):
            self.assertIn(f"已按用户排除规则跳过全部 {kind} 总线探测", str(mode["skipped_stages"]))
        with tempfile.TemporaryDirectory() as tmp:
            h, c = Path(tmp) / "board_pins.h", Path(tmp) / "bringup_test.c"
            h.write_text(header, encoding="utf8")
            c.write_text(source, encoding="utf8")
            syntax = check_c_syntax(h, c)
            self.assertEqual(syntax["errors"], [], syntax)
            if syntax["compiler"]:
                self.assertTrue(syntax["compiler_checked"])

    def test_i2c_exclusion_is_per_bus(self):
        nets = ["I2C1_SCL", "I2C1_SDA", "I2C2_SCL", "I2C2_SDA"]
        nets.append("I2C1_ALERT")
        for net in ("I2C1_SCL", "I2C1_SDA", "I2C1_ALERT"):
            analysis = self._bus_analysis(nets, {net})
            summary = summarize_bringup_topology(analysis)
            self.assertEqual(summary["skipped_i2c_buses"][0]["excluded_nets"], [net])
            self.assertEqual(summary["generated_test_count"], 1)
            source = render_bringup_test_c(analysis)
            self.assertNotIn('pinbridge_i2c_probe("I2C1', source)
            self.assertIn('pinbridge_i2c_probe("I2C2_SCL")', source)

    def test_spi_shared_signals_orphan_cs_and_no_fallback(self):
        nets = ["SPI1_SCK", "SPI1_MOSI", "SPI1_MISO", "SPI1_CS", "FLASH_CS"]
        for excluded in ({"FLASH_CS"}, {"SPI1_CS"}, set(nets[3:]), *({n} for n in nets[:3])):
            with self.subTest(excluded=excluded):
                analysis = self._bus_analysis(nets, excluded)
                source = render_bringup_test_c(analysis)
                summary = summarize_bringup_topology(analysis)
                active = set(nets[3:]) - excluded if excluded.isdisjoint(nets[:3]) else set()
                self.assertEqual(summary["generated_test_count"], len(active))
                self.assertEqual(bool(summary["skipped_spi_buses"]), not active)
                self.assertNotIn("pinbridge_spi_probe(-1)", source)
                for net in nets[3:]:
                    self.assertEqual(f"pinbridge_spi_probe(PIN_{net}_NUM)" in source, net in active)
        analysis = self._bus_analysis(nets, {"FLASH_CS"})
        analysis["mcu"]["pins"][3]["software_gpio"] = False
        self.assertNotIn("pinbridge_spi_probe", render_bringup_test_c(analysis))
        other = self._bus_analysis(nets + ["SPI1_AUX"], {"SPI1_AUX"})
        self.assertNotIn("pinbridge_spi_probe", render_bringup_test_c(other))
        no_cs = self._bus_analysis(nets[:3], set())
        self.assertIn("pinbridge_spi_probe(-1)", render_bringup_test_c(no_cs))

    def test_saved_overrides_reach_prompt_builders_web_and_cli(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import Mock
        from pinbridge_eda import cli, llm_client
        from pinbridge_eda.web import service

        project = str(ROOT / "examples" / "01_normal_stm32_board")
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"PINBRIDGE_HOME": home}):
            base = service.analyze_project(project)
            pin = next(p for p in base["mcu"]["pins"] if p["role"] in {"LED", "BUTTON"} and p.get("net"))
            service.save_project_pin_overrides(project, entries=[{
                "pin_num": pin["pin_num"], "role": pin["role"], "active_polarity": "ACTIVE_LOW",
                "confirmed": True, "exclude_bringup": True,
            }])
            record = storage.load_pin_overrides(normalize_project_key(base["project_root"]))
            analysis, _ = apply_pin_overrides_to_analysis(base, record)
            header = render_board_pins_h(analysis)
            source = render_bringup_test_c(analysis)

            def check(messages):
                user = messages[1]["content"]
                self.assertIn('"user_confirmed": true', user)
                self.assertIn('"exclude_from_bringup": true', user)
                self.assertIn('"active_polarity": "ACTIVE_LOW"', user)

            bringup = llm_client.build_bringup_source_prompt(analysis, header)
            self.assertIn("禁止回退默认探测", bringup[0]["content"])
            self.assertIn("MANUAL_CHECK", bringup[0]["content"])
            check(bringup)
            check(llm_client.build_engineering_report_prompt(analysis, [], {}, {}))
            check(llm_client.build_advanced_feature_prompt("peripheral_driver", analysis, board_pins_h=header))
            store = {"active": {"id": "mock"}, "configured": [{"id": "mock", "name": "mock"}]}
            client = Mock(return_value={"content": source})
            with patch.object(service, "load_models_store", return_value=store), patch.object(
                service, "make_openai_client", return_value=client
            ):
                self.assertTrue(service.run_advanced_feature(project, "peripheral_driver")["ok"])
                check(client.call_args.args[0])
            args = cli.build_parser().parse_args([
                "generate", project, "--out", str(Path(home) / "out"), "--provider", "mock", "--json",
            ])
            client = Mock(return_value={"content": header})
            with patch.object(cli, "make_openai_client", return_value=client), redirect_stdout(io.StringIO()):
                self.assertEqual(cli._cmd_generate(args), 0)
            header_call, = client.call_args_list
            compact = header_call.args[0][1]["content"]
            self.assertIn('"user_confirmed": true', compact)
            self.assertIn('"software_gpio": true', compact)
            generated = (Path(home) / "out" / "bringup_test.c").read_text(encoding="utf8")
            self.assertIn(f"{pin['pin_num']}/{pin['net']}", generated)
            self.assertIn("已按用户确认排除自检引脚", generated)

    def test_storage_isolated_outside_project_dir(self) -> None:
        """持久化记录仅写入 PINBRIDGE_HOME 缓存目录，不污染原工程。"""
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as proj:
            with patch.dict(os.environ, {"PINBRIDGE_HOME": home}):
                key = normalize_project_key(proj)
                storage.save_pin_overrides(key, {"entries": {"14": {"pin_num": "14"}}})
                loaded = storage.load_pin_overrides(key)
                self.assertIsNotNone(loaded)
                self.assertIn("14", loaded["entries"])
                self.assertEqual(list(Path(proj).iterdir()), [])
                self.assertTrue((Path(home) / "pin_overrides.json").is_file())
                storage.clear_pin_overrides(key)
                self.assertIsNone(storage.load_pin_overrides(key))

    def test_exclude_all_gpio_hides_stage_and_subdir_key_matches(self) -> None:
        """排除全部 LED/BUTTON 后 stages 不再误报 gpio_and_keys；传入子目录时仍命中同一份记录。"""
        import shutil
        from pinbridge_eda.web import service

        # 1) 排除全部 LED/BUTTON 后 stages 与 bringup_mode_summary 一致跳过 gpio_and_keys
        base = _sample_analysis()
        rec_all = sanitize_override_entries(
            base,
            [
                {"pin_num": "10", "role": "BUTTON", "active_polarity": "ACTIVE_LOW", "exclude_bringup": True, "confirmed": True},
                {"pin_num": "14", "role": "LED", "active_polarity": "ACTIVE_LOW", "exclude_bringup": True, "confirmed": True},
            ],
        )
        patched, _ = apply_pin_overrides_to_analysis(base, rec_all)
        summary = summarize_bringup_topology(patched)
        self.assertNotIn("gpio_and_keys", summary["stages"])
        bd = build_verification_breakdown(patched, bringup_summary=summary)
        self.assertNotIn("gpio_and_keys", bd["bringup_mode_summary"]["enabled_stages"])

        # 2) 传入工程子目录调用 analyze / save / generate 命中同一持久化键
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as proj_tmp:
            proj_copy = Path(proj_tmp) / "ex01_copy"
            shutil.copytree(ex01, proj_copy)
            sub_dir = next(p for p in proj_copy.iterdir() if p.is_dir())
            with patch.dict(os.environ, {"PINBRIDGE_HOME": home}):
                ares = service.run_analyze(str(sub_dir))
                target_row = next(r for r in ares["pin_review"]["rows"] if r["role"] in {"LED", "BUTTON"})
                service.save_project_pin_overrides(
                    str(sub_dir),
                    entries=[
                        {
                            "pin_num": target_row["pin_num"],
                            "role": target_row["role"],
                            "active_polarity": "ACTIVE_LOW",
                            "exclude_bringup": True,
                            "confirmed": True,
                        }
                    ],
                )
                gres = service.run_generate(str(sub_dir))
                self.assertTrue(gres["ok"])
                self.assertEqual(gres["pin_overrides_summary"]["excluded_count"], 1)


if __name__ == "__main__":
    unittest.main()
