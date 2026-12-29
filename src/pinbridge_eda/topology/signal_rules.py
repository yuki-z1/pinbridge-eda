"""网络命名、供电轨、引脚复用与信号角色判定。"""

from __future__ import annotations

import re
from typing import Any

_DIGITS_RE = re.compile(r"\d+")
_MCU_PIN_PORT_RE = re.compile(
    r"^(?:P[A-K]\d{1,2}|GPIO\d{1,3}|IO\d{1,2}|GP[A-Z]\d+|P\d\.\d{1,2}|P\d{3}|[AB]\d{2})$",
    re.IGNORECASE,
)

# 常见成对总线/差分/方向信号对，避免在拼写相似度检查中被误报为假连接
_PAIRED_TOKEN_SWAPS = {
    frozenset({"TX", "RX"}),
    frozenset({"SDIO", "SDO"}),
    frozenset({"TXD", "RXD"}),
    frozenset({"DP", "DM"}),
    frozenset({"D+", "D-"}),
    frozenset({"SDA", "SCL"}),
    frozenset({"MOSI", "MISO"}),
    frozenset({"CK", "CS"}),
    frozenset({"CLK", "CS"}),
    frozenset({"D", "Q"}),
    frozenset({"DI", "DO"}),
    frozenset({"IN", "OUT"}),
    frozenset({"EN", "CS"}),
    frozenset({"A", "K"}),
    frozenset({"ANODE", "CATHODE"}),
    frozenset({"P", "N"}),
    frozenset({"L", "R"}),
    frozenset({"A", "B"}),
    frozenset({"H", "L"}),
    frozenset({"X", "Y"}),
    frozenset({"HSYNC", "VSYNC"}),
    frozenset({"+", "-"}),
    frozenset({"RS", "RX"}),
    frozenset({"VDD", "VDDA"}),
}
_PAIRED_TOKEN_GROUPS = (
    frozenset({"HSYNC", "VSYNC"}),
    frozenset({"MCLK", "PCLK", "SCLK", "CCLK", "BCLK", "LRCLK", "LRCK", "WCLK", "XCLK"}),
    frozenset({"PWROK", "PWRON", "PWREN"}),
)
_COMPLEMENTARY_CH_RE = re.compile(r"^CH(\d+)(N)?$", re.IGNORECASE)
_THREE_PHASE_SUFFIX_TOKENS = frozenset({"A", "B", "C"})
_FREQ_TOKEN_RE = re.compile(r"^\d+(?:\.\d+)?(?:[KMG]?HZ)$", re.IGNORECASE)
_CLOCK_DIGIT_TOKEN_GROUPS = (
    frozenset({"H", "HT", "HU"}),
    frozenset({"M", "MT", "MU"}),
    frozenset({"S", "ST", "SU"}),
    frozenset({"H", "M", "S"}),
    frozenset({"HT", "MT", "ST"}),
    frozenset({"HU", "MU", "SU"}),
)
_MCU_ALPHA_PORT_PIN_RE = re.compile(r"^P([A-K])(\d{1,2})$", re.IGNORECASE)


def _pin_number_key(number: str) -> tuple:
    """Natural pin order without unbounded integer conversion or equal-key ties."""
    if number.isascii() and number.isdecimal():
        digits = number.lstrip("0") or "0"
        return 0, len(digits), digits, number
    return 1, number


def _damerau_levenshtein_le1(a: str, b: str) -> bool:
    """判断两字符串是否仅差 1 次增/删/改或 1 次相邻字符换位。"""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            return j == i + 1 and a[i] == b[j] and a[j] == b[i]
        return False
    # 长度差 1：检查单字符插入/删除
    shorter, longer = (a, b) if la < lb else (b, a)
    i = j = 0
    skipped = False
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        elif not skipped:
            skipped = True
            j += 1
        else:
            return False
    return True


