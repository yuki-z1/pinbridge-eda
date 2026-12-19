"""独立 HAL 适配层生成器（支持 generic / STM32 HAL 骨架与用户手改防覆盖保护）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .verifier import parse_gpio_port_bit

_AUTO_MARKER = "PINBRIDGE_AUTO_GENERATED_HAL"
_HASH_TAG_RE = re.compile(r"PINBRIDGE_AUTO_HASH=([0-9a-f]{16})")
_SAFE_C_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")


def _sanitize_ident(raw: str) -> str:
    cleaned = _SAFE_C_IDENT_RE.sub("_", str(raw or "").strip()).strip("_").upper()
    if not cleaned:
        return "PIN"
    if cleaned[0].isdigit():
        cleaned = f"P_{cleaned}"
    return cleaned


def _c_str(raw: str) -> str:
    escaped = (
        str(raw or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )
    return f'"{escaped}"'


def _build_pin_ident_map(signal_pins: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    used: set[str] = set()
    mapping: dict[tuple[str, str], str] = {}
    for p in signal_pins:
        net = str(p.get("net") or "")
        pin_num = str(p.get("pin_num") or "")
        prefix = f"PIN_{_sanitize_ident(net)}"
        if prefix in used:
            prefix = f"{prefix}_P{_sanitize_ident(pin_num)}"
        used.add(prefix)
        mapping[(pin_num, net)] = prefix
    return mapping


def _is_sw_gpio(pin: dict[str, Any]) -> bool:
    if "software_gpio" in pin:
        return bool(pin["software_gpio"])
    return pin.get("role") not in {"POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"}


def _body_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _stamp_generated_content(body: str, *, comment_style: str = "c") -> str:
    digest = _body_hash(body)
    if comment_style == "make":
        header = f"# {_AUTO_MARKER} | PINBRIDGE_AUTO_HASH={digest}\n# 如手工修改此文件，后续重生成将自动保留修改并将新模板另存为 .new\n"
    else:
        header = (
            f"/* {_AUTO_MARKER} | PINBRIDGE_AUTO_HASH={digest} */\n"
            "/* 如手工修改此文件，后续重生成将自动保留修改并将新模板另存为 .new */\n"
        )
    return header + body


def write_hal_file_protected(
    target_path: str | Path,
    content: str,
    *,
    comment_style: str = "c",
) -> dict[str, Any]:
    """写出 HAL 适配文件；若既有文件被用户手工修改，绝不覆盖，改写 .new 并提示合并。"""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    stamped = _stamp_generated_content(content, comment_style=comment_style)

    if target.is_file():
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError:
            existing = ""
        is_unmodified_auto = False
        if _AUTO_MARKER in existing:
            m = _HASH_TAG_RE.search(existing)
            if m:
                lines = existing.splitlines(keepends=True)
                if len(lines) >= 2:
                    existing_body = "".join(lines[2:])
                    if _body_hash(existing_body) == m.group(1):
                        is_unmodified_auto = True
        if not is_unmodified_auto:
            new_path = target.with_name(f"{target.name}.new")
            new_path.write_text(stamped, encoding="utf-8")
            return {
                "path": str(target),
                "written_path": str(new_path),
                "preserved_user_file": True,
                "reason_zh": f"检测到用户已手工修改 {target.name}，已保留原文件并将新模板另存为 {new_path.name}",
            }

    target.write_text(stamped, encoding="utf-8")
    return {
        "path": str(target),
        "written_path": str(target),
        "preserved_user_file": False,
        "reason_zh": "",
    }


def render_pinbridge_hal_h(analysis: dict[str, Any]) -> str:
    """生成统一 HAL 抽象头文件（兼容 ANSI C89 / SDCC 4.5.0 与 ARM Cortex-M 工具链）。"""
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    guard = f"PINBRIDGE_{_sanitize_ident(proj_name)}_HAL_H"
    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "/* 统一板级硬件抽象接口：封装物理脚号仅用于查找映射表，严禁直接作为 HAL GPIO 位掩码参数。 */",
        "#define PINBRIDGE_OK 0",
        "#define PINBRIDGE_TEST_PASS 0",
        "#define PINBRIDGE_TEST_FAIL 1",
        "#define PINBRIDGE_TEST_MANUAL 2",
        "#define PINBRIDGE_TEST_NOT_RUN 3",
        "#define PINBRIDGE_TEST_UNSUPPORTED 4",
        "#define PINBRIDGE_STATUS_MANUAL_CHECK PINBRIDGE_TEST_MANUAL",
        "",
        "#define PINBRIDGE_ERR_IO (-1)",
        "#define PINBRIDGE_ERR_NACK (-2)",
        "#define PINBRIDGE_ERR_INVALID_PIN (-3)",
        "#define PINBRIDGE_ERR_NOT_IMPLEMENTED (-100)",
        "",
        "void pinbridge_log(const char *msg);",
        "int pinbridge_gpio_init(int pin_num, int is_output);",
        "int pinbridge_gpio_read(int pin_num);",
        "int pinbridge_gpio_write(int pin_num, int level);",
        "int pinbridge_i2c_probe(const char *bus_name);",
        "int pinbridge_spi_probe(int cs_pin);",
        "void pinbridge_delay_ms(unsigned int ms);",
        "",
        f"#endif /* {guard} */",
        "",
    ]
    return "\n".join(lines)


def render_generic_hal_c(analysis: dict[str, Any]) -> str:
    """生成严格 ANSI C / SDCC 兼容的通用 HAL 桩与故障注入替身（支持 I2C NACK 模拟）。"""
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    lines = [
        f"/* 通用 HAL 桩与测试替身：{proj_name} */",
        '#include "pinbridge_hal.h"',
        "",
        "#ifdef PINBRIDGE_SIMULATION_ONLY",
        "static int pinbridge_str_eq(const char *a, const char *b) {",
        "    if (!a || !b) { return 0; }",
        "    while (*a && *b) {",
        "        if (*a != *b) { return 0; }",
        "        a++;",
        "        b++;",
        "    }",
        "    return (*a == *b) ? 1 : 0;",
        "}",
        "void pinbridge_log(const char *msg) { (void)msg; }",
        "int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_OK; }",
        "int pinbridge_gpio_read(int pin_num) { (void)pin_num; return 1; }",
        "int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_OK; }",
        "int pinbridge_i2c_probe(const char *bus_name) {",
        "#ifdef PINBRIDGE_SIM_I2C_NACK_BUS",
        "    if (pinbridge_str_eq(bus_name, PINBRIDGE_SIM_I2C_NACK_BUS)) {",
        "        return PINBRIDGE_ERR_NACK;",
        "    }",
        "#else",
        "    (void)bus_name;",
        "#endif",
        "    return PINBRIDGE_OK;",
        "}",
        "int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_OK; }",
        "void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
        "#else",
        "void pinbridge_log(const char *msg) { (void)msg; }",
        "int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
        "int pinbridge_gpio_read(int pin_num) { (void)pin_num; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
        "int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
        "int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
        "int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
        "void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
        "#endif",
        "",
    ]
    return "\n".join(lines)


def render_stm32_hal_c(analysis: dict[str, Any]) -> str:
    """生成物理脚号到 STM32 GPIO_TypeDef* / GPIO_PIN_x 位掩码显式映射的 HAL 适配层骨架。"""
    mcu = analysis.get("mcu") or {}
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    signal_pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    ident_map = _build_pin_ident_map(signal_pins)

    map_entries: list[str] = []
    skipped_non_stm32: list[str] = []
    for p in signal_pins:
        pin_num = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pin_name = str(p.get("pin_name") or "")
        if not pin_num.isdigit() or not _is_sw_gpio(p):
            continue
        parsed = parse_gpio_port_bit(pin_name)
        if parsed is None:
            continue
        port_name, bit_num = parsed
        if not re.fullmatch(r"GPIO[A-K]", port_name) or not (0 <= bit_num <= 15):
            skipped_non_stm32.append(f"{pin_num}/{pin_name}({net})")
            continue
        ident = ident_map[(pin_num, net)]
        map_entries.append(
            f"    {{ {ident}_NUM, {port_name}, GPIO_PIN_{bit_num}, {_c_str(net)} }},"
        )

    lines = [
        f"/* STM32 HAL 适配层骨架：{proj_name} ({mcu.get('name') or 'STM32'}) */",
        "/* 重要：封装物理脚号 (*_NUM) 仅作为查表键，严禁直接传入 HAL_GPIO_* 位掩码参数。 */",
        *(
            [f"/* 已跳过非 STM32 端口或超过 15 位的引脚: {', '.join(skipped_non_stm32)} */"]
            if skipped_non_stm32
            else []
        ),
        '#include "pinbridge_hal.h"',
        '#include "board_pins.h"',
        '#include "main.h"',
        "#include <stddef.h>",
        "",
        "typedef struct {",
        "    int package_pin_num;",
        "    GPIO_TypeDef *port;",
        "    uint16_t pin_mask;",
        "    const char *net_name;",
        "} pinbridge_stm32_gpio_map_t;",
        "",
        "static const pinbridge_stm32_gpio_map_t k_gpio_map[] = {",
    ]
    if map_entries:
        lines.extend(map_entries)
    else:
        lines.append("    { -1, NULL, 0U, \"NONE\" }")
    lines.extend([
        "};",
        "",
        "static const pinbridge_stm32_gpio_map_t *find_gpio_entry(int pin_num) {",
        "    size_t i;",
        "    for (i = 0; i < (sizeof(k_gpio_map) / sizeof(k_gpio_map[0])); ++i) {",
        "        if (k_gpio_map[i].package_pin_num == pin_num && k_gpio_map[i].port != NULL) {",
        "            return &k_gpio_map[i];",
        "        }",
        "    }",
        "    return NULL;",
        "}",
        "",
        "void pinbridge_log(const char *msg) {",
        "    /* TODO: 替换为 UART / SEGGER RTT 日志输出 */",
        "    (void)msg;",
        "}",
        "",
        "int pinbridge_gpio_init(int pin_num, int is_output) {",
        "    const pinbridge_stm32_gpio_map_t *entry = find_gpio_entry(pin_num);",
        "    GPIO_InitTypeDef init;",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    init.Pin = entry->pin_mask;",
        "    init.Mode = is_output ? GPIO_MODE_OUTPUT_PP : GPIO_MODE_INPUT;",
        "    init.Pull = is_output ? GPIO_NOPULL : GPIO_PULLUP;",
        "    init.Speed = GPIO_SPEED_FREQ_LOW;",
        "    HAL_GPIO_Init(entry->port, &init);",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_gpio_read(int pin_num) {",
        "    const pinbridge_stm32_gpio_map_t *entry = find_gpio_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    return (HAL_GPIO_ReadPin(entry->port, entry->pin_mask) == GPIO_PIN_SET) ? 1 : 0;",
        "}",
        "",
        "int pinbridge_gpio_write(int pin_num, int level) {",
        "    const pinbridge_stm32_gpio_map_t *entry = find_gpio_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    HAL_GPIO_WritePin(entry->port, entry->pin_mask, level ? GPIO_PIN_SET : GPIO_PIN_RESET);",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_i2c_probe(const char *bus_name) {",
        "    /* TODO: 接入 CubeMX 生成的 &hi2c1 并调用 HAL_I2C_IsDeviceReady 核验目标 7-bit 地址 */",
        "    (void)bus_name;",
        "    return PINBRIDGE_ERR_NOT_IMPLEMENTED;",
        "}",
        "",
        "int pinbridge_spi_probe(int cs_pin) {",
        "    /* TODO: 接入 CubeMX 生成的 &hspi1 并通过 find_gpio_entry(cs_pin) 拉低片选读取 JEDEC ID */",
        "    (void)cs_pin;",
        "    return PINBRIDGE_ERR_NOT_IMPLEMENTED;",
        "}",
        "",
        "void pinbridge_delay_ms(unsigned int ms) {",
        "    HAL_Delay((uint32_t)ms);",
        "}",
        "",
    ])
    return "\n".join(lines)


def render_stm32_makefile_example(analysis: dict[str, Any]) -> str:
    """生成 ARM 交叉编译 L5 构建示例说明（需本机安装 arm-none-eabi-gcc 与 STM32 HAL 源码）。"""
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    return "\n".join([
        f"# PinBridge-EDA STM32 L5 目标工具链构建示例（{proj_name}）",
        "# 用法（在已生成 CubeMX / STM32 HAL 工程根目录中合入后执行）:",
        "#   make -f hal/Makefile.stm32.example HAL_ROOT=/path/to/STM32CubeF1",
        "CC := arm-none-eabi-gcc",
        "OBJCOPY := arm-none-eabi-objcopy",
        "CPU_FLAGS := -mcpu=cortex-m3 -mthumb",
        "CFLAGS := $(CPU_FLAGS) -O2 -Wall -Wextra -DPINBRIDGE_HAL_PROVIDED -I. -I$(HAL_ROOT)/Drivers/STM32F1xx_HAL_Driver/Inc",
        "SRCS := bringup_test.c hal/stm32_hal.c",
        "BUILD_DIR := build_l5",
        "",
        ".PHONY: all check-toolchain",
        "all: check-toolchain",
        "\t@mkdir -p $(BUILD_DIR)",
        "\t$(CC) $(CFLAGS) -c bringup_test.c -o $(BUILD_DIR)/bringup_test.o",
        "\t$(CC) $(CFLAGS) -c hal/stm32_hal.c -o $(BUILD_DIR)/stm32_hal.o",
        "\t@echo '已完成目标对象文件编译；接入启动文件与链接脚本后可生成 .elf 与 .bin'",
        "",
        "check-toolchain:",
        "\t@which $(CC) >/dev/null 2>&1 || (echo '缺少 arm-none-eabi-gcc，请先安装 GNU Arm Embedded Toolchain'; exit 1)",
        "",
    ])
