"""引脚标识、板级自检拓扑规划及分项验证矩阵。"""

from __future__ import annotations

import re
from typing import Any

from pinbridge_eda.verifier import parse_gpio_port_bit

from ._facade_deps import facade_function, resolve_facade_attr


_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")


def _sanitize_c_ident(name: str) -> str:
    """将网络名规范化为合法全大写 C 宏标识符前缀。"""
    cleaned = resolve_facade_attr("_NON_IDENT_RE", _NON_IDENT_RE).sub("_", name.strip()).strip("_").upper()
    if not cleaned:
        cleaned = "SIGNAL"
    if cleaned[0].isdigit():
        cleaned = f"NET_{cleaned}"
    return cleaned


def _c_string_literal(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    if "??" in escaped:
        escaped = escaped.replace("?", r"\?")
    escaped = escaped.replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")
    # 固定三位八进制，避免后续数字被 C 编译器并入转义序列。
    escaped = re.sub(r"[\x00-\x1f\x7f]", lambda m: f"\\{ord(m[0]):03o}", escaped)
    return f'"{escaped}"'


def _c_comment_text(value: Any) -> str:
    text = re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]", " ", str(value))
    return text.replace("/*", "/ *").replace("*/", "* /")


def _match_signal_keyword(net_name: str, keywords: tuple[str, ...]) -> bool:
    """按英文字符边界匹配信号关键词，兼容 SCL1/SDA1/CS1 等数字后缀并防止 SCLK 误命中 SCL。"""
    upper = str(net_name or "").upper()
    return any(re.search(rf"(?<![A-Z]){re.escape(kw)}(?![A-Z])", upper) for kw in keywords)


def _extract_i2c_bus_name(net_name: str) -> str:
    """从 I2C 网络名提取稳定总线名（如 I2C1 / I2C2 / OLED_I2C1 / I2C）。"""
    upper = str(net_name or "").strip().upper()
    m_i2c = re.search(r"(?<![A-Z])I2C(\d*)", upper)
    if m_i2c:
        prefix = upper[: m_i2c.start()].strip("_")
        bus_tag = f"I2C{m_i2c.group(1)}"
        return f"{prefix}_{bus_tag}" if prefix else bus_tag
    m_sig = re.search(r"(?<![A-Z])(?:SCL|SDA)(\d*)", upper)
    if m_sig:
        prefix = upper[: m_sig.start()].strip("_")
        suffix = m_sig.group(1)
        if suffix and prefix:
            return f"{prefix}_I2C{suffix}"
        if suffix:
            return f"I2C{suffix}"
        if prefix:
            return prefix
    return "I2C"


def _extract_spi_bus_name(net_name: str) -> str:
    """从 SPI 网络名提取稳定总线名（如 SPI1 / IMU / FLASH / SPI）。"""
    upper = str(net_name or "").strip().upper()
    m_spi = re.search(r"(?<![A-Z])SPI(\d*)", upper)
    if m_spi:
        prefix = upper[: m_spi.start()].strip("_")
        bus_tag = f"SPI{m_spi.group(1)}"
        return f"{prefix}_{bus_tag}" if prefix else bus_tag
    m_sig = re.search(r"(?<![A-Z])(?:SCLK|SCK|MOSI|MISO|NSS|CSN|CS)(\d*)", upper)
    if m_sig:
        prefix = upper[: m_sig.start()].strip("_")
        suffix = m_sig.group(1)
        if suffix and prefix:
            return f"{prefix}_SPI{suffix}"
        if suffix:
            return f"SPI{suffix}"
        if prefix:
            return prefix
    return "SPI"


def _is_pin_software_gpio(pin: dict[str, Any]) -> bool:
    """判断引脚是否可作为软件 GPIO 操作，兼容未显式携带 software_gpio 字段的精简对象。"""
    if "software_gpio" in pin:
        return bool(pin["software_gpio"])
    return pin.get("role") not in {"POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"}


_parse_gpio_port_bit = parse_gpio_port_bit