def _is_paired_or_indexed_variant(a: str, b: str) -> bool:
    """过滤如 SCL1/SCL2、ROW0/ROW1、FLASH_CK/FLASH_CS、LED_A/LED_K、TIM1_CH1/CH1N、BEMF_A/B/C 等合法成对或编号差异。"""
    if _DIGITS_RE.sub("#", a) == _DIGITS_RE.sub("#", b):
        return True
    ua, ub = a.upper(), b.upper()
    toks_a = [t for t in re.split(r"[^A-Z0-9]+", ua) if t]
    toks_b = [t for t in re.split(r"[^A-Z0-9]+", ub) if t]
    if len(toks_a) == len(toks_b) and len(toks_a) >= 1:
        tok_diffs = [i for i in range(len(toks_a)) if toks_a[i] != toks_b[i]]
        if len(tok_diffs) == 1:
            idx_t = tok_diffs[0]
            ta, tb = toks_a[idx_t], toks_b[idx_t]
            ma = _COMPLEMENTARY_CH_RE.match(ta)
            mb = _COMPLEMENTARY_CH_RE.match(tb)
            if ma and mb and ma.group(1) == mb.group(1):
                return True
            if _FREQ_TOKEN_RE.match(ta) and _FREQ_TOKEN_RE.match(tb):
                return True
            ma_p = _MCU_ALPHA_PORT_PIN_RE.match(ta)
            mb_p = _MCU_ALPHA_PORT_PIN_RE.match(tb)
            if ma_p and mb_p and ma_p.group(2) == mb_p.group(2):
                return True
            if len(toks_a) >= 2:
                if idx_t == len(toks_a) - 1 and {ta, tb}.issubset(_THREE_PHASE_SUFFIX_TOKENS):
                    return True
                pair_tok = frozenset({ta, tb})
                if (
                    pair_tok in _PAIRED_TOKEN_SWAPS
                    or any(pair_tok.issubset(grp) for grp in _PAIRED_TOKEN_GROUPS)
                    or any(pair_tok.issubset(grp) for grp in _CLOCK_DIGIT_TOKEN_GROUPS)
                ):
                    return True
    if len(ua) == len(ub):
        diffs = [i for i in range(len(ua)) if ua[i] != ub[i]]
        if len(diffs) == 1:
            idx = diffs[0]
            if frozenset({ua[idx], ub[idx]}) in _PAIRED_TOKEN_SWAPS:
                return True
            for pair in _PAIRED_TOKEN_SWAPS:
                t1, t2 = tuple(pair)
                if len(t1) == len(t2) and len(t1) >= 2:
                    start = max(0, idx - len(t1) + 1)
                    for pos in range(start, min(idx + 1, len(ua) - len(t1) + 1)):
                        if {ua[pos : pos + len(t1)], ub[pos : pos + len(t2)]} == {t1, t2}:
                            return True
    return False


def _is_multibit_bus_name(name: str) -> bool:
    """判断网络名是否为多路范围/集合总线名（如 DATA[0..7]、BUS[7:0]、A,B），防止多路总线跨分支误短接。"""
    text = str(name or "").strip()
    return any(ch in text for ch in ("[", "]", "..", ":", ",", ";", "{", "}"))


def _select_canonical_net_name(names: set[str], global_nets: set[str]) -> str:
    """在短接合并产生的多个显式网络别名中，按稳定语义优先级选定唯一规范主名。"""
    if len(names) == 1:
        return next(iter(names))
    return min(
        names,
        key=lambda n: (
            1 if _MCU_PIN_PORT_RE.match(n) else 0,
            0 if n in global_nets else 1,
            0 if (_is_ground_net(n) or _is_power_rail_net(n)) else 1,
            n,
        ),
    )


_GND_TOKENS = frozenset({"GND", "VSS", "AGND", "DGND", "PGND", "SGND", "GNDA", "GNDD", "EARTH", "PE"})
_PWR_TOKENS = frozenset(
    {
        "VCC",
        "VDD",
        "VEE",
        "AVCC",
        "AVDD",
        "DVCC",
        "DVDD",
        "PVDD",
        "IOVDD",
        "VDDIO",
        "VBUS",
        "VBAT",
        "VIN",
        "VREF",
        "3V3",
        "5V",
        "1V8",
        "2V5",
        "12V",
        "24V",
        "V3P3",
        "V5P0",
        "V1P8",
    }
)
_PWR_EXCLUDE_RE = re.compile(
    r"^(?:EN|CTRL|PG|PGOOD|FLT|FAULT|DET|ADC|MON|SENSE|SW|ENABLE|CONTROL|DETECT|MONITOR|STATUS|PRESENT)\d*$",
    re.IGNORECASE,
)
_PWR_VOLTAGE_RE = re.compile(r"^\+?\d+(?:[._P]\d+)?V\d*$|^V\d+(?:P\d+)?$")
_SUPPLY_PREFIX = re.compile(r"^(?:(?:A|D|P|IO)?(?:VCC|VDD)|VBUS|VBAT)")


