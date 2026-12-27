"""独立 HAL 适配层生成器（支持 generic / STM32 / STC51 / ESP32 / CH32 HAL 骨架与用户手改防覆盖保护）。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .l4_pin_constraints import is_pin_input_only
from .firmware.storage_and_gate import _guard_output_path
from .verifier import _ch32_swio, _esp_gpio_bit, parse_8051_port_bit, parse_gpio_port_bit

SUPPORTED_HAL_TARGETS = ("generic", "stm32", "stc51", "esp32", "ch32")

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


def _is_hal_pin_eligible(pin: dict[str, Any]) -> bool:
    """HAL 映射表准入条件：严禁纳入 software_gpio=False 专用脚与人工已排除引脚。"""
    if not _is_sw_gpio(pin):
        return False
    if pin.get("exclude_from_bringup") is True:
        return False
    return True


def _body_hash(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _stamp_generated_content(body: str, *, comment_style: str = "c") -> str:
    digest = _body_hash(body)
    if comment_style == "make":
        header = (
            f"# {_AUTO_MARKER} | PINBRIDGE_AUTO_HASH={digest}\n"
            "# 如手工修改此文件，后续重生成将自动保留修改并将新模板另存为 .new\n"
        )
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
    _guard_output_path(target.parent)
    _guard_output_path(target)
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
            _guard_output_path(new_path)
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


def _safe_off_level_8051(pin: dict[str, Any]) -> int:
    """8051 安全关断电平：低有效负载（PNP/共阳 LED）置 1 关断，高有效置 0，未知/输入释放为 1。"""
    role = str(pin.get("role") or "").strip().upper()
    if role == "BUTTON":
        return 1
    pol = str(pin.get("active_polarity") or "").strip().upper()
    if pol:
        return 0 if pol == "ACTIVE_HIGH" else 1
    hints = pin.get("drive_hints") or []
    return 0 if "active_high" in hints and "active_low" not in hints else 1


def _hal_str_eq_helper() -> list[str]:
    return [
        "static int pinbridge_str_eq(const char *a, const char *b) {",
        "    if (!a || !b) { return 0; }",
        "    while (*a && *b) {",
        "        if (*a != *b) { return 0; }",
        "        a++;",
        "        b++;",
        "    }",
        "    return (*a == *b) ? 1 : 0;",
        "}",
    ]


def render_pinbridge_hal_h(analysis: dict[str, Any]) -> str:
    """生成统一 HAL 抽象头文件（兼容 ANSI C89 / SDCC 4.5.0 与 ARM/ESP32/CH32 工具链）。"""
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
        "#define PINBRIDGE_STATUS_UNSUPPORTED PINBRIDGE_ERR_NOT_IMPLEMENTED",
        "",
        "int pinbridge_bringup_run(void);",
        "/* STM32: include main.h before this header to expose the binding API. */",
        "#ifdef HAL_I2C_MODULE_ENABLED",
        "/* Keep bus_name and hi2c alive and stable for the lifetime of the binding. */",
        "int pinbridge_stm32_bind_i2c(const char *bus_name, I2C_HandleTypeDef *hi2c, uint16_t dev_addr_7bit);",
        "#endif",
        "/* STC51 (8051 / SDCC): 显式绑定软件 I2C 引脚与 7 位从机地址。 */",
        "#if defined(__SDCC) || defined(SDCC) || defined(PINBRIDGE_HAL_STC51)",
        "void pinbridge_stc51_safe_init(void);",
        "int pinbridge_stc51_bind_i2c(const char *bus_name, int scl_pin_num, int sda_pin_num, unsigned char dev_addr_7bit);",
        "#endif",
        "/* ESP32 (ESP-IDF): 显式绑定 I2C 端口与 7 位地址。 */",
        "#ifdef PINBRIDGE_HAL_ESP32",
        "int pinbridge_esp32_bind_i2c(const char *bus_name, int i2c_port, unsigned char dev_addr_7bit);",
        "#endif",
        "/* CH32 (WCH SPL): 显式绑定 I2C 外设句柄与 7 位地址。 */",
        "#ifdef PINBRIDGE_HAL_CH32",
        "int pinbridge_ch32_bind_i2c(const char *bus_name, void *i2c_periph, unsigned char dev_addr_7bit);",
        "#endif",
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
        *_hal_str_eq_helper(),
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
    skipped_protected: list[str] = []
    for p in signal_pins:
        pin_num = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pin_name = str(p.get("pin_name") or "")
        if not pin_num.isdigit():
            continue
        if not _is_hal_pin_eligible(p):
            skipped_protected.append(f"{pin_num}/{pin_name}")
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
            [f"/* 已跳过专用硬件脚或人工排除脚: {', '.join(skipped_protected)} */"]
            if skipped_protected
            else []
        ),
        *(
            [f"/* 已跳过非 STM32 端口或超过 15 位的引脚: {', '.join(skipped_non_stm32)} */"]
            if skipped_non_stm32
            else []
        ),
        '#include "main.h"',
        '#include "pinbridge_hal.h"',
        '#include "board_pins.h"',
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
        "static void pinbridge_enable_gpio_clock(GPIO_TypeDef *port) {",
    ])
    for letter in "ABCDEFGHIJK":
        port = f"GPIO{letter}"
        enable = f"__HAL_RCC_{port}_CLK_ENABLE"
        lines.extend([
            f"#if defined({port}) && defined({enable})",
            f"    if (port == {port}) {{ {enable}(); return; }}",
            "#endif",
        ])
    lines.extend([
        "    (void)port;",
        "}",
        "",
        "int pinbridge_gpio_init(int pin_num, int is_output) {",
        "    const pinbridge_stm32_gpio_map_t *entry = find_gpio_entry(pin_num);",
        "    GPIO_InitTypeDef init = {0};",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    init.Pin = entry->pin_mask;",
        "    init.Mode = is_output ? GPIO_MODE_OUTPUT_PP : GPIO_MODE_INPUT;",
        "    init.Pull = is_output ? GPIO_NOPULL : GPIO_PULLUP;",
        "    init.Speed = GPIO_SPEED_FREQ_LOW;",
        "    pinbridge_enable_gpio_clock(entry->port);",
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
        *r"""#ifdef HAL_I2C_MODULE_ENABLED
typedef struct {
    const char *bus_name;
    I2C_HandleTypeDef *hi2c;
    uint16_t dev_addr_7bit;
} pinbridge_i2c_binding_t;

#define PINBRIDGE_I2C_CAPACITY 8U
static pinbridge_i2c_binding_t i2c_bindings[PINBRIDGE_I2C_CAPACITY];
static size_t i2c_count;

