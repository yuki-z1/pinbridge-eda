"""纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电。"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from pinbridge_eda.cli import main
from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CH32 = EXAMPLES / "05_riscv_ch32v203_board"
ESP32 = EXAMPLES / "06_esp32_strapping_demo"


class CrossChipExamplesTest(unittest.TestCase):
    def cli(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            result = main([*map(str, args), "--json"])
        self.assertEqual(result, 0, stdout.getvalue())
        return json.loads(stdout.getvalue())

    def analyze(self, project, name, count):
        compact = self.cli("analyze", project, "--compact")
        self.assertEqual(compact["parse_warnings"], [])
        issues = compact["diagnostics"]["issues"]
        self.assertFalse([i for i in issues if i["severity"] == "error"])
        self.assertEqual(compact["power_on_review"]["status"], "manual_review_required")
        mcu = compact["mcu"]
        self.assertEqual((mcu["designator"], mcu["name"]), ("U1", name))
        self.assertEqual(mcu["total_pins"], count)

        # Compact peers are display strings. L4 needs the structured pin records.
        full = self.cli("analyze", project)
        for component in full["components"]:
            with self.subTest(ref=component["designator"]):
                self.assertTrue(component["footprint"])
                self.assertRegex(component["lcsc_id"], r"^C[0-9]+$")
        l4 = evaluate_l4_pin_constraints(full["mcu"])
        self.assertEqual(l4["errors"], [])
        pins = {int(p["pin_num"]): p for p in mcu["pins"]}
        return compact, pins, l4

    def generate_and_verify(self, project, hal, build_file, l4, signals):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            generated = self.cli("generate", project, "--hal", hal, "--out", out)
            self.assertTrue(generated["ok"])
            self.assertEqual(generated["hal_target"], hal)
            for key in ("profile_id", "status", "input_only_pins", "warnings"):
                self.assertEqual(generated["l4_constraints"][key], l4[key])
            header = out / "board_pins.h"
            source = out / "bringup_test.c"
            adapter = out / "hal" / f"{hal}_hal.c"
            for path in (header, source, adapter, out / "hal" / build_file):
                self.assertTrue(path.is_file() and path.stat().st_size, path)
            result = self.cli(
                "verify", project, "--header", header, "--source", source,
                "--hal", hal, "--hal-source", adapter,
            )
            self.assertTrue(result["ok"])
            self.assertIn(result["verification_level"], ("compiled", "static_only"))
            self.assertEqual(result["verification"]["expected_signal_pins"], signals)
            self.assertEqual(result["verification"]["signal_coverage"], 1.0)
            self.assertTrue(result["hal_verification"]["ok"])
            for check in ("verification", "syntax_check", "hal_verification"):
                self.assertEqual(result[check]["errors"], [])
            return adapter.read_text(encoding="utf-8")

    def test_ch32v203(self):
        report, pins, l4 = self.analyze(CH32, "CH32V203C8T6", 48)
        self.assertEqual(report["diagnostics"]["issue_count"], 0)
        self.assertEqual(l4["profile_id"], "ch32v")
        self.assertEqual(l4["warnings"], [])
        expected = {
            7: ("NRST", "NRST"), 10: ("PA0", "LED_STATUS"), 11: ("PA1", "KEY_USER"),
            21: ("PB10", "I2C2_SCL"), 22: ("PB11", "I2C2_SDA"),
            30: ("PA9", "UART1_TX"), 31: ("PA10", "UART1_RX"),
            34: ("PA13/SWDIO", "SWDIO"), 37: ("PA14/SWCLK", "SWCLK"),
            44: ("BOOT0", "BOOT0"),
        }
        for num, pair in expected.items():
            self.assertEqual((pins[num]["pin_name"], pins[num]["net"]), pair)
        for num in (7, 34, 37, 44):
            self.assertFalse(pins[num]["software_gpio"])
        for num in (21, 22):
            self.assertIn("external_pullup:VCC_3V3", pins[num]["drive_hints"])
        adapter = self.generate_and_verify(CH32, "ch32", "Makefile.ch32.example", l4, 10)
        for token in ("ch32v20x.h", "RCC_APB2Periph_GPIOA", "RCC_APB2Periph_GPIOB"):
            self.assertIn(token, adapter)

    def test_esp32_strapping_and_input_only(self):
        report, pins, l4 = self.analyze(ESP32, "ESP32-WROOM-32E", 39)
        for num in (*range(17, 23), 32):
            self.assertIn(f"{num}:NC", report["mcu"]["unconnected_pins"])
        self.assertEqual(pins[39]["net"], "GND")
        self.assertEqual(pins[3]["pin_name"], "EN")
        self.assertFalse(pins[3]["software_gpio"])
        self.assertEqual(pins[6]["role"], "BUTTON")
        self.assertIn("external_pullup:VCC_3V3", pins[14]["drive_hints"])
        self.assertEqual(l4["profile_id"], "esp32_classic")
        self.assertEqual(l4["status"], "manual_check")
        self.assertIn("6/GPIO34(KEY_USER)", l4["input_only_pins"])
        rules = {
            (w["pin_name"], w["net"]): w["rule_id"]
            for w in l4["warnings"] if w["code"] == "STRAPPING_PIN_BOOT_SENSITIVE"
        }
        self.assertEqual(rules[("GPIO0", "KEY_DOWNLOAD")], "L4_ESP32_CLASSIC_STRAPPING")
        self.assertEqual(rules[("GPIO2", "LED_STATUS")], "L4_ESP32_CLASSIC_STRAPPING_PERIPHERAL_DRIVE")
        self.assertEqual(rules[("GPIO12", "AUX_FLAG")], "L4_ESP32_CLASSIC_STRAPPING_PULL_CONFLICT")
        adapter = self.generate_and_verify(ESP32, "esp32", "CMakeLists.txt.esp32.example", l4, 8)
        self.assertIn('GPIO_NUM_34, 0, "KEY_USER"', adapter)
        self.assertIn('GPIO_NUM_23, 1, "LED_RUN"', adapter)
        self.assertIn("if (is_output && !entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }", adapter)
        self.assertIn("if (!entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }", adapter)

    def test_disclaimers(self):
        notice = "纯手写 MIT 教学与门禁验证样例，禁止直接打样或通电"
        self.assertIn(notice, __doc__)
        for folder in (EXAMPLES, CH32, ESP32):
            with self.subTest(folder=folder.name):
                self.assertIn(notice, (folder / "README.md").read_text(encoding="utf-8"))
