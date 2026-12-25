"""针对固件生成、人话 DRC、网表一致性门禁与大模型自修复闭环的单元测试。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from pinbridge_eda.cli import main as cli_main
from pinbridge_eda.firmware_gen import (
    build_verification_breakdown,
    generate_firmware_bundle,
    render_board_pins_h,
    render_bringup_test_c,
    translate_drc_violations,
)
from pinbridge_eda.llm_client import (
    _is_native_anthropic_endpoint,
    chat_completion,
    check_subscription_endpoint_mismatch,
    enhance_with_verification_loop,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax, resolve_verification_level, verify_bringup_source_constraints, verify_generated_header,
)


class TestBringupConstraints(unittest.TestCase):
    def setUp(self):
        self.pin = {"pin_num": "7", "pin_name": "PA4", "net": "LED_UNK", "role": "LED",
                    "software_gpio": True, "active_polarity": "ACTIVE_HIGH"}
        self.mcu = {"name": "Synthetic", "pins": [self.pin], "designator": "U1",
                    "footprint": "", "connected_pins": 1, "total_pins": 48}

    def test_manual_labels_follow_remaining_gpio_roles(self):
        analysis = analyze_project(Path(__file__).resolve().parents[1] / "examples" / "01_normal_stm32_board")
        for excluded, label in [
            ({"LED"}, "KEY"), ({"BUTTON"}, "LED"),
            ({"LED", "BUTTON"}, "manual-check stages"), (set(), "LED/KEY"),
        ]:
            with self.subTest(excluded=excluded):
                for pin in analysis["mcu"]["pins"]:
                    pin["exclude_from_bringup"] = pin.get("role") in excluded
                source = render_bringup_test_c(analysis)
                if label != "manual-check stages":
                    self.assertIn(f"GPIO/KEY bring-up checked [MANUAL_CHECK: verify {label} physically]", source)
                self.assertIn(f"Bring-up result: MANUAL (visual/physical confirmation required for {label})", source)
                if excluded:
                    self.assertNotIn("LED/KEY", source)

    def check_template(self):
        analysis = {"mcu": self.mcu, "project_name": "Demo"}
        result = verify_bringup_source_constraints(render_bringup_test_c(analysis), analysis)
        self.assertTrue(result["ok"], result)

    def test_led_output(self):
        self.check_template()
        for polarity in ("UNKNOWN", "", "unclear", "ACTIVE_LOW"):
            self.pin["active_polarity"] = polarity
            self.check_template()
            for call in ("pinbridge_gpio_init(PIN_LED_UNK_NUM, 1)",
                         "pinbridge_gpio_write((int)(PIN_LED_UNK_NUM), 1)",
                         "HAL_GPIO_WritePin(GPIOA, GPIO_PIN_4, 1)",
                         "HAL_GPIO_WritePin(GPIOA, (1U << 4), 1)",
                         "HAL_GPIO_TogglePin(PIN_LED_UNK_GPIO_PORT, PIN_LED_UNK_GPIO_MASK)"):
                result = verify_bringup_source_constraints(call, self.mcu)
                self.assertEqual(result["error_codes"], [] if polarity == "ACTIVE_LOW" else
                                 ["UNKNOWN_POLARITY_LED_DRIVEN"], call)
            for mode in ("0", "(0U)", "false", "INPUT"):
                call = f"pinbridge_gpio_init(PIN_LED_UNK_NUM, {mode});"
                self.assertTrue(verify_bringup_source_constraints(call, self.mcu)["ok"])

    def test_esp32_gpio34_direction(self):
        self.mcu["name"] = "ESP32"
        self.pin["pin_name"] = "GPIO34"
        safe = ("GPIO_MODE_INPUT", "GPIO_MODE_DISABLE", "0", "1")
        for mode in safe + ("GPIO_MODE_OUTPUT", "GPIO_MODE_OUTPUT_OD", "GPIO_MODE_INPUT_OUTPUT",
                            "GPIO_MODE_INPUT_OUTPUT_OD"):
            with self.subTest(mode=mode):
                call = f"gpio_set_direction(GPIO_NUM_34, {mode});"
                result = verify_bringup_source_constraints(call, self.mcu)
                self.assertEqual(result["error_codes"], [] if mode in safe else ["L4_INPUT_ONLY_PIN_OUTPUT"])

    def test_esp32_input_only(self):
        for chip in ("ESP32", "ESP32-S3", "ESP32-P4", "ESP32-C3"):
            self.mcu["name"] = chip
            for name in ("GPIO34", "IO35", "SENSOR_VP", "SENSOR_VN"):
                self.pin["pin_name"] = name
                self.check_template()
                gpio = {"GPIO34": 34, "IO35": 35, "SENSOR_VP": 36, "SENSOR_VN": 39}[name]
                for call in ("pinbridge_gpio_init(PIN_LED_UNK_NUM, OUTPUT)",
                             f"gpio_set_level(GPIO_NUM_{gpio}, 1)", f"gpio_set_level({gpio}U, 1)",
                             "pinbridge_gpio_write(7U, 1)", "gpio_set_level(PIN_LED_UNK_NUM, 1)",
                             "HAL_GPIO_TogglePin(GPIO, PIN_LED_UNK_GPIO_MASK)"):
                    result = verify_bringup_source_constraints(call, self.mcu)
                    self.assertEqual(result["error_codes"], ["L4_INPUT_ONLY_PIN_OUTPUT"] if chip == "ESP32"
                                     else [], (chip, name, call))
                source = "pinbridge_gpio_init(7, 0); pinbridge_gpio_read(PIN_LED_UNK_NUM);"
                self.assertTrue(verify_bringup_source_constraints(source, self.mcu)["ok"])

    def test_scan_exclusions_and_header_alias(self):
        self.pin.update(net="SPI1_CS", role="SPI", exclude_from_bringup=True)
        header = "#define MY_CS_PACKAGE_PIN 7 /* @pinbridge pin=7 net=SPI1_CS */"
        safe = """/* PIN_SPI1_CS_NUM */
