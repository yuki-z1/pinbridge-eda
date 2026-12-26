"""L4 确定性硬件引脚约束初筛（声明式家族规则表，零盲猜、零误报；不替代原厂数据手册人工签核）。"""

from __future__ import annotations

import re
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
_CH32V_RE = re.compile(r"CH32V\d*", re.IGNORECASE)
_CH32V00X_RE = re.compile(r"CH32V00[2-7](?![0-9])", re.IGNORECASE)
_RP2040_RP2350_RE = re.compile(r"RP2(?:040|350)", re.IGNORECASE)
_STC89_8051_RE = re.compile(r"(?:STC89|STC90|AT89C5|AT89S5|8051|8052)", re.IGNORECASE)
_NRF52_RE = re.compile(r"NRF52", re.IGNORECASE)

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

# STM32 / CH32V
_PA13_PA14_RE = re.compile(r"(?:^|[^A-Z0-9])PA1[34](?:$|[^A-Z0-9])", re.IGNORECASE)
_PB3_PB4_RE = re.compile(r"(?:^|[^A-Z0-9])PB[34](?:$|[^A-Z0-9])", re.IGNORECASE)
_STM32_BACKUP_PC_RE = re.compile(r"(?:^|[^A-Z0-9])PC1[3-5](?:$|[^A-Z0-9])", re.IGNORECASE)
_BOOT0_PIN_RE = re.compile(r"(?:^|[^A-Z0-9])BOOT0(?:$|[^A-Z0-9])", re.IGNORECASE)
_STM32_DEDICATED_NRST_OSC_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:NRST|OSC32_IN|OSC32_OUT|OSC_IN|OSC_OUT)(?:$|[^A-Z0-9])",
    re.IGNORECASE,
)
_PD1_PIN_RE = re.compile(r"(?:^|[^A-Z0-9])PD1(?:$|[^A-Z0-9])", re.IGNORECASE)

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
    swd_rule_id: str = ""


_ESP32_FAMILY_PROFILES: tuple[tuple[re.Pattern[str], _McuFamilyProfile], ...] = (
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
)

_PROFILES_BY_ID: dict[str, _McuFamilyProfile] = {
    "esp32_classic": _McuFamilyProfile(
        profile_id="esp32_classic",
        profile_label_zh="经典 ESP32 规则集（GPIO34-39 纯输入 / GPIO6-11 Flash / Strapping）",
        input_only_re=_CLASSIC_INPUT_ONLY_RE,
        flash_protect_re=_CLASSIC_FLASH_PIN_RE,
        strapping_re=_strap_pattern(high="0|5|15", low="2|12"),
        strapping_rule_id="L4_ESP32_CLASSIC_STRAPPING",
        strapping_aliases=(("MTDI", "GPIO12"), ("MTDO", "GPIO15")),
    ),
    **{prof.profile_id: prof for _, prof in _ESP32_FAMILY_PROFILES},
    "stm32_generic": _McuFamilyProfile(
        profile_id="stm32_generic",
        profile_label_zh="STM32 通用规则集（SWD/默认JTAG/备份域弱驱/BOOT0/专用脚）",
        swd_re=_PA13_PA14_RE,
        swd_rule_id="L4_STM32_SWD_REPURPOSED",
    ),
    "ch32v": _McuFamilyProfile(
        profile_id="ch32v",
        profile_label_zh="CH32V RISC-V 规则集（V003 PD1/SWIO 与 V203/V307 SWD/BOOT0）",
        swd_re=_PA13_PA14_RE,
        swd_rule_id="L4_CH32V_SWD_REPURPOSED",
    ),
    "rp2040_rp2350": _McuFamilyProfile(
        profile_id="rp2040_rp2350",
        profile_label_zh="RP2040/RP2350 规则集（QSPI Flash 保护 / ADC 复用脚提醒）",
    ),
    "stc89c52_8051": _McuFamilyProfile(
        profile_id="stc89c52_8051",
        profile_label_zh="STC89/8051 规则集（P0 开漏上拉 / EA-RST-ALE-PSEN 专用脚）",
    ),
    "nrf52": _McuFamilyProfile(
        profile_id="nrf52",
        profile_label_zh="nRF52 规则集（P0.09-10 默认 NFC / P0.18 复位脚提醒）",
    ),
    "generic_pin_name_only": _McuFamilyProfile(
        profile_id="generic_pin_name_only",
        profile_label_zh="仅通用引脚名初筛（未内置该芯片原厂封装手册规则）",
    ),
}


