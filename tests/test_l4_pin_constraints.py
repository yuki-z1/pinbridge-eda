"""L4 确定性硬件引脚约束初筛单元测试（声明式家族规则表、零盲猜、零误报）。"""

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
    def _assert_finding_metadata(self, item: dict[str, str], expected_severity: str, expected_basis: str) -> None:
        self.assertTrue(item.get("rule_id"), item)
        self.assertEqual(item.get("severity"), expected_severity, item)
        self.assertEqual(item.get("basis"), expected_basis, item)
        self.assertTrue(item.get("code"), item)
        self.assertTrue(item.get("message_zh"), item)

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
        self._assert_finding_metadata(l4["errors"][0], "error", "family_deterministic")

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

    def test_esp32_subfamilies_distinguished_and_not_input_only(self) -> None:
        """ESP32-S3 / C3 / C6 / P4 独立识别且绝不误套经典 ESP32 的 GPIO34-39/6-11 规则；S31 回退通用。"""
        expected = {
            "ESP32-S3-WROOM-1": "esp32_s3",
            "ESP32-S3": "esp32_s3",
            "ESP32-C3": "esp32_c3",
            "ESP32-C6-MINI-1": "esp32_c6",
            "ESP32-P4": "esp32_p4",
            "ESP32-S31": "generic_pin_name_only",
        }
        for chip, expected_profile in expected.items():
            prof = detect_mcu_constraint_profile(chip)
            self.assertEqual(prof["profile_id"], expected_profile, chip)
            self.assertFalse(is_pin_input_only(chip, "GPIO34"), chip)
            self.assertFalse(is_pin_input_only(chip, "GPIO35"), chip)
            res = evaluate_l4_pin_constraints(
                {
                    "designator": "U1",
                    "name": chip,
                    "pins": [
                        {"pin_num": "10", "pin_name": "GPIO35", "net": "LED_OK", "role": "LED", "software_gpio": True},
                        {"pin_num": "11", "pin_name": "GPIO7", "net": "BUZZER_EN", "role": "GPIO", "software_gpio": True},
                    ],
                }
            )
            self.assertEqual(res["errors"], [], chip)
            # 非经典 ESP32 不得误报片内 Flash 冲突
            self.assertFalse(any(w["code"] == "INTERNAL_FLASH_PIN_CONFLICT" for w in res["warnings"]), (chip, res))

        # ESP32-S3 的 GPIO35 允许输出且零告警；GPIO0/45/19 触发对应提醒
        s3_clean = evaluate_l4_pin_constraints(
            {
                "designator": "U1",
                "name": "ESP32-S3-WROOM-1",
                "pins": [{"pin_num": "10", "pin_name": "GPIO35", "net": "LED_OK", "role": "LED", "software_gpio": True}],
            }
        )
        self.assertEqual(s3_clean["status"], "pass")
        self.assertEqual(s3_clean["warnings"], [])

        s3_warn = evaluate_l4_pin_constraints(
            {
                "designator": "U1",
                "name": "ESP32-S3R8",
                "pins": [
                    {"pin_num": "1", "pin_name": "GPIO0", "net": "KEY_BOOT", "role": "BUTTON", "software_gpio": True},
                    {"pin_num": "2", "pin_name": "GPIO45", "net": "LED_A", "role": "LED", "software_gpio": True},
                    {"pin_num": "3", "pin_name": "GPIO19", "net": "RELAY_CTRL", "role": "GPIO", "software_gpio": True},
                    {"pin_num": "4", "pin_name": "GPIO20", "net": "USB_DP", "role": "USB", "software_gpio": False},
                ],
            }
        )
        self.assertEqual(len(s3_warn["warnings"]), 3, s3_warn)
        codes = [w["code"] for w in s3_warn["warnings"]]
        self.assertEqual(codes.count("STRAPPING_PIN_BOOT_SENSITIVE"), 2)
        self.assertEqual(codes.count("USB_JTAG_PIN_REPURPOSED"), 1)
        for w in s3_warn["warnings"]:
            self._assert_finding_metadata(w, "warning", "family_deterministic")

        # C3 / C6 / P4 各自 Strapping 与 USB-JTAG 正例
        for chip, strap_pin, usb_pin in (
            ("ESP32-C3", "GPIO9", "GPIO18"),
            ("ESP32-C6", "GPIO8", "GPIO12"),
            ("ESP32-P4", "GPIO36", "GPIO24"),
        ):
            r = evaluate_l4_pin_constraints(
                {
                    "designator": "U1",
                    "name": chip,
                    "pins": [
                        {"pin_num": "1", "pin_name": strap_pin, "net": "SIG_A", "role": "GPIO", "software_gpio": True},
                        {"pin_num": "2", "pin_name": usb_pin, "net": "SIG_B", "role": "GPIO", "software_gpio": True},
                    ],
                }
            )
            self.assertEqual(r["errors"], [], chip)
            self.assertEqual({w["code"] for w in r["warnings"]}, {"STRAPPING_PIN_BOOT_SENSITIVE", "USB_JTAG_PIN_REPURPOSED"}, chip)

    def test_classic_esp32_internal_flash_and_strapping_warnings(self) -> None:
        """经典 ESP32 的 GPIO6-11 连业务网络报 Flash 冲突，GPIO0/12 连业务脚报 Strapping 提醒。"""
        mcu = {
            "designator": "U1",
            "name": "ESP32-D0WDQ6",
            "pins": [
                {"pin_num": "20", "pin_name": "GPIO6", "net": "BUZZER_EN", "role": "GPIO", "software_gpio": True},
                {"pin_num": "21", "pin_name": "GPIO7", "net": "FLASH_SD0", "role": "SPI", "software_gpio": True},
                {"pin_num": "22", "pin_name": "GPIO12", "net": "LCD_DC", "role": "GPIO", "software_gpio": True},
            ],
        }
        l4 = evaluate_l4_pin_constraints(mcu)
        self.assertEqual(l4["status"], "manual_check")
        self.assertEqual([w["code"] for w in l4["warnings"]], ["INTERNAL_FLASH_PIN_CONFLICT", "STRAPPING_PIN_BOOT_SENSITIVE"])
        for w in l4["warnings"]:
            self._assert_finding_metadata(w, "warning", "family_deterministic")

    def test_stm32_swd_jtag_backup_boot0_and_dedicated_pins(self) -> None:
        """STM32 覆盖 PA13/14、PB3/4 默认 JTAG、PC13-15 弱驱、BOOT0 复用与纯专用 NRST/OSC 保护。"""
        bad = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [
                {"pin_num": "34", "pin_name": "PA13", "net": "LED_ERR", "role": "LED", "software_gpio": True},
                {"pin_num": "39", "pin_name": "PB3", "net": "SPI_SCK", "role": "SPI", "software_gpio": True},
                {"pin_num": "2", "pin_name": "PC13", "net": "LED_BOARD", "role": "LED", "software_gpio": True},
                {"pin_num": "44", "pin_name": "BOOT0", "net": "KEY_MODE", "role": "BUTTON", "software_gpio": True},
                {"pin_num": "7", "pin_name": "NRST", "net": "LED_RST", "role": "LED", "software_gpio": True},
            ],
        }
        res_bad = evaluate_l4_pin_constraints(bad)
        self.assertEqual(res_bad["status"], "fail")
        self.assertEqual([e["code"] for e in res_bad["errors"]], ["DEDICATED_PIN_MISCLASSIFIED_GPIO"])
        self._assert_finding_metadata(res_bad["errors"][0], "error", "family_deterministic")
        self.assertEqual(
            {w["code"] for w in res_bad["warnings"]},
            {"DEBUG_PIN_REPURPOSED", "JTAG_DEFAULT_PIN_REMAP_REQUIRED", "WEAK_DRIVE_BACKUP_DOMAIN_PIN", "BOOT_PIN_REPURPOSED"},
        )

        # 正常接线与带 GPIO 端口复用的 PF0-OSC_IN 零误报
        ok = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [
                {"pin_num": "34", "pin_name": "PA13/SWDIO", "net": "SWDIO", "role": "SWD", "software_gpio": False},
                {"pin_num": "44", "pin_name": "BOOT0", "net": "BOOT0", "role": "RESET_BOOT", "software_gpio": False},
                {"pin_num": "7", "pin_name": "NRST", "net": "NRST", "role": "RESET_BOOT", "software_gpio": False},
                {"pin_num": "5", "pin_name": "PF0-OSC_IN", "net": "LED_STATUS", "role": "LED", "software_gpio": True},
            ],
        }
        res_ok = evaluate_l4_pin_constraints(ok)
        self.assertEqual(res_ok["status"], "pass")
        self.assertEqual(res_ok["errors"], [])
        self.assertEqual(res_ok["warnings"], [])

    def test_ch32v_distinguishes_v003_swio_from_v203(self) -> None:
        """CH32V003 PD1 复用报 SWIO 高危提醒；接 SWIO 网络不误报；CH32V203 PD1 不误报。"""
        v003 = {
            "designator": "U1",
            "name": "CH32V003F4P6",
            "pins": [
                {"pin_num": "18", "pin_name": "PD1/SWIO", "net": "LED_STATUS", "role": "LED", "software_gpio": True},
            ],
        }
        r003 = evaluate_l4_pin_constraints(v003)
        self.assertEqual(r003["profile_id"], "ch32v")
        self.assertEqual(len(r003["warnings"]), 1, r003)
        self.assertEqual(r003["warnings"][0]["code"], "CH32V003_SWIO_LOCKOUT_RISK")
        self.assertEqual(r003["warnings"][0]["rule_id"], "L4_CH32V003_PD1_SWIO_HIGH_RISK")
        self._assert_finding_metadata(r003["warnings"][0], "warning", "family_deterministic")

        v003_led_dbg = {
            "designator": "U1",
            "name": "CH32V003F4P6",
            "pins": [
                {"pin_num": "18", "pin_name": "PD1/SWIO", "net": "LED_DBG", "role": "LED", "software_gpio": True},
            ],
        }
        r003_ld = evaluate_l4_pin_constraints(v003_led_dbg)
        self.assertEqual([w["code"] for w in r003_ld["warnings"]], ["CH32V003_SWIO_LOCKOUT_RISK"])

        stm_led_dbg = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "pins": [
                {"pin_num": "34", "pin_name": "PA13", "net": "LED_DBG", "role": "LED", "software_gpio": True},
            ],
        }
        rstm_ld = evaluate_l4_pin_constraints(stm_led_dbg)
        self.assertEqual([w["code"] for w in rstm_ld["warnings"]], ["DEBUG_PIN_REPURPOSED"])

        v003_clean = {
            "designator": "U1",
            "name": "CH32V003F4P6",
            "pins": [
                {"pin_num": "18", "pin_name": "PD1/SWIO", "net": "SWIO", "role": "SWD", "software_gpio": False},
            ],
        }
        r003_clean = evaluate_l4_pin_constraints(v003_clean)
        self.assertEqual(r003_clean["warnings"], [], r003_clean)

        v203 = {
            "designator": "U1",
            "name": "CH32V203C8T6",
            "pins": [
                {"pin_num": "5", "pin_name": "PD1", "net": "USER_IO", "role": "GPIO", "software_gpio": True},
                {"pin_num": "34", "pin_name": "PA13", "net": "LED_RUN", "role": "LED", "software_gpio": True},
                {"pin_num": "44", "pin_name": "BOOT0", "net": "SIG_X", "role": "GPIO", "software_gpio": True},
            ],
        }
        r203 = evaluate_l4_pin_constraints(v203)
        self.assertEqual(r203["profile_id"], "ch32v")
        self.assertFalse(any(w["code"] == "CH32V003_SWIO_LOCKOUT_RISK" for w in r203["warnings"]))
        self.assertEqual({w["code"] for w in r203["warnings"]}, {"DEBUG_PIN_REPURPOSED", "BOOT_PIN_REPURPOSED"})

    def test_rp2040_stc89_and_nrf52_rules(self) -> None:
        """覆盖 RP2040 QSPI/ADC、STC89C52 P0/专用控制脚、nRF52 NFC/P0.18 规则。"""
        rp = evaluate_l4_pin_constraints(
            {
                "designator": "U1",
                "name": "RP2040",
                "pins": [
                    {"pin_num": "52", "pin_name": "QSPI_SCLK", "net": "BUZZER", "role": "GPIO", "software_gpio": True},
                    {"pin_num": "38", "pin_name": "GPIO26", "net": "KEY_1", "role": "BUTTON", "software_gpio": True},
                    {"pin_num": "53", "pin_name": "QSPI_SD0", "net": "FLASH_D0", "role": "SPI", "software_gpio": False},
                ],
            }
        )
        self.assertEqual(rp["profile_id"], "rp2040_rp2350")
        self.assertEqual([e["code"] for e in rp["errors"]], ["QSPI_XIP_FLASH_PIN_PROTECTED"])
        self.assertEqual([w["code"] for w in rp["warnings"]], ["ADC_CAPABLE_PIN_NOTICE"])

        stc = evaluate_l4_pin_constraints(
            {
                "designator": "U1",
                "name": "STC89C52RC-40I-PDIP40",
                "pins": [
                    {"pin_num": "39", "pin_name": "P0.0", "net": "SEG_A", "role": "GPIO", "software_gpio": True},
                    {"pin_num": "30", "pin_name": "ALE/PROG", "net": "LED_ALE", "role": "LED", "software_gpio": True},
                ],
            }
        )
        self.assertEqual(stc["profile_id"], "stc89c52_8051")
        self.assertEqual([e["code"] for e in stc["errors"]], ["DEDICATED_8051_CTRL_PIN_PROTECTED"])
        self.assertEqual([w["code"] for w in stc["warnings"]], ["P0_OPEN_DRAIN_PULLUP_REQUIRED"])

        nrf = evaluate_l4_pin_constraints(
            {
                "designator": "U1",
                "name": "nRF52840",
                "pins": [
                    {"pin_num": "1", "pin_name": "P0.09", "net": "LED_BLE", "role": "LED", "software_gpio": True},
                    {"pin_num": "2", "pin_name": "P0.10", "net": "NFC2", "role": "RF", "software_gpio": False},
                    {"pin_num": "3", "pin_name": "P0.18", "net": "KEY_FN", "role": "BUTTON", "software_gpio": True},
                ],
            }
        )
        self.assertEqual(nrf["profile_id"], "nrf52")
        self.assertEqual(nrf["errors"], [])
        self.assertEqual({w["code"] for w in nrf["warnings"]}, {"NRF52_NFC_PINS_DEFAULT_MUX", "NRF52_RESET_PIN_MUX_NOTICE"})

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
        self._assert_finding_metadata(l4["warnings"][0], "warning", "pin_name_heuristic")

    def test_esp_wroom_s0wd_spi_dc_and_swio_rules(self) -> None:
        """验证 ESP-WROOM-32/ESP32-S0WD 识别、SPI_DC 不误吞 Flash 提示与 PA13/SWIO 零误报。"""
        self.assertEqual(detect_mcu_constraint_profile("ESP-WROOM-32")["profile_id"], "esp32_classic")
        self.assertEqual(detect_mcu_constraint_profile("ESP32-S0WD")["profile_id"], "esp32_classic")
        self.assertEqual(detect_mcu_constraint_profile("ESP32-S3")["profile_id"], "esp32_s3")

        esp_mcu = {
            "designator": "U1",
            "name": "ESP-WROOM-32",
            "pins": [
                {"pin_num": "20", "pin_name": "GPIO6", "net": "SPI_DC", "role": "SPI", "software_gpio": True},
                {"pin_num": "21", "pin_name": "GPIO7", "net": "SPI_DISP", "role": "SPI", "software_gpio": True},
            ],
        }
        esp_l4 = evaluate_l4_pin_constraints(esp_mcu)
        self.assertEqual(len(esp_l4["warnings"]), 2, esp_l4)
        self.assertTrue(all(w["code"] == "INTERNAL_FLASH_PIN_CONFLICT" for w in esp_l4["warnings"]))

        stm_mcu = {
            "designator": "U2",
            "name": "STM32F 103C8T6",
            "pins": [
                {"pin_num": "34", "pin_name": "PA13", "net": "SWIO", "role": "GPIO", "software_gpio": True},
            ],
        }
        stm_l4 = evaluate_l4_pin_constraints(stm_mcu)
        self.assertEqual(stm_l4["warnings"], [], stm_l4)