/* Return the unconsumed suffix, or NULL if the name does not start with key. */
static const char *bus_suffix(const char *name, const char *key) {
    while (*key != '\0') {
        if (*name != *key) { return NULL; }
        ++name;
        ++key;
    }
    return name;
}

int pinbridge_stm32_bind_i2c(const char *bus_name, I2C_HandleTypeDef *hi2c, uint16_t dev_addr_7bit) {
    size_t i;
    if (bus_name == NULL || bus_name[0] == '\0' || hi2c == NULL ||
        dev_addr_7bit < 0x08U || dev_addr_7bit > 0x77U) {
        return PINBRIDGE_ERR_IO;
    }
    for (i = 0; i < i2c_count; ++i) {
        const char *suffix = bus_suffix(bus_name, i2c_bindings[i].bus_name);
        if (suffix != NULL && *suffix == '\0') { break; }
    }
    if (i == PINBRIDGE_I2C_CAPACITY) { return PINBRIDGE_ERR_IO; }
    i2c_bindings[i].bus_name = bus_name;
    i2c_bindings[i].hi2c = hi2c;
    i2c_bindings[i].dev_addr_7bit = dev_addr_7bit;
    if (i == i2c_count) { ++i2c_count; }
    return PINBRIDGE_OK;
}

static const pinbridge_i2c_binding_t *find_i2c_binding(const char *bus_name) {
    size_t i;
    const pinbridge_i2c_binding_t *best = NULL;
    const char *best_end = NULL;
    if (bus_name == NULL) { return NULL; }
    for (i = 0; i < i2c_count; ++i) {
        const pinbridge_i2c_binding_t *entry = &i2c_bindings[i];
        const char *suffix = bus_suffix(bus_name, entry->bus_name);
        if (suffix == NULL) { continue; }
        if (*suffix == '\0') { return entry; }
        if ((*suffix == '_' || *suffix == '/' || *suffix == '-') &&
            (best_end == NULL || suffix > best_end)) {
            best = entry;
            best_end = suffix;
        }
    }
    return best;
}