def _resolve_profile(mcu_name: str) -> _McuFamilyProfile:
    upper = str(mcu_name or "").strip().upper()
    if "STM32" in upper:
        return _PROFILES_BY_ID["stm32_generic"]
    if _CH32V_RE.search(upper):
        return _PROFILES_BY_ID["ch32v"]
    if _RP2040_RP2350_RE.search(upper):
        return _PROFILES_BY_ID["rp2040_rp2350"]
    if _STC89_8051_RE.search(upper):
        return _PROFILES_BY_ID["stc89c52_8051"]
    if _NRF52_RE.search(upper):
        return _PROFILES_BY_ID["nrf52"]
    for pattern, profile in _ESP32_FAMILY_PROFILES:
        if pattern.search(upper):
            return profile
    if ("ESP32" in upper or "ESP-WROOM" in upper or "ESP-WROVER" in upper) and not _ESP32_NON_CLASSIC_RE.search(upper):
        return _PROFILES_BY_ID["esp32_classic"]
    return _PROFILES_BY_ID["generic_pin_name_only"]


def detect_mcu_constraint_profile(mcu_name: str) -> dict[str, str]:
    """根据主控型号识别内置 L4 确定性规则集（未知芯片诚实回退为引脚名级检查）。"""
    prof = _resolve_profile(mcu_name)
    return {
        "profile_id": prof.profile_id,
        "profile_label_zh": prof.profile_label_zh,
    }