def _split_net_tokens(net_name: str | None) -> list[str]:
    if not net_name:
        return []
    return [tok for tok in re.split(r"[^A-Za-z0-9.+]+", net_name.strip().upper()) if tok]


def _strip_auto_net_scope_prefix(net_name: str | None) -> str:
    name = (net_name or "").strip()
    match = re.fullmatch(r"s\d+:(?:.+:)?(N\$\d+)", name)
    return match.group(1) if match else name


def _is_ground_net(net_name: str | None) -> bool:
    net_name = _strip_auto_net_scope_prefix(net_name)
    if not net_name:
        return False
    upper = net_name.strip().upper()
    if upper in _GND_TOKENS:
        return True
    tokens = _split_net_tokens(upper)
    return any(tok in _GND_TOKENS or _CORE_GND_PIN_RE.fullmatch(tok) for tok in tokens)


def _is_power_rail_net(net_name: str | None) -> bool:
    net_name = _strip_auto_net_scope_prefix(net_name)
    if not net_name or _is_ground_net(net_name):
        return False
    upper = net_name.strip().upper()
    tokens = _split_net_tokens(upper)
    if not tokens:
        return False
    if any(_PWR_EXCLUDE_RE.fullmatch(_SUPPLY_PREFIX.sub("", tok)) for tok in tokens):
        return False
    for tok in tokens:
        clean_tok = tok.lstrip("+")
        if clean_tok in _PWR_TOKENS:
            return True
        if _SUPPLY_PREFIX.match(clean_tok):
            return True
        if _PWR_VOLTAGE_RE.match(clean_tok):
            return True
    return False


def _has_signal_token(text: str, keywords: tuple[str, ...]) -> bool:
    """按英文字符边界匹配信号关键字，兼容 SCL1/CS1 等数字后缀并防止 SCLK 误命中 SCL。"""
    return any(re.search(rf"(?<![A-Z]){re.escape(kw)}(?![A-Z])", text) for kw in keywords)


def _has_hw_token(text: str, keywords: tuple[str, ...]) -> bool:
    """按英文/数字边界匹配硬件引脚功能关键字。"""
    upper = str(text or "").upper()
    for kw in keywords:
        # 短功能名须独立出现，避免把 MD_LED、SWC_LED、VCL_STATUS 当作专用脚。
        boundary = "[A-Z0-9_]" if kw in {"MD", "SWC", "VCL"} else "[A-Z0-9]"
        if re.search(rf"(?<!{boundary}){re.escape(kw)}(?!{boundary})", upper):
            return True
    return False