int pinbridge_i2c_probe(const char *bus_name) {
    const pinbridge_i2c_binding_t *entry = find_i2c_binding(bus_name);
    HAL_StatusTypeDef status;
    if (entry == NULL || entry->hi2c == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }
    status = HAL_I2C_IsDeviceReady(entry->hi2c, (uint16_t)(entry->dev_addr_7bit << 1), 2U, 50U);
    if (status == HAL_OK) { return PINBRIDGE_OK; }
    if (status == HAL_ERROR) { return PINBRIDGE_ERR_NACK; }
    return PINBRIDGE_ERR_IO;
}
#else
int pinbridge_i2c_probe(const char *bus_name) {
    (void)bus_name;
    return PINBRIDGE_STATUS_UNSUPPORTED;
}
#endif
""".splitlines(),
        "",
        "int pinbridge_spi_probe(int cs_pin) {",
        "    /* TODO: 接入 CubeMX 生成的 &hspi1 并通过 find_gpio_entry(cs_pin) 拉低片选读取 JEDEC ID */",
        "    (void)cs_pin;",
        "    return PINBRIDGE_STATUS_UNSUPPORTED;",
        "}",
        "",
        "void pinbridge_delay_ms(unsigned int ms) {",
        "    HAL_Delay((uint32_t)ms);",
        "}",
        "",
    ])
    return "\n".join(lines)


def render_stc51_hal_c(analysis: dict[str, Any]) -> str:
    """生成严格兼容 SDCC 4.5.0 C89/8051 语法的 STC89C52/8051 HAL 适配层。"""
    mcu = analysis.get("mcu") or {}
    mcu_name = str(mcu.get("name") or "STC89C52RC")
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    signal_pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    ident_map = _build_pin_ident_map(signal_pins)

    map_entries: list[str] = []
    skipped_protected: list[str] = []
    skipped_unmapped: list[str] = []
    for p in signal_pins:
        pin_num = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pin_name = str(p.get("pin_name") or "")
        if not pin_num.isdigit():
            continue
        if not _is_hal_pin_eligible(p):
            skipped_protected.append(f"{pin_num}/{pin_name}")
            continue
        parsed = parse_8051_port_bit(pin_name, pin_num=pin_num, mcu_name=mcu_name)
        if parsed is None:
            skipped_unmapped.append(f"{pin_num}/{pin_name}")
            continue
        port_name, bit_num = parsed
        port_id = int(port_name[1])
        mask_val = 1 << bit_num
        safe_off = _safe_off_level_8051(p)
        ident = ident_map[(pin_num, net)]
        map_entries.append(
            f"    {{ {ident}_NUM, {port_id}U, 0x{mask_val:02X}U, {safe_off}U, {_c_str(net)} }},"
        )

    lines = [
        f"/* STC51 (8051 / SDCC 4.5.0 C89) HAL 适配层：{proj_name} ({mcu_name}) */",
        "/* 注意：仅作宿主 SDCC 编译与脚位映射核验，未自动烧录实物开发板。 */",
        "/* 准双向口读前先写 1；安全初始化按极性将负载置关断电平。 */",
        *(
            [f"/* 已跳过专用硬件脚或人工排除脚: {', '.join(skipped_protected)} */"]
            if skipped_protected
            else []
        ),
        *(
            [f"/* 已跳过无法映射至 P0-P3 的引脚: {', '.join(skipped_unmapped)} */"]
            if skipped_unmapped
            else []
        ),
        "#ifndef PINBRIDGE_HAL_STC51",
        "#define PINBRIDGE_HAL_STC51",
        "#endif",
        "#if defined(__SDCC) || defined(SDCC)",
        "#include <8052.h>",
        "#else",
        "static unsigned char P0 = 0xFFU;",
        "static unsigned char P1 = 0xFFU;",
        "static unsigned char P2 = 0xFFU;",
        "static unsigned char P3 = 0xFFU;",
        "#endif",
        '#include "pinbridge_hal.h"',
        '#include "board_pins.h"',
        "",
        "typedef struct {",
        "    int package_pin_num;",
        "    unsigned char port_id;",
        "    unsigned char bit_mask;",
        "    unsigned char safe_off_level;",
        "    const char *net_name;",
        "} pinbridge_stc51_gpio_map_t;",
        "",
        "static const pinbridge_stc51_gpio_map_t k_stc51_gpio_map[] = {",
    ]
    if map_entries:
        lines.extend(map_entries)
    else:
        lines.append("    { -1, 0xFFU, 0x00U, 1U, \"NONE\" }")
    lines.extend([
        "};",
        "",
        "typedef struct {",
        "    const char *bus_name;",
        "    int scl_pin_num;",
        "    int sda_pin_num;",
        "    unsigned char dev_addr_7bit;",
        "} pinbridge_stc51_i2c_binding_t;",
        "",
        "#define PINBRIDGE_STC51_I2C_CAP 4U",
        "static pinbridge_stc51_i2c_binding_t g_i2c_bindings[PINBRIDGE_STC51_I2C_CAP];",
        "static unsigned char g_i2c_count = 0U;",
        "static unsigned char g_safe_inited = 0U;",
        "",
        *_hal_str_eq_helper(),
        "",
        "static const pinbridge_stc51_gpio_map_t *find_stc51_entry(int pin_num) {",
        "    unsigned char i;",
        "    unsigned char count;",
        "    count = (unsigned char)(sizeof(k_stc51_gpio_map) / sizeof(k_stc51_gpio_map[0]));",
        "    for (i = 0U; i < count; ++i) {",
        "        if (k_stc51_gpio_map[i].package_pin_num == pin_num && k_stc51_gpio_map[i].port_id <= 3U) {",
        "            return &k_stc51_gpio_map[i];",
        "        }",
        "    }",
        "    return 0;",
        "}",
        "",
        "static void stc51_write_raw(const pinbridge_stc51_gpio_map_t *entry, unsigned char level) {",
        "    unsigned char mask;",
        "    mask = entry->bit_mask;",
        "    if (entry->port_id == 0U) {",
        "        if (level) { P0 |= mask; } else { P0 &= (unsigned char)(~mask); }",
        "    } else if (entry->port_id == 1U) {",
        "        if (level) { P1 |= mask; } else { P1 &= (unsigned char)(~mask); }",
        "    } else if (entry->port_id == 2U) {",
        "        if (level) { P2 |= mask; } else { P2 &= (unsigned char)(~mask); }",
        "    } else if (entry->port_id == 3U) {",
        "        if (level) { P3 |= mask; } else { P3 &= (unsigned char)(~mask); }",
        "    }",
        "}",
        "",
        "static int stc51_read_raw(const pinbridge_stc51_gpio_map_t *entry) {",
        "    unsigned char mask;",
        "    mask = entry->bit_mask;",
        "    stc51_write_raw(entry, 1U);",
        "    if (entry->port_id == 0U) { return (P0 & mask) ? 1 : 0; }",
        "    if (entry->port_id == 1U) { return (P1 & mask) ? 1 : 0; }",
        "    if (entry->port_id == 2U) { return (P2 & mask) ? 1 : 0; }",
        "    if (entry->port_id == 3U) { return (P3 & mask) ? 1 : 0; }",
        "    return PINBRIDGE_ERR_INVALID_PIN;",
        "}",
        "",
        "void pinbridge_stc51_safe_init(void) {",
        "    unsigned char i;",
        "    unsigned char count;",
        "    count = (unsigned char)(sizeof(k_stc51_gpio_map) / sizeof(k_stc51_gpio_map[0]));",
        "    for (i = 0U; i < count; ++i) {",
        "        if (k_stc51_gpio_map[i].port_id <= 3U) {",
        "            stc51_write_raw(&k_stc51_gpio_map[i], k_stc51_gpio_map[i].safe_off_level);",
        "        }",
        "    }",
        "    g_safe_inited = 1U;",
        "}",
        "",
        "void pinbridge_log(const char *msg) {",
        "    (void)msg;",
        "}",
        "",
        "int pinbridge_gpio_init(int pin_num, int is_output) {",
        "    const pinbridge_stc51_gpio_map_t *entry;",
        "    if (!g_safe_inited) { pinbridge_stc51_safe_init(); }",
        "    entry = find_stc51_entry(pin_num);",
        "    if (!entry) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    if (!is_output) {",
        "        stc51_write_raw(entry, 1U);",
        "    } else {",
        "        stc51_write_raw(entry, entry->safe_off_level);",
        "    }",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_gpio_read(int pin_num) {",
        "    const pinbridge_stc51_gpio_map_t *entry;",
        "    entry = find_stc51_entry(pin_num);",
        "    if (!entry) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    return stc51_read_raw(entry);",
        "}",
        "",
        "int pinbridge_gpio_write(int pin_num, int level) {",
        "    const pinbridge_stc51_gpio_map_t *entry;",
        "    entry = find_stc51_entry(pin_num);",
        "    if (!entry) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    stc51_write_raw(entry, level ? 1U : 0U);",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "static void stc51_i2c_delay(void) {",
        "    unsigned char k;",
        "    for (k = 0U; k < 4U; ++k) {",
        "#if defined(__SDCC) || defined(SDCC)",
        "        __asm nop __endasm;",
        "#endif",
        "    }",
        "}",
        "",
        "static int stc51_i2c_probe_hw(const pinbridge_stc51_gpio_map_t *scl,",
        "                              const pinbridge_stc51_gpio_map_t *sda,",
        "                              unsigned char addr7) {",
        "    unsigned char byte_val;",
        "    unsigned char i;",
        "    int ack;",
        "    byte_val = (unsigned char)(addr7 << 1);",
        "    stc51_write_raw(sda, 1U);",
        "    stc51_write_raw(scl, 1U);",
        "    stc51_i2c_delay();",
        "    stc51_write_raw(sda, 0U);",
        "    stc51_i2c_delay();",
        "    stc51_write_raw(scl, 0U);",
        "    for (i = 0U; i < 8U; ++i) {",
        "        stc51_write_raw(sda, (byte_val & 0x80U) ? 1U : 0U);",
        "        stc51_i2c_delay();",
        "        stc51_write_raw(scl, 1U);",
        "        stc51_i2c_delay();",
        "        stc51_write_raw(scl, 0U);",
        "        byte_val = (unsigned char)(byte_val << 1);",
        "    }",
        "    stc51_write_raw(sda, 1U);",
        "    stc51_i2c_delay();",
        "    stc51_write_raw(scl, 1U);",
        "    stc51_i2c_delay();",
        "    ack = (stc51_read_raw(sda) == 0) ? 1 : 0;",
        "    stc51_write_raw(scl, 0U);",
        "    stc51_write_raw(sda, 0U);",
        "    stc51_i2c_delay();",
        "    stc51_write_raw(scl, 1U);",
        "    stc51_i2c_delay();",
        "    stc51_write_raw(sda, 1U);",
        "    stc51_i2c_delay();",
        "    return ack ? PINBRIDGE_OK : PINBRIDGE_ERR_NACK;",
        "}",
        "",
        "int pinbridge_stc51_bind_i2c(const char *bus_name, int scl_pin_num, int sda_pin_num, unsigned char dev_addr_7bit) {",
        "    unsigned char i;",
        "    if (!bus_name || bus_name[0] == '\\0' || dev_addr_7bit < 0x08U || dev_addr_7bit > 0x77U) {",
        "        return PINBRIDGE_ERR_IO;",
        "    }",
        "    if (!find_stc51_entry(scl_pin_num) || !find_stc51_entry(sda_pin_num) || scl_pin_num == sda_pin_num) {",
        "        return PINBRIDGE_ERR_INVALID_PIN;",
        "    }",
        "    for (i = 0U; i < g_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_i2c_bindings[i].bus_name, bus_name)) { break; }",
        "    }",
        "    if (i >= PINBRIDGE_STC51_I2C_CAP) { return PINBRIDGE_ERR_IO; }",
        "    g_i2c_bindings[i].bus_name = bus_name;",
        "    g_i2c_bindings[i].scl_pin_num = scl_pin_num;",
        "    g_i2c_bindings[i].sda_pin_num = sda_pin_num;",
        "    g_i2c_bindings[i].dev_addr_7bit = dev_addr_7bit;",
        "    if (i == g_i2c_count) { ++g_i2c_count; }",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_i2c_probe(const char *bus_name) {",
        "    unsigned char i;",
        "    const pinbridge_stc51_gpio_map_t *scl;",
        "    const pinbridge_stc51_gpio_map_t *sda;",
        "    if (!bus_name) { return PINBRIDGE_STATUS_UNSUPPORTED; }",
        "    for (i = 0U; i < g_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_i2c_bindings[i].bus_name, bus_name)) {",
        "            scl = find_stc51_entry(g_i2c_bindings[i].scl_pin_num);",
        "            sda = find_stc51_entry(g_i2c_bindings[i].sda_pin_num);",
        "            if (!scl || !sda) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "            return stc51_i2c_probe_hw(scl, sda, g_i2c_bindings[i].dev_addr_7bit);",
        "        }",
        "    }",
        "    return PINBRIDGE_ERR_NOT_IMPLEMENTED;",
        "}",
        "",
        "int pinbridge_spi_probe(int cs_pin) {",
        "    (void)cs_pin;",
        "    return PINBRIDGE_ERR_NOT_IMPLEMENTED;",
        "}",
        "",
        "void pinbridge_delay_ms(unsigned int ms) {",
        "    unsigned int i;",
        "    unsigned char j;",
        "    for (i = 0U; i < ms; ++i) {",
        "        for (j = 0U; j < 110U; ++j) {",
        "            stc51_i2c_delay();",
        "        }",
        "    }",
        "}",
        "",
    ])
    return "\n".join(lines)


def render_esp32_hal_c(analysis: dict[str, Any]) -> str:
    """生成 ESP-IDF 适配层，复用 L4 纯输入脚拦截。"""
    mcu = analysis.get("mcu") or {}
    mcu_name = str(mcu.get("name") or "ESP32")
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    signal_pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    ident_map = _build_pin_ident_map(signal_pins)

    map_entries: list[str] = []
    skipped_protected: list[str] = []
    skipped_non_esp: list[str] = []
    for p in signal_pins:
        pin_num = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pin_name = str(p.get("pin_name") or "")
        if not pin_num.isdigit():
            continue
        if not _is_hal_pin_eligible(p):
            skipped_protected.append(f"{pin_num}/{pin_name}")
            continue
        input_only = is_pin_input_only(mcu_name, pin_name)
        gpio_bit = _esp_gpio_bit(pin_name, classic=input_only)
        if gpio_bit is None:
            skipped_non_esp.append(f"{pin_num}/{pin_name}")
            continue
        can_output = 0 if input_only else 1
        ident = ident_map[(pin_num, net)]
        map_entries.append(
            f"    {{ {ident}_NUM, GPIO_NUM_{gpio_bit}, {can_output}, {_c_str(net)} }},"
        )

    lines = [
        f"/* ESP32 (ESP-IDF) HAL 适配层骨架：{proj_name} ({mcu_name}) */",
        "/* 重要：纯输入脚 can_output=0，强制拒绝输出初始化与写电平；专用脚已排除出映射表。 */",
        *(
            [f"/* 已跳过专用硬件脚或人工排除脚: {', '.join(skipped_protected)} */"]
            if skipped_protected
            else []
        ),
        *(
            [f"/* 已跳过非 ESP GPIO 命名脚: {', '.join(skipped_non_esp)} */"]
            if skipped_non_esp
            else []
        ),
        "#ifndef PINBRIDGE_HAL_ESP32",
        "#define PINBRIDGE_HAL_ESP32",
        "#endif",
        '#include "driver/gpio.h"',
        '#if defined(PINBRIDGE_ESP32_USE_I2C_MASTER) || (defined(__has_include) && __has_include("driver/i2c_master.h") && !defined(PINBRIDGE_ESP32_USE_LEGACY_I2C))',
        "#ifndef PINBRIDGE_ESP32_HAS_I2C_MASTER",
        "#define PINBRIDGE_ESP32_HAS_I2C_MASTER 1",
        "#endif",
        '#include "driver/i2c_master.h"',
        "#elif defined(PINBRIDGE_ESP32_USE_LEGACY_I2C)",
        '#include "driver/i2c.h"',
        "#endif",
        '#include "freertos/FreeRTOS.h"',
        '#include "freertos/task.h"',
        '#include "pinbridge_hal.h"',
        '#include "board_pins.h"',
        "#include <stddef.h>",
        "#include <stdint.h>",
        "#include <string.h>",
        "",
        "typedef struct {",
        "    int package_pin_num;",
        "    gpio_num_t gpio_num;",
        "    int can_output;",
        "    const char *net_name;",
        "} pinbridge_esp32_gpio_map_t;",
        "",
        "static const pinbridge_esp32_gpio_map_t k_esp32_gpio_map[] = {",
    ]
    if map_entries:
        lines.extend(map_entries)
    else:
        lines.append("    { -1, GPIO_NUM_NC, 0, \"NONE\" }")
    lines.extend([
        "};",
        "",
        "typedef struct {",
        "    const char *bus_name;",
        "    int i2c_port;",
        "    unsigned char dev_addr_7bit;",
        "} pinbridge_esp32_i2c_binding_t;",
        "",
        "#define PINBRIDGE_ESP32_I2C_CAP 4U",
        "static pinbridge_esp32_i2c_binding_t g_esp32_i2c_bindings[PINBRIDGE_ESP32_I2C_CAP];",
        "static size_t g_esp32_i2c_count = 0U;",
        "",
        *_hal_str_eq_helper(),
        "",
        "static const pinbridge_esp32_gpio_map_t *find_esp32_entry(int pin_num) {",
        "    size_t i;",
        "    for (i = 0; i < (sizeof(k_esp32_gpio_map) / sizeof(k_esp32_gpio_map[0])); ++i) {",
        "        if (k_esp32_gpio_map[i].package_pin_num == pin_num && k_esp32_gpio_map[i].gpio_num != GPIO_NUM_NC) {",
        "            return &k_esp32_gpio_map[i];",
        "        }",
        "    }",
        "    return NULL;",
        "}",
        "",
        "void pinbridge_log(const char *msg) {",
        "    /* TODO: 接入 ESP_LOGI */",
        "    (void)msg;",
        "}",
        "",
        "int pinbridge_gpio_init(int pin_num, int is_output) {",
        "    const pinbridge_esp32_gpio_map_t *entry = find_esp32_entry(pin_num);",
        "    gpio_config_t cfg;",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    if (is_output && !entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    memset(&cfg, 0, sizeof(cfg));",
        "    cfg.pin_bit_mask = (1ULL << (unsigned int)entry->gpio_num);",
        "    cfg.mode = is_output ? GPIO_MODE_OUTPUT : GPIO_MODE_INPUT;",
        "    cfg.pull_up_en = is_output ? GPIO_PULLUP_DISABLE : GPIO_PULLUP_ENABLE;",
        "    cfg.pull_down_en = GPIO_PULLDOWN_DISABLE;",
        "    cfg.intr_type = GPIO_INTR_DISABLE;",
        "    return (gpio_config(&cfg) == ESP_OK) ? PINBRIDGE_OK : PINBRIDGE_ERR_IO;",
        "}",
        "",
        "int pinbridge_gpio_read(int pin_num) {",
        "    const pinbridge_esp32_gpio_map_t *entry = find_esp32_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    return gpio_get_level(entry->gpio_num) ? 1 : 0;",
        "}",
        "",
        "int pinbridge_gpio_write(int pin_num, int level) {",
        "    const pinbridge_esp32_gpio_map_t *entry = find_esp32_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    if (!entry->can_output) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    return (gpio_set_level(entry->gpio_num, (uint32_t)(level ? 1U : 0U)) == ESP_OK) ? PINBRIDGE_OK : PINBRIDGE_ERR_IO;",
        "}",
        "",
        "int pinbridge_esp32_bind_i2c(const char *bus_name, int i2c_port, unsigned char dev_addr_7bit) {",
        "    size_t i;",
        "    if (bus_name == NULL || bus_name[0] == '\\0' || i2c_port < 0 ||",
        "        dev_addr_7bit < 0x08U || dev_addr_7bit > 0x77U) {",
        "        return PINBRIDGE_ERR_IO;",
        "    }",
        "    for (i = 0; i < g_esp32_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_esp32_i2c_bindings[i].bus_name, bus_name)) { break; }",
        "    }",
        "    if (i >= PINBRIDGE_ESP32_I2C_CAP) { return PINBRIDGE_ERR_IO; }",
        "    g_esp32_i2c_bindings[i].bus_name = bus_name;",
        "    g_esp32_i2c_bindings[i].i2c_port = i2c_port;",
        "    g_esp32_i2c_bindings[i].dev_addr_7bit = dev_addr_7bit;",
        "    if (i == g_esp32_i2c_count) { ++g_esp32_i2c_count; }",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_i2c_probe(const char *bus_name) {",
        "    size_t i;",
        "    if (bus_name == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }",
        "    for (i = 0; i < g_esp32_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_esp32_i2c_bindings[i].bus_name, bus_name)) {",
        "#if defined(PINBRIDGE_ESP32_HAS_I2C_MASTER)",
        "            i2c_master_bus_handle_t bus_handle = NULL;",
        "            esp_err_t status = i2c_master_get_bus_handle((i2c_port_num_t)g_esp32_i2c_bindings[i].i2c_port, &bus_handle);",
        "            if (status != ESP_OK || bus_handle == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }",
        "            status = i2c_master_probe(bus_handle, (uint16_t)g_esp32_i2c_bindings[i].dev_addr_7bit, 50);",
        "            if (status == ESP_OK) { return PINBRIDGE_OK; }",
        "            return (status == ESP_ERR_NOT_FOUND) ? PINBRIDGE_ERR_NACK : PINBRIDGE_ERR_IO;",
        "#else",
        "            return PINBRIDGE_STATUS_UNSUPPORTED;",
        "#endif",
        "        }",
        "    }",
        "    return PINBRIDGE_STATUS_UNSUPPORTED;",
        "}",
        "",
        "int pinbridge_spi_probe(int cs_pin) {",
        "    (void)cs_pin;",
        "    return PINBRIDGE_STATUS_UNSUPPORTED;",
        "}",
        "",
        "void pinbridge_delay_ms(unsigned int ms) {",
        "    vTaskDelay(pdMS_TO_TICKS(ms));",
        "}",
        "",
    ])
    return "\n".join(lines)


def render_esp32_cmake_example(analysis: dict[str, Any]) -> str:
    """生成 ESP-IDF 组件 CMakeLists.txt 示例片段。"""
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    return (
        f"# PinBridge-EDA ESP-IDF 组件示例: {proj_name}\n"
        "# ESP-IDF v5.3+ 可按需使用 REQUIRES esp_driver_gpio esp_driver_i2c freertos\n"
        "# 将 board_pins.h、pinbridge_hal.h、bringup_test.c、hal/esp32_hal.c 放入 ESP-IDF 组件目录后接入。\n"
        "idf_component_register(\n"
        '    SRCS "bringup_test.c" "hal/esp32_hal.c"\n'
        '    INCLUDE_DIRS "."\n'
        "    REQUIRES driver freertos\n"
        ")\n"
        "target_compile_definitions(${COMPONENT_LIB} PRIVATE\n"
        "    PINBRIDGE_HAL_PROVIDED\n"
        "    PINBRIDGE_HAL_ESP32\n"
        "    PINBRIDGE_NO_MAIN\n"
        ")\n"
    )


def render_ch32_hal_c(analysis: dict[str, Any]) -> str:
    """生成 WCH 标准外设库适配层，自动去重端口时钟使能。"""
    mcu = analysis.get("mcu") or {}
    mcu_name = str(mcu.get("name") or "CH32V203")
    model = mcu_name.upper()
    default_hdr = "ch32v00x.h" if "CH32V00" in model else "ch32v30x.h" if "CH32V30" in model else "ch32v20x.h"
    proj_name = str(analysis.get("project_name") or "PinBridgeBoard")
    signal_pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    ident_map = _build_pin_ident_map(signal_pins)

    map_entries: list[str] = []
    used_ports: list[str] = []
    skipped_protected: list[str] = []
    skipped_non_ch32: list[str] = []
    for p in signal_pins:
        pin_num = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pin_name = str(p.get("pin_name") or "")
        if not pin_num.isdigit():
            continue
        if _ch32_swio(model, pin_name):
            skipped_protected.append(f"{pin_num}/{pin_name} (PD1/SWIO)")
            continue
        if not _is_hal_pin_eligible(p):
            skipped_protected.append(f"{pin_num}/{pin_name}")
            continue
        parsed = parse_gpio_port_bit(pin_name)
        if parsed is None:
            continue
        port_name, bit_num = parsed
        if not re.fullmatch(r"GPIO[A-E]", port_name) or not (0 <= bit_num <= 15):
            skipped_non_ch32.append(f"{pin_num}/{pin_name}")
            continue
        if port_name not in used_ports:
            used_ports.append(port_name)
        ident = ident_map[(pin_num, net)]
        map_entries.append(
            f"    {{ {ident}_NUM, {port_name}, GPIO_Pin_{bit_num}, RCC_APB2Periph_{port_name}, {_c_str(net)} }},"
        )

    used_ports_sorted = sorted(used_ports)
    clock_expr = " | ".join(f"RCC_APB2Periph_{p}" for p in used_ports_sorted) if used_ports_sorted else "0U"

    lines = [
        f"/* CH32 (WCH 标准外设库) HAL 适配层骨架：{proj_name} ({mcu_name}) */",
        "/* 重要：封装物理脚号 (*_NUM) 仅作为查表键，严禁直接传入 GPIO_Pin_* 位掩码参数。 */",
        *(
            [f"/* 已跳过专用硬件脚或人工排除脚: {', '.join(skipped_protected)} */"]
            if skipped_protected
            else []
        ),
        *(
            [f"/* 已跳过非 CH32 GPIOA-GPIOE 或超位引脚: {', '.join(skipped_non_ch32)} */"]
            if skipped_non_ch32
            else []
        ),
        "#ifndef PINBRIDGE_HAL_CH32",
        "#define PINBRIDGE_HAL_CH32",
        "#endif",
        "#ifndef PINBRIDGE_CH32_HEADER",
        "#if defined(CH32V00x) || defined(CH32V003)",
        '#define PINBRIDGE_CH32_HEADER "ch32v00x.h"',
        "#elif defined(CH32V30x) || defined(CH32V30x_D8) || defined(CH32V30x_D8C)",
        '#define PINBRIDGE_CH32_HEADER "ch32v30x.h"',
        "#elif defined(CH32V20x) || defined(CH32V20x_D6) || defined(CH32V20x_D8) || defined(CH32V20x_D8W)",
        '#define PINBRIDGE_CH32_HEADER "ch32v20x.h"',
        "#else",
        f'#define PINBRIDGE_CH32_HEADER "{default_hdr}"',
        "#endif",
        "#endif",
        "#include PINBRIDGE_CH32_HEADER",
        '#include "pinbridge_hal.h"',
        '#include "board_pins.h"',
        "#include <stddef.h>",
        "",
        f"#define PINBRIDGE_CH32_USED_APB2_CLOCKS ({clock_expr})",
        "",
        "typedef struct {",
        "    int package_pin_num;",
        "    GPIO_TypeDef *port;",
        "    uint16_t pin_mask;",
        "    uint32_t apb2_clock;",
        "    const char *net_name;",
        "} pinbridge_ch32_gpio_map_t;",
        "",
        "static const pinbridge_ch32_gpio_map_t k_ch32_gpio_map[] = {",
    ]
    if map_entries:
        lines.extend(map_entries)
    else:
        lines.append("    { -1, NULL, 0U, 0U, \"NONE\" }")
    lines.extend([
        "};",
        "",
        "typedef struct {",
        "    const char *bus_name;",
        "    I2C_TypeDef *i2c_periph;",
        "    unsigned char dev_addr_7bit;",
        "} pinbridge_ch32_i2c_binding_t;",
        "",
        "#define PINBRIDGE_CH32_I2C_CAP 4U",
        "static pinbridge_ch32_i2c_binding_t g_ch32_i2c_bindings[PINBRIDGE_CH32_I2C_CAP];",
        "static size_t g_ch32_i2c_count = 0U;",
        "static uint32_t g_enabled_apb2_clocks = 0U;",
        "",
        *_hal_str_eq_helper(),
        "",
        "static const pinbridge_ch32_gpio_map_t *find_ch32_entry(int pin_num) {",
        "    size_t i;",
        "    for (i = 0; i < (sizeof(k_ch32_gpio_map) / sizeof(k_ch32_gpio_map[0])); ++i) {",
        "        if (k_ch32_gpio_map[i].package_pin_num == pin_num && k_ch32_gpio_map[i].port != NULL) {",
        "            return &k_ch32_gpio_map[i];",
        "        }",
        "    }",
        "    return NULL;",
        "}",
        "",
        "static void pinbridge_enable_gpio_clock(uint32_t apb2_clock) {",
        "    if (apb2_clock != 0U && ((g_enabled_apb2_clocks & apb2_clock) == 0U)) {",
        "        RCC_APB2PeriphClockCmd(apb2_clock, ENABLE);",
        "        g_enabled_apb2_clocks |= apb2_clock;",
        "    }",
        "}",
        "",
        "void pinbridge_log(const char *msg) {",
        "    (void)msg;",
        "}",
        "",
        "int pinbridge_gpio_init(int pin_num, int is_output) {",
        "    const pinbridge_ch32_gpio_map_t *entry = find_ch32_entry(pin_num);",
        "    GPIO_InitTypeDef init = {0};",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    pinbridge_enable_gpio_clock(entry->apb2_clock);",
        "    init.GPIO_Pin = entry->pin_mask;",
        "    init.GPIO_Mode = is_output ? GPIO_Mode_Out_PP : GPIO_Mode_IPU;",
        "    init.GPIO_Speed = GPIO_Speed_10MHz;",
        "    GPIO_Init(entry->port, &init);",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_gpio_read(int pin_num) {",
        "    const pinbridge_ch32_gpio_map_t *entry = find_ch32_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    return (GPIO_ReadInputDataBit(entry->port, entry->pin_mask) != (uint8_t)Bit_RESET) ? 1 : 0;",
        "}",
        "",
        "int pinbridge_gpio_write(int pin_num, int level) {",
        "    const pinbridge_ch32_gpio_map_t *entry = find_ch32_entry(pin_num);",
        "    if (entry == NULL) { return PINBRIDGE_ERR_INVALID_PIN; }",
        "    GPIO_WriteBit(entry->port, entry->pin_mask, level ? Bit_SET : Bit_RESET);",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_ch32_bind_i2c(const char *bus_name, void *i2c_periph, unsigned char dev_addr_7bit) {",
        "    size_t i;",
        "    if (bus_name == NULL || bus_name[0] == '\\0' || i2c_periph == NULL ||",
        "        dev_addr_7bit < 0x08U || dev_addr_7bit > 0x77U) {",
        "        return PINBRIDGE_ERR_IO;",
        "    }",
        "    for (i = 0; i < g_ch32_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_ch32_i2c_bindings[i].bus_name, bus_name)) { break; }",
        "    }",
        "    if (i >= PINBRIDGE_CH32_I2C_CAP) { return PINBRIDGE_ERR_IO; }",
        "    g_ch32_i2c_bindings[i].bus_name = bus_name;",
        "    g_ch32_i2c_bindings[i].i2c_periph = (I2C_TypeDef *)i2c_periph;",
        "    g_ch32_i2c_bindings[i].dev_addr_7bit = dev_addr_7bit;",
        "    if (i == g_ch32_i2c_count) { ++g_ch32_i2c_count; }",
        "    return PINBRIDGE_OK;",
        "}",
        "",
        "int pinbridge_i2c_probe(const char *bus_name) {",
        "    size_t i;",
        "    uint32_t timeout;",
        "    I2C_TypeDef *i2c;",
        "    if (bus_name == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }",
        "    for (i = 0; i < g_ch32_i2c_count; ++i) {",
        "        if (pinbridge_str_eq(g_ch32_i2c_bindings[i].bus_name, bus_name)) {",
        "            i2c = g_ch32_i2c_bindings[i].i2c_periph;",
        "            if (i2c == NULL) { return PINBRIDGE_STATUS_UNSUPPORTED; }",
        "            I2C_GenerateSTART(i2c, ENABLE);",
        "            timeout = 50000U;",
        "            while (!I2C_CheckEvent(i2c, I2C_EVENT_MASTER_MODE_SELECT)) {",
        "                if (--timeout == 0U) { I2C_GenerateSTOP(i2c, ENABLE); return PINBRIDGE_ERR_IO; }",
        "            }",
        "            I2C_Send7bitAddress(i2c, (uint8_t)(g_ch32_i2c_bindings[i].dev_addr_7bit << 1), I2C_Direction_Transmitter);",
        "            timeout = 50000U;",
        "            while (!I2C_CheckEvent(i2c, I2C_EVENT_MASTER_TRANSMITTER_MODE_SELECTED)) {",
        "                if (--timeout == 0U) { I2C_GenerateSTOP(i2c, ENABLE); return PINBRIDGE_ERR_NACK; }",
        "            }",
        "            I2C_GenerateSTOP(i2c, ENABLE);",
        "            return PINBRIDGE_OK;",
        "        }",
        "    }",
        "    return PINBRIDGE_STATUS_UNSUPPORTED;",
        "}",
        "",
        "int pinbridge_spi_probe(int cs_pin) {",
        "    (void)cs_pin;",
        "    return PINBRIDGE_STATUS_UNSUPPORTED;",
        "}",
        "",
        "void pinbridge_delay_ms(unsigned int ms) {",
        "    /* TODO: 接入 WCH Delay_Ms((uint32_t)ms) */",
        "    (void)ms;",
        "}",
        "",
    ])
    return "\n".join(lines)


def render_stm32_makefile_example(analysis: dict[str, Any]) -> str:
    """生成 STM32F103C8T6 L5 构建模板，SDK 和应用由用户提供。"""
    hal = "$(STM32CUBE_F1_DIR)/Drivers/STM32F1xx_HAL_Driver"
    cmsis = "$(STM32CUBE_F1_DIR)/Drivers/CMSIS"
    device = f"{cmsis}/Device/ST/STM32F1xx"
    templates = f"{device}/Source/Templates"
    drivers = (
        "hal", "hal_cortex", "hal_rcc", "hal_rcc_ex", "hal_gpio", "hal_gpio_ex",
        "hal_i2c", "hal_dma", "hal_pwr", "hal_flash", "hal_flash_ex",
    )
    sources = [
        "bringup_test.c", "hal/stm32_hal.c", "$(APP_DIR)/main.c",
        f"{templates}/gcc/startup_stm32f103xb.s", f"{templates}/system_stm32f1xx.c",
        *(f"{hal}/Src/stm32f1xx_{name}.c" for name in drivers),
    ]
    cpu = "-mcpu=cortex-m3 -mthumb"
    flags = (
        "-std=c99 -DSTM32F103xB -DUSE_HAL_DRIVER -DPINBRIDGE_HAL_PROVIDED -DPINBRIDGE_NO_MAIN "
        "-ffunction-sections -fdata-sections -O2 -Wall -Wextra "
        f"-I. -I$(APP_DIR) -I{hal}/Inc -I{device}/Include -I{cmsis}/Include -I{cmsis}/Core/Include"
    )
    link = "-T$(LDSCRIPT) --specs=nano.specs --specs=nosys.specs -Wl,--gc-sections -Wl,-Map=$(BUILD_DIR)/firmware.map"
    command = f"arm-none-eabi-gcc {cpu} {flags} {' '.join(sources)} {link} -o $(BUILD_DIR)/firmware.elf"
    command = (command.replace("$(STM32CUBE_F1_DIR)", "STM32CubeF1")
               .replace("$(LDSCRIPT)", "app/STM32F103C8Tx_FLASH.ld")
               .replace("$(APP_DIR)", "app").replace("$(BUILD_DIR)", "build_l5"))
    return f"""# PinBridge-EDA L5 STM32F103C8T6，使用 GNU make 和 POSIX shell，在导出根目录运行