def is_pin_input_only(mcu_name: str, pin_name: str) -> bool:
    """判断引脚是否属于确定性的纯输入脚（目前仅经典 ESP32 GPIO34-39 / SENSOR_VP / SENSOR_VN）。"""
    prof = _resolve_profile(mcu_name)
    if prof.input_only_re is None:
        return False
    return bool(prof.input_only_re.search(str(pin_name or "")))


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

    mcu_name = str(mcu.get("name") or "")
    mcu_upper = mcu_name.strip().upper()
    prof = _resolve_profile(mcu_name)
    profile_id = prof.profile_id
    is_ch32v00x = profile_id == "ch32v" and bool(_CH32V00X_RE.search(mcu_upper))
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

        # 1) 纯输入脚禁止输出驱动（error，目前仅经典 ESP32 GPIO34-39 / SENSOR_VP / SENSOR_VN）
        if prof.input_only_re is not None and prof.input_only_re.search(pin_name):
            input_only_pins.append(f"{pin_num}/{pin_name}({net})")
            if role in _OUTPUT_ROLES:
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
                if strap.lastgroup == "floating":
                    details.append("该脚默认浮空，请确认外部偏置")
                details.append("请核对上电及复位采样电平与预期启动配置")
                add_warning(
                    "STRAPPING_PIN_BOOT_SENSITIVE", rule, "family_deterministic", pin_num, pin_name, net,
                    f"引脚 {pin_num} ({pin_name}) 为 {profile_id} Strapping 脚，连接 {net} ({role})，"
                    + "，".join(details) + "。",
                )

        if profile_id in {"stm32_generic", "ch32v"}:
            five_volt = sorted(rail for rail in pullups if _FIVE_V_RE.search(rail))
            if five_volt:
                bus = "I2C" if role == "I2C" or _I2C_RE.search(net) else "IO"
                family = "STM32" if profile_id == "stm32_generic" else "CH32V"
                add_warning(
                    "PULLUP_5V_TOLERANCE_CHECK", f"L4_{family}_{bus}_5V_PULLUP", "drive_hints",
                    pin_num, pin_name, net,
                    f"引脚 {pin_num} ({pin_name}) 的 {bus} 网络 {net} 上拉至 {five_volt[0]}，"
                    "若为 3.3V 域，请按具体型号及工作模式人工核查 FT（5V 容忍）与掉电倒灌风险，"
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

        # 4) ESP32-S3 / C3 / C6 / P4 USB-Serial/JTAG 复用提醒（warning）
        if (
            prof.usb_jtag_re is not None
            and prof.usb_jtag_re.search(pin_name)
            and role not in {"USB", "SWD", "DEBUG"}
            and not _USB_NET_HINT_RE.search(net)
        ):
            add_warning(
                "USB_JTAG_PIN_REPURPOSED",
                prof.usb_jtag_rule_id,
                "family_deterministic",
                pin_num,
                pin_name,
                net,
                (
                    f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                    f"属于 {profile_id} 典型 USB-Serial/JTAG 复用脚，改作普通 IO 可能影响内置下载调试。"
                ),
            )

        # 5) 调试接口被业务复用（warning；CH32V00x 的 PD1/SWIO 走专属高危规则，不重复告警）
        explicit_debug_pin = bool(_DEBUG_PIN_NAME_RE.search(pin_name))
        family_swd_pin = prof.swd_re is not None and not is_ch32v00x and bool(prof.swd_re.search(pin_name))
        skip_generic_for_v00x_pd1 = is_ch32v00x and bool(_PD1_PIN_RE.search(pin_name))
        is_debug_net_exempt = (role not in _PERIPH_BUSINESS_ROLES) and bool(_DEBUG_NET_HINT_RE.search(net))
        if (
            not skip_generic_for_v00x_pd1
            and (explicit_debug_pin or family_swd_pin)
            and role not in {"SWD", "DEBUG"}
            and not is_debug_net_exempt
        ):
            dbg_rule_id = prof.swd_rule_id if family_swd_pin else "L4_GENERIC_DEBUG_PIN_REPURPOSED"
            dbg_basis = "family_deterministic" if family_swd_pin else "pin_name_heuristic"
            add_warning(
                "DEBUG_PIN_REPURPOSED",
                dbg_rule_id,
                dbg_basis,
                pin_num,
                pin_name,
                net,
                (
                    f"调试接口引脚 {pin_num} ({pin_name}) 当前用于网络 {net} ({role})，"
                    "可能影响 SWD/JTAG 下载与在线调试，请确认是否有备用调试或恢复方式。"
                ),
            )

        # 6) STM32 家族专属规则
        if profile_id == "stm32_generic":
            if _STM32_BACKUP_PC_RE.search(pin_name) and role in {"LED", "PWM"}:
                add_warning(
                    "WEAK_DRIVE_BACKUP_DOMAIN_PIN",
                    "L4_STM32_BACKUP_WEAK_DRIVE",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接 {net} ({role})，"
                        "STM32 备份域 PC13/PC14/PC15 输出驱动电流受限，建议确认灌/拉电流与限流电阻是否合规。"
                    ),
                )
            if _PB3_PB4_RE.search(pin_name) and role not in {"SWD", "DEBUG"} and not is_debug_net_exempt:
                add_warning(
                    "JTAG_DEFAULT_PIN_REMAP_REQUIRED",
                    "L4_STM32_JTAG_DEFAULT_PB3_PB4",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接网络 {net} ({role})，"
                        "STM32 上电后 PB3/PB4 默认常复用为 JTAG（JTDO/NJTRST），作普通 IO 前需关闭 JTAG 保留 SWD。"
                    ),
                )
            if _BOOT0_PIN_RE.search(pin_name) and role != "RESET_BOOT" and not _BOOT_NET_HINT_RE.search(net):
                add_warning(
                    "BOOT_PIN_REPURPOSED",
                    "L4_STM32_BOOT0_REPURPOSED",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"引脚 {pin_num} ({pin_name}) 挂接业务网络 {net} ({role})，"
                        "BOOT0 决定复位采样启动模式，请确认业务外设不会误拉高影响正常启动。"
                    ),
                )
            if (
                _STM32_DEDICATED_NRST_OSC_RE.search(pin_name)
                and not _GPIO_PORT_ALIAS_RE.search(pin_name)
                and (sw_gpio is True or role in _DRIVE_ROLES)
            ):
                add_error(
                    "DEDICATED_PIN_MISCLASSIFIED_GPIO",
                    "L4_STM32_DEDICATED_NRST_OSC_GPIO",
                    "family_deterministic",
                    pin_num,
                    pin_name,
                    net,
                    (
                        f"纯专用硬件引脚 {pin_num} ({pin_name}) 挂接 {net} ({role}, software_gpio={sw_gpio})，"
                        "严禁将 NRST 或无 GPIO 复用的 OSC 脚当作普通软件 GPIO 操作。"
                    ),
                )

        # 7) CH32V 家族专属规则（区分 V003 PD1/SWIO 与 V203/V307 BOOT0/SWD）
        if profile_id == "ch32v":
            if is_ch32v00x:
                if _PD1_PIN_RE.search(pin_name) and role not in {"SWD", "DEBUG"} and not is_debug_net_exempt:
                    add_warning(
                        "CH32V003_SWIO_LOCKOUT_RISK",
                        "L4_CH32V003_PD1_SWIO_HIGH_RISK",
                        "family_deterministic",
                        pin_num,
                        pin_name,
                        net,
                        (
                            f"高危提醒：CH32V00x 引脚 {pin_num} ({pin_name}) 为单线调试 SWIO 复用脚，"
                            f"当前用于网络 {net} ({role})，软件关闭或重配置 SWIO 后可能无法再次烧录调试。"
                        ),
                    )
            else:
                if _BOOT0_PIN_RE.search(pin_name) and role != "RESET_BOOT" and not _BOOT_NET_HINT_RE.search(net):
                    add_warning(
                        "BOOT_PIN_REPURPOSED",
                        "L4_CH32V_BOOT0_REPURPOSED",
                        "family_deterministic",
                        pin_num,
                        pin_name,
                        net,
                        (
                            f"引脚 {pin_num} ({pin_name}) 挂接业务网络 {net} ({role})，"
                            "BOOT0 影响启动模式采样，请确认外设电平不会干扰正常上电启动。"
                        ),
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