_GPIO_ALIAS_RE = re.compile(r"^(?:P[A-K]\d{1,2}|GPIO\d{1,3}|IO\d{1,2}|P\d\.\d{1,2}|P\d{3})$", re.IGNORECASE)
_VCAP_PIN_RE = re.compile(r"(?<![A-Z0-9_])VCAP(?:_?\d+)?(?![A-Z0-9_])", re.IGNORECASE)
_DEBUG_HW_TOKENS = (
    "SWDIO",
    "SWCLK",
    "SWIO",
    "SWC",
    "SWO",
    "TRACESWO",
    "JTDOTRACESWO",
    "JTAG",
    "JTMS",
    "JTCK",
    "JTDI",
    "JTDO",
    "NJTRST",
    "TMS",
    "TCK",
    "TDI",
    "TDO",
    "TRST",
)
_CLOCK_HW_TOKENS = (
    "OSC_IN",
    "OSC_OUT",
    "OSCIN",
    "OSCOUT",
    "OSC32_IN",
    "OSC32_OUT",
    "OSC32IN",
    "OSC32OUT",
    "XTAL",
    "XTAL1",
    "XTAL2",
    "XI",
    "XO",
    "XIN",
    "XOUT",
    "HSE_IN",
    "HSE_OUT",
    "LSE_IN",
    "LSE_OUT",
)
_CHIP_RESET_TOKENS = ("NRST", "XRSN", "CHIP_PU", "CHIP_EN")
_RESET_BOOT0_TOKENS = _CHIP_RESET_TOKENS + ("RESET", "NRESET", "RESETN", "RST", "RSTN", "MCLR", "BOOT0", "BOOT_0")
_VREF_ANALOG_PIN_RE = re.compile(
    r"(?<![A-Z0-9_])(?:VREF(?:HI|LO)[A-D]?|VREF_ADC|DSI_REXT|CSI_REXT|FB_DCDC|EN_DCDC)(?![A-Z0-9_])",
    re.IGNORECASE,
)
_ESP_MCU_NAME_RE = re.compile(r"(?:ESP32|ESP8266|ESP[-_]?12|ESP[-_]?WROOM|ESP[-_]?WROVER)", re.IGNORECASE)
_USB_DIFF_NET_RE = re.compile(
    r"(?<![A-Z0-9])(?:(?:USB[12]?|OTG)(?:_FS|_HS)?_?D_?(?:[PMN]|[+-])|D[+-]|CC[12])(?![A-Z0-9])",
    re.IGNORECASE,
)
_USB_HW_TOKENS = (
    "USB_DM",
    "USB_DP",
    "USBDM",
    "USBDP",
    "USB1DM",
    "USB1DP",
    "USB2DM",
    "USB2DP",
    "USB_DN",
    "USB_D_P",
    "USB_D_N",
    "OTG_DM",
    "OTG_DP",
    "OTG_FS_DM",
    "OTG_FS_DP",
    "OTG_HS_DM",
    "OTG_HS_DP",
    "USBD_M",
    "USBD_P",
)
_USB_CONNECTOR_PIN_TOKENS = ("DP", "DM", "DP1", "DP2", "DN1", "DN2", "D+", "D-", "USB_DP", "USB_DM", "USBD+", "USBD-")
_CAN_SIGNAL_RE = re.compile(r"(?<![A-Z0-9])(?:FD)?CAN\d*[_-]?(?:TX|RX)D?(?![A-Z0-9])", re.I)
_MATRIX_NET_RE = re.compile(r"(?:(?:KEY|KBD|MATRIX)[_-])?[LR]?(?:ROW|COL)[_-]?\d+", re.I)
_PERIPH_NET_TOKENS = ("LED", "KEY", "BTN", "BUTTON", "PWM", "I2C", "SPI", "UART", "SCL", "SDA", "MOSI", "MISO", "TX", "RX", "GPIO")


def _is_usb_connector_peer(peer: dict[str, Any]) -> bool:
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if any(k in name for k in ("TYPE-C", "TYPE_C", "USB-C", "USB_C", "MICRO_USB", "MINI_USB", "USB")):
        return True
    if des.startswith(("J", "P", "CN", "CON", "USB")):
        if pname in _USB_CONNECTOR_PIN_TOKENS or _has_hw_token(pname, ("DP", "DM", "DP1", "DP2", "DN1", "DN2", "USB_DP", "USB_DM")):
            return True
    return False


_POWER_PREFIX_TOKEN_RE = re.compile(
    r"^(?:A|D|P|IO)?(?:VDD|VCC|VSS|VEE|VBAT|VBUS|VREF|LDO)[A-Z0-9]*$",
    re.IGNORECASE,
)


def _split_pin_segments(pin_name: str) -> list[str]:
    result: list[str] = []
    for seg in re.split(r"[/\\,\s()]+", str(pin_name or "")):
        s = seg.strip()
        if not s:
            continue
        if "-" in s:
            sub = [part.strip() for part in s.split("-") if part.strip()]
            if sub and _POWER_PREFIX_TOKEN_RE.match(sub[0]):
                result.append(s)
            else:
                result.extend(sub)
        elif "_" in s:
            result.append(s)
            sub_u = [part.strip() for part in s.split("_") if part.strip()]
            if sub_u and not _POWER_PREFIX_TOKEN_RE.match(sub_u[0]):
                for part in sub_u:
                    if _GPIO_ALIAS_RE.match(part):
                        result.append(part)
        else:
            result.append(s)
    return result


