"""V3 4 路只读极限对抗压测 P0 与高确定性 P1 收敛修复回归测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pinbridge_eda.eprj3_parser import _to_float, parse_log_document
from pinbridge_eda.epro2_loader import unpack_epru_text_to_eprj3_dir
from pinbridge_eda.firmware_gen import render_board_pins_h
from pinbridge_eda.mcp_server import McpProtocolError, _enforce_isolated_out_dir
from pinbridge_eda.pcb_layout import check_pcb_layout, render_pcb_views
from pinbridge_eda.pin_overrides import build_pin_review_rows, sanitize_override_entries
from pinbridge_eda.topology_engine import (
    _is_software_gpio,
    _split_pin_segments,
    extract_sheet_netlist,
)
from pinbridge_eda.verifier import (
    parse_gpio_port_bit,
    verify_bringup_source_constraints,
    verify_generated_header,
    verify_hal_source,
)

ROOT = Path(__file__).resolve().parent.parent


class TestV3FuzzRegressions(unittest.TestCase):
    def test_to_float_filters_non_finite_and_overflow(self) -> None:
        for bad_num in ("NaN", "nan", "Inf", "-Inf", "Infinity", float("nan"), float("inf"), float("-inf"), 10**400):
            self.assertEqual(_to_float(bad_num, 0.0), 0.0)
        self.assertEqual(_to_float("12.5", 0.0), 12.5)

    def test_pcb_layout_survives_nan_inf_and_extreme_viewport(self) -> None:
        bad_layout = {
            "has_pcb": True,
            "pcb_skipped": False,
            "components": [],
            "pads": [
                {
                    "id": "p1",
                    "designator": "",
                    "num": "1",
                    "layer": 1,
                    "cx": float("nan"),
                    "cy": 0.0,
                    "bbox": {"x1": float("nan"), "y1": 0.0, "x2": 10.0, "y2": 10.0},
                }
            ],
            "vias": [],
            "outlines": [],
            "traces": [],
            "silk_texts": [],
            "silk_lines": [],
            "shapes": [],
            "board_bbox": {"x1": -1e308, "y1": 0.0, "x2": 1e308, "y2": 100.0},
            "warnings": [],
        }
        chk = check_pcb_layout(bad_layout)
        self.assertIn("issue_counts", chk)
        with tempfile.TemporaryDirectory() as tmp:
            rv = render_pcb_views(bad_layout, chk, tmp)
            self.assertTrue(rv["ok"])
            self.assertTrue(Path(rv["overview_svg"]).is_file())

    def test_deep_nested_json_no_recursion_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "deep.esch2"
            nested = "[" * 2000 + "0" + "]" * 2000
            f.write_text(
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|\n'
                f'{{"type":"ATTR","ticket":2,"id":"a"}}||{nested}|\n',
                encoding="utf-8",
            )
            doc = parse_log_document(f)
            self.assertTrue(doc.warnings)
            self.assertIsInstance(doc.to_dict(), dict)

    def test_epru_config_user_non_dict_safe(self) -> None:
        epru_text = (
            '{"type":"DOCHEAD","ticket":1}||{"docType":"CONFIG","user":["not_a_dict"]}|\n'
            '{"type":"META","ticket":2,"id":"META"}||{"defaultSheet":""}|\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "unpacked"
            res = unpack_epru_text_to_eprj3_dir(epru_text, out_dir, default_name="SafeCfg")
            self.assertTrue(Path(res).exists())

    def test_pin_overrides_malformed_inputs_and_default_sw_gpio(self) -> None:
        self.assertEqual(sanitize_override_entries({"mcu": {"pins": []}}, 123)["entries"], {})  # type: ignore[arg-type]
        rev = build_pin_review_rows(
            {
                "mcu": {
                    "designator": "U1",
                    "name": "STM32F103C8T6",
                    "footprint": "LQFP48",
                    "pins": [
                        {
                            "pin_num": "7",
                            "pin_name": "NRST",
                            "net": "NRST",
                            "role": "RESET_BOOT",
                            "peers": [None, "bad_peer"],
                        }
                    ],
                }
            }
        )
        self.assertFalse(rev["rows"][0]["software_gpio"])
        self.assertEqual(rev["rows"][0]["peers_preview"], "")

    def test_topology_wide_wire_non_esp_en_and_underscore_alias(self) -> None:
        sheet = {
            "title": "P1",
            "schematic": "Main",
            "embedded_symbols": {},
            "wire_segments": [
                {"start_x": 0.0, "start_y": 0.0, "end_x": 1e12, "end_y": 0.0, "net": "LONG_NET"},
                {"start_x": 100.0, "start_y": 0.0, "end_x": 100.0, "end_y": 10.0, "net": "BRANCH"},
            ],
            "bus_segments": [],
            "bus_entries": [],
            "floating_net_labels": [],
            "net_flag_nodes": [],
            "no_connect_nodes": [],
            "short_bridges": [],
            "components": [],
        }
        t0 = time.monotonic()
        res = extract_sheet_netlist(sheet)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIn("nets", res)

        self.assertFalse(_is_software_gpio("EN", "LED_BAIT", "LED", [], mcu_name="STM32F103C8T6"))
        self.assertIn("PA13", _split_pin_segments("SWDIO_PA13"))
        self.assertEqual(parse_gpio_port_bit("SWDIO_PA13"), ("GPIOA", 13))
        self.assertIsNone(parse_gpio_port_bit("VDD_IO1"))
        self.assertIsNone(parse_gpio_port_bit("SPI_IO1"))

    def test_comment_escape_in_net_name_roundtrip(self) -> None:
        mcu = {
            "designator": "U1",
            "name": "STM32F103C8T6",
            "footprint": "LQFP48",
            "pins": [
                {
                    "pin_num": "10",
                    "pin_name": "PA0",
                    "net": "NET*/BREAK",
                    "role": "GPIO",
                    "software_gpio": True,
                }
            ],
        }
        hdr = render_board_pins_h({"project_name": "Esc", "mcu": mcu})
        self.assertNotIn("net=NET*/BREAK", hdr)
        self.assertIn("net=NET* /BREAK", hdr)
        ver = verify_generated_header(hdr, mcu)
        self.assertTrue(ver["ok"], ver)
        self.assertEqual(ver["signal_coverage"], 1.0)

    def test_verifier_dedicated_pin_sbit_deep_alias_shift_define_and_multiline_hal(self) -> None:
        mcu = {
            "name": "STM32F103C8T6",
            "pins": [
                {"pin_num": "34", "pin_name": "PA13/SWDIO", "net": "SWDIO", "role": "SWD", "software_gpio": False},
            ],
        }
        self.assertIn(
            "FORBIDDEN_DEDICATED_PIN_DRIVEN",
            verify_bringup_source_constraints("HAL_GPIO_WritePin(GPIOA, GPIO_PIN_13, 1);", mcu)["error_codes"],
        )
        self.assertIn(
            "FORBIDDEN_DEDICATED_PIN_DRIVEN",
            verify_bringup_source_constraints("pinbridge_gpio_write(PIN_SWDIO_NUM, 1);", mcu)["error_codes"],
        )

        mcu_8051 = {
            "name": "STC89C52RC",
            "pins": [
                {"pin_num": "1", "pin_name": "P1.0", "net": "LED_UNK", "role": "LED", "active_polarity": "UNKNOWN", "software_gpio": True},
            ],
        }
        self.assertIn(
            "UNKNOWN_POLARITY_LED_DRIVEN",
            verify_bringup_source_constraints("sbit MY_LED = P1^0;\nMY_LED = 0;\n", mcu_8051)["error_codes"],
        )

        mcu_esp = {
            "name": "ESP32",
            "pins": [
                {"pin_num": "6", "pin_name": "GPIO34", "net": "LED_X", "role": "LED", "active_polarity": "ACTIVE_HIGH", "software_gpio": True},
            ],
        }
        deep_alias = "#define A1 GPIO_NUM_34\n#define A2 A1\n#define A3 A2\n#define A4 A3\ngpio_set_level(A4, 1);\n"
        self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", verify_bringup_source_constraints(deep_alias, mcu_esp)["error_codes"])

        # 带内层括号移位与 #  define 空白写法
        mcu_pa31 = {
            "name": "CUSTOM",
            "pins": [{"pin_num": "1", "pin_name": "GPIO31", "net": "SIG31", "role": "GPIO", "software_gpio": True}],
        }
        hdr_ok = (
            "#ifndef H_OK\n#define H_OK\n"
            "#  define PIN_SIG31_NUM 1 /* @pinbridge pin=1 net=SIG31 */\n"
            "#define PIN_SIG31_GPIO_PORT \"GPIO\"\n"
            "#define PIN_SIG31_GPIO_BIT 31U\n"
            "#define PIN_SIG31_GPIO_MASK ((1U)<<31)\n"
            "#endif\n"
        )
        self.assertTrue(verify_generated_header(hdr_ok, mcu_pa31)["ok"])
        hdr_bad_shift = hdr_ok.replace("((1U)<<31)", "((1)<<31)")
        self.assertFalse(verify_generated_header(hdr_bad_shift, mcu_pa31)["ok"])

        # 跨行结构体映射表端口篡改
        multiline_hal = (
            "static const int k[] = {\n"
            "  {\n    PIN_LED_NUM,\n    GPIOB,\n    GPIO_PIN_0,\n    \"LED\"\n  }\n"
            "}; /* PINBRIDGE_ERR_NOT_IMPLEMENTED */\n"
        )
        mcu_ml = {
            "name": "STM32F103C8T6",
            "pins": [{"pin_num": "10", "pin_name": "PA0", "net": "LED", "role": "LED", "software_gpio": True}],
        }
        res_ml = verify_hal_source(multiline_hal, "stm32", {"mcu": mcu_ml})
        self.assertFalse(res_ml["ok"])
        self.assertTrue(any("HAL_PORT_BIT_MISMATCH" in e for e in res_ml["errors"]))

    def test_mcp_win_long_path_guard_and_batch_array_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            (proj / "demo.eprj3").write_text("{}", encoding="utf-8")
            with self.assertRaises(McpProtocolError) as ctx:
                _enforce_isolated_out_dir("\\\\?\\" + str(proj / "evil"), [proj])
            self.assertEqual((ctx.exception.data or {}).get("code"), "READONLY_PROJECT_GUARD_VIOLATION")

        batch = json.dumps(
            [
                {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 11, "method": "ping"},
            ]
        ).encode("utf-8") + b"\n"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "pinbridge_eda", "mcp"],
            input=batch,
            capture_output=True,
            timeout=20,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        arr = json.loads(lines[0])
        self.assertIsInstance(arr, list)
        self.assertEqual([x["id"] for x in arr], [10, 11])


if __name__ == "__main__":
    unittest.main()
