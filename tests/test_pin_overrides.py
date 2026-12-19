"""引脚映射确认表与工程外五元组持久化单元测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_bringup_test_c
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
        from pinbridge_eda.firmware_gen import build_verification_breakdown, summarize_bringup_topology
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