def _has_gpio_alias(pin_name: str) -> bool:
    return any(_GPIO_ALIAS_RE.match(seg) for seg in _split_pin_segments(pin_name))


def _is_esp_chip_enable_pin(pin_name: str, mcu_name: str = "") -> bool:
    """判断引脚是否为无 GPIO 复用名的独立 EN 或通用 CHIP_PU/CHIP_EN 芯片复位使能脚（不误伤外设 LED_EN/3V3-EN/PWR-EN）。"""
    if _has_hw_token(pin_name, ("CHIP_PU", "CHIP_EN")):
        return True
    if _has_gpio_alias(pin_name):
        return False
    raw_segs = [s.strip().upper() for s in re.split(r"[/\\,\s()]+", str(pin_name or "")) if s.strip()]
    if "EN" in raw_segs:
        return True
    return False


_BUZZER_DES_RE = re.compile(r"^(?:BZ|BUZ|BUZZER|LS|SPK|SPEAKER)(?:\d|_|$)", re.IGNORECASE)
_BUZZER_TEXT_KEYWORDS = ("BUZZER", "SPEAKER", "蜂鸣器", "扬声器")


def _is_buzzer_or_speaker(designator: str, name: str = "", extra_text: str = "") -> bool:
    """判断器件是否为蜂鸣器/扬声器，防止带频率标注（如 2.6kHz）误归类为晶振。"""
    des_u = str(designator or "").strip().upper()
    if des_u and _BUZZER_DES_RE.match(des_u):
        return True
    combined = f"{name or ''} {extra_text or ''}".upper()
    return any(kw in combined for kw in _BUZZER_TEXT_KEYWORDS)


def _is_crystal_peer(peer: dict[str, Any], net_name: str = "") -> bool:
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if _is_buzzer_or_speaker(des, name):
        return False
    if des.startswith(("Y", "XTAL")):
        return True
    # X 也常用于连接器。明确的串行时钟网络上仍保留晶振型号和专用脚证据。
    if des.startswith("X") and not _has_signal_token(net_name.upper(), ("SCK", "SCLK")):
        return True
    if any(k in name for k in ("MHZ", "KHZ", "XTAL", "CRYSTAL", "OSC")):
        return True
    return _has_hw_token(pname, ("OSC", "OSC1", "OSC2", "XTAL", "XI", "XO", "XIN", "XOUT"))


def _is_debug_header_peer(peer: dict[str, Any], allow_generic_header: bool = False) -> bool:
    """判断对端器件是否为调试接口/下载排针，避免仅凭 J* 位号前缀误伤屏幕/触摸 FPC 插座。"""
    des = str(peer.get("designator") or "").strip().upper()
    name = str(peer.get("name") or "").strip().upper()
    pname = str(peer.get("pin_name") or "").strip().upper()
    if any(
        k in name
        for k in (
            "LED",
            "KEY",
            "BUTTON",
            "SENSOR",
            "IMU",
            "OLED",
            "LCD",
            "TOUCH",
            "DISPLAY",
            "PANEL",
            "FPC",
            "FFC",
            "CAM",
            "USB",
            "TYPE-C",
            "UART",
            "SHW",
            "FH26",
            "AFC01",
        )
    ):
        return False
    if des.startswith(("SWD", "DBG", "JTAG")):
        return True
    if any(k in name for k in ("SWD", "JTAG", "DEBUG", "STLINK", "ST-LINK", "DAP", "CMSIS", "ISP", "PROG")):
        return True
    if _has_hw_token(pname, ("SWDIO", "SWCLK", "SWD", "JTAG", "TMS", "TCK", "TDI", "TDO", "TRST")):
        return True
    if allow_generic_header and (
        des.startswith(("J", "P", "CN", "HDR", "CON"))
        or any(k in name for k in ("HEADER", "HDR", "CONN", "PZ2.54", "PINHEADER"))
    ):
        return True
    return False


