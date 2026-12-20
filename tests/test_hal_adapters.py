"""独立 HAL 适配层（generic / STM32 HAL）、防覆盖保护与 I2C NACK 故障替身单测。"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from pinbridge_eda.cli import main as cli_main
from pinbridge_eda.firmware_gen import generate_firmware_bundle, render_bringup_test_c
from pinbridge_eda.hal_adapters import (
    render_generic_hal_c,
    render_pinbridge_hal_h,
    render_stm32_hal_c,
    render_stm32_makefile_example,
    write_hal_file_protected,
)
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


if __name__ == "__main__":
    unittest.main()
