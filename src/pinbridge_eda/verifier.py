"""引脚网表一致性校验门禁与 C 语法静态/编译器检查器。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

_GUARD_IFNDEF_RE = re.compile(r"^\s*#ifndef\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", re.MULTILINE)
_GUARD_DEFINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
_ENDIF_RE = re.compile(r"^\s*#endif\b", re.MULTILINE)
_DEFINE_LINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?$")
_TAG_RE = re.compile(r"/\*\s*@pinbridge\s+pin=([^\s]+)\s+net=(.+?)\s*\*/")
_GPIO_MASK_SHIFT_RE = re.compile(r"^1\s*([uUlL]{0,3})\s*<<\s*(-?\d+)[uUlL]*$")
_GPIO_INT_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|\d+)[uUlL]*$")


def parse_gpio_port_bit(pin_name: str) -> tuple[str, int] | None:
    """从芯片引脚名（如 PA0、PA0/WKUP/ADC0、PB2/BOOT1、GPIO7、GPIO37）提取 GPIO 端口与位号。"""
    for seg in re.split(r"[/\\,\s]+", str(pin_name or "")):
        token = seg.strip().upper()
        match = re.fullmatch(r"P([A-K])(\d{1,2})", token)
        if match:
            bit = int(match.group(2))
            if 0 <= bit <= 31:
                return (f"GPIO{match.group(1)}", bit)
        esp_match = re.fullmatch(r"GPIO(\d{1,2})", token)
        if esp_match:
            bit = int(esp_match.group(1))
            if 0 <= bit <= 63:
                return ("GPIO", bit)
    return None


def _unwrap_c_parens(raw: str) -> str:
    expr = str(raw or "").strip()
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        wrapped = True
        for idx, ch in enumerate(expr):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(expr) - 1:
                    wrapped = False
                    break
        if not wrapped or depth != 0:
            break
        expr = expr[1:-1].strip()
    return expr


def _parse_gpio_bit_literal(raw: str) -> int | None:
    inner = _unwrap_c_parens(raw)
    m = _GPIO_INT_RE.fullmatch(inner)
    if not m:
        return None
    try:
        return int(m.group(1), 0)
    except ValueError:
        return None


def _parse_gpio_mask_expr(raw: str) -> tuple[bool, int | None, str | None]:
    """解析 GPIO 掩码表达式，返回 (width_ok, mask_value, error_code)。"""
    inner = _unwrap_c_parens(raw)
    shift_m = _GPIO_MASK_SHIFT_RE.fullmatch(inner)
    if shift_m:
        suffix = shift_m.group(1).upper()
        shift = int(shift_m.group(2))
        if shift < 0 or shift >= 64:
            return False, None, "GPIO_MASK_WIDTH_OVERFLOW"
        if shift >= 32 and "LL" not in suffix:
            return False, None, "GPIO_MASK_WIDTH_OVERFLOW"
        return True, (1 << shift), None
    int_m = _GPIO_INT_RE.fullmatch(inner)
    if int_m:
        try:
            val = int(int_m.group(1), 0)
        except ValueError:
            return True, None, None
        if val >= (1 << 64):
            return False, None, "GPIO_MASK_WIDTH_OVERFLOW"
        return True, val, None
    return True, None, None


def _logical_lines(text: str) -> Iterator[tuple[int, str]]:
    """先拼接反斜杠续行，行号指向逻辑行的首个物理行。"""
    parts: list[str] = []
    start = 1
    lines = text.replace("\r\n", "\n").split("\n")
    for number, line in enumerate(lines, 1):
        if number < len(lines) and line.endswith("\\"):
            parts.append(line[:-1])
            continue
        parts.append(line)
        yield start, "".join(parts)
        parts.clear()
        start = number + 1


def _scan_c(text: str, *, hide_literals: bool = False) -> tuple[list[str], dict[int, list[re.Match[str]]], int | None]:
    """剥离注释，记录同一逻辑行内的真实标注和未闭合块注释的起始行。"""
    code_lines: list[str] = []
    tags: dict[int, list[re.Match[str]]] = {}
    block_start = None
    for number, line in _logical_lines(text):
        out: list[str] = []
        i = 0
        while i < len(line):
            if block_start is not None or line.startswith("/*", i):
                end = line.find("*/", i if block_start is not None else i + 2)
                out.append(" ")
                if end < 0:
                    block_start = block_start or number
                    break
                if block_start is None:
                    tag = _TAG_RE.fullmatch(line, i, end + 2)
                    if tag:
                        tags.setdefault(number, []).append(tag)
                block_start = None
                i = end + 2
            elif line.startswith("//", i):
                break
            elif line[i] in ('"', "'"):
                start = i
                quote = line[i]
                i += 1
                while i < len(line):
                    ch = line[i]
                    i += 1
                    if ch == "\\":
                        i += 1
                    elif ch == quote:
                        break
                out.append(" " if hide_literals else line[start:i])
            else:
                out.append(line[i])
                i += 1
        # 续行占位，保证条件栈、标注和后续诊断使用同一物理行号。
        code_lines.extend([""] * (number - 1 - len(code_lines)))
        code_lines.append("".join(out))
    return code_lines, tags, block_start


def _normalize_macro_pin_literal(raw: str, is_digit_pin: bool) -> tuple[str, str]:
    """提取宏定义右值并标准化括号、引号及整数后缀，返回 (cleaned_literal, normalized_value)。"""
    literal = str(raw or "").strip()
    unwrapped = literal
    while unwrapped.startswith("(") and unwrapped.endswith(")"):
        inner = unwrapped[1:-1].strip()
        if not inner:
            break
        unwrapped = inner
    if unwrapped.startswith('"') and unwrapped.endswith('"') and len(unwrapped) >= 2:
        value = unwrapped[1:-1]
    else:
        value = re.sub(r"(?<=\d)[uUlL]+$", "", unwrapped) if is_digit_pin else unwrapped
    return literal, value


def _static_condition(expr: str) -> bool | None:
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        expr = expr[1:-1].strip()
    if re.fullmatch(r"(?:0[xX][\da-fA-F]+|\d+)[uUlL]*", expr):
        return bool(re.search(r"[1-9a-fA-F]", expr))
    return None


def _inactive_lines(code_lines: list[str]) -> set[int]:
    """仅排除静态不可达分支，外部宏条件未知时保留可能活动的各分支。"""
    inactive: set[int] = set()
    # 每层保存父分支是否活动、当前条件链是否已有确定命中的分支。
    stack: list[tuple[bool, bool]] = []
    active = True
    for number, line in enumerate(code_lines, 1):
        directive = re.match(r"^\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b(.*)", line)
        if directive:
            op, expr = directive.groups()
            if op in ("if", "ifdef", "ifndef"):
                condition = _static_condition(expr) if op == "if" else None
                stack.append((active, condition is True))
                active = active and condition is not False
            elif stack and op == "endif":
                active, _ = stack.pop()
            elif stack:
                parent, taken = stack[-1]
                condition = True if op == "else" else _static_condition(expr)
                active = parent and not taken and condition is not False
                stack[-1] = (parent, taken or condition is True)
        if not active:
            inactive.add(number)
    return inactive


_BRINGUP_TOKEN = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|<<|\S''')
_BRINGUP_FUNCTIONS = {
    "pinbridge_spi_probe", "pinbridge_i2c_probe", "pinbridge_gpio_init",
    "pinbridge_gpio_read", "pinbridge_gpio_write",
    "HAL_GPIO_WritePin", "HAL_GPIO_ReadPin", "HAL_GPIO_TogglePin",
    "HAL_GPIO_Init", "HAL_GPIO_DeInit", "HAL_GPIO_LockPin",
    "gpio_set_level", "gpio_get_level", "gpio_set_direction", "gpio_reset_pin",
}
_PIN_SUFFIXES = ("_NUM", "_PACKAGE_PIN", "_GPIO_PORT", "_GPIO_BIT", "_GPIO_MASK")


def _extract_hal_init_fields(lines: list[str], call_line: int, init_arg: str) -> tuple[str, str]:
    """在 HAL_GPIO_Init 调用前最近代码块中提取结构体变量 .Pin 与 .Mode 赋值右值。"""
    var_name = _simple_c_arg(init_arg).lstrip("&").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", var_name):
        return "", ""
    pin_rhs = ""
    mode_rhs = ""
    pattern = re.compile(
        rf"\b{re.escape(var_name)}\s*(?:\.|->)\s*(Pin|Mode)\s*=\s*([^;]+)",
    )
    start_idx = max(0, call_line - 21)
    for raw in reversed(lines[start_idx:call_line]):
        for match in pattern.finditer(raw):
            field, rhs = match.group(1), match.group(2).strip()
            if field == "Pin" and not pin_rhs:
                pin_rhs = rhs
            elif field == "Mode" and not mode_rhs:
                mode_rhs = rhs
        if pin_rhs and mode_rhs:
            break
    return pin_rhs, mode_rhs


def _hal_mask_matches_pin(pin_name: str, port_arg: str, mask_expr: str, macros: set[str]) -> bool:
    """判断 STM32 HAL 端口+位掩码表达式（支持 | 组合）是否命中目标引脚。"""
    parts = [_simple_c_arg(p) for p in str(mask_expr or "").split("|") if p.strip()]
    if any(p in macros for p in parts):
        return True
    port_bit = parse_gpio_port_bit(pin_name)
    if not port_bit or port_arg != port_bit[0]:
        return False
    bit = port_bit[1]
    for part in parts:
        if part == f"GPIO_PIN_{bit}":
            return True
        mask = _parse_gpio_mask_expr(part)[1]
        if mask is not None and bool(mask & (1 << bit)):
            return True
    return False


def _simple_c_arg(expr: str) -> str:
    """只消去外层括号及简单类型转换，不对任意 C 表达式求值。"""
    expr = _unwrap_c_parens(expr)
    while match := re.match(r"^\(\s*[A-Za-z_]\w*(?:\s+\w+)*\s*\**\s*\)\s*(?=\S)", expr):
        expr = _unwrap_c_parens(expr[match.end():])
    return expr


def _bringup_calls(lines: list[str]) -> Iterator[tuple[int, str, list[str]]]:
    # 字符串作为单个 token，内部的逗号、括号与函数名均不参与调用识别。
    tokens = [(m.group(), n) for n, line in enumerate(lines, 1) for m in _BRINGUP_TOKEN.finditer(line)]
    for i, (name, line) in enumerate(tokens[:-1]):
        if name not in _BRINGUP_FUNCTIONS or tokens[i + 1][0] != "(":
            continue
        prev = tokens[i - 1][0] if i else ""
        # 带返回类型的函数原型或定义，包含跨行的 static int 等。
        if prev.isidentifier() and prev not in {"return", "else", "do"}:
            continue
        depth = 0
        args: list[str] = []
        parts: list[str] = []
        for j in range(i + 2, len(tokens)):
            token = tokens[j][0]
            if not depth and token in (",", ")"):
                args.append(_simple_c_arg(" ".join(parts)))
                parts.clear()
                if token == ")":
                    yield line, name, args
                    break
            elif token == ";":
                break
            else:
                depth += int(token in "([{") - int(token in ")]}")
                parts.append(token)


def verify_bringup_source_constraints(
    source_c: str,
    topology: dict[str, Any] | None,
    *,
    bus_plan: dict[str, Any] | None = None,
    header_text: str | None = None,
) -> dict[str, Any]:
    """按原图引脚与总线规划检查自检源码中的直接调用及排除宏。"""
    from .firmware_gen import (
        _all_signal_pins, _build_bringup_bus_plan, _build_pin_ident_map,
        _extract_i2c_bus_name, _extract_spi_bus_name, _match_signal_keyword,
        _resolve_led_active_level,
    )
    from .l4_pin_constraints import is_pin_input_only

    mcu = (topology or {}).get("mcu", topology) or {}
    pins = _all_signal_pins(mcu)
    plan = _build_bringup_bus_plan(pins) if bus_plan is None else bus_plan
    prefixes = {key: {prefix} for key, prefix in _build_pin_ident_map(pins).items()}
    if header_text:
        header, tags, _ = _scan_c(header_text)
        inactive = _inactive_lines(header)
        for n, matches in tags.items():
            define = _DEFINE_LINE_RE.match(header[n - 1])
            if n in inactive or not define or not define[2]:
                continue
            macro = define[1]
            prefix = next((macro[:-len(s)] for s in (*_PIN_SUFFIXES, "_NET") if macro.endswith(s)), macro)
            for tag in matches:
                key = (tag[1].strip(), tag[2].strip())
                if key in prefixes:
                    prefixes[key].add(prefix)

    skipped_i2c = plan.get("skipped_i2c_buses", [])
    blocked_names = {b["bus"] for b in skipped_i2c}
    blocked_args = blocked_names | {b["label"] for b in skipped_i2c}
    spi = plan.get("spi_buses", [])
    skipped_spi = plan.get("skipped_spi_buses", [])
    allowed_spi_cs = {net for b in spi for net in b.get("cs_nets", [])}
    skipped_spi_buses = {b["bus"] for b in skipped_spi}
    blocked_cs = {net for b in spi + skipped_spi for net in b.get("excluded_cs_nets", [])}
    allow_default = any(not b["cs_nets"] for b in spi)
    counts = Counter(str(p.get("pin_num")) for p in pins)
    excluded_macros: set[str] = set()
    targets = []
    for pin in pins:
        num, net = str(pin.get("pin_num")), str(pin["net"])
        names = prefixes.get((num, net), set())
        macros = {prefix + suffix for prefix in names for suffix in _PIN_SUFFIXES}
        if pin.get("exclude_from_bringup"):
            excluded_macros.update(macros)
        if _extract_i2c_bus_name(net) in blocked_names and (
            pin.get("role") == "I2C" or re.search(r"I2C|SCL|SDA", net, re.I)
        ):
            blocked_args.add(net)
            blocked_args.update(prefix + "_NET" for prefix in names)
        if pin.get("role") == "SPI" or _match_signal_keyword(
            net, ("SCLK", "SCK", "MOSI", "MISO", "SPI", "NSS", "CS", "CSN")
        ):
            if _extract_spi_bus_name(net) in skipped_spi_buses and net not in allowed_spi_cs:
                blocked_cs.add(net)
            elif (
                skipped_spi
                and _match_signal_keyword(net, ("CS", "NSS", "CSN"))
                and net not in allowed_spi_cs
            ):
                blocked_cs.add(net)
        unknown = pin.get("role") == "LED" and _resolve_led_active_level(pin) is None
        pin_name = str(pin.get("pin_name") or "")
        input_only = is_pin_input_only(str(mcu.get("name") or ""), pin_name)
        if unknown or input_only or pin.get("exclude_from_bringup") or net in blocked_cs:
            targets.append((pin, macros, unknown, input_only))

    violations: list[dict[str, Any]] = []

    def report(code: str, line: int, detail: str) -> None:
        violations.append({"code": code, "line": line, "detail": detail})

    lines, _, _ = _scan_c(source_c, hide_literals=False)
    hidden, _, _ = _scan_c(source_c, hide_literals=True)
    inactive = _inactive_lines(lines)
    for n, clean in enumerate(hidden, 1):
        if n in inactive or clean.lstrip().startswith("#"):
            lines[n - 1] = ""
            continue
        for word in re.findall(r"\w+", clean):
            if word in excluded_macros:
                report("EXCLUDED_PIN_USED", n, f"使用已排除引脚宏 {word}")

    for n, fn, args in _bringup_calls(lines):
        arg = args[0]
        if fn == "pinbridge_i2c_probe":
            bus = arg.strip('"')
            # 未知字符串也会被提取器默认归为 I2C，避免误拦活跃总线的自定义宏。
            inferred = re.search(r"I2C|SCL|SDA", bus, re.I) and _extract_i2c_bus_name(bus) in blocked_names
            if skipped_i2c and (not plan.get("i2c_buses") or bus in blocked_args or inferred):
                report("EXCLUDED_BUS_PROBED", n, f"禁止探测 I2C 总线 {arg}")
            continue
        is_spi = fn == "pinbridge_spi_probe"
        default_cs = arg.startswith("-") and _parse_gpio_bit_literal(_simple_c_arg(arg[1:])) == 1
        blocked_probe = bool(skipped_spi) and (not spi or (default_cs and not allow_default))
        hal = fn.startswith("HAL_GPIO_")
        esp_gpio_fn = fn in {"gpio_set_level", "gpio_get_level", "gpio_set_direction", "gpio_reset_pin"}
        mode = args[1] if len(args) > 1 else ""
        hal_pin_expr, hal_mode_expr = ("", "")
        if fn == "HAL_GPIO_Init":
            hal_pin_expr, hal_mode_expr = _extract_hal_init_fields(lines, n, mode)
        driving = not is_spi and fn not in {
            "pinbridge_gpio_read", "HAL_GPIO_ReadPin", "HAL_GPIO_DeInit",
            "HAL_GPIO_LockPin", "gpio_get_level", "gpio_reset_pin",
        }
        if fn == "pinbridge_gpio_init" and (mode.lower() in {"false", "input"} or _parse_gpio_bit_literal(mode) == 0):
            driving = False
        elif fn == "gpio_set_direction":
            mode_up = re.sub(r"\s+", "", mode.upper()).strip("()")
            mode_num = _parse_gpio_bit_literal(mode)
            if mode_up in {"GPIO_MODE_INPUT", "GPIO_MODE_DISABLE"} or mode_num in {0, 1}:
                driving = False
        elif fn == "HAL_GPIO_Init" and hal_mode_expr and "INPUT" in hal_mode_expr.upper():
            driving = False
        has_excluded_macro_arg = any(
            word in excluded_macros for a in args for word in re.findall(r"\w+", a)
        )
        number = _parse_gpio_bit_literal(arg)
        for pin, macros, unknown, input_only in targets:
            num, net = str(pin.get("pin_num")), str(pin["net"])
            pin_name = str(pin.get("pin_name") or "")
            literal = number is not None and counts[num] == 1 and str(number) == num
            matched = arg in macros or literal
            if hal:
                mask_candidate = hal_pin_expr if fn == "HAL_GPIO_Init" and hal_pin_expr else mode
                matched |= _hal_mask_matches_pin(pin_name, arg, mask_candidate, macros)
            if esp_gpio_fn:
                gpio = re.search(r"\b(?:GPIO|IO)(\d+)\b", pin_name.upper())
                bit_num = gpio[1] if gpio else {"SENSOR_VP": "36", "SENSOR_VN": "39"}.get(pin_name.upper())
                # ESP-IDF 的数值参数是 GPIO 编号，和封装脚号分开匹配。
                matched = arg in macros or (bit_num is not None and (
                    number == int(bit_num) or arg == f"GPIO_NUM_{bit_num}"
                ))
            if not matched:
                continue
            detail = f"{fn} 操作引脚 {num} ({net})"
            if pin.get("exclude_from_bringup") and not has_excluded_macro_arg:
                report("EXCLUDED_PIN_USED", n, detail)
            if is_spi and net in blocked_cs:
                blocked_probe = True
            if driving and unknown:
                report("UNKNOWN_POLARITY_LED_DRIVEN", n, detail)
            if driving and input_only:
                report("L4_INPUT_ONLY_PIN_OUTPUT", n, detail)
        if is_spi and blocked_probe:
            report("EXCLUDED_BUS_PROBED", n, f"禁止探测 SPI 片选 {arg}")

    violations.sort(key=lambda v: v["line"])
    errors = [f"{v['code']}: 第 {v['line']} 行{v['detail']}" for v in violations]
    return {"ok": not errors, "errors": errors, "violations": violations,
            "error_codes": list(dict.fromkeys(v["code"] for v in violations))}


def verify_generated_header(
    header_text: str, mcu_pinmap: dict[str, Any] | None, *, require_gpio_macros: bool = False
) -> dict[str, Any]:
    """反向核验生成的 board_pins.h：校验守护宏、重复宏名以及每条引脚/网络映射与网表真值的一致性。"""
    errors: list[str] = []

    if not mcu_pinmap or not mcu_pinmap.get("pins"):
        return {
            "ok": False,
            "checked_pins": 0,
            "expected_signal_pins": 0,
            "signal_coverage": 0.0,
            "coverage_applicable": False,
            "coverage_display": "缺少主控引脚数据，无可核验信号脚",
            "gpio_mapping": {"checked": 0, "errors": 0, "incomplete": 0, "omitted": 0, "skipped_unmapped": 0},
            "errors": ["缺少主控 MCU 引脚拓扑数据，无法执行一致性校验"],
        }

    code_lines, tags, _ = _scan_c(header_text)
    inactive = _inactive_lines(code_lines)
    for number in inactive:
        code_lines[number - 1] = ""
        tags.pop(number, None)
    cleaned_header = "\n".join(code_lines)

    # 1. 头文件守卫检查（基于去注释文本）
    ifndef_match = _GUARD_IFNDEF_RE.search(cleaned_header)
    if not ifndef_match:
        errors.append("缺少头文件 #ifndef 守卫宏")
    else:
        guard_name = ifndef_match.group(1)
        if not re.search(rf"^\s*#define\s+{re.escape(guard_name)}\b", cleaned_header, re.MULTILINE):
            errors.append(f"头文件守卫宏 {guard_name} 缺少对应的 #define")
    if not _ENDIF_RE.search(cleaned_header):
        errors.append("缺少匹配的 #endif")

    # 2. 建立真实主控引脚真值索引（保留同编号多记录，避免跨页/重复脚号静默覆盖）
    truth_pins_multi: dict[str, list[dict[str, Any]]] = {}
    expected_signal_pins: set[tuple[str, str]] = set()
    for p in mcu_pinmap["pins"]:
        pnum = str(p["pin_num"])
        truth_pins_multi.setdefault(pnum, []).append(p)
        if p.get("net") is not None and p.get("role") != "POWER":
            expected_signal_pins.add((pnum, p["net"]))

    # 3. 基于去注释代码行索引宏，防止块注释内的历史宏触发误报或假绿
    seen_macros: set[str] = set()
    guard_macro = ifndef_match.group(1) if ifndef_match else None
    matched_signal_pins: set[tuple[str, str]] = set()
    num_macros: dict[str, tuple[int, str]] = {}
    package_pins: dict[str, tuple[int, str]] = {}
    gpio_port_macros: dict[str, tuple[int, str]] = {}
    gpio_bit_macros: dict[str, tuple[int, str]] = {}
    gpio_mask_macros: dict[str, tuple[int, str]] = {}
    for line_no, clean_line in enumerate(code_lines, 1):
        m = _DEFINE_LINE_RE.match(clean_line)
        if not m:
            continue
        mname = m.group(1)
        if mname == guard_macro:
            continue
        rhs = m.group(2) or ""
        if mname.endswith("_NUM"):
            num_macros[mname] = (line_no, rhs)
        elif mname.endswith("_PACKAGE_PIN"):
            package_pins[mname] = (line_no, rhs)
        elif mname.endswith("_GPIO_PORT"):
            gpio_port_macros[mname[:-10]] = (line_no, rhs)
        elif mname.endswith("_GPIO_BIT"):
            gpio_bit_macros[mname[:-9]] = (line_no, rhs)
        elif mname.endswith("_GPIO_MASK"):
            gpio_mask_macros[mname[:-10]] = (line_no, rhs)

    verified_package_macros: set[str] = set()
    prefix_bindings: dict[str, dict[str, Any]] = {}
    checked_pins = 0

    for line_no, clean_line in enumerate(code_lines, start=1):
        def_m = _DEFINE_LINE_RE.match(clean_line)
        macro_name = ""
        if def_m:
            macro_name = def_m.group(1)
            if macro_name != guard_macro:
                if macro_name in seen_macros:
                    errors.append(f"第 {line_no} 行重复定义宏 {macro_name}")
                seen_macros.add(macro_name)

        for tag_m in tags.get(line_no, []):
            if not def_m or macro_name == guard_macro or not (def_m[2] or "").strip():
                errors.append(f"ORPHAN_PINBRIDGE: 第 {line_no} 行标注缺少对应宏定义")
                continue
            checked_pins += 1
            claimed_pin = tag_m.group(1).strip()
            claimed_net = tag_m.group(2).strip()

            truth_list = truth_pins_multi.get(claimed_pin)
            if not truth_list:
                errors.append(f"HALLUCINATED_PIN: 第 {line_no} 行引脚 {claimed_pin} 不存在于主控真实引脚列表")
                continue

            truth_nets = [t.get("net") for t in truth_list]
            if claimed_net not in truth_nets:
                shown_truth = truth_nets[0] if len(truth_nets) == 1 else ", ".join(str(x) for x in truth_nets)
                errors.append(
                    f"NET_MISMATCH: 第 {line_no} 行引脚 {claimed_pin} 声称网络 '{claimed_net}'，真实网表为 '{shown_truth}'"
                )
                continue

            pair = (claimed_pin, claimed_net)
            if pair not in expected_signal_pins:
                errors.append(f"POWER_PIN_ANNOTATION: 第 {line_no} 行禁止标注电源脚 {claimed_pin}")
                continue

            values: list[tuple[str, int, str]] = []
            if macro_name.endswith(("_NUM", "_PACKAGE_PIN")):
                values.append((macro_name, line_no, def_m[2] or ""))
            if macro_name.endswith("_NUM"):
                package_name = macro_name[:-4] + "_PACKAGE_PIN"
                if package_name in package_pins:
                    verified_package_macros.add(package_name)
                    values.append((package_name, *package_pins[package_name]))
            elif macro_name.endswith("_PACKAGE_PIN"):
                verified_package_macros.add(macro_name)
                num_name = macro_name[:-12] + "_NUM"
                if num_name in num_macros:
                    values.append((num_name, *num_macros[num_name]))

            if not values:
                errors.append(
                    f"UNBOUND_PINBRIDGE_MACRO: 第 {line_no} 行标注必须绑定 *_NUM 或 *_PACKAGE_PIN 物理脚号宏（当前宏 {macro_name}）"
                )
                continue
            for name, number, raw in values:
                literal, value = _normalize_macro_pin_literal(raw, claimed_pin.isdigit())
                if value != claimed_pin:
                    errors.append(f"MACRO_PIN_MISMATCH: 第 {number} 行宏 {name} 值为 '{literal}'，与标注 pin={claimed_pin} 不符")
                    break
            else:
                matched_signal_pins.add(pair)
                matched_truth = next((t for t in truth_list if t.get("net") == claimed_net), None)
                if matched_truth is not None:
                    bind_prefix = ""
                    if macro_name.endswith("_NUM"):
                        bind_prefix = macro_name[:-4]
                    elif macro_name.endswith("_PACKAGE_PIN"):
                        bind_prefix = macro_name[:-12]
                    if bind_prefix:
                        prefix_bindings[bind_prefix] = matched_truth

    for pkg_name, (pkg_line, pkg_raw) in package_pins.items():
        if pkg_name in verified_package_macros:
            continue
        literal, val = _normalize_macro_pin_literal(pkg_raw, True)
        if not val or val not in truth_pins_multi:
            errors.append(
                f"UNVERIFIED_PACKAGE_PIN: 第 {pkg_line} 行独立封装宏 {pkg_name} 值 '{literal}' 未关联有效 @pinbridge 引脚定义"
            )
        else:
            errors.append(
                f"UNVERIFIED_PACKAGE_PIN: 第 {pkg_line} 行独立封装宏 {pkg_name} 缺少对应的 @pinbridge 或 *_NUM 绑定"
            )

    # 4. 交叉校验同前缀派生 GPIO 宏（PORT / BIT / MASK 与移位位宽安全、专用脚禁定义）
    gpio_checked = 0
    gpio_errors = 0
    gpio_incomplete = 0
    gpio_omitted = 0
    gpio_skipped_unmapped = 0
    has_any_bound_gpio_macro = any(
        gpio_port_macros.get(p) or gpio_bit_macros.get(p) or gpio_mask_macros.get(p)
        for p in prefix_bindings
    )
    for bind_prefix, truth_pin in prefix_bindings.items():
        port_info = gpio_port_macros.get(bind_prefix)
        bit_info = gpio_bit_macros.get(bind_prefix)
        mask_info = gpio_mask_macros.get(bind_prefix)
        fields = (("_GPIO_PORT", port_info), ("_GPIO_BIT", bit_info), ("_GPIO_MASK", mask_info))
        pin_name = str(truth_pin.get("pin_name") or "")
        if truth_pin.get("software_gpio") is False:
            had_err = False
            for suffix, info in fields:
                if info:
                    ln, _ = info
                    errors.append(
                        f"FORBIDDEN_DEDICATED_GPIO_MACRO: 第 {ln} 行专用硬件脚 {pin_name} 禁止定义 GPIO 宏 {bind_prefix}{suffix}"
                    )
                    had_err = True
            if had_err:
                gpio_errors += 1
            continue

        exp = parse_gpio_port_bit(pin_name)
        if exp is not None:
            exp_port, exp_bit = exp
            missing = [suffix for suffix, info in fields if not info]
            if len(missing) == 3:
                gpio_omitted += 1
                if not (require_gpio_macros or has_any_bound_gpio_macro):
                    continue
                detail = "缺失完整 GPIO 派生宏三元组（_GPIO_PORT / _GPIO_BIT / _GPIO_MASK）"
            elif missing:
                detail = f"缺少 {', '.join(missing)}（GPIO 派生宏须成套定义 _GPIO_PORT / _GPIO_BIT / _GPIO_MASK）"
            pin_had_err = bool(missing)
            if missing:
                gpio_incomplete += 1
                errors.append(f"INCOMPLETE_GPIO_MAPPING: {bind_prefix} {detail}")
            if port_info:
                ln, raw_port = port_info
                _, actual_port = _normalize_macro_pin_literal(raw_port, False)
                if actual_port != exp_port:
                    errors.append(
                        f"GPIO_PORT_MISMATCH: 第 {ln} 行宏 {bind_prefix}_GPIO_PORT 预期 '{exp_port}'，实际 '{actual_port}'"
                    )
                    pin_had_err = True
            if bit_info:
                ln, raw_bit = bit_info
                actual_bit = _parse_gpio_bit_literal(raw_bit)
                if actual_bit != exp_bit:
                    errors.append(
                        f"GPIO_BIT_MISMATCH: 第 {ln} 行宏 {bind_prefix}_GPIO_BIT 预期 {exp_bit}，实际 '{raw_bit.strip()}'"
                    )
                    pin_had_err = True
            if mask_info:
                ln, raw_mask = mask_info
                width_ok, mask_val, width_err = _parse_gpio_mask_expr(raw_mask)
                if not width_ok:
                    errors.append(
                        f"{width_err}: 第 {ln} 行宏 {bind_prefix}_GPIO_MASK 移位位宽不安全（预期 1<<{exp_bit}，实际 '{raw_mask.strip()}'）"
                    )
                    pin_had_err = True
                elif mask_val != (1 << exp_bit):
                    errors.append(
                        f"GPIO_MASK_MISMATCH: 第 {ln} 行宏 {bind_prefix}_GPIO_MASK 预期 1<<{exp_bit}，实际 '{raw_mask.strip()}'"
                    )
                    pin_had_err = True
            if pin_had_err:
                gpio_errors += 1
            else:
                gpio_checked += 1
        elif port_info or bit_info or mask_info:
            gpio_skipped_unmapped += 1
            if bit_info and mask_info:
                bit_val = _parse_gpio_bit_literal(bit_info[1])
                ln_m, raw_mask = mask_info
                width_ok, mask_val, width_err = _parse_gpio_mask_expr(raw_mask)
                if not width_ok:
                    errors.append(
                        f"{width_err}: 第 {ln_m} 行宏 {bind_prefix}_GPIO_MASK 移位位宽不安全（实际 '{raw_mask.strip()}'）"
                    )
                    gpio_errors += 1
                elif bit_val is not None and 0 <= bit_val < 64 and mask_val != (1 << bit_val):
                    errors.append(
                        f"GPIO_MASK_MISMATCH: 第 {ln_m} 行宏 {bind_prefix}_GPIO_MASK 预期 1<<{bit_val}，实际 '{raw_mask.strip()}'"
                    )
                    gpio_errors += 1

    if expected_signal_pins and checked_pins == 0:
        errors.append("MISSING_PINBRIDGE_ANNOTATIONS: 未发现任何 @pinbridge 一致性校验标注")

    exp_count = len(expected_signal_pins)
    if exp_count > 0:
        coverage: float | None = round(len(matched_signal_pins) / exp_count, 4)
        coverage_applicable = True
        coverage_display = f"{coverage * 100:.1f}% ({len(matched_signal_pins)}/{exp_count})"
    else:
        coverage = None
        coverage_applicable = False
        coverage_display = "无可核验信号脚 (0/0)"
    if matched_signal_pins != expected_signal_pins:
        missing = [f"{pin}/{net}" for pin, net in sorted(expected_signal_pins - matched_signal_pins)]
        errors.append(f"INCOMPLETE_SIGNAL_COVERAGE: 尚有 {len(missing)} 个已连信号引脚未覆盖: {', '.join(missing[:8])}")

    return {
        "ok": len(errors) == 0,
        "checked_pins": checked_pins,
        "expected_signal_pins": exp_count,
        "signal_coverage": coverage,
        "coverage_applicable": coverage_applicable,
        "coverage_display": coverage_display,
        "gpio_mapping": {
            "checked": gpio_checked,
            "incomplete": gpio_incomplete,
            "omitted": gpio_omitted,
            "errors": gpio_errors,
            "skipped_unmapped": gpio_skipped_unmapped,
        },
        "errors": errors,
    }


def _check_balanced_delimiters(code_text: str) -> list[str]:
    """忽略注释和字符串后检查 () 与 {} 是否配对平衡。"""
    code_lines, _, block_start = _scan_c(code_text, hide_literals=True)
    cleaned = "\n".join(code_lines)
    stack: list[str] = []
    pairs = {")": "(", "}": "{"}
    errors: list[str] = []
    if block_start is not None:
        errors.append(f"第 {block_start} 行存在未闭合的块注释 /*")
    for ch in cleaned:
        if ch in ("(", "{"):
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack[-1] != pairs[ch]:
                errors.append(f"括号或花括号不匹配: 多余的 '{ch}'")
                return errors
            stack.pop()
    if stack:
        errors.append(f"存在未闭合的符号: {''.join(stack)}")
    return errors


def _detect_c_compiler() -> tuple[str, str] | None:
    for name in ("gcc", "clang", "sdcc"):
        path = shutil.which(name)
        if path:
            return name, path
    sdcc_win = Path(r"C:\Program Files\SDCC\bin\sdcc.exe")
    if sdcc_win.is_file():
        return "sdcc", str(sdcc_win)
    return None


def detect_c_compiler_info() -> dict[str, Any]:
    """探测本机可用的 C 编译器并返回结构化状态，供 probe 与环境诊断复用。"""
    detected = _detect_c_compiler()
    if detected is None:
        return {
            "available": False,
            "compiler": None,
            "path": None,
        }
    name, path = detected
    return {
        "available": True,
        "compiler": name,
        "path": path,
    }


def resolve_verification_level(verify_res: dict[str, Any], syntax_res: dict[str, Any]) -> str:
    """结合头文件网表一致性核验与 C 语法/编译检查，返回明确的校验级别枚举。"""
    if not (verify_res.get("ok") and syntax_res.get("ok")):
        return "failed"
    if syntax_res.get("compiler_checked"):
        return "compiled"
    return "static_only"


def check_c_syntax(header_path: str | Path, source_path: str | Path | None = None) -> dict[str, Any]:
    """执行静态括号平衡检查，并在本机存在 C 编译器（gcc/clang/sdcc）时执行真实语法编译核验。"""
    hdr = Path(header_path)
    src = Path(source_path) if source_path else None
    errors: list[str] = []

    hdr_text = hdr.read_text(encoding="utf-8")
    errors.extend(_check_balanced_delimiters(hdr_text))
    if src and src.is_file():
        errors.extend(_check_balanced_delimiters(src.read_text(encoding="utf-8")))
    elif src is not None:
        errors.append(f"找不到源文件: {src}")

    compiler_info = _detect_c_compiler()
    compiler_checked = False
    compiler_name = None
    compiler_output = ""

    if not errors and compiler_info is not None:
        compiler_name, compiler_exe = compiler_info
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            probe = tmp_dir / "_hdr_syntax_probe.c"
            probe.write_text(f'#include "{hdr.name}"\n', encoding="utf-8")
            targets = [src, probe] if src else [probe]
            outputs = []
            for target in targets:
                if compiler_name in ("gcc", "clang"):
                    cmd = [compiler_exe, "-fsyntax-only", "-Wall", f"-I{hdr.parent}", str(target)]
                else:
                    cmd = [compiler_exe, "-c", str(target), f"-I{hdr.parent}", "-o", str(tmp_dir / "check.rel")]
                completed = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=20, check=False,
                )
                output = (completed.stdout + "\n" + completed.stderr).strip()
                if output:
                    outputs.append(output)
                if completed.returncode:
                    errors.append(f"{compiler_name} {target.name} 编译语法校验失败 (code={completed.returncode}): {output}")
            compiler_output = "\n".join(outputs)
            compiler_checked = not errors

    verification_level = "failed" if errors else ("compiled" if compiler_checked else "static_only")
    return {
        "ok": len(errors) == 0,
        "verification_level": verification_level,
        "compiler": compiler_name,
        "compiler_checked": compiler_checked,
        "compiler_output": compiler_output,
        "errors": errors,
    }