_CORE_POWER_PIN_RE = re.compile(
    r"^(?:VCC|VDD|AVCC|AVDD|DVCC|DVDD|PVDD|IOVDD|VDDIO|VDD_CORE)(?:\d+|[A-Z]?)(?:_(?:\d+|IO|CORE|\d+V\d*))?$",
    re.IGNORECASE,
)
_CORE_GND_PIN_RE = re.compile(r"^(?:[ADPS]?GND|GND[AD]|(?:A|D|P|IO)?VSS[AD]?)(?:_?\d+)?$", re.IGNORECASE)
_AUX_POWER_PIN_TOKENS = frozenset({"VBAT", "VREF", "VREF+", "VREF-", "VBUS", "VOUT"})
_STRICT_PWR_PIN_EXACT = frozenset({"3V3", "3.3V", "5V", "5.0V", "1V8", "1.8V", "12V", "24V", "VIN"})


def _is_strict_power_or_gnd_pin(pin_name: str) -> tuple[bool, bool]:
    """严格判断引脚名是否为明确供电/地脚，返回 (is_power_or_gnd, is_core_supply)。"""
    raw = str(pin_name or "").strip()
    if not raw or _has_gpio_alias(raw):
        return False, False
    segs = [s.strip().upper() for s in re.split(r"[/\\,\s]+", raw) if s.strip()]
    if not segs:
        return False, False
    if any(_PWR_EXCLUDE_RE.fullmatch(tok) for tok in _split_net_tokens(raw)):
        return False, False
    has_aux = False
    for seg in segs:
        clean = seg.lstrip("+")
        if _CORE_GND_PIN_RE.match(clean) or _CORE_POWER_PIN_RE.match(clean) or clean in _STRICT_PWR_PIN_EXACT:
            return True, True
        if clean in _AUX_POWER_PIN_TOKENS:
            has_aux = True
    if has_aux:
        return True, False
    return False, False


def _is_reset_net(name: str | None) -> bool:
    # A peripheral's reset input (for example LCD_RESET_N) can be driven by a GPIO.
    return _has_hw_token(name, _CHIP_RESET_TOKENS + ("BOOT0", "BOOT_0", "MCLR")) or bool(
        re.fullmatch(r"[!~#/]?(?:(?:MCU|CPU|SYS)[_-])?N?R(?:ESE|S)T(?:[_-]?[NL]|#)?", name or "", re.I)
    )


