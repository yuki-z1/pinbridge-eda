"""独立 HAL 适配层（generic / STM32 HAL）、防覆盖保护与 I2C NACK 故障替身单测。"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from contextlib import redirect_stdout
from unittest.mock import patch

from pinbridge_eda.cli import main as cli_main
from pinbridge_eda.firmware_gen import (
    build_verification_breakdown,
    generate_firmware_bundle,
    render_board_pins_h,
    render_bringup_test_c,
)
from pinbridge_eda.hal_adapters import (
    SUPPORTED_HAL_TARGETS,
    render_ch32_hal_c,
    render_ch32_makefile_example,
    render_esp32_cmake_example,
    render_esp32_hal_c,
    render_generic_hal_c,
    render_pinbridge_hal_h,
    render_stc51_hal_c,
    render_stm32_hal_c,
    render_stm32_makefile_example,
    write_hal_file_protected,
)
from pinbridge_eda.verifier import parse_8051_port_bit, verify_hal_source
from pinbridge_eda.web import service

ROOT = Path(__file__).resolve().parent.parent


def _find_sdcc() -> str | None:
    found = shutil.which("sdcc")
    if found:
        return found
    win_default = Path(r"C:\Program Files\SDCC\bin\sdcc.exe")
    return str(win_default) if win_default.is_file() else None


class TestHalAdapters(unittest.TestCase):
    def test_stm32_hal_maps_package_pin_to_port_and_bitmask(self) -> None:
        """STM32 HAL 适配层显式把封装脚号 *_NUM 查表映射为 GPIOx / GPIO_PIN_x。"""
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "stm32_out"
            bundle = generate_firmware_bundle(ex01, out_dir, hal_target="stm32")
            self.assertTrue(bundle["ok"], bundle.get("verification"))
            self.assertEqual(bundle["hal_target"], "stm32")
            self.assertEqual(bundle["verification_breakdown"]["target_sdk_build"]["status"], "not_executed")

            hal_h = out_dir / "pinbridge_hal.h"
            stm32_c = out_dir / "hal" / "stm32_hal.c"
            generic_c = out_dir / "hal" / "generic.c"
            mk_file = out_dir / "hal" / "Makefile.stm32.example"
            for fp in (hal_h, stm32_c, generic_c, mk_file):
                self.assertTrue(fp.is_file(), f"缺少 {fp}")

            c_text = stm32_c.read_text(encoding="utf-8")
            self.assertIn("k_gpio_map[]", c_text)
            self.assertIn("find_gpio_entry(pin_num)", c_text)
            self.assertIn("GPIO_PIN_", c_text)
            self.assertIn("HAL_GPIO_WritePin(entry->port, entry->pin_mask", c_text)

            bringup_text = (out_dir / "bringup_test.c").read_text(encoding="utf-8")
            self.assertIn('#include "pinbridge_hal.h"', bringup_text)
            self.assertIn("I2C probe FAIL [NACK]:", bringup_text)
            header = hal_h.read_text(encoding="utf-8")
            self.assertIn("#define PINBRIDGE_STATUS_UNSUPPORTED PINBRIDGE_ERR_NOT_IMPLEMENTED", header)
            self.assertIn("int pinbridge_bringup_run(void);", header)
            self.assertIn("int pinbridge_stm32_bind_i2c(", header)
            self.assertIn("int pinbridge_bringup_run(void) {", bringup_text)
            self.assertIn("#ifndef PINBRIDGE_NO_MAIN\nint main(void) {\n    return pinbridge_bringup_run();\n}\n#endif", bringup_text)

    def test_standalone_main_is_unconditional(self) -> None:
        source = render_bringup_test_c({"mcu": {"name": "demo", "pins": []}}, use_hal_header=False)
        self.assertIn("int main(void) {", source)
        self.assertNotIn("pinbridge_bringup_run", source)
        self.assertNotIn("PINBRIDGE_NO_MAIN", source)

    def test_stm32_gpio_clocks(self) -> None:
        source = render_stm32_hal_c({"mcu": {"pins": []}})
        for letter in "ABCDEFGHIJK":
            port = f"GPIO{letter}"
            enable = f"__HAL_RCC_{port}_CLK_ENABLE"
            self.assertIn(f"#if defined({port}) && defined({enable})\n"
                          f"    if (port == {port}) {{ {enable}(); return; }}\n#endif", source)
        self.assertLess(source.index("pinbridge_enable_gpio_clock(entry->port);"),
                        source.index("HAL_GPIO_Init(entry->port, &init);"))

    def test_stm32_probe_statuses(self) -> None:
        source = render_stm32_hal_c({"mcu": {"pins": []}})
        enabled, fallback = source.split("#ifdef HAL_I2C_MODULE_ENABLED")[1].split("#else")
        self.assertIn("int pinbridge_stm32_bind_i2c(", enabled)
        self.assertIn("dev_addr_7bit < 0x08U || dev_addr_7bit > 0x77U", enabled)
        self.assertIn("HAL_I2C_IsDeviceReady(entry->hi2c, (uint16_t)(entry->dev_addr_7bit << 1), 2U, 50U)", enabled)
        self.assertIn("if (status == HAL_OK) { return PINBRIDGE_OK; }", enabled)
        self.assertIn("if (status == HAL_ERROR) { return PINBRIDGE_ERR_NACK; }\n    return PINBRIDGE_ERR_IO;", enabled)
        self.assertIn("if (entry == NULL || entry->hi2c == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }", enabled)
        for body in (fallback.split("#endif")[0], fallback.split("int pinbridge_spi_probe(int cs_pin)")[1].split("}")[0]):
            self.assertIn("return PINBRIDGE_STATUS_UNSUPPORTED;", body)
            self.assertNotIn("return PINBRIDGE_OK;", body)

    def test_stm32_l5_makefile(self) -> None:
        makefile = render_stm32_makefile_example({})
        for token in ("STM32CUBE_F1_DIR ?= $(HAL_ROOT)", "-DSTM32F103xB", "-DPINBRIDGE_NO_MAIN",
                      "firmware.elf", "firmware.bin", "arm-none-eabi-size", "\nobjects:",
                      "startup_stm32f103xb.s", "system_stm32f1xx.c", "stm32f1xx_hal_i2c.c",
                      "Windows 无 GNU make", "单行编译链接命令"):
            self.assertIn(token, makefile)
        self.assertRegex(makefile, r"(?m)^# arm-none-eabi-gcc .*main\.c .* -o build_l5/firmware\.elf$")
        self.assertNotRegex(makefile, r"(?i)Users|AppData")

    def test_hal_file_protection_preserves_user_edits(self) -> None:
        """用户手工修改 hal/stm32_hal.c 后重生成不得覆盖原文件，应另存 .new。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "hal" / "stm32_hal.c"
            r1 = write_hal_file_protected(target, "/* v1 */\nint x = 1;\n")
            self.assertFalse(r1["preserved_user_file"])
            self.assertTrue(target.is_file())

            # 未修改时重生成可直接更新
            r2 = write_hal_file_protected(target, "/* v2 */\nint x = 2;\n")
            self.assertFalse(r2["preserved_user_file"])
            self.assertIn("int x = 2;", target.read_text(encoding="utf-8"))

            # 用户手工修改后重生成必须保留原文件并生成 .new
            target.write_text(target.read_text(encoding="utf-8") + "// user custom init\n", encoding="utf-8")
            r3 = write_hal_file_protected(target, "/* v3 */\nint x = 3;\n")
            self.assertTrue(r3["preserved_user_file"])
            self.assertIn("// user custom init", target.read_text(encoding="utf-8"))
            new_file = target.with_name("stm32_hal.c.new")
            self.assertTrue(new_file.is_file())
            self.assertIn("int x = 3;", new_file.read_text(encoding="utf-8"))

    def test_generic_hal_and_nack_stub_compile_with_sdcc(self) -> None:
        """pinbridge_hal.h + hal/generic.c + bringup_test.c（含 NACK 故障替身）通过 SDCC 编译。"""
        sdcc = _find_sdcc()
        if not sdcc:
            self.skipTest("本机未安装 SDCC")
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "sdcc_hal"
            bundle = generate_firmware_bundle(ex01, out_dir, hal_target="stm32")
            self.assertTrue(bundle["ok"], bundle.get("syntax_check"))

            generic_c = out_dir / "hal" / "generic.c"
            bringup_c = out_dir / "bringup_test.c"
            gen_text = generic_c.read_text(encoding="utf-8")
            self.assertIn("PINBRIDGE_SIM_I2C_NACK_BUS", gen_text)
            self.assertIn("PINBRIDGE_ERR_NACK", gen_text)

            for src, rel_name in ((generic_c, "generic.rel"), (bringup_c, "bringup.rel")):
                proc = subprocess.run(
                    [
                        sdcc,
                        "-c",
                        "-DPINBRIDGE_SIMULATION_ONLY",
                        '-DPINBRIDGE_SIM_I2C_NACK_BUS="I2C1_SCL"',
                        f"-I{out_dir}",
                        str(src),
                        "-o",
                        str(out_dir / rel_name),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"SDCC 编译 {src.name} 失败: {proc.stdout}\n{proc.stderr}")

    def test_cli_hal_stm32_and_export_zip_whitelist(self) -> None:
        """CLI --hal stm32 正常生成；build_export_zip 安全保留 hal/ 白名单路径并拦 Zip Slip。"""
        ex01 = ROOT / "examples" / "01_normal_stm32_board"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "cli_hal"
            buf = io.StringIO()
            from contextlib import redirect_stdout

            with redirect_stdout(buf):
                rc = cli_main(["generate", str(ex01), "--out", str(out_dir), "--hal", "stm32"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertTrue((out_dir / "hal" / "stm32_hal.c").is_file())

            _zip_name, zip_bytes = service.build_export_zip(
                {
                    "board_name": "stm32_demo",
                    "files": [
                        {"filename": "pinbridge_hal.h", "content": "/* h */"},
                        {"filename": "hal/stm32_hal.c", "content": "/* c */"},
                        {"filename": "hal/generic.c", "content": "/* g */"},
                        {"filename": "../../evil.txt", "content": "blocked"},
                    ],
                }
            )
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = set(zf.namelist())
                self.assertIn("pinbridge_hal.h", names)
                self.assertIn("hal/stm32_hal.c", names)
                self.assertIn("hal/generic.c", names)
                self.assertNotIn("../../evil.txt", names)
                self.assertIn("evil.txt", names)

    def test_stm32_hal_skips_non_stm32_port_and_high_bit_pins(self) -> None:
        """非 STM32 端口或位号 >15（如 ESP32 GPIO37）不得写入 STM32 k_gpio_map。"""
        analysis = {
            "project_name": "MixedChip",
            "mcu": {
                "designator": "U1",
                "name": "MIXED_TEST",
                "pins": [
                    {"pin_num": "5", "pin_name": "PA5", "net": "LED_OK", "role": "LED", "software_gpio": True},
                    {"pin_num": "12", "pin_name": "GPIO37", "net": "IO_HIGH", "role": "GPIO", "software_gpio": True},
                ],
            },
        }
        c_text = render_stm32_hal_c(analysis)
        self.assertIn("GPIOA, GPIO_PIN_5", c_text)
        self.assertNotIn("GPIO_PIN_37", c_text)
        self.assertNotIn(", GPIO, ", c_text)
        self.assertIn("已跳过非 STM32 端口或超过 15 位的引脚", c_text)
        self.assertIn("12/GPIO37(IO_HIGH)", c_text)

    def test_supported_hal_targets_and_8051_port_parser(self) -> None:
        """验证 5 套 HAL 目标常量与 8051 端口/DIP-40 逆序 P0 解析。"""
        self.assertEqual(SUPPORTED_HAL_TARGETS, ("generic", "stm32", "stc51", "esp32", "ch32"))
        self.assertEqual(parse_8051_port_bit("P1.0"), ("P1", 0))
        self.assertEqual(parse_8051_port_bit("P2_7"), ("P2", 7))
        self.assertEqual(parse_8051_port_bit("D0", pin_num="39", mcu_name="STC89C52RC"), ("P0", 0))
        self.assertEqual(parse_8051_port_bit("D7", pin_num="32", mcu_name="STC89C52RC"), ("P0", 7))
        self.assertEqual(parse_8051_port_bit("LED1", pin_num="3", mcu_name="STC89C52RC"), ("P1", 2))
        self.assertIsNone(parse_8051_port_bit("EA/VPP", pin_num="31", mcu_name="STC89C52RC"))
        self.assertIsNone(parse_8051_port_bit("RST", pin_num="9", mcu_name="STC89C52RC"))

    def test_stc51_hal_generation_sdcc_compile_and_protection(self) -> None:
        """STC51 HAL 严格兼容 SDCC 4.5.0、跳过专用/排除脚、保留安全关断极性并支持 .new 防覆盖。"""
        sdcc = _find_sdcc()
        if not sdcc:
            self.skipTest("本机未安装 SDCC")
        analysis = {
            "project_name": "Stc51Demo",
            "mcu": {
                "designator": "U1",
                "name": "STC89C52RC-40I-PDIP40",
                "footprint": "DIP-40",
                "connected_pins": 8,
                "total_pins": 40,
                "pins": [
                    {"pin_num": "1", "pin_name": "P1.0", "net": "PWM_FAN", "role": "PWM", "active_polarity": "ACTIVE_LOW", "software_gpio": True, "exclude_from_bringup": True},
                    {"pin_num": "3", "pin_name": "P1.2", "net": "LED_G", "role": "LED", "active_polarity": "ACTIVE_LOW", "software_gpio": True},
                    {"pin_num": "4", "pin_name": "P1.3", "net": "LED_R", "role": "LED", "active_polarity": "ACTIVE_HIGH", "software_gpio": True},
                    {"pin_num": "12", "pin_name": "P3.2", "net": "KEY_SET", "role": "BUTTON", "software_gpio": True},
                    {"pin_num": "21", "pin_name": "P2.0", "net": "I2C_SCL", "role": "I2C", "software_gpio": True},
                    {"pin_num": "22", "pin_name": "P2.1", "net": "I2C_SDA", "role": "I2C", "software_gpio": True},
                    {"pin_num": "9", "pin_name": "RST", "net": "RST", "role": "RESET_BOOT", "software_gpio": False},
                    {"pin_num": "31", "pin_name": "EA/VPP", "net": "VCC", "role": "POWER", "software_gpio": False},
                ],
            },
        }
        with tempfile.TemporaryDirectory() as tmp, patch("pinbridge_eda.firmware_gen.analyze_project", return_value=analysis):
            out_dir = Path(tmp) / "stc51_out"
            bundle = generate_firmware_bundle(tmp, out_dir, hal_target="stc51")
            self.assertTrue(bundle["ok"], bundle.get("syntax_check"))
            self.assertEqual(bundle["hal_target"], "stc51")
            stc_c = out_dir / "hal" / "stc51_hal.c"
            self.assertTrue(stc_c.is_file())
            c_text = stc_c.read_text(encoding="utf-8")
            self.assertIn("pinbridge_stc51_safe_init", c_text)
            self.assertIn("pinbridge_stc51_bind_i2c", c_text)
            self.assertIn("PINBRIDGE_ERR_NOT_IMPLEMENTED", c_text)
            # 专用脚与人工排除脚严禁写入映射表
            self.assertNotIn("PIN_PWM_FAN_NUM", c_text)
            self.assertNotIn("PIN_RST_NUM", c_text)
            # LED_G 低有效关断电平为 1U，LED_R 高有效关断电平为 0U
            self.assertIn('{ PIN_LED_G_NUM, 1U, 0x04U, 1U, "LED_G" }', c_text)
            self.assertIn('{ PIN_LED_R_NUM, 1U, 0x08U, 0U, "LED_R" }', c_text)
            self.assertTrue(bundle["syntax_check"]["hal_verification"]["compiler_checked"])
            self.assertEqual(bundle["syntax_check"]["hal_verification"]["compiler"], "sdcc")

            # 手工修改后重生成不覆盖，另存 .new
            stc_c.write_text(c_text + "/* user edit */\n", encoding="utf-8")
            bundle2 = generate_firmware_bundle(tmp, out_dir, hal_target="stc51")
            self.assertTrue(bundle2["ok"])
            self.assertIn("stc51_hal.c.new", bundle2["preserved_user_hal_files"])

            # CLI verify --hal stc51 --hal-source 校验
            bp_h = out_dir / "board_pins.h"
            ver = verify_hal_source(
                c_text,
                "stc51",
                analysis,
                header_text=bp_h.read_text(encoding="utf-8"),
                hal_header_text=(out_dir / "pinbridge_hal.h").read_text(encoding="utf-8"),
                hal_file_path=stc_c,
                out_dir=out_dir,
            )
            self.assertTrue(ver["ok"], ver)
            self.assertTrue(ver["compiler_checked"])

    def test_esp32_hal_blocks_input_only_and_marks_non_l5(self) -> None:
        """ESP32 禁止纯输入脚输出，门禁拦截篡改 can_output=1。"""
        analysis = {
            "project_name": "Esp32Demo",
            "mcu": {
                "designator": "U1",
                "name": "ESP32-WROOM-32E",
                "footprint": "ESP32-WROOM",
                "connected_pins": 3,
                "total_pins": 38,
                "pins": [
                    {"pin_num": "6", "pin_name": "GPIO34", "net": "BTN_IN", "role": "BUTTON", "software_gpio": True},
                    {"pin_num": "24", "pin_name": "GPIO2", "net": "LED_OK", "role": "LED", "active_polarity": "ACTIVE_HIGH", "software_gpio": True},
                    {"pin_num": "3", "pin_name": "EN", "net": "CHIP_EN", "role": "RESET_BOOT", "software_gpio": False},
                ],
            },
        }
        with tempfile.TemporaryDirectory() as tmp, patch("pinbridge_eda.firmware_gen.analyze_project", return_value=analysis):
            out_dir = Path(tmp) / "esp32_out"
            bundle = generate_firmware_bundle(tmp, out_dir, hal_target="esp32")
            self.assertTrue(bundle["ok"], bundle.get("syntax_check"))
            esp_c = (out_dir / "hal" / "esp32_hal.c").read_text(encoding="utf-8")
            cmake_txt = (out_dir / "hal" / "CMakeLists.txt.esp32.example").read_text(encoding="utf-8")
            self.assertIn("ESP32 (ESP-IDF) HAL 适配层骨架", esp_c)
            self.assertIn("REQUIRES esp_driver_gpio esp_driver_i2c freertos", cmake_txt)
            self.assertIn('#elif defined(PINBRIDGE_ESP32_USE_LEGACY_I2C)\n#include "driver/i2c.h"\n#endif', esp_c)
            self.assertEqual(esp_c.count('#include "driver/i2c.h"'), 1)
            for token in (
                '__has_include("driver/i2c_master.h")', '#include "driver/i2c_master.h"',
                "#if defined(PINBRIDGE_ESP32_HAS_I2C_MASTER)", "i2c_master_get_bus_handle((i2c_port_num_t)",
                "i2c_master_probe(bus_handle, (uint16_t)g_esp32_i2c_bindings[i].dev_addr_7bit, 50)",
                "ESP_ERR_NOT_FOUND) ? PINBRIDGE_ERR_NACK : PINBRIDGE_ERR_IO",
                "memset(&cfg, 0, sizeof(cfg))", "(uint32_t)(level ? 1U : 0U)",
                "if (is_output && !entry->can_output)", "if (!entry->can_output)",
            ):
                self.assertIn(token, esp_c)
            self.assertIn("idf_component_register", cmake_txt)
            self.assertIn('{ PIN_BTN_IN_NUM, GPIO_NUM_34, 0, "BTN_IN" }', esp_c)
            self.assertIn('{ PIN_LED_OK_NUM, GPIO_NUM_2, 1, "LED_OK" }', esp_c)
            self.assertNotIn("PIN_CHIP_EN_NUM", esp_c)
            self.assertIn("未执行 ESP-IDF 目标工具链编译与链接", bundle["verification_breakdown"]["target_sdk_build"]["display"])

            # 篡改纯输入脚 can_output 为 1 时，门禁必须报错拦截
            tampered = esp_c.replace(
                '{ PIN_BTN_IN_NUM, GPIO_NUM_34, 0, "BTN_IN" }',
                '{ PIN_BTN_IN_NUM, GPIO_NUM_34, 1, "BTN_IN" }',
            )
            bad = verify_hal_source(tampered, "esp32", analysis, header_text=(out_dir / "board_pins.h").read_text(encoding="utf-8"))
            self.assertFalse(bad["ok"])
            self.assertTrue(any("HAL_ESP32_INPUT_ONLY_OUTPUT_ENABLED" in e for e in bad["errors"]), bad)

    def test_ch32_hal_deduplicates_clocks_and_skips_protected_pins(self) -> None:
        """CH32 自动去重端口时钟，排除 SWD 和人工排除脚。"""
        analysis = {
            "project_name": "Ch32Demo",
            "mcu": {
                "designator": "U1",
                "name": "CH32V203C8T6",
                "footprint": "LQFP-48",
                "connected_pins": 5,
                "total_pins": 48,
                "pins": [
                    {"pin_num": "10", "pin_name": "PA0", "net": "LED1", "role": "LED", "active_polarity": "ACTIVE_LOW", "software_gpio": True},
                    {"pin_num": "11", "pin_name": "PA1", "net": "LED2", "role": "LED", "active_polarity": "ACTIVE_HIGH", "software_gpio": True},
                    {"pin_num": "21", "pin_name": "PB10", "net": "I2C2_SCL", "role": "I2C", "software_gpio": True},
                    {"pin_num": "34", "pin_name": "PA13/SWDIO", "net": "SWDIO", "role": "SWD", "software_gpio": False},
                    {"pin_num": "12", "pin_name": "PA2", "net": "RELAY", "role": "GPIO", "software_gpio": True, "exclude_from_bringup": True},
                ],
            },
        }
        with tempfile.TemporaryDirectory() as tmp, patch("pinbridge_eda.firmware_gen.analyze_project", return_value=analysis):
            out_dir = Path(tmp) / "ch32_out"
            bundle = generate_firmware_bundle(tmp, out_dir, hal_target="ch32")
            self.assertTrue(bundle["ok"], bundle.get("syntax_check"))
            ch_c = (out_dir / "hal" / "ch32_hal.c").read_text(encoding="utf-8")
            self.assertIn("CH32 (WCH 标准外设库) HAL 适配层骨架", ch_c)
            self.assertIn("#define PINBRIDGE_CH32_USED_APB2_CLOCKS (RCC_APB2Periph_GPIOA | RCC_APB2Periph_GPIOB)", ch_c)
            self.assertNotIn("PIN_SWDIO_NUM", ch_c)
            self.assertNotIn("PIN_RELAY_NUM", ch_c)
            self.assertIn("RCC_APB2PeriphClockCmd(apb2_clock, ENABLE);", ch_c)
            self.assertIn("未执行 riscv-none-elf-gcc 目标 SDK 编译与链接", bundle["verification_breakdown"]["target_sdk_build"]["display"])
            mk = out_dir / "hal" / "Makefile.ch32.example"
            original = mk.read_text(encoding="utf-8")
            self.assertIn(render_ch32_makefile_example(analysis), original)
            for token in ("riscv-none-elf-gcc", "-march=rv32imac_zicsr_zifencei", "-std=gnu99", "-nostartfiles", "PINBRIDGE_NO_MAIN"):
                self.assertIn(token, original)
            self.assertNotRegex(original, r"(?i)Users|" + "App" + "Data")
            edited = original + "# custom\n"
            mk.write_text(edited, encoding="utf-8")
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                rc = cli_main(["generate", tmp, "--out", str(out_dir), "--hal", "ch32"])
            self.assertEqual(rc, 0, output.getvalue())
            self.assertEqual(mk.read_text(encoding="utf-8"), edited)
            self.assertEqual(mk.with_name(mk.name + ".new").read_text(encoding="utf-8"), original)

    def test_ch32_device_header_and_gpio_types(self) -> None:
        for model, header in (("CH32V203", "ch32v20x.h"), ("ch32v003", "ch32v00x.h"), ("CH32V307", "ch32v30x.h")):
            with self.subTest(model=model):
                source = render_ch32_hal_c({"mcu": {"name": model}})
                self.assertIn("#ifndef PINBRIDGE_CH32_HEADER", source)
                self.assertIn(f'#else\n#define PINBRIDGE_CH32_HEADER "{header}"\n#endif\n#endif\n#include PINBRIDGE_CH32_HEADER', source)
                self.assertIn("GPIO_InitTypeDef init = {0};", source)
                self.assertIn("!= (uint8_t)Bit_RESET", source)
                self.assertEqual(source.count("!I2C_CheckEvent("), 2)

    def test_verify_hal_source_blocks_forbidden_pins_and_missing_unimplemented_status(self) -> None:
        """门禁拦截 HAL 源码引用专用脚宏或缺失未实现返回码。"""
        analysis = {
            "project_name": "GateDemo",
            "mcu": {
                "designator": "U1",
                "name": "STM32F103C8T6",
                "pins": [
                    {"pin_num": "7", "pin_name": "NRST", "net": "NRST", "role": "RESET_BOOT", "software_gpio": False},
                    {"pin_num": "10", "pin_name": "PA0", "net": "LED1", "role": "LED", "software_gpio": True},
                ],
            },
        }
        bad = "int f(void) { return PIN_NRST_NUM; }\n"
        res = verify_hal_source(bad, "stm32", analysis)
        self.assertFalse(res["ok"])
        self.assertTrue(any("HAL_FORBIDDEN_PIN_REF" in e for e in res["errors"]), res)
        self.assertTrue(any("HAL_MISSING_UNIMPLEMENTED_STATUS" in e for e in res["errors"]), res)

        # 篡改端口/位号映射必须触发 HAL_PORT_BIT_MISMATCH
        tampered_stm32 = render_stm32_hal_c(analysis).replace("GPIOA, GPIO_PIN_0", "GPIOB, GPIO_PIN_1")
        res_tm = verify_hal_source(tampered_stm32, "stm32", analysis)
        self.assertFalse(res_tm["ok"])
        self.assertTrue(any("HAL_PORT_BIT_MISMATCH" in e for e in res_tm["errors"]), res_tm)

    def test_all_hal_targets_export_zip_whitelist(self) -> None:
        """build_export_zip 安全保留全部 5 套 HAL 的白名单子路径并拦截穿越。"""
        _name, zbytes = service.build_export_zip(
            {
                "board_name": "multi_hal",
                "files": [
                    {"filename": "pinbridge_hal.h", "content": "/* h */"},
                    {"filename": "hal/stm32_hal.c", "content": "/* stm32 */"},
                    {"filename": "hal/stc51_hal.c", "content": "/* stc51 */"},
                    {"filename": "hal/esp32_hal.c", "content": "/* esp32 */"},
                    {"filename": "hal/CMakeLists.txt.esp32.example", "content": "# cmake"},
                    {"filename": "hal/ch32_hal.c", "content": "/* ch32 */"},
                    {"filename": "hal/Makefile.ch32.example", "content": "# ch32"},
                    {"filename": "hal/generic.c", "content": "/* generic */"},
                    {"filename": "hal/../../escape.txt", "content": "blocked"},
                ],
            }
        )
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            names = set(zf.namelist())
            for expected in (
                "hal/stm32_hal.c",
                "hal/stc51_hal.c",
                "hal/esp32_hal.c",
                "hal/CMakeLists.txt.esp32.example",
                "hal/ch32_hal.c",
                "hal/Makefile.ch32.example",
                "hal/generic.c",
            ):
                self.assertIn(expected, names)
            self.assertNotIn("hal/../../escape.txt", names)


if __name__ == "__main__":
    unittest.main()
