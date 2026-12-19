"""L4 确定性硬件引脚约束初筛单元测试（零盲猜、零误报）。"""

from __future__ import annotations

import unittest

from pinbridge_eda.firmware_gen import (
    build_verification_breakdown,
    render_bringup_test_c,
    render_markdown_report,
)
from pinbridge_eda.l4_pin_constraints import (
    detect_mcu_constraint_profile,
    evaluate_l4_pin_constraints,
    is_pin_input_only,
)


class TestL4PinConstraints(unittest.TestCase):
    def test_classic_esp32_input_only_blocks_led_output_in_bringup(self) -> None:
        """经典 ESP32 的 GPIO34 纯输入脚标为 LED 时必须报 error 且 bringup_test.c 禁输出驱动。"""
        mcu = {
            "designator": "U1",
            "name": "ESP32-WROOM-32E",
            "pins": [
                {
                    "pin_num": "6",
                    "pin_name": "GPIO34",
                    "net": "LED_STATUS",
                    "role": "LED",
                    "active_polarity": "ACTIVE_HIGH",
                    "software_gpio": True,
                }
            ],
        }
        self.assertTrue(is_pin_input_only(mcu["name"], "GPIO34"))
        l4 = evaluate_l4_pin_constraints(mcu)
        self.assertEqual(l4["profile_id"], "esp32_classic")
        self.assertEqual(l4["status"], "fail")
        self.assertEqual(len(l4["errors"]), 1)
        self.assertEqual(l4["errors"][0]["code"], "INPUT_ONLY_OUTPUT_FORBIDDEN")

        c_code = render_bringup_test_c({"mcu": mcu})
        self.assertIn("input-only pin cannot drive LED output", c_code)
        self.assertNotIn("pinbridge_gpio_init(PIN_LED_STATUS_NUM, 1)", c_code)

        report = render_markdown_report(
            {"project_name": "Esp32BadLed", "mcu": {**mcu, "connected_pins": 1, "total_pins": 38}},
            [],
            verify_res={"ok": True, "checked_pins": 1, "expected_signal_pins": 1, "signal_coverage": 1.0, "coverage_applicable": True},
            syntax_res={"ok": True, "compiler_checked": False, "compiler": None},
        )
        self.assertIn("硬件约束初筛 (L4)", report)
        self.assertIn("INPUT_ONLY_OUTPUT_FORBIDDEN", report)

    def test_esp32_s3_s31_p4_not_misclassified_as_classic_input_only(self) -> None:
        """ESP32-S3 / S31 / P4 不得误套经典 ESP32 的 GPIO34-39 纯输入限制。"""
        for chip in ("ESP32-S3-WROOM-1", "ESP32-S31", "ESP32-P4", "ESP32-C3"):
            prof = detect_mcu_constraint_profile(chip)
            self.assertEqual(prof["profile_id"], "generic_pin_name_only", chip)
            self.assertFalse(is_pin_input_only(chip, "GPIO34"), chip)
            res = evaluate_l4_pin_constraints(
                {
                    "designator": "U1",
                    "name": chip,
                    "pins": [{"pin_num": "10", "pin_name": "GPIO34", "net": "LED_OK", "role": "LED", "software_gpio": True}],
                }
            )
            self.assertEqual(res["errors"], [], chip)

    def test_classic_esp32_internal_flash_pin_warning(self) -> None:
        """经典 ESP32 的 GPIO6-11 连业务网络应报 warning，连 Flash/SPI_CLK 零误报。"""
        mcu = {
            "designator": "U1",
            "name": "ESP32-D0WDQ6",
            "pins": [
                {"pin_num": "20", "pin_name": "GPIO6", "net": "BUZZER_EN", "role": "GPIO", "software_gpio": True},
                {"pin_num": "21", "pin_name": "GPIO7", "net": "FLASH_SD0", "role": "SPI", "software_gpio": True},
            ],
        }
        l4 = evaluate_l4_pin_constraints(mcu)
        self.assertEqual(l4["status"], "manual_check")
        self.assertEqual(len(l4["warnings"]), 1)
        self.assertEqual(l4["warnings"][0]["code"], "INTERNAL_FLASH_PIN_CONFLICT")
        self.assertEqual(l4["warnings"][0]["pin_name"], "GPIO6")

    def test_stm32_pa13_repurposed_warns_but_swdio_is_clean(self) -> None:
        """STM32 的 PA13 改接 LED 报调试口占用提醒；接 SWDIO 保持零误报。"""
        bad = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [{"pin_num": "34", "pin_name": "PA13", "net": "LED_ERR", "role": "LED", "software_gpio": True}],
        }
        res_bad = evaluate_l4_pin_constraints(bad)
        self.assertEqual(res_bad["status"], "manual_check")
        self.assertTrue(any(w["code"] == "DEBUG_PIN_REPURPOSED" for w in res_bad["warnings"]))

        ok = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [{"pin_num": "34", "pin_name": "PA13/SWDIO", "net": "SWDIO", "role": "SWD", "software_gpio": False}],
        }
        res_ok = evaluate_l4_pin_constraints(ok)
        self.assertEqual(res_ok["status"], "pass")
        self.assertEqual(res_ok["warnings"], [])

    def test_stm32_backup_domain_pc13_led_warning(self) -> None:
        """STM32 备份域弱驱脚 PC13 标为 LED 时提示核查灌/拉电流。"""
        mcu = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [{"pin_num": "2", "pin_name": "PC13", "net": "LED_BOARD", "role": "LED", "software_gpio": True}],
        }
        l4 = evaluate_l4_pin_constraints(mcu)
        self.assertEqual(l4["status"], "manual_check")
        self.assertEqual(l4["warnings"][0]["code"], "WEAK_DRIVE_BACKUP_DOMAIN_PIN")

    def test_unknown_mcu_uses_generic_pin_name_only_and_breakdown_exposes_l4(self) -> None:
        """未知 MCU 诚实标 generic_pin_name_only，但仍能检出显式 SWDIO 被业务占用。"""
        mcu = {
            "designator": "U1",
            "name": "MY_CUSTOM_MCU_X9",
            "pins": [{"pin_num": "9", "pin_name": "P0_5/SWDIO", "net": "RELAY_CTRL", "role": "GPIO", "software_gpio": True}],
        }
        bd = build_verification_breakdown({"mcu": mcu})
        l4 = bd["hardware_constraints"]
        self.assertEqual(l4["profile_id"], "generic_pin_name_only")
        self.assertFalse(l4["datasheet_verified"])
        self.assertEqual(l4["status"], "manual_check")
        self.assertEqual(l4["warnings"][0]["code"], "DEBUG_PIN_REPURPOSED")


if __name__ == "__main__":
    unittest.main()