def _is_software_gpio(
    pin_name: str,
    net_name: str | None,
    role: str,
    peers: list[dict[str, Any]] | None = None,
    *,
    mcu_name: str = "",
) -> bool:
    """结合复用能力与实际连接外设/网络判断引脚是否允许软件 GPIO 操作。"""
    if role in {"POWER", "RF", "ANALOG", "SWD", "CLOCK", "USB", "RESET_BOOT"}:
        return False
    if _is_esp_chip_enable_pin(pin_name, mcu_name):
        return False

    peers_list = peers or []
    segments = _split_pin_segments(pin_name)
    has_alias = any(_GPIO_ALIAS_RE.match(seg) for seg in segments)
    pin_str = str(pin_name or "")
    net_str = _strip_auto_net_scope_prefix(net_name)

    # 1. 无普通 GPIO 复用名的纯专用脚（NRST/BOOT0/电源/地/无复用晶振或调试脚）直接置 False
    if not has_alias:
        if any(_is_ground_net(seg) or _is_power_rail_net(seg) for seg in segments):
            return False
        if _has_hw_token(pin_str, _RESET_BOOT0_TOKENS + _CLOCK_HW_TOKENS + _DEBUG_HW_TOKENS):
            return False
        if _has_hw_token(pin_str, ("BOOT", "BOOT1", "BOOT_1")):
            return False

    if (_has_hw_token(pin_str, _RESET_BOOT0_TOKENS) or _is_reset_net(net_str)
            or _USB_DIFF_NET_RE.search(net_str) or _has_hw_token(pin_str, _USB_HW_TOKENS)):
        return False

    # 2. 具备 GPIO 复用能力的晶振脚/下载口：结合实际网络名或对端器件判断是否按专用硬件连接
    has_clock_alias = _has_hw_token(pin_str, _CLOCK_HW_TOKENS)
    has_debug_alias = _has_hw_token(pin_str, _DEBUG_HW_TOKENS)

    if has_clock_alias:
        is_osc_net = _has_hw_token(net_str, _CLOCK_HW_TOKENS + ("OSC", "HSE", "LSE", "XTAL", "CLK"))
        if is_osc_net or any(_is_crystal_peer(p, net_str) for p in peers_list):
            return False
        if not has_debug_alias:
            return True

    if has_debug_alias:
        is_dbg_net = _has_hw_token(net_str, _DEBUG_HW_TOKENS + ("SWD", "DBG", "DEBUG"))
        is_periph_net = _has_hw_token(net_str, _PERIPH_NET_TOKENS)
        if is_dbg_net or (
            any(_is_debug_header_peer(p, allow_generic_header=True) for p in peers_list) and not is_periph_net
        ):
            return False
        return True

    if _has_hw_token(net_str, _DEBUG_HW_TOKENS + ("SWD",)) or _has_hw_token(net_str, _CLOCK_HW_TOKENS):
        return False
    if any(_is_crystal_peer(p, net_str) for p in peers_list):
        return False

    # 3. USB 专用差分脚（含 PA11/PA12 等具备 GPIO 复用能力的 USB 口）：连向 USB 接口或 USB 差分网络时禁操作
    has_usb_pin_alias = _has_hw_token(pin_str, _USB_HW_TOKENS) or any(
        k in pin_str.upper() for k in ("USB_D", "USBD", "OTG")
    )
    is_usb_net = _has_hw_token(net_str, _USB_HW_TOKENS) or bool(_USB_DIFF_NET_RE.search(net_str))
    is_periph_net = _has_hw_token(net_str, _PERIPH_NET_TOKENS)
    has_usb_peer = any(_is_usb_connector_peer(p) for p in peers_list)
    if is_usb_net:
        return False
    if has_usb_pin_alias and has_usb_peer:
        return False
    if has_usb_peer and not is_periph_net:
        return False

    return True