// pinbridge_gpio_write(7, 1);
#define IGNORE PIN_SPI1_CS_NUM
int pinbridge_gpio_init(int pin_num, int is_output);
static int pinbridge_spi_probe(int cs_pin) { return -1; }
#if 0
pinbridge_spi_probe(MY_CS_NUM);
#endif
pinbridge_log("excluded PIN_SPI1_CS_NUM pinbridge_spi_probe(7)");
"""
        self.assertTrue(verify_bringup_source_constraints(safe, self.mcu, header_text=header)["ok"])
        bad = safe + "return pinbridge_spi_probe(\n (unsigned int) (MY_CS_\\\nNUM));"
        result = verify_bringup_source_constraints(bad, self.mcu, header_text=header)
        self.assertEqual([(v["code"], v["line"]) for v in result["violations"]],
                         [("EXCLUDED_BUS_PROBED", 10), ("EXCLUDED_PIN_USED", 11)])
        self.mcu["pins"].append(dict(self.pin, net="OTHER", exclude_from_bringup=False))
        self.assertTrue(verify_bringup_source_constraints("pinbridge_gpio_read(7);", self.mcu)["ok"])

    def test_stm32_hal_excluded_and_enabled_pin(self):
        self.mcu["name"] = "STM32F103C8T6"
        self.pin.update(pin_num="14", pin_name="PA4", net="CTRL_LED", role="LED",
                        active_polarity="ACTIVE_LOW", exclude_from_bringup=True)
        decl = (
            "extern void HAL_GPIO_WritePin(int, int, int);\n"
            "extern int HAL_GPIO_ReadPin(int, int);\n"
            "extern void HAL_GPIO_TogglePin(int, int);\n"
            "extern void HAL_GPIO_Init(int, void *);\n"
            "#define GPIOA 1\n#define GPIO_PIN_4 16\n#define GPIO_PIN_5 32\n#define GPIO_PIN_SET 1\n"
        )
        blocked_calls = [
            "HAL_GPIO_WritePin(GPIOA, GPIO_PIN_4, GPIO_PIN_SET);",
            "HAL_GPIO_WritePin(GPIOA, GPIO_PIN_4 | GPIO_PIN_5, GPIO_PIN_SET);",
            "HAL_GPIO_ReadPin(GPIOA, GPIO_PIN_4);",
            "HAL_GPIO_TogglePin(GPIOA, GPIO_PIN_4);",
            "init.Pin = GPIO_PIN_4 | GPIO_PIN_5;\ninit.Mode = GPIO_MODE_OUTPUT_PP;\nHAL_GPIO_Init(GPIOA, &init);",
        ]
        for call in blocked_calls:
            with self.subTest(call=call):
                res = verify_bringup_source_constraints(decl + call, self.mcu)
                self.assertFalse(res["ok"], res)
                self.assertIn("EXCLUDED_PIN_USED", res["error_codes"])
        # 未排除时允许正常 HAL 操作
        self.pin["exclude_from_bringup"] = False
        for call in blocked_calls:
            res = verify_bringup_source_constraints(decl + call, self.mcu)
            self.assertTrue(res["ok"], res)
        # 端到端验证排除后拒绝写入正式文件
        self.pin["exclude_from_bringup"] = True
        src = '#include "board_pins.h"\n' + decl + "int main(void) { HAL_GPIO_WritePin(GPIOA, GPIO_PIN_4, GPIO_PIN_SET); return 0; }\n"
        analysis = {"project_name": "Stm32HalReview", "mcu": self.mcu}
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pinbridge_eda.firmware_gen.analyze_project", return_value=analysis
        ):
            bundle = generate_firmware_bundle(
                tmp, tmp, llm_client_fn=lambda _m: {"content": "```c\n" + src + "```"},
                llm_targets=["bringup"], max_llm_retries=0,
            )
            self.assertFalse(bundle["ok"])
            self.assertIn("EXCLUDED_PIN_USED", bundle["syntax_check"]["constraint_check"]["error_codes"])
            self.assertFalse((Path(tmp) / "bringup_test.c").exists())

    def test_esp32_unknown_led_gpio_set_level_blocked(self):
        self.mcu["name"] = "ESP32"
        self.pin.update(pin_num="14", pin_name="GPIO5", net="CTRL_LED", role="LED",
                        active_polarity="UNKNOWN", exclude_from_bringup=False)
        decl = "extern int gpio_set_level(int, int);\nextern int gpio_set_direction(int, int);\n#define GPIO_NUM_5 5\n"
        # 未知极性 LED 禁止 gpio_set_level 输出
        bad = verify_bringup_source_constraints(decl + "gpio_set_level(GPIO_NUM_5, 1);", self.mcu)
        self.assertFalse(bad["ok"], bad)
        self.assertIn("UNKNOWN_POLARITY_LED_DRIVEN", bad["error_codes"])
        # 输入方向不误报
        safe_in = verify_bringup_source_constraints(decl + "gpio_set_direction(GPIO_NUM_5, GPIO_MODE_INPUT);", self.mcu)
        self.assertTrue(safe_in["ok"], safe_in)
        # 端到端拒绝写入正式文件
        src_bad = '#include "board_pins.h"\n' + decl + "int main(void) { gpio_set_level(GPIO_NUM_5, 1); return 0; }\n"
        analysis = {"project_name": "Esp32LedReview", "mcu": self.mcu}
        with tempfile.TemporaryDirectory() as tmp, patch(
            "pinbridge_eda.firmware_gen.analyze_project", return_value=analysis
        ):
            bundle = generate_firmware_bundle(
                tmp, tmp, llm_client_fn=lambda _m: {"content": "```c\n" + src_bad + "```"},
                llm_targets=["bringup"], max_llm_retries=0,
            )
            self.assertFalse(bundle["ok"])
            self.assertIn("UNKNOWN_POLARITY_LED_DRIVEN", bundle["syntax_check"]["constraint_check"]["error_codes"])
            self.assertFalse((Path(tmp) / "bringup_test.c").exists())
        # 已确认极性 LED 与非 LED 普通引脚允许 gpio_set_level
        for role, pol in (("LED", "ACTIVE_HIGH"), ("GPIO", "UNKNOWN")):
            with self.subTest(role=role, pol=pol):
                self.pin.update(role=role, active_polarity=pol)
                ok_res = verify_bringup_source_constraints(decl + "gpio_set_level(GPIO_NUM_5, 1);", self.mcu)
                self.assertTrue(ok_res["ok"], ok_res)

    def test_wch_spl_and_8051_sfr_constraints(self) -> None:
        """拦截 WCH SPL GPIO_* 与 8051 SFR 直接位/端口操作命中已排除脚或未知极性 LED。"""
        ch_mcu = {
            "name": "CH32V203C8T6",
            "pins": [
                {"pin_num": "14", "pin_name": "PA4", "net": "RELAY_EN", "role": "GPIO", "software_gpio": True, "exclude_from_bringup": True},
                {"pin_num": "15", "pin_name": "PA5", "net": "LED_UNK", "role": "LED", "active_polarity": "UNKNOWN", "software_gpio": True},
            ],
        }
        for bad_call in (
            "GPIO_WriteBit(GPIOA, GPIO_Pin_4, Bit_SET);",
            "GPIO_SetBits(GPIOA, GPIO_Pin_4 | GPIO_Pin_6);",
            "GPIO_Write(GPIOA, 0x0010);",
            "GPIO_InitTypeDef s; s.GPIO_Pin = GPIO_Pin_4; s.GPIO_Mode = GPIO_Mode_Out_PP; GPIO_Init(GPIOA, &s);",
            "GPIO_InitTypeDef s = { .GPIO_Pin = GPIO_Pin_5, .GPIO_Mode = GPIO_Mode_Out_PP }; GPIO_Init(GPIOA, &s);",
        ):
            res = verify_bringup_source_constraints(bad_call, ch_mcu)
            self.assertFalse(res["ok"], (bad_call, res))
        # 输入读取未知极性 LED 不误报
        safe_in = "GPIO_InitTypeDef s = { .GPIO_Pin = GPIO_Pin_5, .GPIO_Mode = GPIO_Mode_IPU }; GPIO_Init(GPIOA, &s); GPIO_ReadInputDataBit(GPIOA, GPIO_Pin_5);"
        self.assertTrue(verify_bringup_source_constraints(safe_in, ch_mcu)["ok"])

        stc_mcu = {
            "name": "STC89C52RC",
            "pins": [
                {"pin_num": "1", "pin_name": "P1.0", "net": "BUZZ", "role": "GPIO", "software_gpio": True, "exclude_from_bringup": True},
                {"pin_num": "3", "pin_name": "P1.2", "net": "LED_UNK", "role": "LED", "active_polarity": "UNKNOWN", "software_gpio": True},
            ],
        }
        for bad_sfr in ("P1_0 = 0;", "P1 |= (1U << 0);", "P1 &= ~(1U << 2);", "P1 = 0xFF;"):
            res = verify_bringup_source_constraints(bad_sfr, stc_mcu)
            self.assertFalse(res["ok"], (bad_sfr, res))
        # 未命中的位操作不误报
        self.assertTrue(verify_bringup_source_constraints("P1 |= (1U << 7);", stc_mcu)["ok"])


def _make_sample_board(root: Path, with_case_fault: bool = False) -> Path:
    """构造带完整主控与 LED/按键的干净合成工程。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "FwDemo.eprj3").write_text(json.dumps({"name": "FwDemo", "format": "folder"}), encoding="utf-8")
    sch_dir = root / "sch" / "Main"
    sch_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
        '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":3,"id":"p1"}||{"x":-40,"y":20}|',
        '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"PA0"}|',
        '{"type":"PIN","ticket":6,"id":"p2"}||{"x":-40,"y":10}|',
        '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"PA1"}|',
        '{"type":"PIN","ticket":9,"id":"p3"}||{"x":-40,"y":0}|',
        '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
        '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"PB6"}|',
        '{"type":"PIN","ticket":12,"id":"p4"}||{"x":-40,"y":-10}|',
        '{"type":"ATTR","ticket":13,"id":"a7"}||{"parentId":"p4","key":"Pin Number","value":"4"}|',
        '{"type":"ATTR","ticket":14,"id":"a8"}||{"parentId":"p4","key":"Pin Name","value":"GND"}|',
        '{"type":"PIN","ticket":15,"id":"p5"}||{"x":40,"y":20}|',
        '{"type":"ATTR","ticket":151,"id":"a9"}||{"parentId":"p5","key":"Pin Number","value":"5"}|',
        '{"type":"ATTR","ticket":152,"id":"a10"}||{"parentId":"p5","key":"Pin Name","value":"PB7"}|',
        '{"type":"PIN","ticket":16,"id":"p6"}||{"x":40,"y":10}|',
        '{"type":"ATTR","ticket":161,"id":"a11"}||{"parentId":"p6","key":"Pin Number","value":"6"}|',
        '{"type":"ATTR","ticket":162,"id":"a12"}||{"parentId":"p6","key":"Pin Name","value":"PA9"}|',
        '{"type":"PIN","ticket":17,"id":"p7"}||{"x":40,"y":0}|',
        '{"type":"ATTR","ticket":171,"id":"a13"}||{"parentId":"p7","key":"Pin Number","value":"7"}|',
        '{"type":"ATTR","ticket":172,"id":"a14"}||{"parentId":"p7","key":"Pin Name","value":"PA10"}|',
        '{"type":"PIN","ticket":18,"id":"p8"}||{"x":40,"y":-10}|',
        '{"type":"ATTR","ticket":181,"id":"a15"}||{"parentId":"p8","key":"Pin Number","value":"8"}|',
        '{"type":"ATTR","ticket":182,"id":"a16"}||{"parentId":"p8","key":"Pin Name","value":"VCC"}|',
        '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
        '{"type":"META","ticket":21,"id":"META"}||{"docType":2}|',
        '{"type":"PIN","ticket":22,"id":"sp1"}||{"x":-20,"y":0}|',
        '{"type":"ATTR","ticket":23,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":24,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
        '{"type":"PIN","ticket":25,"id":"sp2"}||{"x":20,"y":0}|',
        '{"type":"ATTR","ticket":26,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":27,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
        '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
        '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
        '{"type":"COMPONENT","ticket":32,"id":"u1"}||{"x":200,"y":200}|',
        '{"type":"ATTR","ticket":33,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":34,"id":"ua2"}||{"parentId":"u1","key":"Manufacturer Part","value":"STM32G030F6P6"}|',
        '{"type":"ATTR","ticket":35,"id":"ua3"}||{"parentId":"u1","key":"CPU Core","value":"ARM Cortex-M0+"}|',
        '{"type":"ATTR","ticket":36,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
        '{"type":"ATTR","ticket":37,"id":"ua5"}||{"parentId":"u1","key":"Supplier Footprint","value":"TSSOP-20"}|',
        '{"type":"COMPONENT","ticket":40,"id":"led1"}||{"x":80,"y":220}|',
        '{"type":"ATTR","ticket":41,"id":"la1"}||{"parentId":"led1","key":"Designator","value":"LED1"}|',
        '{"type":"ATTR","ticket":42,"id":"la2"}||{"parentId":"led1","key":"Value","value":"LED_BLUE"}|',
        '{"type":"ATTR","ticket":43,"id":"la3"}||{"parentId":"led1","key":"Symbol","value":"sym_2p"}|',
        '{"type":"COMPONENT","ticket":45,"id":"sw1"}||{"x":80,"y":210}|',
        '{"type":"ATTR","ticket":46,"id":"ka1"}||{"parentId":"sw1","key":"Designator","value":"SW1"}|',
        '{"type":"ATTR","ticket":47,"id":"ka2"}||{"parentId":"sw1","key":"Value","value":"KEY_BOOT"}|',
        '{"type":"ATTR","ticket":48,"id":"ka3"}||{"parentId":"sw1","key":"Symbol","value":"sym_2p"}|',
        '{"type":"WIRE","ticket":50,"id":"w1"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":51,"id":"l1"}||{"startX":100,"startY":220,"endX":160,"endY":220,"lineGroup":"w1"}|',
        '{"type":"ATTR","ticket":52,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"LED_STAT"}|',
        '{"type":"WIRE","ticket":53,"id":"w2"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":54,"id":"l2"}||{"startX":100,"startY":210,"endX":160,"endY":210,"lineGroup":"w2"}|',
        '{"type":"ATTR","ticket":55,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"KEY_USER"}|',
        '{"type":"WIRE","ticket":56,"id":"w3"}||{"zIndex":1}|',
        '{"type":"LINE","ticket":57,"id":"l3"}||{"startX":120,"startY":200,"endX":160,"endY":200,"lineGroup":"w3"}|',
        '{"type":"ATTR","ticket":58,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"I2C_SCL"}|',
    ]
    if with_case_fault:
        lines.extend(
            [
                '{"type":"COMPONENT","ticket":69,"id":"r_bad"}||{"x":320,"y":200}|',
                '{"type":"ATTR","ticket":691,"id":"rba1"}||{"parentId":"r_bad","key":"Designator","value":"R9"}|',
                '{"type":"ATTR","ticket":692,"id":"rba2"}||{"parentId":"r_bad","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":70,"id":"w_bad"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":71,"id":"l_bad"}||{"startX":300,"startY":200,"endX":320,"endY":200,"lineGroup":"w_bad"}|',
                '{"type":"ATTR","ticket":72,"id":"wa_bad"}||{"parentId":"w_bad","key":"NET","value":"i2c_scl"}|',
            ]
        )

    (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


class TestFirmwareGenAndVerifier(unittest.TestCase):
    def test_gpio_bit_cannot_anchor_package_pin(self):
        header = """#ifndef H
#define H
#define LED_GPIO_BIT 0 /* @pinbridge pin=10 net=LED */
#endif"""
        result = verify_generated_header(header, {"pins": [{"pin_num": "10", "net": "LED"}]})
        self.assertFalse(result["ok"])
        self.assertEqual(result["signal_coverage"], 0)
        self.assertIn("UNBOUND_PINBRIDGE_MACRO", str(result["errors"]))

    def test_only_active_pin_definitions_count(self):
        pins = {"pins": [{"pin_num": "10", "net": "LED"}]}
        anchor = "#define LED_NUM 10 /* @pinbridge pin=10 net=LED */"
        header = f"""#ifndef H
#define H
#if 0
{anchor}
#ifdef PINBRIDGE_DEBUG
#else
#define LED_PACKAGE_PIN 99
#endif
#elif (0)
{anchor}
#else
ACTIVE
#endif
#endif"""
        missing = verify_generated_header(header.replace("ACTIVE", ""), pins)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["checked_pins"], 0)
        self.assertEqual(missing["signal_coverage"], 0)
        for branch in (anchor, "#if 0\n#elif 1\n" + anchor + "\n#else\n#define LED_NUM 99\n#endif"):
            result = verify_generated_header(header.replace("ACTIVE", branch), pins)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["checked_pins"], 1)

    def test_boolean_identifiers_keep_both_pin_branches(self):
        pins = {"pins": [{"pin_num": "10", "net": "LED"}]}
        anchor = "#define LED_NUM 10 /* @pinbridge pin=10 net=LED */"
        wrong = "#define LED_NUM 11"
        for condition, first, second in (("true", anchor, wrong), ("false", wrong, anchor)):
            with self.subTest(condition=condition):
                header = f"#ifndef H\n#define H\n#if {condition}\n{first}\n#else\n{second}\n#endif\n#endif"
                result = verify_generated_header(header, pins)
                self.assertFalse(result["ok"], result)
                self.assertTrue(any("LED_NUM" in error for error in result["errors"]), result)

    def test_stage_retries_creation_and_late_source_write(self):
        from contextlib import ExitStack
        from pinbridge_eda import firmware_gen as gen

        factory = tempfile.TemporaryDirectory
        for fail_create in (True, False):
            with factory() as root, ExitStack() as stack:
                out = Path(root)
                def create(**kwargs):
                    if fail_create and "dir" in kwargs:
                        raise PermissionError("mkdir")
                    return factory(**kwargs)

                with patch.object(tempfile, "TemporaryDirectory", side_effect=create) as calls:
                    stage = gen._FirmwareStage(stack, out, "header")
                    stage.write()
                    original = Path.write_text
                    def write(path, *args, **kwargs):
                        if path.parent.parent == out:
                            raise PermissionError("write")
                        return original(path, *args, **kwargs)

                    with patch.object(Path, "write_text", write):
                        h, c = stage.write("source")
                    self.assertEqual((h.read_text(), c.read_text()), ("header", "source"))
                    self.assertEqual(calls.call_count, 2)
                    self.assertNotIn("dir", calls.call_args.kwargs)
            self.assertFalse(h.exists())

    def test_unavailable_stage_and_output(self):
        from contextlib import ExitStack
        from pinbridge_eda import firmware_gen as gen

        with ExitStack() as stack, patch.object(tempfile, "TemporaryDirectory", side_effect=PermissionError):
            with self.assertRaises(gen.FirmwareStorageError) as caught:
                gen._FirmwareStage(stack, Path("out"), "header").write()
            self.assertEqual(caught.exception.code, "STAGE_CREATE_FAILED")
        with patch.object(gen, "analyze_project", return_value={}), patch.object(Path, "mkdir", side_effect=PermissionError):
            with self.assertRaises(gen.FirmwareStorageError) as caught:
                generate_firmware_bundle("fake", "out")
            self.assertEqual(caught.exception.code, "OUTPUT_DIR_UNWRITABLE")

    def test_stage_cleanup_does_not_mask_write_error(self):
        from contextlib import ExitStack
        from pinbridge_eda import firmware_gen as gen

        with (
            patch.object(tempfile, "TemporaryDirectory") as factory,
            patch.object(Path, "write_text", side_effect=PermissionError("denied")),
            self.assertRaises(gen.FirmwareStorageError) as caught,
            ExitStack() as stack,
        ):
            factory.return_value.name = "stage"
            factory.return_value.cleanup.side_effect = OSError("cleanup")
            gen._FirmwareStage(stack, Path("out"), "header").write()
        self.assertEqual(caught.exception.code, "STAGE_WRITE_FAILED")
        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.assertEqual(factory.return_value.cleanup.call_count, 2)

    def test_source_write_failure_rolls_back_header(self):
        from pinbridge_eda import firmware_gen as gen

        for existing in (False, True):
            with tempfile.TemporaryDirectory() as root:
                h, c = Path(root) / "board_pins.h", Path(root) / "bringup_test.c"
                if existing:
                    h.write_bytes(b"old\r\n\xff")
                c.write_bytes(b"old source")
                original = gen._atomic_write_text
                def write(path, text):
                    if path == c:
                        self.assertEqual(h.read_bytes(), b"new")
                        raise PermissionError("busy")
                    original(path, text)

                with patch.object(gen, "_atomic_write_text", side_effect=write):
                    with self.assertRaises(gen.FirmwareStorageError) as caught:
                        gen._commit_files_transactional(h, "new", c, "new source")
                self.assertEqual(caught.exception.code, "OUTPUT_WRITE_FAILED")
                self.assertEqual(c.read_bytes(), b"old source")
                self.assertEqual(h.read_bytes() if h.exists() else None, b"old\r\n\xff" if existing else None)

    def test_trace_redacts_paths_and_nested_credentials(self):
        from pinbridge_eda.llm_client import _sanitize_secret, sanitize_secrets_in_obj

        for prefix in (str(Path.home()), "/home/demo", "/Users/demo", r"D:\Users\demo"):
            self.assertEqual(_sanitize_secret(prefix + "/board"), "~/board")
        keys = ("API_KEY", "apiKey", "Authorization", "X-API-Key", "access_token", "secret", "token")
        data = {"fields": [{key: "opaque" for key in keys}], "token": "", "total_tokens": 12}
        clean = sanitize_secrets_in_obj(data)
        self.assertEqual(clean["fields"][0], dict.fromkeys(keys, "[REDACTED]"))
        self.assertEqual(clean["token"], "")
        self.assertEqual(clean["total_tokens"], 12)

    def test_trace_file_redacts_runtime_data_before_preview_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"TEST_API_KEY": "fixture-value"}):
            board = _make_sample_board(Path(tmp))
            header = render_board_pins_h(analyze_project(board))
            content = "/* " + "x" * 1987 + " sk-abcdefghijklmno */\n" + header
            output = Path(tmp) / "output"
            generate_firmware_bundle(
                board, output, llm_targets=["pins"],
                llm_client_fn=lambda _: {
                    "content": content, "model": "test-model",
                    "usage": {"token": "opaque", "note": f"{Path.home()} fixture-value"},
                },
            )
            trace = (output / "llm_trace.json").read_text(encoding="utf-8")
            self.assertIn("[REDACTED]", trace)
            for value in ("sk-abcdef", "opaque", "fixture-value", json.dumps(str(Path.home()))[1:-1]):
                self.assertNotIn(value, trace)

    def test_deepseek_defaults_and_text_models(self):
        from pinbridge_eda.llm_client import PROVIDER_PRESETS, resolve_model_vision_capability

        default = PROVIDER_PRESETS["deepseek"]["default_model"]
        self.assertEqual(default, "deepseek-v4.1-flash-1214")
        for name in (default, "deepseek-v4-legacy", "deepseek-reasoner", "deepseek-chat"):
            self.assertIs(resolve_model_vision_capability(model=name)["supports_vision"], False)

    def test_annotation_and_package_gate(self):
        pins = {"pins": [{"pin_num": "10", "net": "A"}, {"pin_num": "10", "net": "B"},
                         {"pin_num": "2", "net": "GND", "role": "POWER"}]}
        a = "#define A_NUM 10u /* @pinbridge pin=10 net=A */"
        b = "#define B_NUM 10UL /* @pinbridge pin=10 net=B */"

        def verify(*lines):
            return verify_generated_header("\n".join(["#ifndef H", "#define H", *lines, "#endif"]), pins)

        partial = verify(a)
        self.assertEqual(partial["expected_signal_pins"], 2)
        self.assertEqual(partial["signal_coverage"], 0.5)
        self.assertFalse(partial["ok"])
        for value in ("10u", "10UL", '"10"'):
            self.assertTrue(verify("#define A_PACKAGE_PIN " + value, a, b)["ok"])
        for line, reason in [
            ("#define A_PACKAGE_PIN 11UL", "MACRO_PIN_MISMATCH"),
            ("/* @pinbridge pin=10 net=A */", "ORPHAN_PINBRIDGE"),
            ("#define P_NUM 2 /* @pinbridge pin=2 net=GND */", "POWER_PIN_ANNOTATION"),
        ]:
            result = verify(a, b, line)
            self.assertFalse(result["ok"])
            self.assertIn(reason, str(result["errors"]))

    def test_source_cannot_hide_a_broken_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            hdr, src = Path(tmp) / "bad.h", Path(tmp) / "independent.c"
            hdr.write_text("int = ;", encoding="utf-8")
            src.write_text("int x;", encoding="utf-8")

            def compile_file(cmd, **kwargs):
                text = Path(cmd[-1]).read_text(encoding="utf-8")
                return MagicMock(returncode=int('#include "bad.h"' in text), stdout="", stderr="")

            with patch("pinbridge_eda.verifier._detect_c_compiler", return_value=("gcc", "gcc")), patch(
                "pinbridge_eda.verifier.subprocess.run", side_effect=compile_file
            ) as run:
                result = check_c_syntax(hdr, src)
            self.assertEqual(run.call_count, 2)
            self.assertFalse(result["compiler_checked"])
            self.assertEqual(result["verification_level"], "failed")

    def test_allow_warnings_does_not_override_errors_or_missing_inputs(self):
        from pinbridge_eda.llm_client import build_engineering_report_prompt

        notice = "未联网核验原厂数据手册，待人工确认"
        self.assertIn(notice, build_engineering_report_prompt({}, [], {}, {})[0]["content"])
        with tempfile.TemporaryDirectory() as tmp:
            board = _make_sample_board(Path(tmp))
            original = analyze_project(board)
            for change in [
                {"parse_warnings": ["broken"]}, {"mcu": None},
                {"project_health": {"status": "incomplete", "is_orphan_index": True}},
                {"project_health": {"status": "incomplete", "has_schematics": True}},
                {"mcu": None, "diagnostics": {"issues": [
                    {"code": "MCU_UNCONNECTED_SUSPECT", "severity": "error"}
                ]}},
                *[{"diagnostics": {"issues": [{"code": code, "severity": "error"}]}}
                  for code in ("DUPLICATE_DESIGNATOR", "NET_CASE_MISMATCH", "IC_POWER_PIN_UNCONNECTED")],
            ]:
                with self.subTest(change=change), patch(
                    "pinbridge_eda.firmware_gen.analyze_project", return_value={**original, **change}
                ):
                    result = generate_firmware_bundle(board, Path(tmp) / "out", allow_warnings=True)
                    self.assertTrue(result["blocked"])
                    self.assertFalse(result["ok"])
                    report = Path(result["files"]["report"]).read_text(encoding="utf-8")
                    self.assertIn(notice, report)
                    self.assertIn("未包含 .epcb2 板图，已跳过 PCB 图面检查", report)
                    self.assertNotIn("已正常完成原理图体检与代码生成", report)

    def test_gpio_target_selection_and_polarity(self):
        from pinbridge_eda.firmware_gen import summarize_bringup_topology

        pin = {"pin_num": "1", "net": "STATUS", "pin_name": "PA0", "role": "LED", "software_gpio": True}
        analysis = {"mcu": {"name": "TEST_MCU", "pins": [pin]}}
        for polarity, level in [("低电平有效", 0), ("高电平有效", 1)]:
            pin["polarity_summary"] = polarity
            self.assertIn(f"pinbridge_gpio_write(PIN_STATUS_NUM, {level})", render_bringup_test_c(analysis))
        pin["role"] = "GPIO"
        source = render_bringup_test_c(analysis)
        self.assertNotIn("pinbridge_gpio_init(PIN_", source)
        self.assertNotIn("pinbridge_gpio_write(PIN_", source)
        self.assertIn("int total_stages = 0;", source)
        self.assertEqual(summarize_bringup_topology(analysis)["generated_test_count"], 0)

    def test_header_only_llm_origin_in_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = _make_sample_board(Path(tmp))
            header = render_board_pins_h(analyze_project(board))
            result = generate_firmware_bundle(
                board, Path(tmp) / "out", llm_targets=["pins"], llm_model_name="test-model",
                llm_client_fn=lambda messages: {"content": header, "model": "test-model"},
            )
            self.assertTrue(result["ok"], result.get("verification"))
            report = Path(result["files"]["report"]).read_text(encoding="utf-8")
            self.assertIn("test-model", report)
            self.assertNotIn("非大模型生成", report)

    def test_end_to_end_generation_and_syntax_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "proj", with_case_fault=False)
            out_dir = tmp_path / "out"

            res = generate_firmware_bundle(proj, out_dir)
            self.assertTrue(res["ok"], res)
            self.assertFalse(res["blocked"])
            self.assertEqual(res["verification"]["signal_coverage"], 1.0)
            self.assertTrue(res["syntax_check"]["ok"])
            self.assertIn(res["verification_level"], {"compiled", "static_only"})
            self.assertEqual(res["syntax_check"]["verification_level"], res["verification_level"])
            self.assertEqual(res["power_on_review"]["status"], "manual_review_required")
            self.assertTrue(res["power_on_review"]["reasons"])

            hdr = Path(res["files"]["header"]).read_text(encoding="utf-8")
            self.assertIn("PIN_LED_STAT_NUM 1", hdr)
            self.assertIn("PIN_LED_STAT_PACKAGE_PIN 1", hdr)
            self.assertIn('PIN_LED_STAT_GPIO_PORT "GPIOA"', hdr)
            self.assertIn("PIN_LED_STAT_GPIO_BIT 0U", hdr)
            self.assertIn("PIN_LED_STAT_GPIO_MASK (1U << 0)", hdr)
            self.assertIn("PIN_KEY_USER_NUM 2", hdr)
            self.assertIn("PIN_I2C_SCL_NUM 3", hdr)
            src = Path(res["files"]["source"]).read_text(encoding="utf-8")
            self.assertIn("PINBRIDGE_STATUS_MANUAL_CHECK", src)

    def test_verifier_blocks_hallucinated_pin_and_net_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp), with_case_fault=False)
            analysis = analyze_project(proj)
            bad_header = "\n".join(
                [
                    "#ifndef DEMO_H",
                    "#define DEMO_H",
                    "#define PIN_FAKE_NUM 99 /* @pinbridge pin=99 net=FAKE_NET */",
                    "#define PIN_LED_STAT_NUM 1 /* @pinbridge pin=1 net=WRONG_NET */",
                    "#endif",
                ]
            )
            verify_res = verify_generated_header(bad_header, analysis["mcu"])
            self.assertFalse(verify_res["ok"])
            joined = "\n".join(verify_res["errors"])
            self.assertIn("HALLUCINATED_PIN", joined)
            self.assertIn("NET_MISMATCH", joined)

            # 兼容 *_PACKAGE_PIN 与 10u 无符号后缀，并能拦截 *_PACKAGE_PIN 宏值篡改
            pkg_ok_header = "\n".join(
                [
                    "#ifndef PKG_OK_H",
                    "#define PKG_OK_H",
                    "#define BOARD_LED_PACKAGE_PIN 1u /* @pinbridge pin=1 net=LED_STAT */",
                    "#define BOARD_KEY_PACKAGE_PIN 2U /* @pinbridge pin=2 net=KEY_USER */",
                    "#define BOARD_SCL_PACKAGE_PIN 3UL /* @pinbridge pin=3 net=I2C_SCL */",
                    "#define BOARD_SDA_PACKAGE_PIN 5 /* @pinbridge pin=5 net=None */",
                    "#define BOARD_TX_PACKAGE_PIN 6 /* @pinbridge pin=6 net=None */",
                    "#define BOARD_RX_PACKAGE_PIN 7 /* @pinbridge pin=7 net=None */",
                    "#endif",
                ]
            )
            # 该合成板仅连接 1/2/3 三根信号脚，5/6/7 未连接，故仅写 1/2/3 即可覆盖 100%
            pkg_ok_min = "\n".join(
                [
                    "#ifndef PKG_OK_H",
                    "#define PKG_OK_H",
                    "#define BOARD_LED_PACKAGE_PIN 1u /* @pinbridge pin=1 net=LED_STAT */",
                    "#define BOARD_KEY_PACKAGE_PIN 2U /* @pinbridge pin=2 net=KEY_USER */",
                    "#define BOARD_SCL_PACKAGE_PIN 3UL /* @pinbridge pin=3 net=I2C_SCL */",
                    "#endif",
                ]
            )
            pkg_res = verify_generated_header(pkg_ok_min, analysis["mcu"])
            self.assertTrue(pkg_res["ok"], pkg_res)

            pkg_bad = "\n".join(
                [
                    "#ifndef PKG_BAD_H",
                    "#define PKG_BAD_H",
                    "#define BOARD_LED_PACKAGE_PIN 9u /* @pinbridge pin=1 net=LED_STAT */",
                    "#define BOARD_KEY_PACKAGE_PIN 2u /* @pinbridge pin=2 net=KEY_USER */",
                    "#define BOARD_SCL_PACKAGE_PIN 3u /* @pinbridge pin=3 net=I2C_SCL */",
                    "#endif",
                ]
            )
            pkg_bad_res = verify_generated_header(pkg_bad, analysis["mcu"])
            self.assertFalse(pkg_bad_res["ok"])
            self.assertIn("MACRO_PIN_MISMATCH", "\n".join(pkg_bad_res["errors"]))

    def test_faulty_project_blocks_firmware_generation_and_writes_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "bad_proj", with_case_fault=True)
            out_dir = tmp_path / "out"

            res = generate_firmware_bundle(proj, out_dir)
            self.assertFalse(res["ok"])
            self.assertTrue(res["blocked"])
            self.assertEqual(res["power_on_review"]["status"], "manual_review_required")
            self.assertTrue(any("NET_CASE_MISMATCH" in r for r in res["power_on_review"]["reasons"]))
            self.assertFalse((out_dir / "board_pins.h").exists())
            self.assertTrue((out_dir / "report.md").is_file())
            report_text = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("安全阻断警告", report_text)
            self.assertIn("NET_CASE_MISMATCH", report_text)

    def test_llm_verification_loop_auto_repairs_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp), with_case_fault=False)
            analysis = analyze_project(proj)

            calls = {"n": 0}

            def mock_client(messages):
                calls["n"] += 1
                if calls["n"] == 1:
                    # 首次故意编造不存在的引脚 88
                    content = (
                        "```c\n#ifndef X_H\n#define X_H\n"
                        "#define PIN_BAD_NUM 88 /* @pinbridge pin=88 net=BAD */\n"
                        "#endif\n```"
                    )
                else:
                    # 收到门禁纠错反馈后输出 100% 匹配真值
                    content = (
                        "```c\n#ifndef X_H\n#define X_H\n"
                        "#define PIN_LED_STAT_NUM 1 /* @pinbridge pin=1 net=LED_STAT */\n"
                        "#define PIN_KEY_USER_NUM 2 /* @pinbridge pin=2 net=KEY_USER */\n"
                        "#define PIN_I2C_SCL_NUM 3 /* @pinbridge pin=3 net=I2C_SCL */\n"
                        "#endif\n```"
                    )
                return {"content": content, "model": "mock-model", "usage": {"total_tokens": 120}, "latency_ms": 10.0}

            loop_res = enhance_with_verification_loop(analysis, mock_client, max_retries=1)
            self.assertTrue(loop_res["ok"], loop_res)
            self.assertEqual(loop_res["attempts_used"], 2)
            self.assertEqual(loop_res["verification"]["signal_coverage"], 1.0)

    def test_translate_drc_violations_produces_chinese_hints(self) -> None:
        items = translate_drc_violations(
            drc_items=["Pin U1.5 is unconnected", "Duplicate designator R3"],
            diagnostics={"issues": [{"code": "NET_CASE_MISMATCH", "severity": "error", "message": "3V3 vs 3v3"}]},
        )
        self.assertEqual(len(items), 3)
        self.assertIn("NC", items[0]["fix_hint_zh"])
        self.assertIn("重复位号", items[1]["fix_hint_zh"])
        self.assertIn("大小写", items[2]["fix_hint_zh"])

    @patch("pinbridge_eda.llm_client.urllib.request.build_opener")
    def test_anthropic_protocol_request_and_response(self, mock_build_opener) -> None:
        captured = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return json.dumps(
                    {
                        "model": "claude-sonnet-5-5",
                        "content": [{"type": "text", "text": "```c\n#ifndef A_H\n#define A_H\n#endif\n```"}],
                        "usage": {"input_tokens": 10, "output_tokens": 20},
                    }
                ).encode("utf-8")

        fake_opener = MagicMock()

        def _fake_open(req, timeout=60):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        fake_opener.open.side_effect = _fake_open
        mock_build_opener.return_value = fake_opener

        res = chat_completion(
            base_url="https://api.anthropic.com/v1",
            api_key="test-key-placeholder",
            model="claude-sonnet-5-5",
            messages=[
                {"role": "system", "content": "sys prompt"},
                {"role": "user", "content": "user prompt"},
            ],
        )
        self.assertEqual(captured["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(captured["headers"].get("x-api-key"), "test-key-placeholder")
        self.assertEqual(captured["headers"].get("anthropic-version"), "2023-06-01")
        self.assertEqual(captured["body"]["system"], "sys prompt")
        self.assertEqual(len(captured["body"]["messages"]), 1)
        self.assertIn("#ifndef A_H", res["content"])

    def test_incomplete_project_vs_no_mcu_and_pcb_skipped_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. 空壳孤立工程：应明确归类 INCOMPLETE_PROJECT，不能误报缺主控
            orphan_dir = tmp_path / "orphan"
            orphan_dir.mkdir()
            (orphan_dir / "Orphan.eprj3").write_text('{"name":"Orphan"}', encoding="utf-8")
            orphan_res = generate_firmware_bundle(orphan_dir, tmp_path / "out_orphan")
            self.assertTrue(orphan_res["blocked"])
            self.assertEqual(orphan_res["block_category"], "INCOMPLETE_PROJECT")
            joined_reasons = "\n".join(orphan_res["blocking_reasons"])
            self.assertIn("不完整", joined_reasons)
            self.assertNotIn("未在工程中识别出包含足够信号引脚的主控", joined_reasons)

            # 2. 有原理图与器件（但无 MCU）：应明确归类 NO_MCU_FOUND
            no_mcu_dir = tmp_path / "no_mcu"
            (no_mcu_dir / "sch" / "Main").mkdir(parents=True)
            (no_mcu_dir / "NoMcu.eprj3").write_text('{"name":"NoMcu"}', encoding="utf-8")
            (no_mcu_dir / "sch" / "Main" / "P1.esch2").write_text(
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
            no_mcu_res = generate_firmware_bundle(no_mcu_dir, tmp_path / "out_nomcu")
            self.assertTrue(no_mcu_res["blocked"])
            self.assertEqual(no_mcu_res["block_category"], "NO_MCU_FOUND")

            # 3. 有原理图无 PCB：正常放行且标记 pcb_skipped=True，支持 --mcu 手动指定
            ok_dir = _make_sample_board(tmp_path / "sch_only", with_case_fault=False)
            ok_res = generate_firmware_bundle(ok_dir, tmp_path / "out_sch_only", mcu_designator="U1")
            self.assertTrue(ok_res["ok"])
            self.assertTrue(ok_res["pcb_skipped"])
            self.assertTrue(ok_res["analysis"]["mcu"]["manual_override"])

    def test_subscription_mismatch_guard_and_anthropic_endpoints(self) -> None:
        bad = check_subscription_endpoint_mismatch(
            "sk-sp-demo123456",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            provider_id="aliyun_qwen",
        )
        self.assertTrue(bad["mismatch"])

        good = check_subscription_endpoint_mismatch(
            "sk-sp-demo123456",
            "https://coding.dashscope.aliyuncs.com/v1",
            provider_id="aliyun_qwen",
        )
        self.assertFalse(good["mismatch"])

        self.assertTrue(_is_native_anthropic_endpoint("https://coding.dashscope.aliyuncs.com/apps/anthropic"))
        self.assertTrue(_is_native_anthropic_endpoint("https://ark.cn-beijing.volces.com/api/coding"))
        self.assertFalse(_is_native_anthropic_endpoint("https://coding.dashscope.aliyuncs.com/v1"))

    def test_suffix_numbered_i2c_and_sclk_boundary_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bus_board"
            root.mkdir(parents=True, exist_ok=True)
            (root / "BusBoard.eprj3").write_text(json.dumps({"name": "BusBoard", "format": "folder"}), encoding="utf-8")
            sch_dir = root / "sch" / "Main"
            sch_dir.mkdir(parents=True, exist_ok=True)

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu8"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||{"x":-40,"y":20}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"PB6"}|',
                '{"type":"PIN","ticket":6,"id":"p2"}||{"x":-40,"y":10}|',
                '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"PB7"}|',
                '{"type":"PIN","ticket":9,"id":"p3"}||{"x":-40,"y":0}|',
                '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"PB10"}|',
                '{"type":"PIN","ticket":12,"id":"p4"}||{"x":-40,"y":-10}|',
                '{"type":"ATTR","ticket":13,"id":"a7"}||{"parentId":"p4","key":"Pin Number","value":"4"}|',
                '{"type":"ATTR","ticket":14,"id":"a8"}||{"parentId":"p4","key":"Pin Name","value":"PB11"}|',
                '{"type":"PIN","ticket":15,"id":"p5"}||{"x":40,"y":20}|',
                '{"type":"ATTR","ticket":151,"id":"a9"}||{"parentId":"p5","key":"Pin Number","value":"5"}|',
                '{"type":"ATTR","ticket":152,"id":"a10"}||{"parentId":"p5","key":"Pin Name","value":"PB13"}|',
                '{"type":"PIN","ticket":16,"id":"p6"}||{"x":40,"y":10}|',
                '{"type":"ATTR","ticket":161,"id":"a11"}||{"parentId":"p6","key":"Pin Number","value":"6"}|',
                '{"type":"ATTR","ticket":162,"id":"a12"}||{"parentId":"p6","key":"Pin Name","value":"PB12"}|',
                '{"type":"PIN","ticket":17,"id":"p7"}||{"x":40,"y":0}|',
                '{"type":"ATTR","ticket":171,"id":"a13"}||{"parentId":"p7","key":"Pin Number","value":"7"}|',
                '{"type":"ATTR","ticket":172,"id":"a14"}||{"parentId":"p7","key":"Pin Name","value":"PA0"}|',
                '{"type":"PIN","ticket":18,"id":"p8"}||{"x":40,"y":-10}|',
                '{"type":"ATTR","ticket":181,"id":"a15"}||{"parentId":"p8","key":"Pin Number","value":"8"}|',
                '{"type":"ATTR","ticket":182,"id":"a16"}||{"parentId":"p8","key":"Pin Name","value":"GND"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":22,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":23,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":24,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"SCL"}|',
                '{"type":"PIN","ticket":25,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":26,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":27,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"SDA"}|',
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":32,"id":"u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":33,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":34,"id":"ua2"}||{"parentId":"u1","key":"Manufacturer Part","value":"CH32V203C8T6"}|',
                '{"type":"ATTR","ticket":35,"id":"ua3"}||{"parentId":"u1","key":"CPU Core","value":"RISC-V"}|',
                '{"type":"ATTR","ticket":36,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu8"}|',
                '{"type":"ATTR","ticket":37,"id":"ua5"}||{"parentId":"u1","key":"Supplier Footprint","value":"LQFP-48"}|',
                '{"type":"COMPONENT","ticket":38,"id":"u2"}||{"x":60,"y":220}|',
                '{"type":"ATTR","ticket":39,"id":"u2a1"}||{"parentId":"u2","key":"Designator","value":"U2"}|',
                '{"type":"ATTR","ticket":40,"id":"u2a2"}||{"parentId":"u2","key":"Value","value":"HT16K33A"}|',
                '{"type":"ATTR","ticket":41,"id":"u2a3"}||{"parentId":"u2","key":"Symbol","value":"sym_2p"}|',
                '{"type":"COMPONENT","ticket":42,"id":"u3"}||{"x":60,"y":200}|',
                '{"type":"ATTR","ticket":43,"id":"u3a1"}||{"parentId":"u3","key":"Designator","value":"U3"}|',
                '{"type":"ATTR","ticket":44,"id":"u3a2"}||{"parentId":"u3","key":"Value","value":"W25Q64"}|',
                '{"type":"ATTR","ticket":45,"id":"u3a3"}||{"parentId":"u3","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":50,"id":"w1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":51,"id":"l1"}||{"startX":120,"startY":220,"endX":160,"endY":220,"lineGroup":"w1"}|',
                '{"type":"ATTR","ticket":52,"id":"wa1"}||{"parentId":"w1","key":"NET","value":"SCL1"}|',
                '{"type":"WIRE","ticket":53,"id":"w2"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":54,"id":"l2"}||{"startX":120,"startY":210,"endX":160,"endY":210,"lineGroup":"w2"}|',
                '{"type":"ATTR","ticket":55,"id":"wa2"}||{"parentId":"w2","key":"NET","value":"SDA1"}|',
                '{"type":"WIRE","ticket":56,"id":"w3"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":57,"id":"l3"}||{"startX":120,"startY":200,"endX":160,"endY":200,"lineGroup":"w3"}|',
                '{"type":"ATTR","ticket":58,"id":"wa3"}||{"parentId":"w3","key":"NET","value":"SCL2"}|',
                '{"type":"WIRE","ticket":59,"id":"w4"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":60,"id":"l4"}||{"startX":120,"startY":190,"endX":160,"endY":190,"lineGroup":"w4"}|',
                '{"type":"ATTR","ticket":61,"id":"wa4"}||{"parentId":"w4","key":"NET","value":"SDA2"}|',
                '{"type":"WIRE","ticket":62,"id":"w5"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":63,"id":"l5"}||{"startX":240,"startY":220,"endX":260,"endY":220,"lineGroup":"w5"}|',
                '{"type":"ATTR","ticket":64,"id":"wa5"}||{"parentId":"w5","key":"NET","value":"SCLK"}|',
                '{"type":"WIRE","ticket":65,"id":"w6"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":66,"id":"l6"}||{"startX":240,"startY":210,"endX":260,"endY":210,"lineGroup":"w6"}|',
                '{"type":"ATTR","ticket":67,"id":"wa6"}||{"parentId":"w6","key":"NET","value":"FLASH_CS"}|',
                '{"type":"WIRE","ticket":68,"id":"w7"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":69,"id":"l7"}||{"startX":240,"startY":200,"endX":260,"endY":200,"lineGroup":"w7"}|',
                '{"type":"ATTR","ticket":70,"id":"wa7"}||{"parentId":"w7","key":"NET","value":"LED_STAT"}|',
            ]
            (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = generate_firmware_bundle(root, Path(tmp) / "out")
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["syntax_check"]["ok"], res["syntax_check"])

            summary = res["bringup_summary"]
            self.assertEqual(summary["i2c_bus_count"], 2)
            self.assertEqual(summary["spi_bus_count"], 1)
            self.assertGreaterEqual(summary["generated_test_count"], 3)

            pins_by_net = {p["net"]: p for p in res["analysis"]["mcu"]["pins"] if p.get("net")}
            self.assertEqual(pins_by_net["SCLK"]["role"], "SPI")
            self.assertEqual(pins_by_net["SCL1"]["role"], "I2C")

            src_text = Path(res["files"]["source"]).read_text(encoding="utf-8")
            self.assertIn('pinbridge_i2c_probe("SCL1")', src_text)
            self.assertIn('pinbridge_i2c_probe("SCL2")', src_text)
            self.assertNotIn('pinbridge_i2c_probe("SCLK")', src_text)
            self.assertIn("pinbridge_spi_probe(PIN_FLASH_CS_NUM)", src_text)

            report_text = Path(res["files"]["report"]).read_text(encoding="utf-8")
            self.assertIn("识别总线与外设", report_text)
            self.assertIn("I2C×2", report_text)

    def test_bringup_template_has_no_always_true_fake_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp) / "proj", with_case_fault=False)
            res = generate_firmware_bundle(proj, Path(tmp) / "out")
            self.assertTrue(res["ok"], res)
            src_text = Path(res["files"]["source"]).read_text(encoding="utf-8")
            self.assertNotIn("(passed >= 0)", src_text)
            self.assertNotIn("(bringup_test_gpio_and_keys() >= 0)", src_text)
            self.assertIn("if (total_stages <= 0) { return PINBRIDGE_TEST_NOT_RUN; }", src_text)
            self.assertIn("return (passed == total_stages) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_FAIL;", src_text)
            self.assertIn("checked > 0", src_text)

            empty_c = render_bringup_test_c(
                {"mcu": {"designator": "U1", "name": "EMPTY_MCU", "pins": []}}
            )
            self.assertIn("int total_stages = 0;", empty_c)
            self.assertIn("if (total_stages <= 0) { return PINBRIDGE_TEST_NOT_RUN; }", empty_c)

    def test_report_sequential_sections_chinese_part_class_and_passive_graceful_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. 正常工程报告：章节序号连续 1..5，且立创库分布格式化为易读中文
            repo_root = Path(__file__).resolve().parent.parent
            ex01 = repo_root / "examples" / "01_normal_stm32_board"
            ok_res = generate_firmware_bundle(ex01, tmp_path / "out_ex01")
            self.assertTrue(ok_res["ok"])
            ok_report = Path(ok_res["files"]["report"]).read_text(encoding="utf-8")
            self.assertIn("基础库", ok_report)
            self.assertIn("扩展库", ok_report)
            self.assertNotIn('{"Basic Part"', ok_report)
            self.assertNotIn('{"Extended Part"', ok_report)
            headings = [line for line in ok_report.splitlines() if line.startswith("## ")]
            self.assertEqual(
                [h.split(".", 1)[0] for h in headings],
                [f"## {i}" for i in range(1, len(headings) + 1)],
            )

            # 2. 无主控纯无源/电源转接板：保留网表与 BOM 报告并优雅跳过固件生成
            passive_dir = tmp_path / "passive_board"
            (passive_dir / "sch" / "Main").mkdir(parents=True)
            (passive_dir / "Passive.eprj3").write_text('{"name":"PassivePowerBoard"}', encoding="utf-8")
            (passive_dir / "sch" / "Main" / "P1.esch2").write_text(
                "\n".join(
                    [
                        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE"}|',
                        '{"type":"COMPONENT","ticket":2,"id":"r1"}||{"x":10,"y":10}|',
                        '{"type":"ATTR","ticket":3,"id":"ra1"}||{"parentId":"r1","key":"Designator","value":"R1"}|',
                        '{"type":"ATTR","ticket":4,"id":"ra2"}||{"parentId":"r1","key":"Value","value":"10k"}|',
                        '{"type":"ATTR","ticket":5,"id":"ra3"}||{"parentId":"r1","key":"Footprint","value":"0603"}|',
                        '{"type":"ATTR","ticket":6,"id":"ra4"}||{"parentId":"r1","key":"Supplier Part","value":"C25804"}|',
                        '{"type":"ATTR","ticket":7,"id":"ra5"}||{"parentId":"r1","key":"JLCPCB Part Class","value":"Basic Part"}|',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            passive_out = tmp_path / "out_passive"
            passive_res = generate_firmware_bundle(passive_dir, passive_out)
            self.assertTrue(passive_res["blocked"])
            self.assertTrue(passive_res["firmware_skipped"])
            self.assertEqual(passive_res["block_category"], "NO_MCU_FOUND")
            self.assertIn("--mcu", passive_res["guidance_zh"])
            self.assertFalse((passive_out / "board_pins.h").exists())
            passive_report = (passive_out / "report.md").read_text(encoding="utf-8")
            self.assertIn("自动跳过固件生成", passive_report)
            self.assertIn("--mcu", passive_report)
            p_headings = [line for line in passive_report.splitlines() if line.startswith("## ")]
            self.assertEqual(
                [h.split(".", 1)[0] for h in p_headings],
                [f"## {i}" for i in range(1, len(p_headings) + 1)],
            )

    def test_dedicated_hardware_pins_excluded_from_gpio_and_warnings_do_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "dedicated_hw_proj"
            (proj / "sch" / "Main").mkdir(parents=True)
            (proj / "DedicatedHw.eprj3").write_text('{"name":"DedicatedHw"}', encoding="utf-8")

            lines = [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_mcu"}|',
                '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||{"x":-40,"y":30}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||{"parentId":"p1","key":"Pin Name","value":"NRST"}|',
                '{"type":"PIN","ticket":6,"id":"p2"}||{"x":-40,"y":20}|',
                '{"type":"ATTR","ticket":7,"id":"a3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":8,"id":"a4"}||{"parentId":"p2","key":"Pin Name","value":"BOOT0"}|',
                '{"type":"PIN","ticket":9,"id":"p3"}||{"x":-40,"y":10}|',
                '{"type":"ATTR","ticket":10,"id":"a5"}||{"parentId":"p3","key":"Pin Number","value":"3"}|',
                '{"type":"ATTR","ticket":11,"id":"a6"}||{"parentId":"p3","key":"Pin Name","value":"OSC_IN/PD0"}|',
                '{"type":"PIN","ticket":12,"id":"p4"}||{"x":-40,"y":0}|',
                '{"type":"ATTR","ticket":13,"id":"a7"}||{"parentId":"p4","key":"Pin Number","value":"4"}|',
                '{"type":"ATTR","ticket":14,"id":"a8"}||{"parentId":"p4","key":"Pin Name","value":"PA13/SWDIO"}|',
                '{"type":"PIN","ticket":15,"id":"p5"}||{"x":40,"y":30}|',
                '{"type":"ATTR","ticket":151,"id":"a9"}||{"parentId":"p5","key":"Pin Number","value":"5"}|',
                '{"type":"ATTR","ticket":152,"id":"a10"}||{"parentId":"p5","key":"Pin Name","value":"PB2/BOOT1"}|',
                '{"type":"PIN","ticket":16,"id":"p6"}||{"x":40,"y":20}|',
                '{"type":"ATTR","ticket":161,"id":"a11"}||{"parentId":"p6","key":"Pin Number","value":"6"}|',
                '{"type":"ATTR","ticket":162,"id":"a12"}||{"parentId":"p6","key":"Pin Name","value":"PA0"}|',
                '{"type":"PIN","ticket":17,"id":"p7"}||{"x":40,"y":10}|',
                '{"type":"ATTR","ticket":171,"id":"a13"}||{"parentId":"p7","key":"Pin Number","value":"7"}|',
                '{"type":"ATTR","ticket":172,"id":"a14"}||{"parentId":"p7","key":"Pin Name","value":"PB6"}|',
                '{"type":"PIN","ticket":18,"id":"p8"}||{"x":40,"y":0}|',
                '{"type":"ATTR","ticket":181,"id":"a15"}||{"parentId":"p8","key":"Pin Number","value":"8"}|',
                '{"type":"ATTR","ticket":182,"id":"a16"}||{"parentId":"p8","key":"Pin Name","value":"GND"}|',
                '{"type":"DOCHEAD","ticket":20}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":21,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":22,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":23,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":24,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":25,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":26,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":27,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":30}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":31,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":32,"id":"u1"}||{"x":200,"y":200}|',
                '{"type":"ATTR","ticket":33,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                '{"type":"ATTR","ticket":34,"id":"ua2"}||{"parentId":"u1","key":"Manufacturer Part","value":"STM32F103C8T6"}|',
                '{"type":"ATTR","ticket":35,"id":"ua3"}||{"parentId":"u1","key":"CPU Core","value":"ARM Cortex-M3"}|',
                '{"type":"ATTR","ticket":36,"id":"ua4"}||{"parentId":"u1","key":"Symbol","value":"sym_mcu"}|',
                '{"type":"COMPONENT","ticket":40,"id":"led1"}||{"x":280,"y":220}|',
                '{"type":"ATTR","ticket":41,"id":"la1"}||{"parentId":"led1","key":"Designator","value":"LED1"}|',
                '{"type":"ATTR","ticket":42,"id":"la2"}||{"parentId":"led1","key":"Value","value":"RED_LED"}|',
                '{"type":"ATTR","ticket":43,"id":"la3"}||{"parentId":"led1","key":"Symbol","value":"sym_2p"}|',
                '{"type":"WIRE","ticket":50,"id":"w_nrst"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":51,"id":"l_nrst"}||{"startX":120,"startY":230,"endX":160,"endY":230,"lineGroup":"w_nrst"}|',
                '{"type":"ATTR","ticket":52,"id":"wa_nrst"}||{"parentId":"w_nrst","key":"NET","value":"NRST"}|',
                '{"type":"WIRE","ticket":53,"id":"w_boot0"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":54,"id":"l_boot0"}||{"startX":120,"startY":220,"endX":160,"endY":220,"lineGroup":"w_boot0"}|',
                '{"type":"ATTR","ticket":55,"id":"wa_boot0"}||{"parentId":"w_boot0","key":"NET","value":"BOOT0"}|',
                '{"type":"WIRE","ticket":56,"id":"w_osc"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":57,"id":"l_osc"}||{"startX":120,"startY":210,"endX":160,"endY":210,"lineGroup":"w_osc"}|',
                '{"type":"ATTR","ticket":58,"id":"wa_osc"}||{"parentId":"w_osc","key":"NET","value":"OSC_IN"}|',
                '{"type":"WIRE","ticket":59,"id":"w_swd"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":60,"id":"l_swd"}||{"startX":120,"startY":200,"endX":160,"endY":200,"lineGroup":"w_swd"}|',
                '{"type":"ATTR","ticket":61,"id":"wa_swd"}||{"parentId":"w_swd","key":"NET","value":"SWDIO"}|',
                '{"type":"WIRE","ticket":62,"id":"w_boot1"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":63,"id":"l_boot1"}||{"startX":240,"startY":230,"endX":260,"endY":230,"lineGroup":"w_boot1"}|',
                '{"type":"ATTR","ticket":64,"id":"wa_boot1"}||{"parentId":"w_boot1","key":"NET","value":"BOOT1"}|',
                '{"type":"WIRE","ticket":65,"id":"w_led"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":66,"id":"l_led"}||{"startX":240,"startY":220,"endX":260,"endY":220,"lineGroup":"w_led"}|',
                '{"type":"ATTR","ticket":67,"id":"wa_led"}||{"parentId":"w_led","key":"NET","value":"LED_STAT"}|',
                '{"type":"WIRE","ticket":68,"id":"w_scl"}||{"zIndex":1}|',
                '{"type":"LINE","ticket":69,"id":"l_scl"}||{"startX":240,"startY":210,"endX":260,"endY":210,"lineGroup":"w_scl"}|',
                '{"type":"ATTR","ticket":70,"id":"wa_scl"}||{"parentId":"w_scl","key":"NET","value":"I2C1_SCL"}|',
            ]
            (proj / "sch" / "Main" / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")

            res = generate_firmware_bundle(proj, tmp_path / "out")
            self.assertTrue(res["ok"], res)
            self.assertFalse(res["blocked"])
            self.assertEqual(res["verification"]["signal_coverage"], 1.0)
            self.assertTrue(res["syntax_check"]["ok"])

            hdr_text = Path(res["files"]["header"]).read_text(encoding="utf-8")
            for macro in ("PIN_NRST_NUM", "PIN_BOOT0_NUM", "PIN_OSC_IN_NUM", "PIN_SWDIO_NUM"):
                self.assertIn(macro, hdr_text)
            for forbidden_gpio in ("PIN_NRST_GPIO_MASK", "PIN_BOOT0_GPIO_MASK", "PIN_OSC_IN_GPIO_MASK", "PIN_SWDIO_GPIO_MASK"):
                self.assertNotIn(forbidden_gpio, hdr_text)
            self.assertIn("PIN_BOOT1_GPIO_MASK (1U << 2)", hdr_text)
            self.assertIn("禁止软件 GPIO 操作", hdr_text)

            src_text = Path(res["files"]["source"]).read_text(encoding="utf-8")
            for forbidden in ("PIN_NRST_NUM", "PIN_BOOT0_NUM", "PIN_OSC_IN_NUM", "PIN_SWDIO_NUM"):
                self.assertNotIn(forbidden, src_text)
            self.assertIn("LED_STAT: LED polarity unknown", src_text)
            self.assertNotIn("pinbridge_gpio_write(PIN_LED_STAT_NUM", src_text)

            # 新增 warning 诊断可翻译为中文且不阻断生成
            codes = {it["code"] for it in res["analysis"]["diagnostics"]["issues"]}
            self.assertIn("I2C_MISSING_PULLUP", codes)
            self.assertIn("FLOATING_COMPONENT_TERMINAL", codes)
            report_text = Path(res["files"]["report"]).read_text(encoding="utf-8")
            self.assertIn("I2C_MISSING_PULLUP", report_text)
            self.assertIn("FLOATING_COMPONENT_TERMINAL", report_text)
            self.assertIn("能力边界声明", report_text)

    def test_hal_stubs_do_not_fake_pass_by_default_and_isolate_simulation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = _make_sample_board(Path(tmp) / "proj", with_case_fault=False)
            res = generate_firmware_bundle(proj, Path(tmp) / "out")
            self.assertTrue(res["ok"], res)
            src_text = Path(res["files"]["source"]).read_text(encoding="utf-8")
            self.assertIn("PINBRIDGE_ERR_NOT_IMPLEMENTED", src_text)
            self.assertIn("#ifdef PINBRIDGE_SIMULATION_ONLY", src_text)
            self.assertIn("[SIMULATION]", src_text)
            # 默认未对接驱动分支必须返回未实现码，绝不能直接返回 0 / 1 伪报通过
            default_branch = src_text.split("#else", 1)[1].split("#endif", 1)[0]
            self.assertIn("return PINBRIDGE_ERR_NOT_IMPLEMENTED;", default_branch)
            self.assertNotIn("return PINBRIDGE_OK;", default_branch)
            self.assertNotIn("return 1;", default_branch)

    def test_verification_level_enum_distinguishes_compiled_static_and_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hdr = tmp_path / "board_pins.h"
            src = tmp_path / "bringup_test.c"
            hdr.write_text("#ifndef T_H\n#define T_H\n#define PIN_A_NUM 1 /* @pinbridge pin=1 net=A */\n#endif\n", encoding="utf-8")
            src.write_text('#include "board_pins.h"\nint main(void) { return 0; }\n', encoding="utf-8")

            with patch("pinbridge_eda.verifier._detect_c_compiler", return_value=None):
                static_syn = check_c_syntax(hdr, src)
            self.assertTrue(static_syn["ok"])
            self.assertFalse(static_syn["compiler_checked"])
            self.assertEqual(static_syn["verification_level"], "static_only")
            self.assertEqual(resolve_verification_level({"ok": True}, static_syn), "static_only")

            fake_proc = MagicMock(returncode=0, stdout="", stderr="")
            with patch("pinbridge_eda.verifier._detect_c_compiler", return_value=("sdcc", "C:/sdcc.exe")), patch(
                "pinbridge_eda.verifier.subprocess.run", return_value=fake_proc
            ):
                comp_syn = check_c_syntax(hdr, src)
            self.assertTrue(comp_syn["ok"])
            self.assertTrue(comp_syn["compiler_checked"])
            self.assertEqual(comp_syn["verification_level"], "compiled")
            self.assertEqual(resolve_verification_level({"ok": True}, comp_syn), "compiled")
            self.assertEqual(resolve_verification_level({"ok": False}, comp_syn), "failed")

            bad_src = tmp_path / "broken.c"
            bad_src.write_text("int main(void) {\n", encoding="utf-8")
            fail_syn = check_c_syntax(hdr, bad_src)
            self.assertFalse(fail_syn["ok"])
            self.assertEqual(fail_syn["verification_level"], "failed")

    def test_verify_generated_header_preserves_duplicate_pin_numbers_without_overwrite(self) -> None:
        """验证主控出现重号引脚记录时，truth_pins_multi 保留全部候选而不静默覆盖。"""
        mcu_pinmap = {
            "designator": "U1",
            "pins": [
                {"pin_num": "1", "pin_name": "GPIO1", "net": "SIG_A", "role": "GPIO"},
                {"pin_num": "1", "pin_name": "ALT1", "net": "SIG_B", "role": "GPIO"},
            ],
        }
        hdr = "\n".join(
            [
                "#ifndef T_DUP_H",
                "#define T_DUP_H",
                "#define PIN_SIG_A_NUM 1 /* @pinbridge pin=1 net=SIG_A */",
                "#define PIN_SIG_B_NUM 1 /* @pinbridge pin=1 net=SIG_B */",
                "#endif",
            ]
        )
        res = verify_generated_header(hdr, mcu_pinmap)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["checked_pins"], 2)
        self.assertEqual(res["signal_coverage"], 1.0)

    @staticmethod
    def _make_sanity_test_project(
        root: Path,
        *,
        part_name: str,
        pin_names: list[str],
        connect_mcu_pins: int,
        board_wire_count: int = 6,
        is_mcu_cpu_attr: bool = True,
    ) -> Path:
        """构造纯合成工程：支持指定主控/非主控、引脚数、主控接网数与全板导线数。"""
        root.mkdir(parents=True, exist_ok=True)
        (root / "SanityDemo.eprj3").write_text(json.dumps({"name": "SanityDemo", "format": "folder"}), encoding="utf-8")
        sch_dir = root / "sch" / "Main"
        sch_dir.mkdir(parents=True, exist_ok=True)

        lines = [
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_ic"}|',
            '{"type":"META","ticket":2,"id":"META"}||{"docType":2}|',
        ]
        for idx, pname in enumerate(pin_names, start=1):
            py = idx * 10
            lines.extend(
                [
                    f'{{"type":"PIN","ticket":{10 + idx * 3},"id":"p{idx}"}}||{{"x":-20,"y":{py}}}|',
                    f'{{"type":"ATTR","ticket":{11 + idx * 3},"id":"pa{idx}n"}}||{{"parentId":"p{idx}","key":"Pin Number","value":"{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{12 + idx * 3},"id":"pa{idx}m"}}||{{"parentId":"p{idx}","key":"Pin Name","value":"{pname}"}}|',
                ]
            )

        lines.extend(
            [
                '{"type":"DOCHEAD","ticket":200}||{"docType":"SYMBOL","uuid":"sym_2p"}|',
                '{"type":"META","ticket":201,"id":"META"}||{"docType":2}|',
                '{"type":"PIN","ticket":202,"id":"sp1"}||{"x":-20,"y":0}|',
                '{"type":"ATTR","ticket":203,"id":"sa1"}||{"parentId":"sp1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":204,"id":"sa2"}||{"parentId":"sp1","key":"Pin Name","value":"1"}|',
                '{"type":"PIN","ticket":205,"id":"sp2"}||{"x":20,"y":0}|',
                '{"type":"ATTR","ticket":206,"id":"sa3"}||{"parentId":"sp2","key":"Pin Number","value":"2"}|',
                '{"type":"ATTR","ticket":207,"id":"sa4"}||{"parentId":"sp2","key":"Pin Name","value":"2"}|',
                '{"type":"DOCHEAD","ticket":300}||{"docType":"SCH_PAGE"}|',
                '{"type":"META","ticket":301,"id":"META"}||{"title":"P1"}|',
                '{"type":"COMPONENT","ticket":302,"id":"u1"}||{"x":100,"y":0}|',
                '{"type":"ATTR","ticket":303,"id":"ua1"}||{"parentId":"u1","key":"Designator","value":"U1"}|',
                f'{{"type":"ATTR","ticket":304,"id":"ua2"}}||{{"parentId":"u1","key":"Manufacturer Part","value":"{part_name}"}}|',
                '{"type":"ATTR","ticket":305,"id":"ua3"}||{"parentId":"u1","key":"Symbol","value":"sym_ic"}|',
            ]
        )
        if is_mcu_cpu_attr:
            lines.append('{"type":"ATTR","ticket":306,"id":"ua4"}||{"parentId":"u1","key":"CPU Core","value":"ARM Cortex-M"}|')

        # 为主控前 connect_mcu_pins 根脚接上带电阻闭环的导线（y=idx*10, x=80..40）
        t = 400
        for idx in range(1, connect_mcu_pins + 1):
            py = idx * 10
            net_name = "VCC" if idx == connect_mcu_pins and connect_mcu_pins >= 2 else f"SIG_{idx}"
            lines.extend(
                [
                    f'{{"type":"COMPONENT","ticket":{t},"id":"rm{idx}"}}||{{"x":20,"y":{py}}}|',
                    f'{{"type":"ATTR","ticket":{t + 1},"id":"rma{idx}"}}||{{"parentId":"rm{idx}","key":"Designator","value":"RM{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{t + 2},"id":"rmb{idx}"}}||{{"parentId":"rm{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"WIRE","ticket":{t + 3},"id":"wm{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{t + 4},"id":"lm{idx}"}}||{{"startX":40,"startY":{py},"endX":80,"endY":{py},"lineGroup":"wm{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{t + 5},"id":"wma{idx}"}}||{{"parentId":"wm{idx}","key":"NET","value":"{net_name}"}}|',
                ]
            )
            t += 10

        # 其余外围电阻与导线放在远离主控引脚的坐标 (x=500..600)，确保不连到 U1
        extra_wires = max(0, board_wire_count - connect_mcu_pins)
        for idx in range(1, extra_wires + 1):
            py = 1000 + idx * 20
            net_name = f"AUX_NET_{idx}"
            lines.extend(
                [
                    f'{{"type":"COMPONENT","ticket":{t},"id":"ra{idx}"}}||{{"x":480,"y":{py}}}|',
                    f'{{"type":"ATTR","ticket":{t + 1},"id":"raa{idx}"}}||{{"parentId":"ra{idx}","key":"Designator","value":"RA{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{t + 2},"id":"rab{idx}"}}||{{"parentId":"ra{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"COMPONENT","ticket":{t + 3},"id":"rb{idx}"}}||{{"x":580,"y":{py}}}|',
                    f'{{"type":"ATTR","ticket":{t + 4},"id":"rba{idx}"}}||{{"parentId":"rb{idx}","key":"Designator","value":"RB{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{t + 5},"id":"rbb{idx}"}}||{{"parentId":"rb{idx}","key":"Symbol","value":"sym_2p"}}|',
                    f'{{"type":"WIRE","ticket":{t + 6},"id":"wa{idx}"}}||{{"zIndex":1}}|',
                    f'{{"type":"LINE","ticket":{t + 7},"id":"la{idx}"}}||{{"startX":500,"startY":{py},"endX":560,"endY":{py},"lineGroup":"wa{idx}"}}|',
                    f'{{"type":"ATTR","ticket":{t + 8},"id":"waa{idx}"}}||{{"parentId":"wa{idx}","key":"NET","value":"{net_name}"}}|',
                ]
            )
            t += 15

        (sch_dir / "P1.esch2").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return root

    def test_parse_sanity_guard_blocks_unconnected_mcu_in_strict_mode(self) -> None:
        """验证 16+ 脚主控解析连通为 0 时触发 MCU_UNCONNECTED_SUSPECT 并在严格模式下阻断放行。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pin_names = [f"P{i:02d}" for i in range(20)]
            pin_names[0] = "SWDIO"
            pin_names[1] = "PA0"
            pin_names[2] = "PA1"
            proj = self._make_sanity_test_project(
                tmp_path / "unconn_mcu",
                part_name="R7FA6E2BB3CNE",
                pin_names=pin_names,
                connect_mcu_pins=0,
                board_wire_count=4,
            )

            analysis = analyze_project(proj)
            self.assertIsNotNone(analysis["mcu"])
            self.assertEqual(analysis["mcu"]["total_pins"], 20)
            self.assertEqual(analysis["mcu"]["connected_pins"], 0)
            sanity_issues = [
                it for it in analysis["diagnostics"]["issues"] if it["code"] == "MCU_UNCONNECTED_SUSPECT"
            ]
            self.assertEqual(len(sanity_issues), 1)
            self.assertEqual(sanity_issues[0]["severity"], "error")
            self.assertTrue(any("MCU_UNCONNECTED_SUSPECT" in r for r in analysis["power_on_review"]["reasons"]))

            out_dir = tmp_path / "out_strict"
            res = generate_firmware_bundle(proj, out_dir)
            self.assertFalse(res["ok"])
            self.assertTrue(res["blocked"])
            self.assertEqual(res["block_category"], "PARSE_SANITY_WARNING")
            self.assertFalse((out_dir / "board_pins.h").exists())
            self.assertTrue((out_dir / "report.md").is_file())
            report_text = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("符号坐标变换", report_text)
            self.assertIn("导出网表", report_text)

            out_cli = tmp_path / "out_cli"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["generate", str(proj), "--out", str(out_cli), "--json"])
            self.assertEqual(rc, 1)
            cli_data = json.loads(buf.getvalue())
            self.assertEqual(cli_data["block_category"], "PARSE_SANITY_WARNING")
            self.assertIn("符号坐标变换", cli_data.get("live_fallback_hint", ""))

    def test_parse_sanity_guard_flags_extreme_low_connectivity_and_allows_override(self) -> None:
        """验证全板有正常导线但 24 脚主控仅 1 脚接网时触发阻断，且 --allow-warnings 可人工放行。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pin_names = [f"PA{i}" if i < 16 else f"PB{i - 16}" for i in range(24)]
            proj = self._make_sanity_test_project(
                tmp_path / "low_conn_mcu",
                part_name="STM32F103C8T6",
                pin_names=pin_names,
                connect_mcu_pins=1,
                board_wire_count=6,
            )

            analysis = analyze_project(proj)
            self.assertEqual(analysis["mcu"]["total_pins"], 24)
            self.assertEqual(analysis["mcu"]["connected_pins"], 1)
            self.assertTrue(
                any(it["code"] == "MCU_UNCONNECTED_SUSPECT" for it in analysis["diagnostics"]["issues"])
            )

            blocked_res = generate_firmware_bundle(proj, tmp_path / "out_blocked")
            self.assertFalse(blocked_res["ok"])
            self.assertTrue(blocked_res["blocked"])
            self.assertEqual(blocked_res["block_category"], "PARSE_SANITY_WARNING")

            override_res = generate_firmware_bundle(proj, tmp_path / "out_override", allow_warnings=True)
            self.assertTrue(override_res["ok"], override_res)
            self.assertFalse(override_res["blocked"])
            self.assertTrue((tmp_path / "out_override" / "board_pins.h").is_file())

    def test_parse_sanity_guard_does_not_false_positive_on_connected_mcu_or_non_mcu_board(self) -> None:
        """验证真实已连线主控与无 MCU 纯驱动板均不被误伤。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 场景 A：20 脚主控正常接网 4 脚（含信号 + 电源）
            mcu_pins = [f"PA{i}" if i < 16 else f"PB{i - 16}" for i in range(20)]
            proj_ok = self._make_sanity_test_project(
                tmp_path / "normal_mcu",
                part_name="STM32F103C8T6",
                pin_names=mcu_pins,
                connect_mcu_pins=4,
                board_wire_count=6,
            )
            res_ok = generate_firmware_bundle(proj_ok, tmp_path / "out_ok")
            self.assertTrue(res_ok["ok"], res_ok)
            self.assertFalse(res_ok["blocked"])
            self.assertFalse(
                any(it["code"] == "MCU_UNCONNECTED_SUSPECT" for it in res_ok["analysis"]["diagnostics"]["issues"])
            )

            # 场景 B：24 脚纯电机驱动芯片（非 MCU），0 脚接网应走 NO_MCU_FOUND
            drv_pins = ["REF", "RC2", "SLEEP#", "OUT2B", "LOAD1", "GND", "SENSE2", "OUT2A", "STEP", "DIR", "MS1", "VDD"] * 2
            proj_drv = self._make_sanity_test_project(
                tmp_path / "non_mcu_drv",
                part_name="A3967SLBTR-T",
                pin_names=drv_pins,
                connect_mcu_pins=0,
                board_wire_count=5,
                is_mcu_cpu_attr=False,
            )
            res_drv = generate_firmware_bundle(proj_drv, tmp_path / "out_drv")
            self.assertFalse(res_drv["ok"])
            self.assertTrue(res_drv["blocked"])
            self.assertTrue(res_drv["firmware_skipped"])
            self.assertEqual(res_drv["block_category"], "NO_MCU_FOUND")
            self.assertIsNone(res_drv["analysis"]["mcu"])
            self.assertFalse(
                any(it["code"] == "MCU_UNCONNECTED_SUSPECT" for it in res_drv["analysis"]["diagnostics"]["issues"])
            )

    def test_esp32_gpio_port_bit_macro_extraction_and_64bit_mask(self) -> None:
        """验证 ESP32 系列 GPIO<n> 宏字段提取与 >=32 位引脚的 1ULL 掩码。"""
        fake_analysis = {
            "project_name": "esp32_p4_test",
            "mcu": {
                "designator": "U1",
                "name": "ESP32-P4NRW32X",
                "footprint": "QFN-104",
                "pins": [
                    {
                        "pin_num": "7",
                        "pin_name": "GPIO7",
                        "net": "TP_SDA",
                        "role": "I2C",
                        "software_gpio": True,
                        "peers": [],
                    },
                    {
                        "pin_num": "69",
                        "pin_name": "GPIO37",
                        "net": "UART0_TX",
                        "role": "UART",
                        "software_gpio": True,
                        "peers": [],
                    },
                ],
            },
        }
        hdr = render_board_pins_h(fake_analysis)
        self.assertIn('#define PIN_TP_SDA_GPIO_PORT "GPIO"', hdr)
        self.assertIn("#define PIN_TP_SDA_GPIO_BIT 7U", hdr)
        self.assertIn("#define PIN_TP_SDA_GPIO_MASK (1U << 7)", hdr)
        self.assertIn('#define PIN_UART0_TX_GPIO_PORT "GPIO"', hdr)
        self.assertIn("#define PIN_UART0_TX_GPIO_BIT 37U", hdr)
        self.assertIn("#define PIN_UART0_TX_GPIO_MASK (1ULL << 37)", hdr)

    def test_verify_generated_header_supports_spaces_in_sheet_or_net_names(self) -> None:
        """验证含空格图页名匿名网络（如 Core User:N$1）可被 @pinbridge 注释正则完整匹配。"""
        mcu_pinmap = {
            "designator": "U1",
            "pins": [
                {"pin_num": "73", "pin_name": "GPIO73", "net": "Core User:N$4", "role": "GPIO"},
                {"pin_num": "74", "pin_name": "GPIO74", "net": "LED_STATUS", "role": "LED"},
            ],
        }
        hdr = "\n".join(
            [
                "#ifndef T_SPACE_H",
                "#define T_SPACE_H",
                "#define PIN_CORE_USER_N_4_NUM 73 /* @pinbridge pin=73 net=Core User:N$4 */",
                "#define PIN_LED_STATUS_NUM 74 /* @pinbridge pin=74 net=LED_STATUS */",
                "#endif",
            ]
        )
        res = verify_generated_header(hdr, mcu_pinmap)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["checked_pins"], 2)
        self.assertEqual(res["signal_coverage"], 1.0)

    def test_verifier_ignores_commented_macros_and_blocks_orphan_package_pin(self) -> None:
        """蓝图 #9：块注释内旧宏不误杀合法宏，未关联的独立 *_PACKAGE_PIN 错定义必被拦截。"""
        mcu_pinmap = {
            "designator": "U1",
            "pins": [
                {"pin_num": "10", "pin_name": "PA0", "net": "LED_STATUS", "role": "LED"},
            ],
        }
        hdr_with_comments = "\n".join(
            [
                "#ifndef T_CMT_H",
                "#define T_CMT_H",
                "/* #define PIN_LED_STATUS_PACKAGE_PIN 99 */",
                "/*",
                " * #define PIN_LED_STATUS_NUM 88 /* @pinbridge pin=88 net=OLD */",
                " */",
                "#define PIN_LED_STATUS_NUM (10u) /* @pinbridge pin=10 net=LED_STATUS */",
                "#define PIN_LED_STATUS_PACKAGE_PIN 10U",
                "#endif",
            ]
        )
        ok_res = verify_generated_header(hdr_with_comments, mcu_pinmap)
        self.assertTrue(ok_res["ok"], ok_res)

        hdr_orphan_pkg = "\n".join(
            [
                "#ifndef T_PKG_H",
                "#define T_PKG_H",
                "#define PIN_LED_STATUS_NUM 10 /* @pinbridge pin=10 net=LED_STATUS */",
                "#define PIN_STRAY_PACKAGE_PIN 99",
                "#endif",
            ]
        )
        bad_res = verify_generated_header(hdr_orphan_pkg, mcu_pinmap)
        self.assertFalse(bad_res["ok"])
        self.assertIn("UNVERIFIED_PACKAGE_PIN", str(bad_res["errors"]))

    def test_failed_llm_generation_preserves_existing_valid_files_and_manual_check_exit_code(self) -> None:
        """蓝图 #10：生成失败时保护原有合法产物不覆写、pins 失败短路下游，且 MANUAL_CHECK 不计入自动 passed。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "proj", with_case_fault=False)
            out_dir = tmp_path / "out"

            first_res = generate_firmware_bundle(proj, out_dir)
            self.assertTrue(first_res["ok"], first_res)
            orig_hdr = (out_dir / "board_pins.h").read_text(encoding="utf-8")
            orig_src = (out_dir / "bringup_test.c").read_text(encoding="utf-8")
            self.assertNotIn("manual_checks += 1; passed += 1;", orig_src)
            self.assertIn("manual_checks += 1;", orig_src)

            calls: list[str] = []

            def _bad_pins_client(messages):
                calls.append(messages[0]["content"])
                return {"content": "```c\n#ifndef BAD_H\n#define BAD_H\n/* broken */\n#endif\n```", "model": "bad-m"}

            fail_res = generate_firmware_bundle(
                proj,
                out_dir,
                llm_client_fn=_bad_pins_client,
                max_llm_retries=0,
                llm_model_name="bad-m",
                llm_full_suite=True,
            )
            self.assertFalse(fail_res["ok"])
            self.assertTrue(fail_res["llm"]["source_skipped"])
            # pins 失败后不应再调用 bringup_test.c 生成（仅 1 次 pins + 1 次 report）
            self.assertFalse(any("bringup_test.c" in c for c in calls))
            self.assertNotIn("header", fail_res["files"])
            self.assertNotIn("source", fail_res["files"])
            # 正式目录原有合法头文件与源文件必须完好保留
            self.assertEqual((out_dir / "board_pins.h").read_text(encoding="utf-8"), orig_hdr)
            self.assertEqual((out_dir / "bringup_test.c").read_text(encoding="utf-8"), orig_src)

    def test_bringup_five_state_exit_codes_and_c89_compile(self) -> None:
        """P0-1：5 态退出码宏、结构化日志与 SDCC/宿主编译器 C89 编译通过。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "proj", with_case_fault=False)
            out_dir = tmp_path / "out"
            res = generate_firmware_bundle(proj, out_dir)
            self.assertTrue(res["ok"], res)
            src_path = out_dir / "bringup_test.c"
            hdr_path = out_dir / "board_pins.h"
            src = src_path.read_text(encoding="utf-8")

            for macro in (
                "#define PINBRIDGE_TEST_PASS 0",
                "#define PINBRIDGE_TEST_FAIL 1",
                "#define PINBRIDGE_TEST_MANUAL 2",
                "#define PINBRIDGE_TEST_NOT_RUN 3",
                "#define PINBRIDGE_TEST_UNSUPPORTED 4",
                "#define PINBRIDGE_STATUS_MANUAL_CHECK PINBRIDGE_TEST_MANUAL",
            ):
                self.assertIn(macro, src)
            self.assertIn("Bring-up summary:", src)
            self.assertIn("if (total_stages <= 0) { return PINBRIDGE_TEST_NOT_RUN; }", src)
            self.assertIn("if (failed > 0) { return PINBRIDGE_TEST_FAIL; }", src)
            self.assertIn("if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }", src)
            self.assertIn("if (manual_checks > 0) { return PINBRIDGE_TEST_MANUAL; }", src)
            self.assertNotIn("manual_checks += 1; passed += 1;", src)

            syn_default = check_c_syntax(hdr_path, src_path)
            self.assertTrue(syn_default["ok"], syn_default)

            # 若本机存在 gcc/clang，额外实编译运行验证 5 态优先级退出码
            import shutil, subprocess
            cc = shutil.which("gcc") or shutil.which("clang")
            if cc:
                exe = tmp_path / "bringup_sim.exe"
                p = subprocess.run([cc, "-DPINBRIDGE_SIMULATION_ONLY", str(src_path), "-o", str(exe)], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stderr)
                r_manual = subprocess.run([str(exe)], capture_output=True)
                self.assertEqual(r_manual.returncode, 2)

                # 无 HAL 默认桩应返回 UNSUPPORTED (4)
                exe_unsup = tmp_path / "bringup_unsup.exe"
                p2 = subprocess.run([cc, str(src_path), "-o", str(exe_unsup)], capture_output=True, text=True)
                self.assertEqual(p2.returncode, 0, p2.stderr)
                r_unsup = subprocess.run([str(exe_unsup)], capture_output=True)
                self.assertEqual(r_unsup.returncode, 4)

    def test_led_unknown_polarity_skips_active_drive(self) -> None:
        """P0-2：结构化极性映射与未知/空值/含糊描述禁止默认高电平输出。"""
        from pinbridge_eda.firmware_gen import render_bringup_test_c

        analysis = {
            "project_name": "PolarityGuard",
            "mcu": {
                "designator": "U1",
                "name": "STM32F103C8T6",
                "footprint": "LQFP-48",
                "pins": [
                    {"pin_num": "10", "pin_name": "PA0", "net": "LED_HIGH", "role": "LED", "software_gpio": True, "active_polarity": "ACTIVE_HIGH", "polarity_summary": ""},
                    {"pin_num": "11", "pin_name": "PA1", "net": "LED_LOW", "role": "LED", "software_gpio": True, "active_polarity": "ACTIVE_LOW", "polarity_summary": ""},
                    {"pin_num": "12", "pin_name": "PA2", "net": "LED_UNK", "role": "LED", "software_gpio": True, "active_polarity": "UNKNOWN", "polarity_summary": "低电平有效"},
                    {"pin_num": "13", "pin_name": "PA3", "net": "LED_EMPTY", "role": "LED", "software_gpio": True, "polarity_summary": ""},
                    {"pin_num": "14", "pin_name": "PA4", "net": "LED_AMBIG", "role": "LED", "software_gpio": True, "polarity_summary": "高有效或低有效待确认"},
                ],
            },
            "components": [],
        }
        src = render_bringup_test_c(analysis)
        self.assertIn("pinbridge_gpio_write(PIN_LED_HIGH_NUM, 1)", src)
        self.assertIn("pinbridge_gpio_write(PIN_LED_LOW_NUM, 0)", src)
        for skipped in ("PIN_LED_UNK_NUM", "PIN_LED_EMPTY_NUM", "PIN_LED_AMBIG_NUM"):
            self.assertNotIn(f"pinbridge_gpio_init({skipped}", src)
            self.assertNotIn(f"pinbridge_gpio_write({skipped}", src)
        for net in ("LED_UNK", "LED_EMPTY", "LED_AMBIG"):
            self.assertIn(f"{net}: LED polarity unknown. Confirm schematic before enabling output.", src)

    def test_gpio_init_failure_short_circuits_read_write(self) -> None:
        """P0-3：GPIO init 失败或未实现时短路跳过后续 read/write。"""
        from pinbridge_eda.firmware_gen import render_bringup_test_c

        analysis = {
            "project_name": "InitShortCircuit",
            "mcu": {
                "designator": "U1",
                "name": "STM32F103C8T6",
                "footprint": "LQFP-48",
                "pins": [
                    {"pin_num": "10", "pin_name": "PA0", "net": "LED_RUN", "role": "LED", "software_gpio": True, "active_polarity": "ACTIVE_HIGH", "polarity_summary": "高电平有效"},
                    {"pin_num": "11", "pin_name": "PA1", "net": "KEY_USR", "role": "BUTTON", "software_gpio": True, "active_polarity": "ACTIVE_LOW", "polarity_summary": "低电平有效"},
                ],
            },
            "components": [],
        }
        src = render_bringup_test_c(analysis)
        self.assertIn("rc = pinbridge_gpio_init(PIN_KEY_USR_NUM, 0);", src)
        self.assertIn("if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {\n        unsupported += 1;\n    } else if (rc != PINBRIDGE_OK) {\n        failed += 1;\n    } else {\n        rc = pinbridge_gpio_read(PIN_KEY_USR_NUM);", src)
        self.assertIn("rc = pinbridge_gpio_init(PIN_LED_RUN_NUM, 1);", src)
        self.assertIn("if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {\n        unsupported += 1;\n    } else if (rc != PINBRIDGE_OK) {\n        failed += 1;\n    } else {\n        rc = pinbridge_gpio_write(PIN_LED_RUN_NUM, 1);", src)

    def test_failed_generation_warns_about_preserved_previous_files(self) -> None:
        """P0-4：复用输出目录生成失败时保留旧产物并在 guidance_zh 与报告中显著提示防误用。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = _make_sample_board(tmp_path / "proj", with_case_fault=False)
            out_dir = tmp_path / "out"
            first_res = generate_firmware_bundle(proj, out_dir)
            self.assertTrue(first_res["ok"], first_res)
            orig_hdr = (out_dir / "board_pins.h").read_bytes()
            orig_src = (out_dir / "bringup_test.c").read_bytes()

            def _bad_pins_client(_messages):
                return {"content": "```c\n#ifndef BAD_H\n#define BAD_H\n/* broken */\n#endif\n```", "model": "bad-m"}

            fail_res = generate_firmware_bundle(
                proj,
                out_dir,
                llm_client_fn=_bad_pins_client,
                max_llm_retries=0,
                llm_model_name="bad-m",
                llm_full_suite=True,
            )
            self.assertFalse(fail_res["ok"])
            self.assertEqual(fail_res["preserved_previous_files"], ["board_pins.h", "bringup_test.c"])
            self.assertIn("上一次成功生成", fail_res["guidance_zh"])
            report_text = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("历史产物防误用提醒", report_text)
            self.assertEqual((out_dir / "board_pins.h").read_bytes(), orig_hdr)
            self.assertEqual((out_dir / "bringup_test.c").read_bytes(), orig_src)

    def test_gpio_triplet_missing_and_legacy_headers(self) -> None:
        mcu = {"pins": [
            {"pin_num": "1", "pin_name": "PA0", "net": "LED1", "role": "LED"},
            {"pin_num": "2", "pin_name": "PB1", "net": "LED2", "role": "LED"},
        ]}
        analysis = {"mcu": mcu}
        nums = "".join(f"#define PIN_LED{i}_NUM {i} /* @pinbridge pin={i} net=LED{i} */\n" for i in (1, 2))

        def header(extra):
            return f"#ifndef LED_H\n#define LED_H\n{nums}{extra}#endif\n"

        ports = '#define PIN_LED1_GPIO_PORT "GPIOA"\n#define PIN_LED2_GPIO_PORT "GPIOB"\n'
        one = ports.splitlines()[0] + "\n#define PIN_LED1_GPIO_BIT 0U\n#define PIN_LED1_GPIO_MASK (1U << 0)\n"
        for extra, strict, checked, incomplete, omitted, status in (
            (ports, False, 0, 2, 0, "fail"),
            (one, False, 1, 1, 1, "fail"),
            ("", False, 0, 0, 2, "not_executed"),
            ("", True, 0, 2, 2, "fail"),
        ):
            with self.subTest(extra=extra, strict=strict):
                result = verify_generated_header(header(extra), mcu, require_gpio_macros=strict)
                self.assertEqual(result["ok"], not incomplete)
                self.assertEqual(sum("INCOMPLETE_GPIO_MAPPING" in e for e in result["errors"]), incomplete)
                self.assertEqual(result["gpio_mapping"], {
                    "checked": checked, "errors": incomplete, "incomplete": incomplete,
                    "omitted": omitted, "skipped_unmapped": 0,
                })
                mapping = build_verification_breakdown(analysis, result)["gpio_mapping"]
                self.assertEqual(mapping["status"], status)
                self.assertIn(f"省略未核验 {omitted}", mapping["display"])
        bad = verify_generated_header(header(ports.replace("GPIOA", "GPIOC")), mcu)
        self.assertTrue(any("GPIO_PORT_MISMATCH" in e for e in bad["errors"]))
        self.assertEqual(bad["gpio_mapping"]["errors"], 2)

    def test_verifier_gpio_derived_macros_cross_check(self) -> None:
        """P0-5：交叉校验 *_GPIO_PORT / *_GPIO_BIT / *_GPIO_MASK、移位位宽与专用脚禁定义。"""
        mcu_pinmap = {
            "pins": [
                {"pin_num": "10", "pin_name": "PA0", "net": "LED1", "role": "LED", "software_gpio": True},
                {"pin_num": "7", "pin_name": "NRST", "net": "NRST", "role": "RESET_BOOT", "software_gpio": False},
                {"pin_num": "37", "pin_name": "GPIO37", "net": "UART_TX", "role": "UART", "software_gpio": True},
            ]
        }
        good_hdr = (
            "#ifndef TEST_GPIO_H\n#define TEST_GPIO_H\n"
            "#define PIN_LED1_NUM 10 /* @pinbridge pin=10 net=LED1 */\n"
            '#define PIN_LED1_GPIO_PORT "GPIOA"\n'
            "#define PIN_LED1_GPIO_BIT 0U\n"
            "#define PIN_LED1_GPIO_MASK (1U << 0)\n"
            "#define PIN_NRST_NUM 7 /* @pinbridge pin=7 net=NRST */\n"
            "#define PIN_UART_TX_NUM 37 /* @pinbridge pin=37 net=UART_TX */\n"
            '#define PIN_UART_TX_GPIO_PORT "GPIO"\n'
            "#define PIN_UART_TX_GPIO_BIT 37U\n"
            "#define PIN_UART_TX_GPIO_MASK (1ULL << 37)\n"
            "#endif\n"
        )
        ok_res = verify_generated_header(good_hdr, mcu_pinmap)
        self.assertTrue(ok_res["ok"], ok_res)
        self.assertEqual(ok_res["gpio_mapping"], {"checked": 2, "errors": 0, "incomplete": 0, "omitted": 0, "skipped_unmapped": 0})

        bad_port = verify_generated_header(good_hdr.replace('"GPIOA"', '"GPIOB"'), mcu_pinmap)
        self.assertFalse(bad_port["ok"])
        self.assertTrue(any("GPIO_PORT_MISMATCH" in e and "GPIOA" in e and "GPIOB" in e for e in bad_port["errors"]), bad_port["errors"])

        bad_bit = verify_generated_header(good_hdr.replace("GPIO_BIT 0U", "GPIO_BIT 5U"), mcu_pinmap)
        self.assertFalse(bad_bit["ok"])
        self.assertTrue(any("GPIO_BIT_MISMATCH" in e for e in bad_bit["errors"]), bad_bit["errors"])

        bad_mask = verify_generated_header(good_hdr.replace("(1U << 0)", "(1U << 5)"), mcu_pinmap)
        self.assertFalse(bad_mask["ok"])
        self.assertTrue(any("GPIO_MASK_MISMATCH" in e for e in bad_mask["errors"]), bad_mask["errors"])

        overflow_mask = verify_generated_header(good_hdr.replace("(1ULL << 37)", "(1U << 37)"), mcu_pinmap)
        self.assertFalse(overflow_mask["ok"])
        self.assertTrue(any("GPIO_MASK_WIDTH_OVERFLOW" in e for e in overflow_mask["errors"]), overflow_mask["errors"])

        dedicated_hdr = good_hdr.replace("#endif\n", '#define PIN_NRST_GPIO_PORT "GPIOA"\n#endif\n')
        bad_ded = verify_generated_header(dedicated_hdr, mcu_pinmap)
        self.assertFalse(bad_ded["ok"])
        self.assertTrue(any("FORBIDDEN_DEDICATED_GPIO_MACRO" in e for e in bad_ded["errors"]), bad_ded["errors"])

    def test_verifier_zero_expected_signal_pins_not_100_percent(self) -> None:
        """P0-6：无可核验信号脚（0/0）时不得返回 1.0 或显示 100.0%。"""
        from pinbridge_eda.firmware_gen import render_markdown_report

        mcu_pinmap = {"pins": [{"pin_num": "1", "pin_name": "VDD", "net": "VCC_3V3", "role": "POWER"}]}
        hdr = "#ifndef NO_SIG_H\n#define NO_SIG_H\n#endif\n"
        res = verify_generated_header(hdr, mcu_pinmap)
        self.assertTrue(res["ok"], res)
        self.assertIsNone(res["signal_coverage"])
        self.assertFalse(res["coverage_applicable"])
        self.assertIn("无可核验信号脚", res["coverage_display"])

        report = render_markdown_report(
            {
                "project_name": "PowerOnly",
                "mcu": {
                    "designator": "U1",
                    "name": "PWR_ONLY_MCU",
                    "footprint": "QFN",
                    "lcsc_id": "",
                    "connected_pins": 1,
                    "total_pins": 1,
                    **mcu_pinmap,
                },
                "diagnostics": {},
                "component_count": 1,
            },
            [],
            verify_res=res,
        )
        self.assertIn("无可核验信号脚", report)
        self.assertNotIn("100.0%", report)

    def test_verification_breakdown_and_report_matrix(self) -> None:
        """P0.5：分项验证结果拆清 6 项维度并透明展示自检模式与跳过原因。"""
        from pinbridge_eda.firmware_gen import build_verification_breakdown, render_markdown_report

        analysis = {
            "project_name": "BreakdownDemo",
            "mcu": {
                "designator": "U1",
                "name": "STM32F103C8T6",
                "footprint": "LQFP48",
                "lcsc_id": "C8734",
                "connected_pins": 3,
                "total_pins": 48,
                "pins": [
                    {"pin_num": "1", "pin_name": "PA0", "net": "LED_UNKNOWN", "role": "LED", "active_polarity": "UNKNOWN", "software_gpio": True},
                    {"pin_num": "2", "pin_name": "PA1", "net": "KEY_BTN", "role": "BUTTON", "active_polarity": "ACTIVE_LOW", "software_gpio": True},
                    {"pin_num": "3", "pin_name": "PB6", "net": "I2C1_SCL", "role": "I2C", "software_gpio": True},
                ],
            },
            "diagnostics": {},
            "component_count": 3,
        }
        verify_res = {
            "ok": True,
            "checked_pins": 3,
            "expected_signal_pins": 3,
            "signal_coverage": 1.0,
            "coverage_applicable": True,
            "coverage_display": "100.0% (3/3)",
            "gpio_mapping": {"checked": 3, "errors": 0, "incomplete": 0, "omitted": 0, "skipped_unmapped": 0},
        }
        syntax_res = {"ok": True, "compiler_checked": True, "compiler": "sdcc"}
        bd = build_verification_breakdown(analysis, verify_res=verify_res, syntax_res=syntax_res)
        for key in ("netlist_coverage", "gpio_mapping", "polarity_and_mux", "c_syntax", "target_sdk_build", "hardware_validation", "bringup_mode_summary"):
            self.assertIn(key, bd)
        self.assertEqual(bd["netlist_coverage"]["status"], "pass")
        self.assertEqual(bd["gpio_mapping"]["status"], "pass")
        self.assertEqual(bd["polarity_and_mux"]["auto_confirmed"], 1)
        self.assertEqual(bd["polarity_and_mux"]["unknown"], 1)
        self.assertEqual(bd["polarity_and_mux"]["mux_unverified"], 1)
        self.assertEqual(bd["target_sdk_build"]["status"], "not_executed")
        self.assertEqual(bd["hardware_validation"]["status"], "not_executed")
        self.assertIn("LED_UNKNOWN", bd["bringup_mode_summary"]["unknown_polarity_skipped"])
        self.assertIn("sdcc -c", bd["c_syntax"]["display"])

        report = render_markdown_report(analysis, [], verify_res=verify_res, syntax_res=syntax_res, verification_breakdown=bd)
        self.assertIn("### 分项验证结果", report)
        self.assertIn("目标 SDK 构建", report)
        self.assertIn("实板验证", report)
        self.assertIn("未执行", report)
        self.assertIn("LED_UNKNOWN", report)
        self.assertIn("spi_devices", report)

        # 0/0 场景不得显示 100%
        zero_bd = build_verification_breakdown(
            {"mcu": {"designator": "U1", "name": "PWR_ONLY", "pins": []}},
            verify_res={"ok": True, "checked_pins": 0, "expected_signal_pins": 0, "signal_coverage": None, "coverage_applicable": False, "coverage_display": "无可核验信号脚 (0/0)"},
            syntax_res={"ok": True, "compiler_checked": False, "compiler": None},
        )
        self.assertEqual(zero_bd["netlist_coverage"]["status"], "not_applicable")
        self.assertIn("无可核验信号脚", zero_bd["netlist_coverage"]["display"])
        self.assertNotIn("100%", zero_bd["netlist_coverage"]["display"])
        self.assertEqual(zero_bd["c_syntax"]["status"], "static_only")

    def test_parse_gpio_port_bit_io_and_hyphen_separators(self) -> None:
        from pinbridge_eda.verifier import parse_gpio_port_bit

        self.assertEqual(parse_gpio_port_bit("IO4"), ("GPIO", 4))
        self.assertEqual(parse_gpio_port_bit("IO04"), ("GPIO", 4))
        self.assertEqual(parse_gpio_port_bit("IO48"), ("GPIO", 48))
        self.assertEqual(parse_gpio_port_bit("PA0-WKUP"), ("GPIOA", 0))
        self.assertEqual(parse_gpio_port_bit("PC13-TAMPER-RTC"), ("GPIOC", 13))
        self.assertEqual(parse_gpio_port_bit("PB3(JTDO)"), ("GPIOB", 3))
        for bad in ("VDD_IO1", "VCC_IO2", "SDIO0", "SWDIO"):
            self.assertIsNone(parse_gpio_port_bit(bad), bad)

    def test_verifier_gpio_pin_all_esp_gpio_config_alias_and_io034(self) -> None:
        from pinbridge_eda.verifier import verify_bringup_source_constraints

        stm_mcu = {
            "name": "STM32F103C8T6",
            "pins": [
                {
                    "pin_num": "14",
                    "pin_name": "PA4",
                    "net": "CTRL_LED",
                    "role": "LED",
                    "active_polarity": "ACTIVE_LOW",
                    "exclude_from_bringup": True,
                }
            ],
        }
        c99_agg = (
            "extern void HAL_GPIO_Init(int, void *);\n"
            "#define GPIOA 1\n"
            "GPIO_InitTypeDef cfg = { .Pin = GPIO_PIN_All, .Mode = GPIO_MODE_OUTPUT_PP };\n"
            "HAL_GPIO_Init(GPIOA, &cfg);\n"
        )
        res_all = verify_bringup_source_constraints(c99_agg, stm_mcu)
        self.assertFalse(res_all["ok"], res_all)
        self.assertIn("EXCLUDED_PIN_USED", res_all["error_codes"])

        alias_src = (
            "#define PIN_CTRL_LED_NUM 14\n"
            "#define MY_HIDDEN_PIN PIN_CTRL_LED_NUM\n"
            "pinbridge_gpio_write(MY_HIDDEN_PIN, 1);\n"
        )
        hdr = "#define PIN_CTRL_LED_NUM 14 /* @pinbridge pin=14 net=CTRL_LED */\n"
        res_alias = verify_bringup_source_constraints(alias_src, stm_mcu, header_text=hdr)
        self.assertFalse(res_alias["ok"], res_alias)
        self.assertIn("EXCLUDED_PIN_USED", res_alias["error_codes"])

        esp_mcu = {
            "name": "ESP32",
            "pins": [
                {"pin_num": "6", "pin_name": "IO034", "net": "LED_IO34", "role": "LED", "active_polarity": "ACTIVE_HIGH"}
            ],
        }
        esp_out = (
            "gpio_config_t cfg = { .pin_bit_mask = (1ULL << 34), .mode = GPIO_MODE_OUTPUT };\n"
            "gpio_config(&cfg);\n"
        )
        res_esp_out = verify_bringup_source_constraints(esp_out, esp_mcu)
        self.assertFalse(res_esp_out["ok"], res_esp_out)
        self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", res_esp_out["error_codes"])

        esp_bit64 = (
            "gpio_config_t cfg = { .pin_bit_mask = BIT64(34), .mode = GPIO_MODE_OUTPUT };\n"
            "gpio_config(&cfg);\n"
        )
        self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", verify_bringup_source_constraints(esp_bit64, esp_mcu)["error_codes"])

        esp_in = (
            "gpio_config_t cfg = { .pin_bit_mask = (1ULL << 34), .mode = GPIO_MODE_INPUT };\n"
            "gpio_config(&cfg);\n"
        )
        self.assertTrue(verify_bringup_source_constraints(esp_in, esp_mcu)["ok"])

        esp_num = "gpio_set_level(GPIO_NUM_34, 1);\n"
        self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", verify_bringup_source_constraints(esp_num, esp_mcu)["error_codes"])

    def test_verifier_signed_shift31_casts_and_orphan_gpio_prefix(self) -> None:
        from pinbridge_eda.verifier import _parse_gpio_mask_expr, verify_generated_header

        self.assertEqual(_parse_gpio_mask_expr("1 << 31"), (False, None, "GPIO_MASK_WIDTH_OVERFLOW"))
        self.assertEqual(_parse_gpio_mask_expr("((uint32_t)1 << 31)"), (True, 1 << 31, None))
        self.assertEqual(_parse_gpio_mask_expr("((uint64_t)1 << 37)"), (True, 1 << 37, None))

        mcu = {
            "pins": [
                {"pin_num": "10", "pin_name": "PA0", "net": "LED1", "role": "LED", "software_gpio": True}
            ]
        }
        header = (
            "#ifndef BOARD_PINS_H\n"
            "#define BOARD_PINS_H\n"
            "#define PIN_LED1_NUM 10 /* @pinbridge pin=10 net=LED1 */\n"
            "#define PIN_LED1_PACKAGE_PIN 10u\n"
            "#define PIN_LED1_GPIO_PORT \"GPIOA\"\n"
            "#define PIN_LED1_GPIO_BIT 0u\n"
            "#define PIN_LED1_GPIO_MASK (1u << 0)\n"
            "#define LED1_TYPO_GPIO_PORT \"GPIOA\"\n"
            "#define LED1_TYPO_GPIO_MASK (1u << 40)\n"
            "#endif\n"
        )
        res = verify_generated_header(header, mcu)
        self.assertFalse(res["ok"], res)
        self.assertTrue(any("UNVERIFIED_GPIO_MACRO" in e for e in res["errors"]), res["errors"])

    def test_verifier_paren_alias_header_gpio_config_and_breakdown_isolation(self) -> None:
        from pinbridge_eda.firmware_gen import build_verification_breakdown
        from pinbridge_eda.verifier import parse_gpio_port_bit, verify_bringup_source_constraints

        # 1. 带括号宏别名（.c 与头文件定义）均不可绕过 EXCLUDED_PIN_USED / L4_INPUT_ONLY_PIN_OUTPUT
        stm_mcu = {
            "name": "STM32F103C8T6",
            "pins": [
                {
                    "pin_num": "14",
                    "pin_name": "PA4",
                    "net": "CTRL_LED",
                    "role": "LED",
                    "active_polarity": "ACTIVE_LOW",
                    "exclude_from_bringup": True,
                }
            ],
        }
        hdr_stm = (
            "#define PIN_CTRL_LED_NUM 14 /* @pinbridge pin=14 net=CTRL_LED */\n"
            "#define PIN_CTRL_LED_GPIO_BIT 4u\n"
            "#define HDR_ALIAS_PIN (PIN_CTRL_LED_NUM)\n"
        )
        res_c_paren = verify_bringup_source_constraints(
            "#define MY_HIDDEN_PIN (PIN_CTRL_LED_NUM)\npinbridge_gpio_write(MY_HIDDEN_PIN, 1);\n",
            stm_mcu,
            header_text=hdr_stm,
        )
        self.assertIn("EXCLUDED_PIN_USED", res_c_paren["error_codes"], res_c_paren)

        res_hdr_paren = verify_bringup_source_constraints(
            "pinbridge_gpio_write(HDR_ALIAS_PIN, 1);\n",
            stm_mcu,
            header_text=hdr_stm,
        )
        self.assertIn("EXCLUDED_PIN_USED", res_hdr_paren["error_codes"], res_hdr_paren)

        # 确认 PIN_PA4_GPIO_BIT=4u 不会误撞另一个 pin_num="4" 的排除脚
        stm_collision = {
            "name": "STM32F103C8T6",
            "pins": [
                {"pin_num": "4", "pin_name": "PC15", "net": "EXC4", "role": "GPIO", "exclude_from_bringup": True},
                {"pin_num": "14", "pin_name": "PA4", "net": "OK_PA4", "role": "GPIO", "exclude_from_bringup": False},
            ],
        }
        hdr_collision = (
            "#define PIN_EXC4_NUM 4 /* @pinbridge pin=4 net=EXC4 */\n"
            "#define PIN_OK_PA4_NUM 14 /* @pinbridge pin=14 net=OK_PA4 */\n"
            "#define PIN_OK_PA4_GPIO_BIT 4u\n"
        )
        res_no_collision = verify_bringup_source_constraints(
            "pinbridge_gpio_write(PIN_OK_PA4_GPIO_BIT, 1);\n",
            stm_collision,
            header_text=hdr_collision,
        )
        self.assertTrue(res_no_collision["ok"], res_no_collision)

        # 2. ESP-IDF 带括号别名与 gpio_config 引用头文件宏/GPIO_NUM_34 均须拦截，GPIO_MODE_INPUT 放行
        esp_mcu = {
            "name": "ESP32",
            "pins": [
                {"pin_num": "6", "pin_name": "IO034", "net": "LED_IO34", "role": "LED", "active_polarity": "ACTIVE_HIGH"}
            ],
        }
        hdr_esp = (
            "#define PIN_LED_IO34_NUM 6 /* @pinbridge pin=6 net=LED_IO34 */\n"
            "#define PIN_LED_IO34_GPIO_PORT \"GPIO\"\n"
            "#define PIN_LED_IO34_GPIO_BIT 34u\n"
            "#define PIN_LED_IO34_GPIO_MASK (1ULL << 34)\n"
        )
        res_esp_paren = verify_bringup_source_constraints(
            "#define MY_GPIO (GPIO_NUM_34)\ngpio_set_level(MY_GPIO, 1);\n",
            esp_mcu,
            header_text=hdr_esp,
        )
        self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", res_esp_paren["error_codes"], res_esp_paren)

        for mask_expr in (
            "PIN_LED_IO34_GPIO_MASK",
            "(1ULL << PIN_LED_IO34_GPIO_BIT)",
            "(1ULL << GPIO_NUM_34)",
            "BIT64(GPIO_NUM_34)",
        ):
            src_out = f"gpio_config_t cfg = {{ .pin_bit_mask = {mask_expr}, .mode = GPIO_MODE_OUTPUT }};\ngpio_config(&cfg);\n"
            res_out = verify_bringup_source_constraints(src_out, esp_mcu, header_text=hdr_esp)
            self.assertIn("L4_INPUT_ONLY_PIN_OUTPUT", res_out["error_codes"], (mask_expr, res_out))
            src_in = f"gpio_config_t cfg = {{ .pin_bit_mask = {mask_expr}, .mode = GPIO_MODE_INPUT }};\ngpio_config(&cfg);\n"
            res_in = verify_bringup_source_constraints(src_in, esp_mcu, header_text=hdr_esp)
            self.assertTrue(res_in["ok"], (mask_expr, res_in))

        # 3. parse_gpio_port_bit 连字符反序别名与电源防误判
        self.assertEqual(parse_gpio_port_bit("BOOT1-PB2"), ("GPIOB", 2))
        self.assertEqual(parse_gpio_port_bit("WKUP-PA0"), ("GPIOA", 0))
        for bad in ("VDD-IO1", "VCC-IO2", "AVDD-IO0", "VDD_IO1", "VCC_IO2"):
            self.assertIsNone(parse_gpio_port_bit(bad), bad)

        # 4. 7 行矩阵第 1 行在物理脚 100% 覆盖且仅存在 GPIO 错误时保持 pass，真网表错误仍 fail
        dummy_analysis = {"mcu": {"designator": "U1", "name": "STM32F103C8T6", "pins": []}}
        bd_gpio_only = build_verification_breakdown(
            dummy_analysis,
            verify_res={
                "ok": False,
                "checked_pins": 39,
                "expected_signal_pins": 39,
                "signal_coverage": 1.0,
                "coverage_applicable": True,
                "coverage_display": "100.0% (39/39)",
                "gpio_mapping": {"checked": 28, "incomplete": 2, "omitted": 0, "errors": 2, "skipped_unmapped": 0},
                "errors": ["INCOMPLETE_GPIO_MAPPING: PIN_SWIO 缺少完整三元组"],
            },
            syntax_res={"ok": True, "compiler_checked": True, "compiler": "sdcc"},
        )
        self.assertEqual(bd_gpio_only["netlist_coverage"]["status"], "pass")
        self.assertEqual(bd_gpio_only["gpio_mapping"]["status"], "fail")

        bd_net_err = build_verification_breakdown(
            dummy_analysis,
            verify_res={
                "ok": False,
                "checked_pins": 39,
                "expected_signal_pins": 39,
                "signal_coverage": 1.0,
                "coverage_applicable": True,
                "coverage_display": "100.0% (39/39)",
                "gpio_mapping": {"checked": 28, "incomplete": 0, "omitted": 0, "errors": 0, "skipped_unmapped": 0},
                "errors": ["NET_MISMATCH: 第 10 行网络不符"],
            },
            syntax_res={"ok": True, "compiler_checked": True, "compiler": "sdcc"},
        )
        self.assertEqual(bd_net_err["netlist_coverage"]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