def _resolve_led_active_level(pin: dict[str, Any]) -> int | None:
    """解析 LED 有效电平：优先使用结构化 active_polarity，未知或含糊一律返回 None（绝不默认高电平）。"""
    structured = str(pin.get("active_polarity") or "").strip().upper()
    if structured in {"ACTIVE_LOW", "ACTIVE_HIGH", "UNKNOWN"}:
        return {"ACTIVE_LOW": 0, "ACTIVE_HIGH": 1, "UNKNOWN": None}[structured]

    hints = pin.get("drive_hints")
    if isinstance(hints, list):
        has_low = "active_low" in hints
        has_high = "active_high" in hints
        if has_low and not has_high:
            return 0
        if has_high and not has_low:
            return 1
        if has_low and has_high:
            return None

    polarity = str(pin.get("polarity_summary") or "")
    text_low = ("低电平有效" in polarity) or ("低有效" in polarity)
    text_high = ("高电平有效" in polarity) or ("高有效" in polarity)
    if text_low and not text_high:
        return 0
    if text_high and not text_low:
        return 1
    return None


def _build_pin_ident_map(signal_pins: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """为所有非电源信号引脚生成与 board_pins.h 一致且无重名的 C 宏前缀。"""
    used_prefixes: set[str] = set()
    mapping: dict[tuple[str, str], str] = {}
    for p in signal_pins:
        net = str(p.get("net") or "")
        pin_num = str(p.get("pin_num") or "")
        prefix = f"PIN_{facade_function(_sanitize_c_ident)(net)}"
        if prefix in used_prefixes:
            prefix = f"{prefix}_P{facade_function(_sanitize_c_ident)(pin_num)}"
        used_prefixes.add(prefix)
        mapping[(pin_num, net)] = prefix
    return mapping


def _all_signal_pins(mcu: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]


def _bringup_gpio_targets(bringup_pins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        p for role in ("BUTTON", "LED") for p in bringup_pins
        if p.get("role") == role and facade_function(_is_pin_software_gpio)(p) and str(p.get("pin_num") or "").isdigit()
    ][:8]


def _build_bringup_bus_plan(all_signal_pins: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按原图归组后再应用排除规则，避免把已排除的片选误判为原图无片选。"""
    matches = facade_function(_match_signal_keyword)
    i2c_groups: dict[str, list[dict[str, Any]]] = {}
    spi_groups: dict[str, list[dict[str, Any]]] = {}
    for p in all_signal_pins:
        net = str(p["net"])
        role = p.get("role")
        if role == "I2C" or matches(net, ("SCL", "SDA", "I2C")):
            i2c_groups.setdefault(facade_function(_extract_i2c_bus_name)(net), []).append(p)
        elif role == "SPI" or matches(net, ("SCLK", "SCK", "MOSI", "MISO", "SPI", "NSS", "CS", "CSN")):
            spi_groups.setdefault(facade_function(_extract_spi_bus_name)(net), []).append(p)

    def partition(pins, signals):
        groups = {key: [] for key in (*signals, "other")}
        for pin in pins:
            key = next((k for k, words in signals.items() if matches(pin["net"], words)), "other")
            groups[key].append(pin)
        return groups

    def excluded(pins):
        return list(dict.fromkeys(str(p["net"]) for p in pins if p.get("exclude_from_bringup")))

    def first_net(pins):
        return str(pins[0]["net"]) if pins else None

    i2c_buses, skipped_i2c_buses = [], []
    for bus, pins in i2c_groups.items():
        parts = partition(pins, {"scl": ("SCL",), "sda": ("SDA",)})
        scl, sda = first_net(parts["scl"]), first_net(parts["sda"])
        pair = f"{scl}/{sda}" if scl and sda else (scl or sda or "/".join(str(p["net"]) for p in parts["other"]))
        label = f"{bus}({pair})" if pair else bus
        blocked = excluded(pins)
        if blocked:
            skipped_i2c_buses.append({
                "bus": bus, "label": label, "excluded_nets": blocked,
                "reason_zh": "用户已排除 I2C 信号 " + ", ".join(blocked),
            })
        else:
            i2c_buses.append({"bus": bus, "label": label, "scl": scl, "sda": sda, "complete": bool(scl and sda)})

    # 仅有一条核心总线时，先合并 FLASH_CS 等无独立编号的孤立片选。
    signals = {"clk": ("SCLK", "SCK"), "mosi": ("MOSI",), "miso": ("MISO",), "cs": ("CS", "NSS", "CSN")}
    groups = {bus: partition(pins, signals) for bus, pins in spi_groups.items()}
    cores = [bus for bus, parts in groups.items() if any(parts[k] for k in ("clk", "mosi", "miso", "other"))]
    if len(cores) == 1:
        primary = cores[0]
        for bus in list(groups):
            if bus != primary and not re.search(r"\d+$", bus):
                groups[primary]["cs"].extend(groups.pop(bus)["cs"])

    spi_buses, skipped_spi_buses = [], []
    for bus, parts in groups.items():
        shared = [p for key, pins in parts.items() if key != "cs" for p in pins]
        blocked = excluded(shared)
        orig_cs_pins = parts["cs"]
        excluded_cs_nets = excluded(orig_cs_pins)
        active_cs_pins = [
            p for p in orig_cs_pins if not p.get("exclude_from_bringup")
            and str(p.get("pin_num") or "").isdigit() and facade_function(_is_pin_software_gpio)(p)
        ]
        clk = first_net(parts["clk"])
        detail = clk or "/".join(str(p["net"]) for p in shared)
        if blocked or (orig_cs_pins and not active_cs_pins):
            if blocked:
                reason = "用户已排除 SPI 共享信号 " + ", ".join(blocked)
            elif all(p.get("exclude_from_bringup") for p in orig_cs_pins):
                reason = "全部片选脚已被用户排除自检，禁止回退默认探测"
            else:
                reason = "无可探测的数字软件 GPIO 片选，禁止回退默认探测"
            skipped_spi_buses.append({
                "bus": bus, "label": f"{bus}({detail})" if detail else bus,
                "excluded_nets": blocked + excluded_cs_nets, "excluded_cs_nets": excluded_cs_nets,
                "reason_zh": reason,
            })
            continue
        cs_nets = [str(p["net"]) for p in active_cs_pins]
        detail = ", ".join(cs_nets) or detail
        spi_buses.append({
            "bus": bus, "clk": clk, "mosi": first_net(parts["mosi"]), "miso": first_net(parts["miso"]),
            "cs_nets": cs_nets, "cs_pin_nums": [str(p["pin_num"]) for p in active_cs_pins],
            "excluded_cs_nets": excluded_cs_nets, "label": f"{bus}({detail})" if detail else bus,
        })
    return {
        "i2c_buses": i2c_buses, "skipped_i2c_buses": skipped_i2c_buses,
        "spi_buses": spi_buses, "skipped_spi_buses": skipped_spi_buses,
    }


def summarize_bringup_topology(analysis: dict[str, Any]) -> dict[str, Any]:
    """保留原图外设识别，自检阶段与计数只包含实际生成的项目。"""
    is_gpio = facade_function(_is_pin_software_gpio)
    all_signal_pins = facade_function(_all_signal_pins)(analysis.get("mcu") or {})
    bringup_pins = [p for p in all_signal_pins if not p.get("exclude_from_bringup")]
    plan = facade_function(_build_bringup_bus_plan)(all_signal_pins)
    i2c_buses, spi_buses = plan["i2c_buses"], plan["spi_buses"]
    spi_cs_count = sum(len(b["cs_nets"]) for b in spi_buses)
    key_peripherals: list[str] = []
    seen_periph: set[str] = set()
    for p in all_signal_pins:
        for peer in p.get("peers") or []:
            des = str(peer.get("designator") or "").strip()
            name = str(peer.get("name") or "").strip()
            des_up = des.upper()
            if des_up.startswith(("U", "IC", "OLED", "LCD", "IMU", "FLASH", "EEPROM", "SENSOR")):
                label = f"{des}({name})" if name and name.upper() != des_up else des
                if label and label not in seen_periph:
                    seen_periph.add(label)
                    key_peripherals.append(label)

    led_pins = [p for p in bringup_pins if p.get("role") == "LED" and is_gpio(p)]
    button_pins = [p for p in bringup_pins if p.get("role") == "BUTTON" and is_gpio(p)]
    gpio_pins = [p for p in bringup_pins if p.get("role") == "GPIO" and is_gpio(p)]
    uart_pins = [p for p in bringup_pins if p.get("role") == "UART"]

    gpio_test_items = len(facade_function(_bringup_gpio_targets)(bringup_pins))

    stages: list[str] = []
    if gpio_test_items > 0:
        stages.append("gpio_and_keys")
    if i2c_buses:
        stages.append("i2c_buses")
    if spi_buses:
        stages.append("spi_devices")

    generated_test_count = gpio_test_items + len(i2c_buses) + sum(max(1, len(g["cs_nets"])) for g in spi_buses)
    i2c_desc = ", ".join(b["label"] for b in i2c_buses) if i2c_buses else "无"
    spi_desc = ", ".join(b["label"] for b in spi_buses) if spi_buses else "无"
    periph_desc = ", ".join(key_peripherals[:8]) if key_peripherals else "无"
    summary_line_zh = (
        f"I2C×{len(i2c_buses)}({i2c_desc}) | SPI×{len(spi_buses)}({spi_desc}) | "
        f"关键外设×{len(key_peripherals)}({periph_desc}) | 自检项×{generated_test_count}"
    )

    return {
        **plan,
        "i2c_bus_count": len(i2c_buses),
        "spi_bus_count": len(spi_buses),
        "spi_cs_count": spi_cs_count,
        "key_peripherals": key_peripherals,
        "key_peripheral_count": len(key_peripherals),
        "led_count": len(led_pins),
        "button_count": len(button_pins),
        "uart_pin_count": len(uart_pins),
        "gpio_pin_count": len(gpio_pins),
        "stages": stages,
        "generated_test_count": generated_test_count,
        "summary_line_zh": summary_line_zh,
    }


_MUX_REVIEW_ROLES = frozenset({"I2C", "SPI", "UART", "PWM", "ADC", "USB", "CAN"})


def _evaluate_l4_for_breakdown(mcu: dict[str, Any] | None) -> dict[str, Any]:
    from ..l4_pin_constraints import evaluate_l4_pin_constraints

    return evaluate_l4_pin_constraints(mcu)


def build_verification_breakdown(
    analysis: dict[str, Any],
    verify_res: dict[str, Any] | None = None,
    syntax_res: dict[str, Any] | None = None,
    *,
    bringup_summary: dict[str, Any] | None = None,
    hal_target: str = "generic",
    override_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建 7 项独立可信度矩阵与自检运行模式摘要，禁止用单一总百分比掩盖未核验维度。"""
    mcu = analysis.get("mcu") or {}
    pins = [p for p in (mcu.get("pins") or []) if p.get("net") is not None and p.get("role") != "POWER"]
    summary = bringup_summary or (facade_function(summarize_bringup_topology)(analysis) if mcu else {})

    ver = verify_res or {}
    syn = syntax_res or {}
    ovr = override_summary or {}

    exp_count = int(ver.get("expected_signal_pins") or 0)
    matched_count = int(ver.get("checked_pins") or 0)
    applicable = ver.get("coverage_applicable")
    if applicable is None:
        applicable = exp_count > 0
    if not applicable:
        netlist_status = "not_applicable"
        netlist_display = str(ver.get("coverage_display") or "无可核验信号脚 (0/0)")
        missing_count = 0
    else:
        cov_val = ver.get("signal_coverage")
        ver_errors = ver.get("errors")
        gpio_only_error_prefixes = (
            "FORBIDDEN_DEDICATED_GPIO_MACRO:",
            "INCOMPLETE_GPIO_MAPPING:",
            "GPIO_PORT_MISMATCH:",
            "GPIO_BIT_MISMATCH:",
            "GPIO_MASK_MISMATCH:",
            "GPIO_MASK_WIDTH_OVERFLOW:",
            "UNVERIFIED_GPIO_MACRO:",
        )
        is_gpio_only_fail = (
            cov_val == 1.0
            and isinstance(ver_errors, list)
            and len(ver_errors) > 0
            and all(str(e).startswith(gpio_only_error_prefixes) for e in ver_errors)
        )
        netlist_status = "pass" if (ver.get("ok") or is_gpio_only_fail) else "fail"
        netlist_display = str(
            ver.get("coverage_display")
            or (f"{cov_val * 100:.1f}% ({matched_count}/{exp_count})" if isinstance(cov_val, (int, float)) else f"{matched_count}/{exp_count}")
        )
        missing_count = max(0, exp_count - matched_count)
    mcu_des = str(mcu.get("designator") or "")
    mcu_name = str(mcu.get("name") or "")

    gpio_raw = ver.get("gpio_mapping") if isinstance(ver.get("gpio_mapping"), dict) else {}
    g_checked = int(gpio_raw.get("checked") or 0)
    g_errors = int(gpio_raw.get("errors") or 0)
    g_skipped = int(gpio_raw.get("skipped_unmapped") or 0)
    g_incomplete = int(gpio_raw.get("incomplete") or 0)
    g_omitted = int(gpio_raw.get("omitted") or 0)
    if g_errors or g_incomplete:
        gpio_status = "fail"
    elif g_omitted:
        gpio_status = "not_executed"
    elif g_checked > 0:
        gpio_status = "pass"
    else:
        gpio_status = "not_applicable"
    gpio_display = f"已核验 {g_checked} 项 ｜ 冲突 {g_errors} 项 ｜ 未映射跳过 {g_skipped} 项"

    if g_incomplete or g_omitted:
        gpio_display += f" ｜ 残缺 {g_incomplete} 项 ｜ 省略未核验 {g_omitted} 项"

    auto_confirmed = 0
    user_confirmed = 0
    unknown_polarity = 0
    unknown_led_nets: list[str] = []
    excluded_bringup_nets: list[str] = []
    mux_unverified = 0
    total_led_button = 0
    for p in pins:
        role = str(p.get("role") or "")
        net = str(p.get("net") or "")
        if p.get("exclude_from_bringup") is True and net:
            excluded_bringup_nets.append(net)
        if role in {"LED", "BUTTON"} and facade_function(_is_pin_software_gpio)(p):
            total_led_button += 1
            pol = str(p.get("active_polarity") or "").strip().upper()
            if p.get("user_confirmed") is True and pol in {"ACTIVE_LOW", "ACTIVE_HIGH"}:
                user_confirmed += 1
            elif pol in {"ACTIVE_LOW", "ACTIVE_HIGH"} or (pol not in {"UNKNOWN"} and facade_function(_resolve_led_active_level)(p) is not None):
                auto_confirmed += 1
            else:
                unknown_polarity += 1
                if role == "LED" and p.get("exclude_from_bringup") is not True and net:
                    unknown_led_nets.append(net)
        if role in resolve_facade_attr("_MUX_REVIEW_ROLES", _MUX_REVIEW_ROLES) and p.get("user_confirmed") is not True:
            mux_unverified += 1

    if unknown_polarity > 0 or mux_unverified > 0:
        pol_status = "manual_check"
    elif total_led_button > 0:
        pol_status = "pass"
    else:
        pol_status = "not_applicable"
    pol_display = (
        f"自动识别 {auto_confirmed} ｜ 人工确认 {user_confirmed} ｜ "
        f"极性未知 {unknown_polarity} ｜ 复用待核验 {mux_unverified}"
    )

    compiler_name = syn.get("compiler")
    compiler_checked = bool(syn.get("compiler_checked"))
    if compiler_name in ("gcc", "clang"):
        compiler_args = f"{compiler_name} -fsyntax-only -Wall"
    elif compiler_name == "sdcc":
        compiler_args = "sdcc -c"
    else:
        compiler_args = None
    if syntax_res is None:
        c_status = "not_executed"
        c_display = "未执行 C 语法检查"
    elif not syn.get("ok"):
        c_status = "fail"
        c_display = f"{compiler_args or '静态检查'} 未通过"
    elif compiler_checked:
        c_status = "pass"
        c_display = f"宿主编译器实测通过（{compiler_args}）"
    else:
        c_status = "static_only"
        c_display = "仅静态括号/注释检查（未检测到 C 编译器）"

    hal_norm = (hal_target or "generic").strip().lower()
    if hal_norm == "stm32":
        sdk_display = "已生成 hal/stm32_hal.c 适配骨架，未执行 arm-none-eabi-gcc 目标 SDK 编译与链接"
        mode_label = "stm32_hal_skeleton"
        mode_note = "已导出物理分离的 pinbridge_hal.h 与 hal/stm32_hal.c 适配层；需接入 STM32 HAL 工程并完成目标工具链编译。"
    elif hal_norm == "stc51":
        sdk_display = "已生成 hal/stc51_hal.c（兼容 SDCC 4.5.0 C89/8051），未执行实物开发板烧录"
        mode_label = "stc51_hal_adapter"
        mode_note = "已导出 pinbridge_hal.h 与 hal/stc51_hal.c（含端口位映射、安全关断极性初始化与软件 I2C 探测桩）；实板烧录与上电仍需人工确认。"
    elif hal_norm == "esp32":
        sdk_display = "已生成 hal/esp32_hal.c 与 hal/CMakeLists.txt.esp32.example 适配骨架，未执行 ESP-IDF 目标工具链编译与链接"
        mode_label = "esp32_hal_skeleton"
        mode_note = "已导出 pinbridge_hal.h、hal/esp32_hal.c 与 hal/CMakeLists.txt.esp32.example（纯输入脚硬禁输出，兼容 ESP-IDF v5 i2c_master.h 条件编译）；需接入 ESP-IDF 工程完成目标工具链编译。"
    elif hal_norm == "ch32":
        sdk_display = "已生成 hal/ch32_hal.c 与 hal/Makefile.ch32.example 适配骨架，未执行 riscv-none-elf-gcc 目标 SDK 编译与链接"
        mode_label = "ch32_hal_skeleton"
        mode_note = "已导出 pinbridge_hal.h、hal/ch32_hal.c 与 hal/Makefile.ch32.example（自动去重端口时钟使能）；需接入 WCH 标准外设库工程完成目标工具链编译。"
    else:
        sdk_display = "未执行目标 MCU SDK 编译与链接"
        mode_label = "generic_stub_template"
        mode_note = "当前为未接入硬件驱动的通用模板（默认返回 PINBRIDGE_ERR_NOT_IMPLEMENTED，仅 -DPINBRIDGE_SIMULATION_ONLY 启用模拟演示）。"

    enabled_stages = list(summary.get("stages") or [])
    skipped_stages: list[dict[str, str]] = []
    if "gpio_and_keys" not in enabled_stages:
        skipped_stages.append({"stage": "gpio_and_keys", "reason": "未检测到可软件控制的 LED/按键引脚（或已全部排除）"})
    for stage, kind in (("i2c_buses", "i2c"), ("spi_devices", "spi")):
        if stage not in enabled_stages:
            skipped = summary.get(f"skipped_{kind}_buses") or []
            reason = f"未识别到 {kind.upper()} 总线"
            if skipped:
                reason = f"已按用户排除规则跳过全部 {kind.upper()} 总线探测"
                if not all(b["excluded_nets"] for b in skipped):
                    reason = "；".join(b["reason_zh"] for b in skipped)
            skipped_stages.append({"stage": stage, "reason": reason})

    if unknown_led_nets:
        mode_note += f" 其中 {len(unknown_led_nets)} 个 LED 引脚极性未知，已跳过主动输出驱动并列为待人工确认。"
    if excluded_bringup_nets:
        mode_note += f" 已按人工确认排除自检引脚 {len(excluded_bringup_nets)} 个。"

    return {
        "netlist_coverage": {
            "status": netlist_status,
            "matched": matched_count,
            "expected": exp_count,
            "applicable": bool(applicable),
            "display": netlist_display,
            "mcu_designator": mcu_des,
            "mcu_name": mcu_name,
            "missing_count": missing_count,
        },
        "gpio_mapping": {
            "status": gpio_status,
            "checked": g_checked,
            "incomplete": g_incomplete,
            "omitted": g_omitted,
            "errors": g_errors,
            "skipped_unmapped": g_skipped,
            "display": gpio_display,
        },
        "hardware_constraints": facade_function(_evaluate_l4_for_breakdown)(mcu),
        "polarity_and_mux": {
            "status": pol_status,
            "auto_confirmed": auto_confirmed,
            "user_confirmed": user_confirmed,
            "unknown": unknown_polarity,
            "mux_unverified": mux_unverified,
            "total_led_button": total_led_button,
            "applied_overrides": int(ovr.get("applied_count") or 0),
            "excluded_bringup_count": len(excluded_bringup_nets),
            "display": pol_display,
        },
        "c_syntax": {
            "status": c_status,
            "compiler_checked": compiler_checked,
            "compiler": compiler_name,
            "compiler_args": compiler_args,
            "display": c_display,
        },
        "target_sdk_build": {
            "status": "not_executed",
            "hal_target": hal_norm,
            "toolchain": None,
            "display": sdk_display,
        },
        "hardware_validation": {
            "status": "not_executed",
            "display": "未执行实物开发板烧录、上电与实测",
        },
        "bringup_mode_summary": {
            "mode": mode_label,
            "hal_target": hal_norm,
            "enabled_stages": enabled_stages,
            "skipped_stages": skipped_stages,
            "unknown_polarity_skipped": unknown_led_nets,
            "excluded_bringup_pins": excluded_bringup_nets,
            "note_zh": mode_note,
        },
    }