def _classify_signal_role(
    pin_name: str,
    net_name: str | None,
    peer_designators: list[str],
    peers: list[dict[str, Any]] | None = None,
    *,
    mcu_name: str = "",
) -> str:
    """根据引脚名、网络名与对端器件类型推断信号功能角色。"""
    net_name = _strip_auto_net_scope_prefix(net_name)
    # 芯片复位和使能优先于按键等对端线索；开关电源和参考脚须排除 GPIO 复用名。
    if (_has_hw_token(pin_name, _RESET_BOOT0_TOKENS) or _is_reset_net(net_name)
            or _is_esp_chip_enable_pin(pin_name, mcu_name)):
        return "RESET_BOOT"
    if _has_hw_token(pin_name, ("ANT", "RF_ANT")):
        return "RF"
    has_alias = _has_gpio_alias(pin_name)
    if not has_alias and _has_hw_token(pin_name, ("BOOT", "BOOT1", "BOOT_1")):
        return "RESET_BOOT"
    if not has_alias:
        if _has_hw_token(pin_name, ("VSW", "VFBSW", "VCL", "VREGENZ")) or _VCAP_PIN_RE.search(pin_name or ""):
            return "POWER"
        if _VREF_ANALOG_PIN_RE.search(pin_name or ""):
            return "ANALOG"
    has_md = _has_hw_token(pin_name, ("MD",))
    if has_md and (not has_alias or _has_hw_token(net_name, ("MD", "BOOT", "BOOT0"))):
        return "RESET_BOOT"
    if _has_hw_token(pin_name, _USB_HW_TOKENS) or (
        _USB_DIFF_NET_RE.search(pin_name) and (not has_alias or _has_hw_token(pin_name, ("D+", "D-"))
                                               or "USB" in pin_name.upper())
    ):
        return "USB"
    if not net_name:
        if _is_strict_power_or_gnd_pin(pin_name)[0] or _is_ground_net(pin_name) or _is_power_rail_net(pin_name):
            return "POWER"
        if _has_hw_token(pin_name, _DEBUG_HW_TOKENS):
            return "SWD"
        if _has_hw_token(pin_name, _CLOCK_HW_TOKENS):
            return "CLOCK"
        return "UNCONNECTED"
    combined = f"{pin_name} {net_name}".upper()
    peers_upper = " ".join(peer_designators).upper()
    peers_list = peers or []

    if any(_is_ground_net(name) or _is_power_rail_net(name) or _CORE_GND_PIN_RE.fullmatch(name)
           for name in (pin_name or "", net_name)):
        return "POWER"
    if has_alias:
        net_upper = str(net_name or "").upper()
        is_periph_net = _has_hw_token(net_name, _PERIPH_NET_TOKENS)
        is_usb_net = (
            _has_hw_token(net_name, _USB_HW_TOKENS)
            or bool(_USB_DIFF_NET_RE.search(net_upper))
            or (_has_hw_token(net_name, ("DM", "DP")) and not is_periph_net)
        )
        if is_usb_net or (any(_is_usb_connector_peer(p) for p in peers_list) and not is_periph_net):
            return "USB"
    elif bool(_USB_DIFF_NET_RE.search(combined)) or _has_hw_token(combined, ("DM", "DP", "CC1", "CC2")):
        return "USB"
    if has_alias:
        is_dbg_net = _has_hw_token(net_name, _DEBUG_HW_TOKENS + ("SWD", "DBG", "DEBUG"))
        is_periph_net = _has_hw_token(net_name, _PERIPH_NET_TOKENS)
        pin_has_dbg_alias = _has_hw_token(pin_name, _DEBUG_HW_TOKENS)
        if is_dbg_net or (pin_has_dbg_alias and _has_hw_token(net_name, ("CLK", "DIO"))) or (
            any(_is_debug_header_peer(p, allow_generic_header=pin_has_dbg_alias) for p in peers_list)
            and not is_periph_net
        ):
            return "SWD"
    elif _has_hw_token(combined, _DEBUG_HW_TOKENS + ("SWD",)):
        return "SWD"
    if (_has_hw_token(net_name, _CLOCK_HW_TOKENS + ("OSC", "HSE", "LSE", "XTAL"))
            or any(_is_crystal_peer(p, net_name) for p in peers_list)):
        return "CLOCK"
    if re.fullmatch(r"N\$\d+", net_name):
        if _has_hw_token(pin_name, _DEBUG_HW_TOKENS):
            return "SWD"
        if _has_hw_token(pin_name, _CLOCK_HW_TOKENS):
            return "CLOCK"
    if _CAN_SIGNAL_RE.search(net_name) or _CAN_SIGNAL_RE.fullmatch(pin_name or ""):
        return "CAN"
    if _has_signal_token(combined, ("SCL", "SDA", "I2C")):
        return "I2C"
    if _has_signal_token(combined, ("SCLK", "SCK", "MOSI", "MISO", "SPI", "NSS", "CS", "CSN", "NCS")):
        return "SPI"
    if re.search(r"(?:^|[^A-Z0-9])LED(?:_|$)", str(net_name or "").upper()):
        return "LED"
    if any(k in combined for k in ("UART", "USART", "TXD", "RXD", "_TX", "_RX", "TX_", "RX_")):
        return "UART"
    if not has_alias and any(k in combined for k in ("OSC", "XTAL", "HSE", "LSE")):
        return "CLOCK"
    if not has_md and _has_hw_token(combined, ("BOOT",)):
        return "RESET_BOOT"
    if _MATRIX_NET_RE.fullmatch(net_name):
        # 行列编号本身不代表 LED，也不能把矩阵开关当成独立按键。
        led_peer = "LED" in peers_upper or any(
            str(p.get("designator") or "").upper().startswith("D") and "LED" in str(p.get("name") or "").upper()
            for p in peers_list
        )
        return "LED" if led_peer else "GPIO"
    if any(k in combined for k in ("KEY", "BTN", "BUTTON")) or any(p.startswith("SW") for p in peer_designators):
        return "BUTTON"
    if "LED" in combined or "LED" in peers_upper:
        return "LED"
    return "GPIO"
