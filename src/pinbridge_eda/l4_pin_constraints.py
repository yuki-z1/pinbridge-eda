"""L4 硬件引脚约束初筛，声明式家族规则不替代原厂数据手册人工签核。"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------------------
# 芯片家族与引脚正则匹配（严格区分同系子型号，严禁把 ESP32-S3/C3/C6/P4/S31 误作经典 ESP32）
# ---------------------------------------------------------------------------
_ESP32_NON_CLASSIC_RE = re.compile(r"ESP32[-_\s]?(?:S[1-9]\d*|C\d+|H\d+|P\d+)", re.IGNORECASE)
_ESP32_S3_RE = re.compile(r"ESP32[-_\s]?S3(?![0-9])", re.IGNORECASE)
_ESP32_C3_RE = re.compile(r"(?:ESP32[-_\s]?C3(?![0-9])|ESP8685(?![0-9]))", re.IGNORECASE)
_ESP32_C6_RE = re.compile(r"ESP32[-_\s]?C6(?![0-9])", re.IGNORECASE)
_ESP32_P4_RE = re.compile(r"ESP32[-_\s]?P4(?![0-9])", re.IGNORECASE)


def _pin_pattern(names: str) -> re.Pattern[str]:
    """只匹配完整引脚词元，支持斜线、连字符等分隔的复用别名。"""
    return re.compile(rf"(?<![A-Z0-9])(?:{names})(?![A-Z0-9])", re.I)

# 通用引脚与网络语义词元
_GPIO_PORT_ALIAS_RE = re.compile(
    r"(?:^|[^A-Z0-9])P[A-K](?:[0-9]|1[0-5])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_DEBUG_PIN_NAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:SWDIO|SWCLK|SWIO|JTMS|JTCK)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_DEBUG_NET_HINT_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:SWD|SWDIO|SWCLK|SWIO|SWC|JTAG|JTMS|JTCK|TMS|TCK|DBG|DEBUG)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_FLASH_NET_HINT_RE = re.compile(
    r"(?:FLASH|QSPI|SPI_?HD|SPI_?WP|SPI_?CS0|SPI_?CLK|(?:SPI_?D|SPI_?Q)(?:$|[^A-Z0-9])|SD_?DATA|SD_?CMD|SD_?CLK|SDIO)",
    re.IGNORECASE,
)
_USB_NET_HINT_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:USB[12]?_?D[PMN]?|USBD[+-]?|USBD_[PM]|OTG(?:_FS|_HS)?_?D[PMN]?|JTAG|USB_?SERIAL)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_BOOT_NET_HINT_RE = re.compile(r"(?:^|[^A-Z0-9])BOOT\d*(?:$|[^A-Z0-9])", re.IGNORECASE)
_RESET_NET_HINT_RE = re.compile(r"(?:^|[^A-Z0-9])(?:N?RESET|NRST|RST)(?:$|[^A-Z0-9])", re.IGNORECASE)
_NFC_NET_HINT_RE = re.compile(r"(?:^|[^A-Z0-9])NFC[12]?(?:$|[^A-Z0-9])", re.IGNORECASE)

# 经典 ESP32
_CLASSIC_INPUT_ONLY_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:(?:GPIO|IO)0?(?:3[4-9])|SENSOR_V[PN])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_CLASSIC_FLASH_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:GPIO|IO)0?(?:[6-9]|1[01])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)

# 调试、启动与专用功能
_PA13_PA14_RE = _pin_pattern("PA1[34]")
_G0_SWCLK_BOOT_RE = _pin_pattern("PA14")
_SWD_NET_RE = _pin_pattern("SWD|SWDIO|SWCLK|SWDCLK|SWIO|SWC")
_PB3_PB4_RE = _pin_pattern("PB[34]")
_BACKUP_PC_RE = _pin_pattern("PC1[3-5]")
_BOOT0_PIN_RE = _pin_pattern("BOOT0")
_BOOT01_RE = _pin_pattern("BOOT[01]")
_BOOT01_PB2_RE = _pin_pattern("BOOT[01]|PB2")
_BSL_RE = _pin_pattern("BSL")
_BOOT_ALIASES = {"PB2": "BOOT1", "PA18": "BSL"}
_NRST_RE = _pin_pattern("NRST")
_NRST_OSC = r"NRST|OSC[A-Z0-9]*"
_NRST_OSC_RE = _pin_pattern(_NRST_OSC)
_SWIO_RE = _pin_pattern("PD1|SWIO")
_PD7_RE = _pin_pattern("PD7")
_H2_GPIO2_RE = _pin_pattern(r"(?:GPIO|IO)0?2")

# RP2040 / RP2350
_RP_QSPI_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])QSPI_?(?:SCLK|SS|CSN|SD[0-3])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_RP_ADC_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:(?:GPIO|GP|IO)0?(?:2[6-9])|ADC[0-3])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)

# STC89C52 / 8051
_8051_P0_PIN_RE = re.compile(r"(?:^|[^A-Z0-9])P0[._]?[0-7](?:$|[^A-Z0-9])", re.IGNORECASE)
_8051_ANY_PORT_RE = re.compile(r"(?:^|[^A-Z0-9])P[0-3][._][0-7](?:$|[^A-Z0-9])", re.IGNORECASE)
_8051_DEDICATED_CTRL_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:EA|RST|ALE|PSEN)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)

# nRF52
_NRF52_NFC_PIN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:P0[._]?0?(?:9|10)|NFC[12])(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_NRF52_RESET_PIN_RE = re.compile(r"(?:^|[^A-Z0-9])P0[._]?18(?:$|[^A-Z0-9])", re.IGNORECASE)

_OUTPUT_ROLES = frozenset({"LED", "PWM", "OUTPUT"})
_DRIVE_ROLES = frozenset({"LED", "PWM", "OUTPUT", "SPI", "I2C", "UART"})
_PERIPH_BUSINESS_ROLES = frozenset({"LED", "BUTTON", "PWM", "I2C", "SPI", "UART"})


def _esp_gpio_pattern(nums: tuple[int, ...]) -> re.Pattern[str]:
    alt = "|".join(f"0?{n}" for n in nums)
    return re.compile(rf"(?:^|[^A-Z0-9])(?:GPIO|IO)(?:{alt})(?:$|[^A-Z0-9])", re.IGNORECASE)


def _strap_pattern(*, high: str, low: str = "", floating: str = "") -> re.Pattern[str]:
    """按复位时内部偏置分组，浮空脚没有可推断的默认电平。"""
    groups = []
    for level, numbers in (("high", high), ("low", low), ("floating", floating)):
        if numbers:
            groups.append(rf"(?P<{level}>(?:GPIO|IO)0?(?:{numbers}))")
    return re.compile(rf"(?<![A-Z0-9])(?:{'|'.join(groups)})(?![A-Z0-9])", re.IGNORECASE)


_FIVE_V_RE = re.compile(r"(?<![A-Z0-9.+-])(?:\+|VCC|VDD|VUSB)?5(?:\.0+V|V0*)(?![A-Z0-9])", re.I)
_FT_CHECK = "FT（5V 容忍）标记及适用条件"
_I2C_RE = re.compile(r"(?<![A-Z0-9])(?:I2C|SDA|SCL)\d*(?![A-Z0-9])", re.I)
_COMM_RULES = (
    ("USB_DATA", re.compile(
        r"(?<![A-Z0-9])(?:(?:USB\d?|OTG)(?:_OTG)?(?:_?FS|_?HS)?_?D_?[PMN+-]|D[+-])(?![A-Z0-9])", re.I),
     {"USB"}, "核对 D+/D- 极性与 USB 复用配置，禁止普通 GPIO 驱动差分数据线。"),
    ("CAN", re.compile(r"(?<![A-Z0-9])(?:FD)?CAN\d*[_-]?(?:TX|RX)D?(?![A-Z0-9])", re.I),
     {"CAN", "FDCAN"}, "核对 CAN 控制器复用及收发器 TX/RX 方向，避免误驱动总线。"),
    ("RS485_DE", re.compile(r"(?<![A-Z0-9])(?:RS[_-]?)?485[_-]?DE(?![A-Z0-9])", re.I),
     {"RS485", "RS485_DE"}, "核对 RS485 收发器 DE 有效极性、复位默认态与收发切换时序，避免总线争用。"),
)


def _external_pulls(pin: dict[str, Any]) -> tuple[set[str], bool]:
    hints = pin.get("drive_hints") or []
    if isinstance(hints, str):
        hints = [hints]
    rails = set()
    down = False
    for hint in hints:
        kind, _, rail = str(hint).strip().lower().partition(":")
        if kind in {"external_pullup", "pullup", "pull_up"}:
            rails.add(rail.strip().upper())
        elif kind in {"external_pulldown", "pulldown", "pull_down"}:
            down = True
    return rails, down


@dataclass(frozen=True)
class _MuxRule:
    pin_re: re.Pattern[str]
    normal_roles: tuple[str, ...]
    code: str
    advice: str
    normal_net: re.Pattern[str] | None = None


@dataclass(frozen=True)
class _McuFamilyProfile:
    """声明式芯片家族约束档案（仅记录公开确定性电气约束，不编造手册章节号）。"""

    profile_id: str
    profile_label_zh: str
    input_only_re: re.Pattern[str] | None = None
    flash_protect_re: re.Pattern[str] | None = None
    strapping_re: re.Pattern[str] | None = None
    strapping_rule_id: str = ""
    strapping_aliases: tuple[tuple[str, str], ...] = ()
    usb_jtag_re: re.Pattern[str] | None = None
    usb_jtag_rule_id: str = ""
    swd_re: re.Pattern[str] | None = None
    default_jtag: bool = False
    backup_drive_roles: frozenset[str] = frozenset()
    boot_re: re.Pattern[str] | None = None
    dedicated_re: re.Pattern[str] | None = None
    port_alias_re: re.Pattern[str] = _GPIO_PORT_ALIAS_RE
    pullup_check: str = ""
    mux_rules: tuple[_MuxRule, ...] = ()

    @property
    def rule_family(self) -> str:
        return "STM32" if self.profile_id == "stm32_generic" else self.profile_id.upper()


_FAMILY_PROFILES: tuple[tuple[re.Pattern[str], _McuFamilyProfile], ...] = (
    (
        re.compile(r"ESP32[-_\s]?S2(?![0-9])"),
        _McuFamilyProfile(
            "esp32_s2", "ESP32-S2 规则集（Strapping GPIO0/45/46 / USB GPIO19-20）",
            input_only_re=_esp_gpio_pattern((46,)),
            strapping_re=_strap_pattern(high="0", low="45|46"),
            strapping_rule_id="L4_ESP32_S2_STRAPPING",
            usb_jtag_re=_esp_gpio_pattern((19, 20)),
            usb_jtag_rule_id="L4_ESP32_S2_USB",
        ),
    ),
    (
        re.compile(r"ESP32[-_\s]?H2(?![0-9])"),
        _McuFamilyProfile(
            "esp32_h2", "ESP32-H2 规则集（启动偏置核查 / USB-Serial/JTAG GPIO26-27）",
            strapping_re=_strap_pattern(high="9", floating="2|8|25"),
            strapping_rule_id="L4_ESP32_H2_STRAPPING",
            usb_jtag_re=_esp_gpio_pattern((26, 27)),
            usb_jtag_rule_id="L4_ESP32_H2_USB_JTAG",
        ),
    ),
    (
        _ESP32_S3_RE,
        _McuFamilyProfile(
            profile_id="esp32_s3",
            profile_label_zh="ESP32-S3 规则集（Strapping GPIO0/3/45/46 / USB-JTAG GPIO19-20）",
            strapping_re=_strap_pattern(high="0", low="45|46", floating="3"),
            strapping_rule_id="L4_ESP32_S3_STRAPPING",
            usb_jtag_re=_esp_gpio_pattern((19, 20)),
            usb_jtag_rule_id="L4_ESP32_S3_USB_JTAG",
        ),
    ),
    (
        _ESP32_C3_RE,
        _McuFamilyProfile(
            profile_id="esp32_c3",
            profile_label_zh="ESP32-C3 规则集（Strapping GPIO2/8/9 / USB-JTAG GPIO18-19）",
            strapping_re=_strap_pattern(high="9", floating="2|8"),
            strapping_rule_id="L4_ESP32_C3_STRAPPING",
            usb_jtag_re=_esp_gpio_pattern((18, 19)),
            usb_jtag_rule_id="L4_ESP32_C3_USB_JTAG",
        ),
    ),
    (
        _ESP32_C6_RE,
        _McuFamilyProfile(
            profile_id="esp32_c6",
            profile_label_zh="ESP32-C6 规则集（Strapping GPIO4/5/8/9/15 / USB-JTAG GPIO12-13）",
            strapping_re=_strap_pattern(high="9", floating="4|5|8|15"),
            strapping_rule_id="L4_ESP32_C6_STRAPPING",
            strapping_aliases=(("MTMS", "GPIO4"), ("MTDI", "GPIO5")),
            usb_jtag_re=_esp_gpio_pattern((12, 13)),
            usb_jtag_rule_id="L4_ESP32_C6_USB_JTAG",
        ),
    ),
    (
        _ESP32_P4_RE,
        _McuFamilyProfile(
            profile_id="esp32_p4",
            profile_label_zh="ESP32-P4 规则集（Strapping GPIO34-38 / USB-JTAG GPIO24-25）",
            strapping_re=_strap_pattern(high="35", floating="34|36|37|38"),
            strapping_rule_id="L4_ESP32_P4_STRAPPING",
            usb_jtag_re=_esp_gpio_pattern((24, 25)),
            usb_jtag_rule_id="L4_ESP32_P4_USB_JTAG",
        ),
    ),
    # 先匹配具体子系，再匹配通用家族。SWD、启动、JTAG 与备份域分别配置。
    (re.compile(r"GD32F30[0-9X]"), _McuFamilyProfile(
        "gd32f30x", "GD32F30x 规则集（SWD/JTAG/备份域弱驱/BOOT0/BOOT1）",
        swd_re=_PA13_PA14_RE, default_jtag=True, backup_drive_roles=_OUTPUT_ROLES,
        boot_re=_BOOT01_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile(r"GD32F4[0-9X]{2}"), _McuFamilyProfile(
        "gd32f4xx", "GD32F4xx 规则集（SWD/JTAG/BOOT0/BOOT1-PB2）",
        swd_re=_PA13_PA14_RE, default_jtag=True, boot_re=_BOOT01_PB2_RE,
        dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("STM32G0"), _McuFamilyProfile(
        "stm32g0", "STM32G0 规则集（SWD/PA14-SWCLK-BOOT0/专用脚）",
        swd_re=_pin_pattern("PA13"), boot_re=_BOOT0_PIN_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("STM32F4"), _McuFamilyProfile(
        "stm32f4", "STM32F4 规则集（SWD/JTAG/备份域弱驱/BOOT0/BOOT1-PB2）",
        swd_re=_PA13_PA14_RE, default_jtag=True, backup_drive_roles=_OUTPUT_ROLES,
        boot_re=_BOOT01_PB2_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("STM32H7"), _McuFamilyProfile(
        "stm32h7", "STM32H7 规则集（SWD/JTAG/BOOT0/VCAP/电源域核查）",
        swd_re=_PA13_PA14_RE, default_jtag=True, boot_re=_BOOT0_PIN_RE,
        dedicated_re=_pin_pattern(_NRST_OSC + r"|VCAP\d*"),
        pullup_check="原厂 PDF 中的 FT/TT/TT_a 容限、VDD 域",
    )),
    (re.compile("STM32F1"), _McuFamilyProfile(
        "stm32f1", "STM32F1 规则集（SWD/默认JTAG/备份域弱驱/BOOT0/BOOT1-PB2）",
        swd_re=_PA13_PA14_RE, default_jtag=True, backup_drive_roles=_OUTPUT_ROLES,
        boot_re=_BOOT01_PB2_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("STM32"), _McuFamilyProfile(
        "stm32_generic", "STM32 通用规则集（SWD/默认JTAG/备份域弱驱/BOOT0/专用脚）",
        swd_re=_PA13_PA14_RE, default_jtag=True, backup_drive_roles=frozenset({"LED", "PWM"}),
        boot_re=_BOOT0_PIN_RE, dedicated_re=_pin_pattern("NRST|OSC(?:32)?_(?:IN|OUT)"), pullup_check=_FT_CHECK,
    )),
    (re.compile("MSPM0"), _McuFamilyProfile(
        "ti_mspm0", "TI MSPM0 规则集（PA19/PA20 SWD、PA18 BSL、NRST）",
        swd_re=_pin_pattern("PA19|PA20"), boot_re=_pin_pattern("PA18|BSL"), dedicated_re=_NRST_RE,
        port_alias_re=_pin_pattern(r"P[A-K](?:\d|[12]\d|3[01])"),
        pullup_check="原厂 PDF 中该 IO 的 5V 容限",
    )),
    (re.compile("AT32F4"), _McuFamilyProfile(
        "at32f4xx", "雅特力 AT32F4xx 规则集（SWD/JTAG/BOOT0/BOOT1）",
        swd_re=_PA13_PA14_RE, default_jtag=True, boot_re=_BOOT01_RE,
        dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile(r"CH32V00[2-7](?![0-9])"), _McuFamilyProfile(
        "ch32v00x", "CH32V00x 规则集（PD1/SWIO、PD7/NRST）",
        dedicated_re=_NRST_RE, pullup_check=_FT_CHECK,
        mux_rules=(
            _MuxRule(_pin_pattern("PD7"), ("RESET_BOOT",), "RESET_PIN_MUX_NOTICE",
                     "PD7 可能复用 NRST，请核对复位配置、外部负载与恢复通路。", _RESET_NET_HINT_RE),
        ),
    )),
    (re.compile(r"CH32V103(?![0-9])"), _McuFamilyProfile(
        "ch32v103", "CH32V103 规则集（SWD/BOOT0/专用脚）",
        swd_re=_PA13_PA14_RE, boot_re=_BOOT0_PIN_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile(r"CH32V30[3578](?![0-9])"), _McuFamilyProfile(
        "ch32v30x", "CH32V30x 规则集（SWD/BOOT0/BOOT1-PB2/专用脚）",
        swd_re=_PA13_PA14_RE, boot_re=_BOOT01_PB2_RE, dedicated_re=_NRST_OSC_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("CH32V"), _McuFamilyProfile(
        "ch32v", "CH32V RISC-V 通用规则集（SWD/BOOT0）",
        swd_re=_PA13_PA14_RE, boot_re=_BOOT0_PIN_RE, pullup_check=_FT_CHECK,
    )),
    (re.compile("STC(?:8[HGA]|12|15|32G)"), _McuFamilyProfile(
        "stc8h_stc32g", "STC8H/G/A、STC12/15 与 STC32G 规则集（串口 ISP / P5.4 复位复用）",
        dedicated_re=_pin_pattern("N?RST"), port_alias_re=_pin_pattern(r"P[0-7][._][0-7]"),
        mux_rules=(
            _MuxRule(_pin_pattern(r"P3[._][01]"), ("UART",), "ISP_PIN_REPURPOSED",
                     "请核对 P3.0/P3.1 串口 ISP 下载负载隔离或替代下载通路。"),
            _MuxRule(_pin_pattern(r"P5[._]4"), ("RESET_BOOT",), "RESET_PIN_MUX_NOTICE",
                     "P5.4 可能复用复位功能，请核对烧录选项中的复位脚配置。", _RESET_NET_HINT_RE),
        ),
    )),
    (re.compile("ATMEGA328"), _McuFamilyProfile(
        "avr_atmega328p", "AVR ATmega328 系列规则集（RESET 熔丝 / ISP / UART）",
        dedicated_re=_pin_pattern("RESET|NRST"),
        mux_rules=(
            _MuxRule(_pin_pattern("PC6"), ("RESET_BOOT",), "RESET_PIN_MUX_NOTICE",
                     "请核对 PC6 的 RESET 熔丝配置，禁用复位可能影响 ISP 下载。", _RESET_NET_HINT_RE),
            _MuxRule(_pin_pattern("PB[345]"), ("SPI", "DEBUG"), "ISP_PIN_REPURPOSED",
                     "请核对 PB3/PB4/PB5 的 SPI ISP 下载负载隔离。"),
            _MuxRule(_pin_pattern("PD[01]"), ("UART",), "UART_BOOTLOADER_PIN_REPURPOSED",
                     "如需串口 Bootloader，请核对 PD0/PD1 下载通路与外设负载。"),
        ),
    )),
    (re.compile(r"RP2(?:040|350)"), _McuFamilyProfile(
        "rp2040_rp2350", "RP2040/RP2350 规则集（QSPI Flash 保护 / ADC 复用脚提醒）",
    )),
    (re.compile(r"STC89|STC90|AT89C5|AT89S5|8051|8052"), _McuFamilyProfile(
        "stc89c52_8051", "STC89/8051 规则集（P0 开漏上拉 / EA-RST-ALE-PSEN 专用脚）",
    )),
    (re.compile("NRF52"), _McuFamilyProfile(
        "nrf52", "nRF52 规则集（P0.09-10 默认 NFC / P0.18 复位脚提醒）",
    )),
)

_CLASSIC_ESP32 = _McuFamilyProfile(
    "esp32_classic", "经典 ESP32 规则集（GPIO34-39 纯输入 / GPIO6-11 Flash / Strapping）",
    input_only_re=_CLASSIC_INPUT_ONLY_RE,
    flash_protect_re=_CLASSIC_FLASH_PIN_RE,
    strapping_re=_strap_pattern(high="0|5|15", low="2|12"),
    strapping_rule_id="L4_ESP32_CLASSIC_STRAPPING",
    strapping_aliases=(("MTDI", "GPIO12"), ("MTDO", "GPIO15")),
)
_GENERIC = _McuFamilyProfile(
    "generic_pin_name_only", "仅通用引脚名初筛（未内置该芯片原厂封装手册规则）",
)


def _resolve_profile(mcu_name: str) -> _McuFamilyProfile:
    upper = str(mcu_name or "").strip().upper()
    for pattern, profile in _FAMILY_PROFILES:
        if pattern.search(upper):
            return profile
    if ("ESP32" in upper or "ESP-WROOM" in upper or "ESP-WROVER" in upper) and not _ESP32_NON_CLASSIC_RE.search(upper):
        return _CLASSIC_ESP32
    return _GENERIC


def list_supported_l4_profiles() -> list[dict[str, str]]:
    """列出具名规则集，不含未知型号的通用引脚名回退。"""
    profiles = [_CLASSIC_ESP32, *(profile for _, profile in _FAMILY_PROFILES)]
    return [{"profile_id": p.profile_id, "profile_label_zh": p.profile_label_zh} for p in profiles]


def detect_mcu_constraint_profile(mcu_name: str) -> dict[str, str]:
    """根据主控型号识别内置 L4 确定性规则集（未知芯片诚实回退为引脚名级检查）。"""
    prof = _resolve_profile(mcu_name)
    return {
        "profile_id": prof.profile_id,
        "profile_label_zh": prof.profile_label_zh,
    }


def is_pin_input_only(mcu_name: str, pin_name: str) -> bool:
    """判断纯输入脚，包括经典 ESP32 GPIO34-39 与 ESP32-S2 GPIO46。"""
    prof = _resolve_profile(mcu_name)
    if prof.input_only_re is None:
        return False
    return bool(prof.input_only_re.search(str(pin_name or "")))


def build_l4_summary(l4_constraints: dict[str, Any] | None) -> dict[str, Any]:
    """压缩为 MCP 同款摘要，先列错误，再按规则 ID 和诊断码排序。"""
    l4 = l4_constraints or {}
    errors = l4.get("errors") or []
    warnings = l4.get("warnings") or []
    counts = Counter(
        (hit["rule_id"], hit["code"], hit["severity"])
        for findings in (errors, warnings)
        for hit in findings
    )
    keys = sorted(counts, key=lambda key: (0 if key[2] == "error" else 1, key[0], key[1]))
    return {
        "status": str(l4.get("status") or "not_applicable"),
        "profile_id": str(l4.get("profile_id") or "none"),
        "checked_pins": int(l4.get("checked_pins") or 0),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "total_hits": len(errors) + len(warnings),
        "rules": [
            {"rule_id": rule_id, "code": code, "severity": severity, "count": counts[rule_id, code, severity]}
            for rule_id, code, severity in keys
        ],
    }


def _make_finding(
    *,
    code: str,
    rule_id: str,
    severity: str,
    basis: str,
    pin_num: str,
    pin_name: str,
    net: str,
    message_zh: str,
) -> dict[str, str]:
    return {
        "code": code,
        "rule_id": rule_id,
        "severity": severity,
        "basis": basis,
        "pin_num": pin_num,
        "pin_name": pin_name,
        "net": net,
        "message_zh": message_zh,
    }


def evaluate_l4_pin_constraints(mcu: dict[str, Any] | None) -> dict[str, Any]:
    """执行 L4 确定性硬件引脚约束初筛，返回错误、提醒与分项状态摘要。"""
    if not isinstance(mcu, dict) or not mcu:
        return {
            "status": "not_applicable",
            "profile_id": "none",
            "profile_label_zh": "无主控 MCU",
            "datasheet_verified": False,
            "checked_pins": 0,
            "input_only_pins": [],
            "errors": [],
            "warnings": [],
            "display": "无可核验主控引脚",
            "summary_zh": "未识别主控 MCU，跳过 L4 硬件引脚约束初筛。",
        }

    prof = _resolve_profile(str(mcu.get("name") or ""))
    profile_id = prof.profile_id
    family = prof.rule_family
    pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]

    checked_pins = 0
    input_only_pins: list[str] = []
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def add_error(code: str, rule_id: str, basis: str, pin_num: str, pin_name: str, net: str, msg: str) -> None:
        errors.append(
            _make_finding(
                code=code,
                rule_id=rule_id,
                severity="error",
                basis=basis,
                pin_num=pin_num,
                pin_name=pin_name,
                net=net,
                message_zh=msg,
            )
        )

    def add_warning(code: str, rule_id: str, basis: str, pin_num: str, pin_name: str, net: str, msg: str) -> None:
        warnings.append(
            _make_finding(
                code=code,
                rule_id=rule_id,
                severity="warning",
                basis=basis,
                pin_num=pin_num,
                pin_name=pin_name,
                net=net,
                message_zh=msg,
            )
        )

    for p in pins:
        pin_num = str(p.get("pin_num") or "")
        pin_name = str(p.get("pin_name") or "")
        net = str(p.get("net") or "")
        role = str(p.get("role") or "").strip().upper()
        sw_gpio = p.get("software_gpio")
        checked_pins += 1

        # ESP32-S2 GPIO46 的输出提醒合并到启动脚检查，保留纯输入标记供 HAL 使用。
        input_only = prof.input_only_re is not None and prof.input_only_re.search(pin_name)
        if input_only:
            input_only_pins.append(f"{pin_num}/{pin_name}({net})")
            if profile_id == "esp32_classic" and role in _OUTPUT_ROLES:
                add_error(
                    "INPUT_ONLY_OUTPUT_FORBIDDEN",
                    "L4_ESP32_CLASSIC_INPUT_ONLY_OUTPUT",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} 被标为 {role}，"
                        "但经典 ESP32 该脚为纯输入脚（无输出驱动能力），严禁生成输出驱动代码。"
                    ),
                )

        # 2) 经典 ESP32 片内 Flash 引脚冲突（warning）
        if prof.flash_protect_re is not None and prof.flash_protect_re.search(pin_name) and not _FLASH_NET_HINT_RE.search(net):
            add_warning(
                "INTERNAL_FLASH_PIN_CONFLICT",
                "L4_ESP32_CLASSIC_INTERNAL_FLASH",
                "family_deterministic",
                pin_num,
                pin_name,
                net,
                (
                    f"引脚 {pin_num} ({pin_name}) 挂接业务网络 {net}，"
                    "经典 ESP32 的 GPIO6-11 通常连接片内 SPI Flash，复用可能导致启动异常，请核对模组手册。"
                ),
            )

        # 3) 保留旧 code，每个启动脚合并为一条提醒，优先显示偏置冲突。
        pullups, pulldown = _external_pulls(p)
        strap_name = dict(prof.strapping_aliases).get(pin_name.strip().upper(), pin_name)
        strap = prof.strapping_re.search(strap_name) if prof.strapping_re else None
        if strap:
            conflict = (strap.lastgroup == "high" and pulldown) or (strap.lastgroup == "low" and bool(pullups))
            driven = role in _DRIVE_ROLES or role in {"CAN", "RS485", "USB", "DAC"} or any(
                re.fullmatch(r"OUT|DOUT|TXD?|Q", str(peer.get("pin_name") or ""), re.I)
                for peer in p.get("peers") or []
            )
            if conflict or driven or role != "RESET_BOOT":
                rule = prof.strapping_rule_id
                details = []
                if conflict:
                    rule += "_PULL_CONFLICT"
                    details.append("外部下拉与默认弱上拉相反" if strap.lastgroup == "high"
                                   else "外部上拉与默认弱下拉相反")
                elif driven:
                    rule += "_PERIPHERAL_DRIVE"
                if driven:
                    details.append("请确认复位采样期间外设驱动状态及负载不会改变采样电平")
                if profile_id == "esp32_s2" and input_only:
                    details.append("原厂手册标明 GPIO46 为纯输入型启动脚")
                    if role in _OUTPUT_ROLES:
                        details.append("当前标为输出角色，请核对引脚分配并改用可输出脚")
                description = f"为 {profile_id} Strapping 脚"
                if profile_id == "esp32_h2" and _H2_GPIO2_RE.fullmatch(strap.group()):
                    description = "需复核 ESP32-H2 Strapping 配置"
                    details.append("不同版本资料对 GPIO2 的标注有差异，请按具体版本核对是否参与采样及浮空时的偏置")
                elif strap.lastgroup == "floating":
                    details.append("该脚默认浮空，请确认外部偏置")
                details.append("请核对上电及复位采样电平与预期启动配置")
                add_warning(
                    "STRAPPING_PIN_BOOT_SENSITIVE", rule, "family_deterministic", pin_num, pin_name, net,
                    f"引脚 {pin_num} ({pin_name}) {description}，连接 {net} ({role})，"
                    + "，".join(details) + "。",
                )

        if prof.pullup_check:
            five_volt = sorted(rail for rail in pullups if _FIVE_V_RE.search(rail))
            if five_volt:
                bus = "I2C" if role == "I2C" or _I2C_RE.search(net) else "IO"
                pull_family = "CH32V" if profile_id == "ch32v00x" else family
                add_warning(
                    "PULLUP_5V_TOLERANCE_CHECK", f"L4_{pull_family}_{bus}_5V_PULLUP", "drive_hints",
                    pin_num, pin_name, net,
                    f"引脚 {pin_num} ({pin_name}) 的 {bus} 网络 {net} 上拉至 {five_volt[0]}，"
                    f"请按具体型号及工作模式人工核查{prof.pullup_check}与掉电倒灌风险，"
                    "必要时改用同域上拉或电平转换。" + ("I2C 须核对开漏配置。" if bus == "I2C" else ""),
                )

        # 网络优先。复用脚仅列出备选功能，不能据此认定当前网络在使用该总线。
        for kind, pattern, roles, advice in _COMM_RULES:
            if not (pattern.search(net) or pattern.fullmatch(pin_name.strip())):
                continue
            if role in roles and (kind != "USB_DATA" or sw_gpio is not True):
                continue
            if sw_gpio is not True and role not in _DRIVE_ROLES | {"GPIO", "BUTTON", "INPUT"}:
                continue
            report = add_error if kind == "USB_DATA" else add_warning
            report(
                f"{kind}_GPIO_CONFLICT", f"L4_{kind}_GPIO_PROTECTED", "pin_name_heuristic",
                pin_num, pin_name, net,
                f"引脚 {pin_num} ({pin_name}) 连接 {net} ({role})，不宜按普通 GPIO 操作。{advice}",
            )
            break

        # 4) ESP32 系列 USB 复用提醒
        if (
            prof.usb_jtag_re is not None
            and prof.usb_jtag_re.search(pin_name)
            and role not in {"USB", "SWD", "DEBUG"}
            and not _USB_NET_HINT_RE.search(net)
        ):
            interface = "USB" if profile_id == "esp32_s2" else "USB-Serial/JTAG"
            add_warning(
                "USB_JTAG_PIN_REPURPOSED",
                prof.usb_jtag_rule_id,
                "family_deterministic",
                pin_num,
                pin_name,
                net,
                (
                    f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                    f"属于 {profile_id} 典型 {interface} 复用脚，请核对通信和下载通路。"
                ),
            )

        # 复用脚只走一条调试/启动规则。即使网络或角色豁免，也不能再落入通用规则。
        context = f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
        debug_net = _DEBUG_NET_HINT_RE.search(net) and role not in _PERIPH_BUSINESS_ROLES
        debug_use = role in {"SWD", "DEBUG"} or debug_net
        boot_use = role == "RESET_BOOT" or _BOOT_NET_HINT_RE.search(net)
        g0_swclk = profile_id == "stm32g0" and _G0_SWCLK_BOOT_RE.search(pin_name)
        family_swd = prof.swd_re and prof.swd_re.search(pin_name)
        if g0_swclk:
            if not (debug_use or boot_use or _SWD_NET_RE.search(net)):
                add_warning(
                    "SWCLK_BOOT0_PIN_REPURPOSED", "L4_STM32G0_PA14_SWCLK_BOOT0_REPURPOSED",
                    "family_deterministic", pin_num, pin_name, net,
                    context + "PA14 同时涉及 SWCLK 调试与 BOOT0 启动模式采样，请核对选项字节及复位时的外设负载。",
                )
        elif profile_id == "ch32v00x" and _SWIO_RE.search(pin_name):
            if not debug_use:
                add_warning(
                    "CH32V003_SWIO_LOCKOUT_RISK", "L4_CH32V003_PD1_SWIO_HIGH_RISK",
                    "family_deterministic", pin_num, pin_name, net,
                    context + "高危提醒，关闭或重配置单线调试 SWIO 后可能无法再次烧录，请核对调试与恢复通路。",
                )
        elif not debug_use and (family_swd or _DEBUG_PIN_NAME_RE.search(pin_name)):
            add_warning(
                "DEBUG_PIN_REPURPOSED",
                f"L4_{family}_SWD_REPURPOSED" if family_swd else "L4_GENERIC_DEBUG_PIN_REPURPOSED",
                "family_deterministic" if family_swd else "pin_name_heuristic",
                pin_num, pin_name, net,
                context + "可能影响 SWD/JTAG 下载与在线调试，请确认是否有备用调试或恢复方式。",
            )
        elif prof.default_jtag and _PB3_PB4_RE.search(pin_name) and not debug_use:
            add_warning(
                "JTAG_DEFAULT_PIN_REMAP_REQUIRED", f"L4_{family}_JTAG_DEFAULT_PB3_PB4",
                "family_deterministic", pin_num, pin_name, net,
                context + "PB3/PB4 可能默认复用为 JTAG，请核对调试口配置及保留 SWD 的方法。",
            )

        if role in prof.backup_drive_roles and _BACKUP_PC_RE.search(pin_name):
            add_warning(
                "WEAK_DRIVE_BACKUP_DOMAIN_PIN", f"L4_{family}_BACKUP_WEAK_DRIVE",
                "family_deterministic", pin_num, pin_name, net,
                context + "请核对备份域 PC13/PC14/PC15 的驱动能力、灌拉电流及限流电阻。",
            )

        boot_match = prof.boot_re and prof.boot_re.search(pin_name)
        if boot_match and not g0_swclk and not boot_use:
            name = boot_match.group().upper()
            boot_pin = _BOOT_ALIASES.get(name, name)
            if boot_pin != "BSL" or (role != "BSL" and not _BSL_RE.search(net)):
                add_warning(
                    "BOOT_PIN_REPURPOSED", f"L4_{family}_{boot_pin}_REPURPOSED",
                    "family_deterministic", pin_num, pin_name, net,
                    context + f"请核对 {boot_pin} 启动采样配置及复位期间的外设电平，避免误入下载模式。",
                )

        if (
            prof.dedicated_re and prof.dedicated_re.search(pin_name)
            and not prof.port_alias_re.search(pin_name)
            and (sw_gpio is True or role in _DRIVE_ROLES)
        ):
            rule = "L4_STM32_DEDICATED_NRST_OSC_GPIO" if profile_id == "stm32_generic" else f"L4_{family}_DEDICATED_GPIO"
            add_error(
                "DEDICATED_PIN_MISCLASSIFIED_GPIO", rule, "family_deterministic", pin_num, pin_name, net,
                context + "未见 GPIO 端口别名，请按原厂封装引脚表核对专用功能，禁止当作普通软件 GPIO 驱动。",
            )

        for mux in prof.mux_rules:
            if not mux.pin_re.search(pin_name) or role in mux.normal_roles:
                continue
            if mux.normal_net and mux.normal_net.search(net):
                continue
            add_warning(
                mux.code, f"L4_{family}_{mux.code}", "family_deterministic",
                pin_num, pin_name, net, context + mux.advice,
            )

        # 8) RP2040 / RP2350 家族专属规则
        if profile_id == "rp2040_rp2350":
            if _RP_QSPI_PIN_RE.search(pin_name) and (sw_gpio is True or not _FLASH_NET_HINT_RE.search(net)):
                add_error(
                    "QSPI_XIP_FLASH_PIN_PROTECTED",
                    "L4_RP2040_QSPI_FLASH_PROTECTED",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 为外部 QSPI XIP Flash 专用脚，"
                        f"当前连接 {net} ({role}, software_gpio={sw_gpio})，严禁当作普通软件 GPIO 驱动。"
                    ),
                )
            elif _RP_ADC_PIN_RE.search(pin_name):
                add_warning(
                    "ADC_CAPABLE_PIN_NOTICE",
                    "L4_RP2040_ADC_PIN_NOTICE",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                        "RP2040/RP2350 的 GPIO26-29 复用 ADC 输入通道，请核对模拟输入耐压与漏电/上拉特性。"
                    ),
                )

        # 9) STC89C52 / 8051 家族专属规则
        if profile_id == "stc89c52_8051":
            if _8051_P0_PIN_RE.search(pin_name):
                add_warning(
                    "P0_OPEN_DRAIN_PULLUP_REQUIRED",
                    "L4_8051_P0_OPEN_DRAIN_PULLUP",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 属于 8051 P0 口（漏极开路无内部上拉），"
                        f"挂接 {net} ({role}) 作通用 IO 输出高电平时必须外接上拉电阻。"
                    ),
                )
            if (
                _8051_DEDICATED_CTRL_RE.search(pin_name)
                and not _8051_ANY_PORT_RE.search(pin_name)
                and (sw_gpio is True or role in _DRIVE_ROLES)
            ):
                add_error(
                    "DEDICATED_8051_CTRL_PIN_PROTECTED",
                    "L4_8051_DEDICATED_CTRL_PIN",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"8051 专用控制引脚 {pin_num} ({pin_name}) 挂接 {net} ({role}, software_gpio={sw_gpio})，"
                        "EA/RST/ALE/PSEN 严禁当作普通软件 GPIO 操作。"
                    ),
                )

        # 10) nRF52 家族专属规则
        if profile_id == "nrf52":
            if _NRF52_NFC_PIN_RE.search(pin_name) and not _NFC_NET_HINT_RE.search(net):
                add_warning(
                    "NRF52_NFC_PINS_DEFAULT_MUX",
                    "L4_NRF52_NFC_DEFAULT_P009_P010",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                        "nRF52 默认将 P0.09/P0.10 配置为 NFC 天线脚，改作普通 GPIO 需显式配置 UICR。"
                    ),
                )
            if _NRF52_RESET_PIN_RE.search(pin_name) and role != "RESET_BOOT" and not _RESET_NET_HINT_RE.search(net):
                add_warning(
                    "NRF52_RESET_PIN_MUX_NOTICE",
                    "L4_NRF52_P018_RESET_PIN",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                        "nRF52 的 P0.18 常被配置为芯片复位脚（RESET），请确认硬件电路与 UICR 配置一致。"
                    ),
                )

    if errors:
        status = "fail"
    elif warnings:
        status = "manual_check"
    elif checked_pins > 0:
        status = "pass"
    else:
        status = "not_applicable"

    display = (
        f"{prof.profile_label_zh} ｜ 冲突 {len(errors)} ｜ 提醒 {len(warnings)}"
        if checked_pins > 0
        else "无可核验信号脚 (0/0)"
    )
    summary_zh = (
        f"L4 初筛完成：检查 {checked_pins} 脚，冲突 {len(errors)} 项，提醒 {len(warnings)} 项（未联网核验原厂数据手册）。"
    )
    return {
        "status": status,
        "profile_id": profile_id,
        "profile_label_zh": prof.profile_label_zh,
        "datasheet_verified": False,
        "checked_pins": checked_pins,
        "input_only_pins": input_only_pins,
        "errors": errors,
        "warnings": warnings,
        "display": display,
        "summary_zh": summary_zh,
    }