# make -f hal/Makefile.stm32.example STM32CUBE_F1_DIR=STM32CubeF1
# app 提供 main.c、main.h、stm32f1xx_hal_conf.h 与链接脚本。FLASH 起点 0x08000000，64KB Flash / 20KB RAM，RAM 起点 0x20000000。
# 保留向量表 KEEP(*(.isr_vector))，入口 Reset_Handler，提供启动代码需要的栈顶、数据段和 BSS 符号。
# main.c 先包含 main.h 再包含 pinbridge_hal.h，初始化 HAL、时钟和 I2C 后注册句柄，再调用 pinbridge_bringup_run()。
# 如 MSP 初始化在独立文件中，可传 EXTRA_SRCS=app/stm32f1xx_hal_msp.c。
# Windows 无 GNU make 时的单行编译链接命令（先创建 build_l5，SDK 放在 STM32CubeF1，路径不含空格）
# {command}

STM32CUBE_F1_DIR ?= $(HAL_ROOT)
APP_DIR ?= app
LDSCRIPT ?= $(APP_DIR)/STM32F103C8Tx_FLASH.ld
BUILD_DIR ?= build_l5
CC := arm-none-eabi-gcc
OBJCOPY := arm-none-eabi-objcopy
SIZE := arm-none-eabi-size
CPU_FLAGS := {cpu}
CFLAGS := $(CPU_FLAGS) {flags}
LDFLAGS := $(CPU_FLAGS) {link}
SRCS := {" ".join(sources)} $(EXTRA_SRCS)

