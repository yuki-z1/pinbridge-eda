"""Offline regression tests for cross-family GPIO restrictions and HAL mapping checks."""

import unittest

from pinbridge_eda.hal_adapters import render_ch32_hal_c, render_esp32_hal_c
from pinbridge_eda.verifier import (
    _parse_gpio_mask_expr,
    verify_bringup_source_constraints,
    verify_generated_header,
    verify_hal_source,
)


def board(model, name, *, num="7", software=True, excluded=False):
    # Synthetic package keys exercise the distinction between pin numbers and SDK indices.
    pin = dict(pin_num=num, pin_name=name, net="TEST", role="GPIO",
               software_gpio=software, exclude_from_bringup=excluded)
    return {"mcu": {"name": model, "pins": [pin]}}


DEDICATED = "FORBIDDEN_DEDICATED_PIN_DRIVEN"
INPUT_ONLY = "L4_INPUT_ONLY_PIN_OUTPUT"
EXCLUDED = "EXCLUDED_PIN_USED"


class CrossChipEdges(unittest.TestCase):
    def check_source(self, analysis, source, code=None, **kwargs):
        result = verify_bringup_source_constraints(source, analysis, **kwargs)
        if code:
            self.assertIn(code, result["error_codes"], (source, result))
        else:
            self.assertTrue(result["ok"], (source, result))
        return result

    def check_hal(self, analysis, source, code=None, target="ch32"):
        result = verify_hal_source(source, target, analysis)
        if code:
            self.assertTrue(any(code in e for e in result["errors"]), result)
        else:
            self.assertTrue(result["ok"], result)

    def test_swio_excluded_even_without_debug_alias(self):
        for model in ("CH32V002", "CH32V003F4P6", "CH32V007", "CH32V00x"):
            for name in ("PD1", "PD1/SWIO", "SWIO"):
                a = board(model, name)
                source = render_ch32_hal_c(a)
                self.assertNotIn("PIN_TEST_NUM", source)
                self.assertIn("SWIO", source)
                self.check_hal(a, source)

    def test_swio_direct_writes(self):
        for fn in ("GPIO_WriteBit", "GPIO_SetBits", "GPIO_ResetBits", "GPIO_Write"):
            tail = ", Bit_SET" if fn == "GPIO_WriteBit" else ""
            self.check_source(board("CH32V003", "PD1"),
                              f"{fn}((GPIO_TypeDef *)GPIOD, (uint16_t)GPIO_Pin_1{tail});", DEDICATED)

    def test_swio_init_fields_and_input(self):
        a = board("CH32V003", "PD1/SWIO", software=False)
        source = """#define BIT(n) (1U << (n))
GPIO_InitTypeDef cfg = {
    .GPIO_Mode = GPIO_Mode_Out_PP,
    .GPIO_Pin = (uint16_t)BIT(1)
};
GPIO_Init(GPIOD, &cfg);"""
        self.check_source(a, source, DEDICATED)
        self.check_source(a, source.replace("Out_PP", "IPU"))

    def test_swio_package_calls(self):
        a = board("CH32V003", "PD1")
        for call in ("pinbridge_gpio_write((int)7,0)", "pinbridge_gpio_init(PIN_TEST_NUM,1)"):
            self.check_source(a, call, DEDICATED)
        self.check_source(a, "pinbridge_gpio_init(7,0); GPIO_ReadInputDataBit(GPIOD,GPIO_Pin_1);")

    def test_swio_other_models_and_other_bits(self):
        for model in ("CH32V203", "CH32V307"):
            a = board(model, "PD1")
            self.check_source(a, "GPIO_Write(GPIOD,0);")
            self.assertIn("PIN_TEST_NUM", render_ch32_hal_c(a))
        self.check_source(board("CH32V003", "PD1"), "GPIO_SetBits(GPIOD,GPIO_Pin_10);")

    def test_swio_hal_reinsertion_by_numeric_key(self):
        a = board("CH32V003", "PD1")
        source = render_ch32_hal_c(a).replace("-1, NULL, 0U, 0U", "7, GPIOD, GPIO_Pin_1, RCC_APB2Periph_GPIOD")
        self.check_hal(a, source, "HAL_FORBIDDEN_PIN_REF")

    def test_clock_forwarding_must_be_live(self):
        a = board("CH32V203", "PB4")
        src = render_ch32_hal_c(a)
        for old, new in (("apb2_clock, ENABLE", "apb2_clock, DISABLE"),
                         ("entry->apb2_clock", "0U"),
                         ("RCC_APB2PeriphClockCmd", "unused")):
            self.check_hal(a, src.replace(old, new), "HAL_CH32_MISSING_PORT_CLOCK")

    def test_clock_summary_must_cover_each_port(self):
        a = board("CH32V307", "PE5")
        a["mcu"]["pins"].append(dict(a["mcu"]["pins"][0], net="A", pin_num="8", pin_name="PA2"))
        src = render_ch32_hal_c(a)
        self.check_hal(a, src)
        self.check_hal(a, src.replace(" | RCC_APB2Periph_GPIOE", ""), "HAL_CH32_MISSING_PORT_CLOCK")
        self.check_hal(a, src.replace("RCC_APB2Periph_GPIOE", "RCC_APB2Periph_GPIOC"),
                       "HAL_CH32_MISSING_PORT_CLOCK")

    def test_clock_explicit_or_and_inactive_decoy(self):
        a = board("CH32V307", "PE5")
        src = render_ch32_hal_c(a).replace("apb2_clock, ENABLE", "RCC_APB2Periph_GPIOA | RCC_APB2Periph_GPIOE, ENABLE")
        self.check_hal(a, src)
        src = src.replace("GPIOE, ENABLE", "GPIOB, ENABLE")
        self.check_hal(a, src + "\n#if 0\nRCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOE,ENABLE);\n#endif",
                       "HAL_CH32_MISSING_PORT_CLOCK")

    def test_ch32_mapping_exact_mask(self):
        a = board("CH32V203", "PB4")
        src = ("#define BIT_MASK(x) ((uint16_t)(1U << (x)))\n#define ALIAS BIT_MASK\n"
               "#define PORT ((GPIO_TypeDef *) GPIOB)\n" +
               render_ch32_hal_c(a).replace("GPIOB, GPIO_Pin_4", "PORT, ALIAS(4)"))
        self.check_hal(a, src)
        for bad in (src.replace("ALIAS(4)", "ALIAS(5)"), src.replace("ALIAS(4)", "ALIAS(4)|1U"),
                    src.replace("*) GPIOB", "*) GPIOA")):
            self.check_hal(a, bad, "HAL_PORT_BIT_MISMATCH")

    def test_ch32_table_port_mask_correlation(self):
        a = board("CH32V003", "PD1")
        src = """static const struct { GPIO_TypeDef *port; uint16_t mask; } tbl[] =
    {{GPIOA,GPIO_Pin_1},{GPIOD,(1U << 2)}};
GPIO_SetBits(tbl[i].port,tbl[i].mask);"""
        self.check_source(a, src)
        self.check_source(a, src.replace("<< 2", "<< 1"), DEDICATED)

    def test_classic_all_input_only_gpio_indices(self):
        for bit in range(34, 40):
            a = board("ESP32-WROOM-32", f"GPIO{bit}")
            self.check_source(a, f"gpio_set_level((const gpio_num_t)GPIO_NUM_{bit},1);", INPUT_ONLY)
            self.check_source(a, f"gpio_get_level({bit}); gpio_set_direction({bit}, GPIO_MODE_INPUT);")

    def test_classic_sensor_aliases_and_can_output(self):
        for name, bit in (("SENSOR_VP", 36), ("SENSOR_VN", 39)):
            a = board("ESP32", name)
            self.check_source(a, f"gpio_set_direction({bit},GPIO_MODE_INPUT_OUTPUT);", INPUT_ONLY)
            src = render_esp32_hal_c(a)
            self.assertIn(f"GPIO_NUM_{bit}, 0", src)
            self.check_hal(a, src, target="esp32")
            bad = "#define FLAG(x) ((unsigned char)(x))\n#define ON FLAG(1U)\n" + src.replace(
                f"GPIO_NUM_{bit}, 0", f"(gpio_num_t)GPIO_NUM_{bit}, ON")
            self.check_hal(a, bad, "HAL_ESP32_INPUT_ONLY_OUTPUT_ENABLED", "esp32")

    def test_classic_continuations_and_line_numbers(self):
        src = "#define DRIVE(p) \\\n gpio_set_level((gpio_num_t)(p), 1)\n\nDRIVE(\\\n GPIO_NUM_34);\ngpio_set_level(\n34,0);"
        result = self.check_source(board("ESP32", "GPIO34"), src, INPUT_ONLY)
        self.assertEqual([r["line"] for r in result["violations"]], [4, 6])

    def test_classic_config_nested_functions_from_header(self):
        header = "#define SHIFT(n) (1ULL << ((uint32_t)(n)))\n#define SEL(x) \\\n ((uint64_t) SHIFT(x))"
        src = """gpio_config_t c = {
 .pin_bit_mask = SEL(GPIO_NUM_35) | SEL(2),
 .mode = (gpio_mode_t)GPIO_MODE_OUTPUT
};
gpio_config(&c);"""
        a = board("ESP32", "IO35")
        self.check_source(a, src, INPUT_ONLY, header_text=header)
        self.check_source(a, src.replace("OUTPUT", "INPUT"), header_text=header)

    def test_classic_struct_designator_and_cast(self):
        src = """struct { int pin; } cfg = {
 .pin = (unsigned long)GPIO_NUM_38
};
gpio_set_level((gpio_num_t)cfg.pin,1);"""
        self.check_source(board("ESP32", "GPIO38"), src, INPUT_ONLY)

    def test_config_order_on_one_line(self):
        a = board("ESP32", "GPIO34")
        src = ("cfg.pin_bit_mask = (1ULL << 34); cfg.mode = GPIO_MODE_OUTPUT; "
               "gpio_config(&cfg); cfg.mode = GPIO_MODE_INPUT; gpio_config(&cfg);")
        result = self.check_source(a, src, INPUT_ONLY)
        self.assertEqual(len(result["violations"]), 1)

    def test_config_compound_literal(self):
        a = board("ESP32", "SENSOR_VP")
        src = "gpio_config(&(gpio_config_t){.mode=GPIO_MODE_OUTPUT,.pin_bit_mask=BIT64(SENSOR_VP)});"
        self.check_source(a, src, INPUT_ONLY)
        self.check_source(a, src.replace("OUTPUT", "INPUT"))

    def test_config_array_mode_correlated_with_mask(self):
        a = board("ESP32", "GPIO34")
        src = """gpio_config_t t[] = {
    {.mode=GPIO_MODE_OUTPUT, .pin_bit_mask=BIT64(3)},
    {.mode=GPIO_MODE_INPUT, .pin_bit_mask=BIT64(34)}
};
gpio_config(&t[i]);"""
        self.check_source(a, src)
        self.check_source(a, src.replace("INPUT", "OUTPUT"), INPUT_ONLY)

    def test_classic_struct_array_and_constant_index(self):
        src = """static const struct { int value; gpio_num_t pin; } tbl[] =
 {{34, GPIO_NUM_2}, {1, (gpio_num_t)GPIO_NUM_34}};
gpio_set_level(tbl[i].pin,0);"""
        a = board("ESP32", "GPIO34")
        self.check_source(a, src, INPUT_ONLY)
        self.check_source(a, src.replace("[i]", "[0]"))

    def test_classic_package_array(self):
        a = board("ESP32", "GPIO34")
        self.check_source(a, "int pins[]={1,(int)PIN_TEST_NUM}; pinbridge_gpio_write(pins[i],1);", INPUT_ONLY)
        self.check_source(a, "int pins[]={1,34}; pinbridge_gpio_write(pins[i],1);")

    def test_nonclassic_ordinary_outputs(self):
        for chip, bit in (("S3", 35), ("C3", 4), ("C6", 6), *(("P4", n) for n in range(34, 39))):
            a = board("ESP32-" + chip, f"GPIO{bit}")
            self.check_source(a, f"gpio_set_level({bit},1); pinbridge_gpio_write(7,1);")
            self.check_hal(a, render_esp32_hal_c(a), target="esp32")

    def test_esp_protected_outputs_and_legal_reads(self):
        for model, bit in (("ESP32", 6), ("ESP32-S3", 19), ("ESP32-C3", 9), ("ESP32-C6", 12), ("ESP32-P4", 34)):
            for excluded in (True, False):
                a = board(model, f"GPIO{bit}", software=excluded, excluded=excluded)
                self.check_source(a, f"gpio_set_level({bit},1);", EXCLUDED if excluded else DEDICATED)
                self.check_source(a, f"gpio_get_level({bit});gpio_set_direction({bit},GPIO_MODE_INPUT);")
                self.check_hal(a, render_esp32_hal_c(board(model, f"GPIO{bit}")), "HAL_FORBIDDEN_PIN_REF", "esp32")

    def test_rp_qspi_sdk_drives(self):
        for chip in ("RP2040", "RP2350"):
            a = board(chip, "QSPI_SD0", software=False)
            for call in ("gpio_init(PIN_TEST_NUM)", "gpio_put(QSPI_SD0,1)", "gpio_set_dir((uint8_t)7,GPIO_OUT)"):
                self.check_source(a, call, DEDICATED)

    def test_rp_input_direction_excluded(self):
        a = board("RP2040", "QSPI_SS", excluded=True)
        for mode in ("GPIO_IN", "0", "false", "(int)0U"):
            self.check_source(a, f"gpio_set_dir(PIN_TEST_NUM,{mode});")
        self.check_source(a, "gpio_set_dir(PIN_TEST_NUM,1);", EXCLUDED)

    def test_rp_mask_functions(self):
        a = board("RP2040", "QSPI_SD2", software=False)
        for fn in ("gpio_set_mask", "gpio_clr_mask"):
            src = "#define M(n) ((uint32_t)(1U << (n)))\n" + fn + "(M(7));"
            self.check_source(a, src, DEDICATED)
            self.check_source(a, src.replace("M(7)", "M(6)"))

    def test_rp_mask_by_symbol(self):
        a = board("RP2040", "QSPI_SD2", excluded=True)
        for symbol in ("PIN_TEST_NUM", "QSPI_SD2", "PIN_TEST_GPIO_BIT"):
            self.check_source(a, f"gpio_clr_mask((uint32_t)(1U << {symbol}));", EXCLUDED)

    def test_rp_table_and_real_gpio_index(self):
        a = board("RP2350", "GPIO14", excluded=True)
        src = "static const int pins[] = {7, (uint8_t)14}; gpio_put(pins[i],1);"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("[i]", "[0]"))

    def test_nrf_sdk_calls(self):
        for bit in (9, 10, 18):
            a = board("nRF52840", f"P0.{bit:02}", software=False)
            for fn in ("nrf_gpio_cfg_output", "nrf_gpio_pin_set", "nrf_gpio_pin_clear", "nrf_gpio_pin_write"):
                tail = ",1" if fn.endswith("write") else ""
                self.check_source(a, f"{fn}((uint32_t){bit}{tail});", DEDICATED)
                self.check_source(a, f"{fn}(7{tail});")

    def test_nrf_port_map_and_exclusion(self):
        a = board("nRF52832", "P0.09/NFC1", excluded=True)
        src = "#define NFC(n) NRF_GPIO_PIN_MAP(0,(n))\nnrf_gpio_pin_set(NFC(9));"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("MAP(0", "MAP(1"))

    def test_nrf_struct_table(self):
        a = board("nRF52840", "P0.18", software=False)
        src = "struct { int pin; } t[]={{.pin=3},{.pin=18}};nrf_gpio_pin_write(t[i].pin,0);"
        self.check_source(a, src, DEDICATED)
        self.check_source(a, src.replace("[i]", "[0]"))

    def test_stc_control_pins(self):
        for name in ("EA", "ALE", "RST", "PSEN"):
            a = board("STC89C52", name, software=False)
            self.check_source(a, "pinbridge_gpio_write((unsigned int)PIN_TEST_NUM,1);", DEDICATED)
            self.check_source(a, f"{name} = 0;", DEDICATED)
            self.check_source(a, f"if ({name} == 0) return;")

    def test_stc_bit_expression_and_continuation(self):
        a = board("STC89C52", "P1.2", excluded=True)
        src = "#define B(x) \\\n ((unsigned char)(1U << (x)))\nP1 &=\n (unsigned char)~((B(2) | B(6)) & 0x7fU);"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("B(2)", "B(3)"))

    def test_stc_sbit_followed_by_write(self):
        a = board("STC89C52", "P1.2", excluded=True)
        src = "#define IDX (2U)\nsbit line = P1 ^ IDX; line = 0;"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("2U", "3U"))

    def test_stc_indirect_port_write(self):
        a = board("STC89C52", "P1.2", excluded=True)
        src = "volatile unsigned char *ports[]={&P2,&P1}; *ports[i] |= (unsigned char)(1U << 2);"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("[i]", "[0]"))
        self.check_source(a, src.replace("<< 2", "<< 3"))

    def test_stc_table_mask_and_sbit_alias(self):
        a = board("STC89C52", "P1.2", excluded=True)
        src = "sbit alias=P1^2; unsigned char bits[]={P1_3,alias};bits[i]=1;"
        self.check_source(a, src, EXCLUDED)
        self.check_source(a, src.replace("[i]", "[0]"))

    def test_header_function_macros_preserve_width_checks(self):
        a = board("ESP32", "GPIO34")
        header = """#ifndef BOARD_H
#define BOARD_H
#define PIN_TEST_NUM 7 /* @pinbridge pin=7 net=TEST */
#define PIN_TEST_PACKAGE_PIN 7u
#define PIN_TEST_GPIO_PORT "GPIO"
#define PIN_TEST_GPIO_BIT ((uint8_t)34)
#define MASK(n) ((uint64_t)1U << (n))
#define PIN_TEST_GPIO_MASK MASK(PIN_TEST_GPIO_BIT)
#endif"""
        result = verify_generated_header(header, a["mcu"])
        self.assertTrue(result["ok"], result)
        self.assertFalse(verify_generated_header(header.replace("uint64_t", "uint32_t"), a["mcu"])["ok"])
        self.assertFalse(_parse_gpio_mask_expr("(uint64_t)(1U << 34)")[0])

    def test_macro_cycles_do_not_hide_later_calls(self):
        src = "#define LOOP(x) LOOP(x)\n#define A B\n#define B A\nLOOP(A);\ngpio_set_level(34,1);"
        self.check_source(board("ESP32", "GPIO34"), src, INPUT_ONLY)

    def test_comments_and_inactive_code_do_not_create_calls(self):
        src = """#define SET(n) gpio_set_level(n,1)
#if 0
SET(34);
#endif
log("SET(34)"); /* SET(34); */
SET(3);"""
        self.check_source(board("ESP32", "GPIO34"), src)