class TestElectricalReview(unittest.TestCase):
    def check_pin(self, chip, name, net="SIG", role="GPIO", hints=(), **fields):
        pin = {"pin_name": name, "net": net, "role": role, "drive_hints": hints, **fields}
        return evaluate_l4_pin_constraints({"name": chip, "pins": [pin]})

    def test_pull_conflicts_even_on_reset_boot(self):
        for chip, name, pull, family in (
            ("ESP32", "IO12", "external_pullup:3V3", "CLASSIC"),
            ("ESP32-S3", "GPIO45", "external_pullup:3V3", "S3"),
            ("ESP32-C3", "GPIO09", "external_pulldown", "C3"),
            ("ESP32-C6", "GPIO9/ALT", "external_pulldown", "C6"),
            ("ESP32-P4", "IO35", "external_pulldown", "P4"),
        ):
            with self.subTest(chip=chip):
                result = self.check_pin(chip, name, "BOOT", "RESET_BOOT", [pull])
                warning, = result["warnings"]
                self.assertEqual(warning["rule_id"], f"L4_ESP32_{family}_STRAPPING_PULL_CONFLICT")
                self.assertEqual(warning["severity"], "warning")
                self.assertIn("相反", warning["message_zh"])

    def test_strap_alias_is_family_specific(self):
        classic = self.check_pin("ESP32", "MTDI", hints=["external_pullup:3V3"])
        c6 = self.check_pin("ESP32-C6", "MTDI", hints=["external_pullup:3V3"])
        self.assertTrue(classic["warnings"][0]["rule_id"].endswith("_PULL_CONFLICT"))
        self.assertIn("浮空", c6["warnings"][0]["message_zh"])
        self.assertEqual(self.check_pin("ESP32-S3", "MTDI")["status"], "pass")

    def test_classic_gpio5_and_matching_pull(self):
        result = self.check_pin("ESP32", "GPIO5", role="SPI", hints=["external_pullup:3V3"])
        self.assertEqual(result["warnings"][0]["rule_id"], "L4_ESP32_CLASSIC_STRAPPING_PERIPHERAL_DRIVE")
        self.assertEqual(self.check_pin("ESP32-S3", "GPIO5")["status"], "pass")

    def test_peripheral_and_bias_conflict_coalesce(self):
        result = self.check_pin("ESP32", "GPIO0", role="LED", hints=["external_pulldown"])
        warning, = result["warnings"]
        self.assertIn("外设驱动", warning["message_zh"])
        self.assertIn("弱上拉", warning["message_zh"])

    def test_output_peer_drives_generic_net(self):
        result = self.check_pin("ESP32-C6", "GPIO8", peers=[{"pin_name": "DOUT"}])
        self.assertTrue(result["warnings"][0]["rule_id"].endswith("_PERIPHERAL_DRIVE"))

    def test_floating_straps_do_not_assume_bias(self):
        for chip, name in (("ESP32-S3", "IO3"), ("ESP32-C3", "IO2"), ("ESP32-C6", "IO15"), ("ESP32-P4", "IO34")):
            warning, = self.check_pin(chip, name, hints=["external_pullup:3V3"])["warnings"]
            self.assertIn("浮空", warning["message_zh"])
            self.assertTrue(warning["rule_id"].endswith("_STRAPPING"))

    def test_internal_bias_request_is_not_external(self):
        result = self.check_pin("ESP32-S3", "IO0", role="RESET_BOOT", hints=["needs_internal_pulldown"])
        self.assertEqual(result["status"], "pass")

    def test_stm32_i2c_5v_review(self):
        for rail in ("+5V", "5V0", "VCC5V", "5.0V", "USB_5V"):
            result = self.check_pin("STM32", "PB6", "I2C1_SCL", "I2C",
                                    ["open_drain", "external_pullup:3V3", f"external_pullup:{rail}"])
            self.assertEqual(result["status"], "manual_check", rail)
            warning, = result["warnings"]
            self.assertEqual(warning["rule_id"], "L4_STM32_I2C_5V_PULLUP")
            for term in ("FT", "5V", "开漏", "人工核查"):
                self.assertIn(term, warning["message_zh"])

    def test_ch32v_i2c_and_other_io(self):
        for net, bus in (("SDA", "I2C"), ("INT", "IO")):
            warning, = self.check_pin("CH32V203", "PB7", net, hints=["external_pullup:5v"])["warnings"]
            self.assertEqual(warning["rule_id"], f"L4_CH32V_{bus}_5V_PULLUP")

    def test_unrelated_rails_and_missing_pullups(self):
        for rail in ("15V", "3V3", "2.5V", "-5V", "5V6", "VCC", "1V5"):
            hints = ["missing_external_pullup", f"external_pullup:{rail}"]
            self.assertEqual(self.check_pin("STM32", "PB7", "SDA", "I2C", hints)["status"], "pass", rail)

    def test_usb_gpio_blocked(self):
        for net in ("USB_D+", "USB_D-", "D+", "D-", "USB_DP", "USB_OTG_FS_DM"):
            error, = self.check_pin("STM32", "PA11", net, software_gpio=True)["errors"]
            self.assertEqual(error["rule_id"], "L4_USB_DATA_GPIO_PROTECTED")
            self.assertEqual(error["severity"], "error")

    def test_usb_role_with_unsafe_gpio_flag(self):
        result = self.check_pin("Custom", "USB_DM", "DATA", "USB", software_gpio=True)
        self.assertEqual(result["status"], "fail")

    def test_can_uart_misclassification(self):
        for net in ("CAN_TX", "CAN_RX", "CAN1_RX", "FDCAN2_TX"):
            warning, = self.check_pin("STM32", "PB8", net, "UART", software_gpio=True)["warnings"]
            self.assertEqual(warning["rule_id"], "L4_CAN_GPIO_PROTECTED")

    def test_rs485_direction_requires_review(self):
        warning, = self.check_pin("CH32V203", "PB8", "RS485_DE", software_gpio=True)["warnings"]
        self.assertEqual(warning["rule_id"], "L4_RS485_DE_GPIO_PROTECTED")
        self.assertIn("争用", warning["message_zh"])

    def test_intentional_bus_roles_and_unused_aliases(self):
        for name, net, role in (
            ("PA11/USB_DM/CAN_RX", "LED_STATUS", "LED"), ("PA11", "USB_DM", "USB"),
            ("PB9", "CAN_TX", "CAN"), ("PB8", "RS485_DE", "RS485"),
            ("PB8", "SCAN_TX", "GPIO"), ("PB8", "RS485_DEBUG", "GPIO"),
        ):
            result = self.check_pin("STM32", name, net, role, software_gpio=role != "USB")
            self.assertEqual(result["status"], "pass", net)

    def test_disconnected_and_power_are_excluded(self):
        for net, role in ((None, "GPIO"), ("5V", "POWER")):
            result = self.check_pin("ESP32", "GPIO0", net, role, ["external_pulldown"])
            self.assertEqual(result["checked_pins"], 0)


if __name__ == "__main__":
    unittest.main()