.PHONY: all objects clean check-toolchain
all: check-toolchain $(BUILD_DIR)/firmware.elf $(BUILD_DIR)/firmware.bin
\t$(SIZE) $(BUILD_DIR)/firmware.elf

$(BUILD_DIR):
\tmkdir -p "$@"

$(BUILD_DIR)/firmware.elf: $(SRCS) $(LDSCRIPT) board_pins.h pinbridge_hal.h $(wildcard $(APP_DIR)/*.h) | $(BUILD_DIR)
\t$(CC) $(CFLAGS) $(SRCS) $(LDFLAGS) -o $@

$(BUILD_DIR)/firmware.bin: $(BUILD_DIR)/firmware.elf
\t$(OBJCOPY) -O binary $< $@

objects: | $(BUILD_DIR)
\t$(CC) $(CFLAGS) -c bringup_test.c -o $(BUILD_DIR)/bringup_test.o
\t$(CC) $(CFLAGS) -c hal/stm32_hal.c -o $(BUILD_DIR)/stm32_hal.o

check-toolchain:
\t@$(CC) --version
\t@$(OBJCOPY) --version
\t@$(SIZE) --version

clean:
\t$(RM) $(BUILD_DIR)/bringup_test.o $(BUILD_DIR)/stm32_hal.o $(BUILD_DIR)/firmware.elf $(BUILD_DIR)/firmware.bin $(BUILD_DIR)/firmware.map
"""


def render_ch32_makefile_example(analysis: dict[str, Any]) -> str:
    """生成 CH32V20x D6 构建示例，SDK 和应用由用户提供。"""
    evt = "$(WCH_EVT_SRC_DIR)"
    sources = [
        "bringup_test.c", "hal/ch32_hal.c", "$(APP_DIR)/main.c", "$(APP_DIR)/system_ch32v20x.c",
        f"{evt}/Startup/startup_ch32v20x_D6.S", f"{evt}/Core/core_riscv.c",
        *(f"{evt}/Peripheral/src/ch32v20x_{name}.c" for name in ("rcc", "gpio", "i2c", "misc")),
    ]
    cpu = "-march=rv32imac_zicsr_zifencei -mabi=ilp32 -msmall-data-limit=8"
    flags = (
        "-std=gnu99 -DCH32V20x_D6 -DPINBRIDGE_HAL_PROVIDED -DPINBRIDGE_HAL_CH32 -DPINBRIDGE_NO_MAIN "
        "-ffunction-sections -fdata-sections -O2 -Wall -Wextra "
        f"-I. -I$(APP_DIR) -I{evt}/Core -I{evt}/Debug -I{evt}/Peripheral/inc"
    )
    link = "-T$(LDSCRIPT) -nostartfiles --specs=nano.specs --specs=nosys.specs -Wl,--gc-sections -Wl,-Map=$(BUILD_DIR)/firmware.map"
    command = f"riscv-none-elf-gcc {cpu} {flags} {' '.join(sources)} {link} -o $(BUILD_DIR)/firmware.elf"
    command = (command.replace("$(LDSCRIPT)", f"{evt}/Ld/Link.ld")
               .replace(evt, "openwch_ch32v20x/EVT/EXAM/SRC")
               .replace("$(APP_DIR)", "app").replace("$(BUILD_DIR)", "build_l5"))
    return f"""# PinBridge-EDA CH32V20x D6，使用 GNU make 和 POSIX shell，在导出根目录运行
# make -f hal/Makefile.ch32.example WCH_SDK_DIR=openwch_ch32v20x
# app 提供 main.c、system_ch32v20x.c 和配置头。其他型号请同步调整设备宏、启动文件、外设库与链接脚本。
# 注：WCH core_riscv.h 使用 GNU asm 关键字与 fence.i 指令，故使用 -std=gnu99 与 _zifencei 扩展（GCC 12+ 必需）。
# Windows 无 GNU make 时的单行编译链接命令（先创建 build_l5，路径不含空格）
# {command}

WCH_SDK_DIR ?= $(WCH_SDK_ROOT)
WCH_EVT_SRC_DIR ?= $(WCH_SDK_DIR)/EVT/EXAM/SRC
APP_DIR ?= app
LDSCRIPT ?= $(WCH_EVT_SRC_DIR)/Ld/Link.ld
BUILD_DIR ?= build_l5
CC := riscv-none-elf-gcc
OBJCOPY := riscv-none-elf-objcopy
SIZE := riscv-none-elf-size
CPU_FLAGS := {cpu}
CFLAGS := $(CPU_FLAGS) {flags}
LDFLAGS := $(CPU_FLAGS) {link}
SRCS := {" ".join(sources)} $(EXTRA_SRCS)

.PHONY: all objects clean check-toolchain
all: check-toolchain $(BUILD_DIR)/firmware.elf $(BUILD_DIR)/firmware.bin
\t$(SIZE) $(BUILD_DIR)/firmware.elf

$(BUILD_DIR):
\tmkdir -p "$@"

$(BUILD_DIR)/firmware.elf: $(SRCS) $(LDSCRIPT) board_pins.h pinbridge_hal.h $(wildcard $(APP_DIR)/*.h) | $(BUILD_DIR)
\t$(CC) $(CFLAGS) $(SRCS) $(LDFLAGS) -o $@

$(BUILD_DIR)/firmware.bin: $(BUILD_DIR)/firmware.elf
\t$(OBJCOPY) -O binary $< $@

objects: | $(BUILD_DIR)
\t$(CC) $(CFLAGS) -c bringup_test.c -o $(BUILD_DIR)/bringup_test.o
\t$(CC) $(CFLAGS) -c hal/ch32_hal.c -o $(BUILD_DIR)/ch32_hal.o

check-toolchain:
\t@$(CC) --version
\t@$(OBJCOPY) --version
\t@$(SIZE) --version

clean:
\t$(RM) $(BUILD_DIR)/firmware.elf $(BUILD_DIR)/firmware.bin $(BUILD_DIR)/firmware.map $(BUILD_DIR)/bringup_test.o $(BUILD_DIR)/ch32_hal.o
"""
