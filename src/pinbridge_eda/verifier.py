"""引脚网表一致性校验门禁与 C 语法静态/编译器检查器。"""

from __future__ import annotations

import ast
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
_DEFINE_LINE_RE = re.compile(r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?$")
_TAG_RE = re.compile(r"/\*\s*@pinbridge\s+pin=([^\s]+)\s+net=(.+?)\s*\*/")
_GPIO_MASK_SHIFT_RE = re.compile(
    r"^(?:\(\s*(uint64_t|uint32_t|unsigned\s+long\s+long|unsigned\s+long|unsigned\s+int|unsigned)\s*\)\s*)?\(*1\s*([uUlL]{0,3})\)*\s*<<\s*\(*(-?\d+)[uUlL]*\)*$"
)
_GPIO_INT_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|\d+)[uUlL]*$")


_POWER_PREFIX_TOKEN_RE = re.compile(
    r"^(?:A|D|P|IO)?(?:VDD|VCC|VSS|VEE|VBAT|VBUS|VREF|LDO)[A-Z0-9]*$",
    re.IGNORECASE,
)
_MCU_8051_NAME_RE = re.compile(r"(?:STC89|STC90|AT89C5|AT89S5|8051|8052)", re.IGNORECASE)
_PIN_8051_RE = re.compile(r"(?:^|[^A-Z0-9])P([0-3])[._]([0-7])(?:$|[^A-Z0-9])", re.IGNORECASE)


def parse_8051_port_bit(
    pin_name: str,
    *,
    pin_num: str = "",
    mcu_name: str = "",
) -> tuple[str, int] | None:
    """解析 8051 端口位号（如 P1.0 / P2_1），必要时对 STC89/AT89 DIP-40 物理脚号兜底映射。"""
    raw_name = str(pin_name or "").strip().upper()
    m = _PIN_8051_RE.search(raw_name)
    if m:
        return (f"P{m.group(1)}", int(m.group(2)))
    if not _MCU_8051_NAME_RE.search(str(mcu_name or "")):
        return None
    # 若引脚名明确是专用控制/电源/晶振脚则绝不强行映射到 P0-P3
    if re.search(r"(?:^|[^A-Z0-9])(?:EA|RST|ALE|PSEN|XTAL\d*|VCC|GND|VSS|VDD)(?:$|[^A-Z0-9])", raw_name):
        return None
    num_str = str(pin_num or "").strip()
    if not num_str.isdigit():
        return None
    p = int(num_str)
    if 1 <= p <= 8:
        return ("P1", p - 1)
    if 10 <= p <= 17:
        return ("P3", p - 10)
    if 21 <= p <= 28:
        return ("P2", p - 21)
    if 32 <= p <= 39:
        return ("P0", 39 - p)
    return None


def parse_gpio_port_bit(pin_name: str) -> tuple[str, int] | None:
    """从芯片引脚名（如 PA0、PA0-WKUP、BOOT1-PB2、PC13-TAMPER-RTC、PB3(JTDO)、GPIO7、IO34）提取 GPIO 端口与位号。"""
    def _match_token(raw_seg: str) -> tuple[str, int] | None:
        token = raw_seg.strip().upper()
        match = re.fullmatch(r"P([A-K])(\d{1,2})(?:[-_].*)?", token)
        if match:
            bit = int(match.group(2))
            if 0 <= bit <= 31:
                return (f"GPIO{match.group(1)}", bit)
        esp_match = re.fullmatch(r"(?:GPIO|IO)0?(\d{1,2})(?:[-_].*)?", token)
        if esp_match:
            bit = int(esp_match.group(1))
            if 0 <= bit <= 63:
                return ("GPIO", bit)
        return None

    for seg in re.split(r"[/\\,\s()\[\]]+", str(pin_name or "")):
        hit = _match_token(seg)
        if hit is not None:
            return hit
        if "-" in seg:
            sub = [s.strip() for s in seg.split("-") if s.strip()]
            if sub and not _POWER_PREFIX_TOKEN_RE.match(sub[0]):
                for sub_seg in sub:
                    sub_hit = _match_token(sub_seg)
                    if sub_hit is not None:
                        return sub_hit
        elif "_" in seg:
            sub_u = [s.strip() for s in seg.split("_") if s.strip()]
            if sub_u and not _POWER_PREFIX_TOKEN_RE.match(sub_u[0]):
                for sub_seg in sub_u:
                    pa_m = re.fullmatch(r"P([A-K])(\d{1,2})", sub_seg.upper())
                    if pa_m and 0 <= int(pa_m.group(2)) <= 31:
                        return (f"GPIO{pa_m.group(1)}", int(pa_m.group(2)))
    return None


def _ch32_swio(model: str, name: str) -> bool:
    return bool(re.search(r"CH32V00[2-7X](?!\d)", model, re.I)
                and re.search(r"(?<![A-Z0-9])(?:PD1|SWIO)(?![A-Z0-9])", name, re.I))


def _esp_gpio_bit(name: str, *, classic: bool) -> int | None:
    parsed = parse_gpio_port_bit(name)
    if parsed and parsed[0] == "GPIO":
        return parsed[1]
    if not classic:
        return None
    sensor = re.search(r"(?<![A-Z0-9])SENSOR_V([PN])(?![A-Z0-9])", name.upper())
    return (36 if sensor[1] == "P" else 39) if sensor else None


_C_CAST = re.compile(
    r"\(\s*(?:(?:const|volatile)\s+)*"
    r"((?:unsigned|signed)(?:\s+(?:long\s+long|long|short|int|char))?|long(?:\s+long)?|"
    r"short|int|char|bool|[A-Za-z_]\w*(?:_t|TypeDef))"
    r"(?:\s+(?:int|const|volatile))*\s*(?:\*\s*(?:(?:const|volatile)\s*)?)*\)\s*(?=\S)"
)


def _unwrap_c_parens(raw: str) -> str:
    expr = _C_CAST.sub("", str(raw or "")).strip()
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
        # Only a cast of the left operand widens a shift. Casting its result is too late.
        lhs = raw.split("<<", 1)[0]
        cast_type = ""
        for cast in _C_CAST.finditer(lhs):
            after = lhs[cast.end():]
            if after.count("(") <= after.count(")"):
                cast_type = " ".join(cast[1].split())
                break
        suffix = shift_m.group(2).upper()
        shift = int(shift_m.group(3))
        if shift < 0 or shift >= 64:
            return False, None, "GPIO_MASK_WIDTH_OVERFLOW"
        is_unsigned = cast_type.startswith(("uint", "unsigned")) if cast_type else "U" in suffix
        is_64bit = cast_type in {"uint64_t", "unsigned long long"} if cast_type else "LL" in suffix
        if shift == 31 and not is_unsigned:
            return False, None, "GPIO_MASK_WIDTH_OVERFLOW"
        if shift >= 32 and not is_64bit:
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
    "GPIO_Init", "GPIO_WriteBit", "GPIO_SetBits", "GPIO_ResetBits", "GPIO_Write",
    "GPIO_ReadInputDataBit", "GPIO_ReadOutputDataBit",
    "gpio_set_level", "gpio_get_level", "gpio_set_direction", "gpio_reset_pin",
    "gpio_config", "gpio_init", "gpio_set_dir", "gpio_put", "gpio_set_mask", "gpio_clr_mask",
    "nrf_gpio_cfg_output", "nrf_gpio_pin_set", "nrf_gpio_pin_clear", "nrf_gpio_pin_write",
    "RCC_APB2PeriphClockCmd", "pinbridge_enable_gpio_clock",
}
_PIN_SUFFIXES = ("_NUM", "_PACKAGE_PIN", "_GPIO_PORT", "_GPIO_BIT", "_GPIO_MASK")


_HAL_BUILTIN_CONST_RE = re.compile(
    r"^(?:GPIO[A-K]|GPIO_PIN_(?:\d+|ALL)|GPIO_Pin_(?:\d+|All)|GPIO_NUM_\d+|GPIO_MODE_\w+)$",
    re.IGNORECASE,
)


def _build_local_macro_aliases(lines: list[str], inactive: set[int]) -> dict[str, str]:
    """收集活动行内的简单对象式 #define 别名（#define A B），用于防别名绕过检查。"""
    aliases: dict[str, str] = {}
    for n, line in enumerate(lines, 1):
        if n in inactive:
            continue
        m = _DEFINE_LINE_RE.match(line)
        if not m or not m.group(2):
            continue
        name, rhs = m.group(1), m.group(2).strip()
        if not rhs:
            continue
        # 保留标准 HAL 符号常量名（如 #define GPIOA 1、#define GPIO_PIN_4 16），避免误展开导致端口/位号匹配失效。
        if _HAL_BUILTIN_CONST_RE.fullmatch(name) and _GPIO_INT_RE.fullmatch(_unwrap_c_parens(rhs)):
            continue
        aliases[name] = rhs
    return aliases


def _resolve_macro_alias(expr: str, aliases: dict[str, str], max_depth: int = 8) -> str:
    """对标识符表达式执行有限深度（默认 8 层防环）的 #define 别名展开，并剥离外层括号。"""
    cur = str(expr or "").strip()
    seen: set[str] = set()
    for _ in range(max_depth):
        ident = _simple_c_arg(cur)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ident) or ident in seen:
            break
        nxt = aliases.get(ident)
        if not nxt:
            break
        seen.add(ident)
        cur = nxt.strip()
    return _simple_c_arg(cur)


_C_WORD = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b[A-Za-z_]\w*""")
_FUNCTION_DEFINE = re.compile(r"^\s*#\s*define\s+(\w+)\(([\w,\s]*)\)\s*(.+)$")
_Functions = dict[str, tuple[list[str], str]]


def _function_macros(lines: list[str], inactive: set[int]) -> _Functions:
    return {m[1]: (re.findall(r"\w+", m[2]), m[3])
            for n, line in enumerate(lines, 1)
            if n not in inactive and (m := _FUNCTION_DEFINE.match(line))}


def _split_c(text: str, start: int = 0) -> tuple[list[str], int]:
    """Split at top-level commas, stopping just after the matching close delimiter."""
    fields = []
    depth = 0
    for m in _BRINGUP_TOKEN.finditer(text, start):
        token = m[0]
        if not depth and token in ",)}]":
            fields.append(text[start:m.start()].strip())
            start = m.end()
            if token != ",":
                return fields, start
        elif token in ("(", "[", "{"):
            depth += 1
        elif token in (")", "]", "}"):
            depth -= 1
    return fields + [text[start:].strip()], len(text)


def _expand_c(text: str, aliases: dict[str, str], functions: _Functions) -> str:
    """Expand local macros without evaluating C. Bound both recursion and output growth."""
    limit = len(text) + 65536
    for _ in range(16):
        parts = []
        end = growth = 0
        for m in _C_WORD.finditer(text):
            if m.start() < end:
                continue
            name = m[0]
            stop = m.end()
            if name in functions:
                paren = re.compile(r"\s*\(").match(text, stop)
                if not paren:
                    continue
                args, stop = _split_c(text, paren.end())
                params, body = functions[name]
                if not params and args == [""]:
                    args = []
                if len(params) != len(args) or text[stop-1] != ")":
                    continue
                values = dict(zip(params, args))
                if sum(len(values.get(t[0], "")) for t in _C_WORD.finditer(body)) > limit:
                    continue
                replacement = _C_WORD.sub(lambda t: values.get(t[0], t[0]), body)
                replacement = re.sub(r"\s*##\s*", "", replacement)
                # Preserve the invocation line and all subsequent physical line numbers.
                replacement = replacement.replace("\n", " ") + "\n" * text.count("\n", m.start(), stop)
            elif name in aliases:
                replacement = aliases[name]
            else:
                continue
            growth += max(0, len(replacement) - (stop - m.start()))
            if len(text) + growth > limit:
                return text
            parts.extend((text[end:m.start()], replacement))
            end = stop
        if not parts:
            break
        expanded = "".join(parts) + text[end:]
        if expanded == text:
            break
        text = expanded
    return text


def _active_code(lines: list[str], inactive: set[int], aliases: dict[str, str], functions: _Functions) -> list[str]:
    code = "\n".join("" if n in inactive or line.lstrip().startswith("#") else line
                     for n, line in enumerate(lines, 1))
    return _expand_c(code, aliases, functions).split("\n")


_Tables = dict[str, list[dict[str, str]]]
_TABLE_REF = re.compile(r"\b(\w+)\s*(?:\[\s*([^\]]+?)\s*\]\s*(?:\.\s*(\w+))?|\.\s*(\w+))")


def _c_tables(code: str) -> _Tables:
    """Record positional and designated fields separately for each initializer row."""
    structs = {}
    for decl in re.finditer(r"\bstruct\s*(\w*)\s*\{([^{}]*)\}\s*(\w+)", code):
        names = [m[1] for m in re.finditer(r"(\w+)\s*[,;]", decl[2])]
        structs[decl[3]] = names
        if decl[1]:
            structs[decl[1]] = names
    tables = {}
    for init in re.finditer(r"(?:(\w+)\s+)?(\w+)\s*(\[[^\]]*\])?\s*=\s*\{", code):
        typ, name, array = init.groups()
        names = structs.get(name) or structs.get(typ) or {
            "gpio_config_t": ["pin_bit_mask", "mode"],
            "GPIO_InitTypeDef": ["GPIO_Pin", "GPIO_Speed", "GPIO_Mode"],
        }.get(typ, [])
        items, _ = _split_c(code, init.end())
        rows = []
        for item in items if array else [None]:
            if item == "":
                continue
            if item is not None and not item.startswith("{"):
                rows.append({"": item})
                continue
            row = {}
            for j, field in enumerate(items if item is None else _split_c(item, 1)[0]):
                desig = re.match(r"\.\s*(\w+)\s*=\s*(.*)", field, re.S)
                if desig:
                    row[desig[1]] = desig[2]
                elif j < len(names):
                    row[names[j]] = field
            rows.append(row)
        tables[name] = rows
    return tables


def _table_variants(expr: str, tables: _Tables, depth: int = 0) -> Iterator[str]:
    """A constant subscript selects one row. Keep fields with the same index correlated."""
    if tables and depth < 8:
        for m in _TABLE_REF.finditer(expr):
            rows = tables.get(m[1])
            if not rows or not any((m[3] or m[4] or "") in row for row in rows):
                continue
            index = _parse_gpio_bit_literal(m[2] or "0")
            for i in range(len(rows)) if index is None else [index]:
                def replace(ref: re.Match[str]) -> str:
                    other = tables.get(ref[1], [])
                    if ref[2] != m[2] or i >= len(other):
                        return ref[0]
                    return other[i].get(ref[3] or ref[4] or "", ref[0])

                resolved = _TABLE_REF.sub(replace, expr)
                if resolved != expr:
                    yield from _table_variants(resolved, tables, depth + 1)
                else:
                    yield expr
            return
    yield expr


def _config_fields(before: str, var: str, fields: tuple[str, ...]) -> dict[str, str]:
    """Read designated initializers and subsequent assignments up to this exact call."""
    found = {}
    if var.startswith("{"):
        before, var = "cfg = " + var, "cfg"
    if not var.isidentifier():
        return found
    pattern = re.compile(rf"\b{re.escape(var)}\s*(?:(?:\.|->)\s*(\w+)\s*=(?!=)\s*([^;]+)|=\s*\{{)")
    for match in pattern.finditer(before):
        if match[1]:
            if match[1] in fields:
                found[match[1]] = match[2].strip()
        else:
            found.clear()
            for item in _split_c(before, match.end())[0]:
                desig = re.match(r"\.\s*(\w+)\s*=\s*(.*)", item, re.S)
                if desig and desig[1] in fields:
                    found[desig[1]] = desig[2]
    return found


def _esp_bit_mask_matches(
    pin_bit: int,
    mask_expr: str,
    macros: set[str] | None = None,
    bit_macros: dict[str, int] | None = None,
) -> bool:
    """判断 ESP-IDF gpio_config_t.pin_bit_mask 表达式（支持 |、macros、GPIO_NUM_n、*_GPIO_BIT、1ULL<<n、BIT64(n)）是否命中目标 GPIO 位。"""
    normalized = re.sub(r"\bGPIO_NUM_(\d+)\b", r"\1", _unwrap_c_parens(mask_expr), flags=re.I)
    if macros and _simple_c_arg(normalized) in macros:
        return True
    if macros:
        # A shift by the protected pin symbol also selects its bit.
        normalized = _C_WORD.sub(lambda m: str(pin_bit) if m[0] in macros and not m[0].endswith("_MASK")
                                 else m[0], normalized)
    normalized = re.sub(r"\bBIT(?:64)?\s*\(", "(1 << ", normalized, flags=re.I)
    if bit_macros:
        normalized = _C_WORD.sub(lambda m: str(bit_macros.get(m[0], m[0])), normalized)
    value = _mask_value(normalized)
    if value is not None:
        return bool(value & (1 << pin_bit))
    # An unresolved term in an OR must not hide a known mask in another term.
    for part in normalized.split("|"):
        if macros and _simple_c_arg(part) in macros:
            return True
        if (_mask_value(part) or 0) & (1 << pin_bit):
            return True
    return False


def _hal_mask_matches_pin(pin_name: str, port_arg: str, mask_expr: str, macros: set[str]) -> bool:
    """判断 STM32 HAL / WCH SPL 端口+位掩码表达式（支持 | 组合、GPIO_PIN_All / GPIO_Pin_All）是否命中目标引脚。"""
    port_arg = _simple_c_arg(port_arg)
    parts = [_simple_c_arg(p) for p in _unwrap_c_parens(mask_expr).split("|") if p.strip()]
    if any(p in macros for p in parts):
        return True
    port_bit = parse_gpio_port_bit(pin_name)
    if not port_bit or port_arg != port_bit[0]:
        return False
    bit = port_bit[1]
    value = _mask_value(mask_expr)
    if value is not None:
        return bool(value & (1 << bit))
    return any((_mask_value(p) or 0) & (1 << bit) for p in parts)


def _mask_value(expr: str) -> int | None:
    """Integer bit operations only. Do not execute user code or allocate unbounded shifts."""
    raw = _unwrap_c_parens(expr)
    raw = re.sub(r"\bGPIO_PIN_(\d+|ALL)\b", lambda m: "65535" if m[1].upper() == "ALL"
                 else f"(1 << {m[1]})", raw, flags=re.I)
    raw = re.sub(r"\b(0[xX][\da-fA-F]+|\d+)[uUlL]+\b", r"\1", raw)
    if not raw or len(raw) > 512 or re.search(r"[^0-9a-fA-FxX\s~()<>|&^+-]", raw):
        return None

    def integer(node: ast.AST) -> int:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.UnaryOp):
            val = integer(node.operand)
            if isinstance(node.op, ast.Invert):
                return ~val
            if isinstance(node.op, ast.USub):
                return -val
        if isinstance(node, ast.BinOp):
            a, b = integer(node.left), integer(node.right)
            if isinstance(node.op, ast.BitOr):
                return a | b
            if isinstance(node.op, ast.BitAnd):
                return a & b
            if isinstance(node.op, ast.BitXor):
                return a ^ b
            if isinstance(node.op, ast.LShift) and 0 <= b < 64:
                return a << b
            if isinstance(node.op, ast.RShift) and 0 <= b < 64:
                return a >> b
        raise ValueError

    try:
        return integer(ast.parse(" ".join(raw.split()), mode="eval").body)
    except (ValueError, SyntaxError, RecursionError):
        return None


def _eval_8051_mask_expr(expr: str) -> int | None:
    value = _mask_value(expr)
    return None if value is None else value & 0xFF


def _simple_c_arg(expr: str) -> str:
    return _unwrap_c_parens(expr)


def _bringup_calls(lines: list[str]) -> Iterator[tuple[int, int, str, list[str]]]:
    # 字符串作为单个 token，内部的逗号、括号与函数名均不参与调用识别。
    tokens = [(m.group(), n, m.start()) for n, line in enumerate(lines, 1) for m in _BRINGUP_TOKEN.finditer(line)]
    for i, (name, line, column) in enumerate(tokens[:-1]):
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
                    yield line, column, name, args
                    break
            elif token == ";":
                break
            else:
                depth += int(token in "([{") - int(token in ")]}")
                parts.append(token)


def _resolved_calls(lines: list[str], tables: _Tables) -> Iterator[tuple[int, str, list[str]]]:
    layouts = {"HAL_GPIO_Init": ("Pin", "Mode"), "GPIO_Init": ("GPIO_Pin", "GPIO_Mode"),
               "gpio_config": ("pin_bit_mask", "mode")}
    for n, column, fn, args in _bringup_calls(lines):
        if fn in layouts:
            fields = layouts[fn]
            var = _simple_c_arg(args[-1].lstrip("&"))
            before = "\n".join([*lines[:n - 1], lines[n - 1][:column]])
            values = _config_fields(before, var, fields)
            args.extend(values.get(key, f"{var}.{key}") for key in fields)
        for resolved in _table_variants("\0".join(args), tables):
            yield n, fn, [_simple_c_arg(a) for a in resolved.split("\0")]


def _sdk_pin_bit(profile: str, name: str, package: str) -> int | None:
    if profile == "nrf52":
        match = re.search(r"\bP([01])[._](\d{1,2})(?!\d)", name, re.I)
        if match:
            return 32 * int(match[1]) + int(match[2])
    if profile == "rp2040_rp2350":
        gpio = re.search(r"(?<![A-Z0-9])(?:GP|GPIO)(\d+)(?!\d)", name, re.I)
        if gpio:
            return int(gpio[1])
        # QSPI has no ordinary GPIO index. Also reject attempts to use its package number.
        if "QSPI" in name.upper() and package.isdigit():
            return int(package)
    return None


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
    from .l4_pin_constraints import detect_mcu_constraint_profile, is_pin_input_only

    mcu = (topology or {}).get("mcu", topology) or {}
    model = str(mcu.get("name") or "")
    profile = detect_mcu_constraint_profile(model)["profile_id"]
    pins = _all_signal_pins(mcu)
    functions: _Functions = {}
    plan = _build_bringup_bus_plan(pins) if bus_plan is None else bus_plan
    prefixes = {key: {prefix} for key, prefix in _build_pin_ident_map(pins).items()}
    header_aliases: dict[str, str] = {}
    header_raw_aliases: dict[str, str] = {}
    header_bit_macros: dict[str, int] = {}
    if header_text:
        header, tags, _ = _scan_c(header_text)
        inactive = _inactive_lines(header)
        header_raw_aliases = _build_local_macro_aliases(header, inactive)
        functions.update(_function_macros(header, inactive))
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
    known_pin_macros = {
        prefix + suffix
        for names in prefixes.values()
        for prefix in names
        for suffix in (*_PIN_SUFFIXES, "_NET")
    }
    if header_raw_aliases:
        for h_name, h_rhs in header_raw_aliases.items():
            if h_name not in known_pin_macros:
                header_aliases[h_name] = h_rhs
        for h_name, h_rhs in header_raw_aliases.items():
            if h_name.endswith("_GPIO_BIT"):
                bit_lit = _parse_gpio_bit_literal(h_rhs)
                if bit_lit is not None and 0 <= bit_lit < 64:
                    header_bit_macros[h_name] = bit_lit
        for h_name, h_rhs in header_raw_aliases.items():
            if h_name in known_pin_macros or h_name in header_bit_macros:
                continue
            resolved = _resolve_macro_alias(h_rhs, header_raw_aliases)
            if resolved in header_bit_macros:
                header_bit_macros[h_name] = header_bit_macros[resolved]
            else:
                bit_m = re.fullmatch(r"GPIO_NUM_(\d+)", resolved, re.IGNORECASE)
                if bit_m and 0 <= int(bit_m.group(1)) < 64:
                    header_bit_macros[h_name] = int(bit_m.group(1))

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
        input_only = is_pin_input_only(model, pin_name)
        dedicated_forbidden = (pin.get("software_gpio") is False or _ch32_swio(model, pin_name)
                               or (profile == "stc89c52_8051" and bool(re.search(
                                   r"\b(?:EA|RST|ALE|PSEN)\b", pin_name, re.I))))
        if unknown or input_only or dedicated_forbidden or pin.get("exclude_from_bringup") or net in blocked_cs:
            targets.append((pin, macros, unknown, input_only, dedicated_forbidden))

    violations: list[dict[str, Any]] = []

    def report(code: str, line: int, detail: str) -> None:
        violations.append({"code": code, "line": line, "detail": detail})

    lines, _, _ = _scan_c(source_c, hide_literals=False)
    hidden, _, _ = _scan_c(source_c, hide_literals=True)
    inactive = _inactive_lines(lines)
    aliases = dict(header_aliases)
    aliases.update(_build_local_macro_aliases(lines, inactive))
    functions.update(_function_macros(lines, inactive))
    lines = _active_code(lines, inactive, aliases, functions)
    code = "\n".join(lines)
    hidden_code = re.sub(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""", " ", code)
    tables = _c_tables(hidden_code)
    allow_reads = (profile.startswith("esp32_") or profile in {"rp2040_rp2350", "nrf52"}
                   or bool(re.search(r"CH32V00[2-7X]", model, re.I)))
    reported_macros = set()
    for n, clean in enumerate(hidden, 1):
        # SDK calls and table data on these families are evaluated at the drive site.
        if n in inactive or clean.lstrip().startswith("#") or allow_reads:
            continue
        for word in re.findall(r"\w+", clean):
            if word in excluded_macros:
                reported_macros.add(word)
                report("EXCLUDED_PIN_USED", n, f"使用已排除引脚宏 {word}")

    for n, fn, args in _resolved_calls(lines, tables):
        if fn in {"RCC_APB2PeriphClockCmd", "pinbridge_enable_gpio_clock"}:
            continue
        pico = fn in {"gpio_init", "gpio_set_dir", "gpio_put", "gpio_set_mask", "gpio_clr_mask"}
        nrf = fn.startswith("nrf_gpio_")
        if (pico and profile != "rp2040_rp2350") or (nrf and profile != "nrf52"):
            continue
        raw_arg = arg = args[0]
        if nrf:
            mapped = re.fullmatch(r"NRF_GPIO_PIN_MAP\s*\((.*),(.*)\)", arg)
            if mapped:
                port, bit = map(_parse_gpio_bit_literal, mapped.groups())
                if port is not None and bit is not None:
                    arg = str(port * 32 + bit)
        if fn == "pinbridge_i2c_probe":
            bus = arg.strip('"')
            # 未知字符串也会被提取器默认归为 I2C，避免误拦活跃总线的自定义宏。
            inferred = re.search(r"I2C|SCL|SDA", bus, re.I) and _extract_i2c_bus_name(bus) in blocked_names
            if skipped_i2c and (not plan.get("i2c_buses") or bus in blocked_args or inferred):
                report("EXCLUDED_BUS_PROBED", n, f"禁止探测 I2C 总线 {raw_arg}")
            continue
        is_spi = fn == "pinbridge_spi_probe"
        default_cs = arg.startswith("-") and _parse_gpio_bit_literal(_simple_c_arg(arg[1:])) == 1
        blocked_probe = bool(skipped_spi) and (not spi or (default_cs and not allow_default))
        hal = fn.startswith("HAL_GPIO_")
        wch_spl = fn in {
            "GPIO_Init", "GPIO_WriteBit", "GPIO_SetBits", "GPIO_ResetBits", "GPIO_Write",
            "GPIO_ReadInputDataBit", "GPIO_ReadOutputDataBit",
        }
        esp_cfg_fn = fn == "gpio_config"
        esp_gpio_fn = fn in {"gpio_set_level", "gpio_get_level", "gpio_set_direction", "gpio_reset_pin"}
        mode = args[1] if len(args) > 1 else ""
        hal_pin_expr, hal_mode_expr = args[-2:] if fn in {"HAL_GPIO_Init", "GPIO_Init"} else ("", "")
        esp_cfg_mask_expr, esp_cfg_mode_expr = args[-2:] if esp_cfg_fn else ("", "")
        driving = not is_spi and fn not in {
            "pinbridge_gpio_read", "HAL_GPIO_ReadPin", "HAL_GPIO_DeInit",
            "HAL_GPIO_LockPin", "GPIO_ReadInputDataBit", "GPIO_ReadOutputDataBit",
            "gpio_get_level", "gpio_reset_pin",
        }
        if fn == "pinbridge_gpio_init" and (mode.lower() in {"false", "input"} or _parse_gpio_bit_literal(mode) == 0):
            driving = False
        elif fn == "gpio_set_dir" and (mode.lower() in {"gpio_in", "false"} or _parse_gpio_bit_literal(mode) == 0):
            driving = False
        elif fn == "gpio_set_direction":
            mode_up = re.sub(r"\s+", "", mode.upper()).strip("()")
            mode_num = _parse_gpio_bit_literal(mode)
            if mode_up in {"GPIO_MODE_INPUT", "GPIO_MODE_DISABLE"} or mode_num in {0, 1}:
                driving = False
        elif esp_cfg_fn and esp_cfg_mode_expr:
            mode_up = re.sub(r"\s+", "", esp_cfg_mode_expr.upper()).strip("()")
            mode_num = _parse_gpio_bit_literal(esp_cfg_mode_expr)
            if mode_up in {"GPIO_MODE_INPUT", "GPIO_MODE_DISABLE"} or mode_num in {0, 1}:
                driving = False
        elif fn == "HAL_GPIO_Init" and hal_mode_expr and "INPUT" in hal_mode_expr.upper():
            driving = False
        elif fn == "GPIO_Init" and hal_mode_expr:
            hm = hal_mode_expr.upper()
            if hm in {"GPIO_MODE_IN", "GPIO_MODE_IN_FLOATING", "GPIO_MODE_INPUT", "GPIO_MODE_IPU",
                      "GPIO_MODE_IPD", "GPIO_MODE_AIN"}:
                driving = False
        has_excluded_macro_arg = any(
            word in reported_macros for a in args for word in re.findall(r"\w+", a)
        )
        number = _parse_gpio_bit_literal(arg)
        for pin, macros, unknown, input_only, dedicated_forbidden in targets:
            num, net = str(pin.get("pin_num")), str(pin["net"])
            pin_name = str(pin.get("pin_name") or "")
            literal = number is not None and counts[num] == 1 and str(number) == num
            matched = (raw_arg in macros) or (arg in macros) or literal
            if hal or wch_spl:
                if fn == "GPIO_Write":
                    # GPIO_Write(GPIOx, value) 作用整口，按端口全掩码核对
                    mask_candidate = "GPIO_Pin_All"
                elif fn in {"HAL_GPIO_Init", "GPIO_Init"} and hal_pin_expr:
                    mask_candidate = hal_pin_expr
                else:
                    mask_candidate = mode
                if _ch32_swio(model, pin_name):
                    pin_name = "PD1"
                matched |= _hal_mask_matches_pin(pin_name, arg, mask_candidate, macros)
            if pico or nrf:
                sdk_bit = _sdk_pin_bit(profile, pin_name, num)
                labels = set(re.findall(r"\b(?:QSPI_\w+|GP(?:IO)?\d+|P[01]_\d+)\b", pin_name.upper()))
                if nrf:
                    labels.add(pin_name.split("/")[0].upper().replace(".", "_"))
                matched = arg in macros or arg.upper() in labels
                if sdk_bit is not None:
                    if fn in {"gpio_set_mask", "gpio_clr_mask"}:
                        matched |= sdk_bit < 64 and _esp_bit_mask_matches(sdk_bit, arg, macros | labels, header_bit_macros)
                    else:
                        matched |= number == sdk_bit or arg == f"GPIO_NUM_{sdk_bit}"
            if esp_gpio_fn or esp_cfg_fn:
                bit_num = _esp_gpio_bit(pin_name, classic=profile == "esp32_classic")
                symbols = macros | set(re.findall(r"\b(?:SENSOR_V[PN]|(?:GPIO|IO)\d+)\b", pin_name.upper()))
                if esp_cfg_fn:
                    matched = False
                    if bit_num is not None and esp_cfg_mask_expr:
                        matched = _esp_bit_mask_matches(bit_num, esp_cfg_mask_expr, symbols, header_bit_macros)
                else:
                    # ESP-IDF 的数值参数是 GPIO 编号，和封装脚号分开匹配。
                    matched = arg in symbols or (bit_num is not None and (
                        number == bit_num or arg == f"GPIO_NUM_{bit_num}"
                    ))
            if not matched:
                continue
            detail = f"{fn} 操作引脚 {num} ({net})"
            if (pin.get("exclude_from_bringup") and (driving or is_spi or not allow_reads)
                    and not has_excluded_macro_arg):
                report("EXCLUDED_PIN_USED", n, detail)
            if is_spi and net in blocked_cs:
                blocked_probe = True
            if driving and unknown:
                report("UNKNOWN_POLARITY_LED_DRIVEN", n, detail)
            if driving and input_only:
                report("L4_INPUT_ONLY_PIN_OUTPUT", n, detail)
            if driving and dedicated_forbidden and not pin.get("exclude_from_bringup"):
                report("FORBIDDEN_DEDICATED_PIN_DRIVEN", n, detail)
        if is_spi and blocked_probe:
            report("EXCLUDED_BUS_PROBED", n, f"禁止探测 SPI 片选 {raw_arg}")

    # 8051 bit aliases and register tables. Keep the assignment's physical line.
    sfr_targets = []
    for pin, _, unknown, input_only, dedicated in targets:
        name = str(pin.get("pin_name") or "")
        port_bit = parse_8051_port_bit(name, pin_num=str(pin.get("pin_num")), mcu_name=model)
        control = re.search(r"\b(EA|RST|ALE|PSEN)\b", name.upper()) if profile == "stc89c52_8051" else None
        if port_bit or control:
            sfr_targets.append((pin, port_bit or (control[1], None), unknown, input_only, dedicated))
    if sfr_targets:
        sfr_code = hidden_code
        bits = {}
        for decl in re.finditer(r"\bsbit\s+(\w+)\s*=\s*([^;]+);", sfr_code, re.I):
            rhs = _simple_c_arg(decl[2])
            match = re.fullmatch(r"(P[0-3])\s*[\^_]\s*(.+)", rhs, re.I)
            if match and (bit := _parse_gpio_bit_literal(match[2])) is not None:
                bits[decl[1]] = (match[1].upper(), bit)
            elif rhs.upper() in {"EA", "RST", "ALE", "PSEN"}:
                bits[decl[1]] = (rhs.upper(), None)
        assignment = re.compile(
            r"\b(\w+(?:\s*\[[^\]]+\])?(?:\s*\.\s*\w+)?)\s*\)*\s*([|&^]?=)(?!=)\s*([^;]+)"
        )
        for match in assignment.finditer(sfr_code):
            prefix = sfr_code[:match.start()].rstrip()
            if re.search(r"\b(?:sbit|sfr|char|int|volatile)$", prefix, re.I):
                continue
            n = sfr_code.count("\n", 0, match.start()) + 1
            for variant in _table_variants(match[1] + "\0" + match[3], tables):
                lhs, rhs = variant.split("\0")
                lhs = _simple_c_arg(lhs).lstrip("&").strip()
                port, bit = bits.get(lhs, (lhs.upper(), None))
                direct = re.fullmatch(r"(P[0-3])_([0-7])", port)
                if direct:
                    port, bit = direct[1], int(direct[2])
                for pin, (wanted, index), unknown, input_only, dedicated in sfr_targets:
                    if port != wanted or (bit is not None and bit != index):
                        continue
                    if bit is None and index is not None and match[2] != "=":
                        mask = _eval_8051_mask_expr(rhs)
                        if mask is not None and bool(mask & (1 << index)) == (match[2] == "&="):
                            continue
                    detail = f"{lhs} 写入引脚 {pin.get('pin_num')} ({pin.get('net')})"
                    if pin.get("exclude_from_bringup"):
                        report("EXCLUDED_PIN_USED", n, detail)
                    elif dedicated:
                        report("FORBIDDEN_DEDICATED_PIN_DRIVEN", n, detail)
                    if unknown:
                        report("UNKNOWN_POLARITY_LED_DRIVEN", n, detail)
                    if input_only:
                        report("L4_INPUT_ONLY_PIN_OUTPUT", n, detail)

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
    aliases = _build_local_macro_aliases(code_lines, inactive)
    functions = _function_macros(code_lines, inactive)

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
        if mname.endswith(("_GPIO_PORT", "_GPIO_BIT", "_GPIO_MASK")):
            rhs = _expand_c(rhs, aliases, functions)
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
            matched_truth_net = claimed_net
            if claimed_net not in truth_nets:
                escaped_hit = next(
                    (
                        tn for tn in truth_nets
                        if isinstance(tn, str)
                        and ("*/" in tn or "/*" in tn)
                        and tn.replace("*/", "* /").replace("/*", "/ *") == claimed_net
                    ),
                    None,
                )
                if escaped_hit is None:
                    shown_truth = truth_nets[0] if len(truth_nets) == 1 else ", ".join(str(x) for x in truth_nets)
                    errors.append(
                        f"NET_MISMATCH: 第 {line_no} 行引脚 {claimed_pin} 声称网络 '{claimed_net}'，真实网表为 '{shown_truth}'"
                    )
                    continue
                matched_truth_net = escaped_hit

            pair = (claimed_pin, matched_truth_net)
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
                matched_truth = next((t for t in truth_list if t.get("net") == matched_truth_net), None)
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
                elif bit_val is not None and not (0 <= bit_val < 64):
                    errors.append(
                        f"GPIO_MASK_WIDTH_OVERFLOW: 第 {bit_info[0]} 行宏 {bind_prefix}_GPIO_BIT 位号越界（实际 '{bit_info[1].strip()}'）"
                    )
                    gpio_errors += 1
                elif bit_val is not None and mask_val != (1 << bit_val):
                    errors.append(
                        f"GPIO_MASK_MISMATCH: 第 {ln_m} 行宏 {bind_prefix}_GPIO_MASK 预期 1<<{bit_val}，实际 '{raw_mask.strip()}'"
                    )
                    gpio_errors += 1

    # 4b. 拦截孤立/错拼前缀的未绑定 GPIO 派生宏
    orphan_gpio_prefixes = sorted(
        (set(gpio_port_macros) | set(gpio_bit_macros) | set(gpio_mask_macros)) - set(prefix_bindings)
    )
    for orphan_prefix in orphan_gpio_prefixes:
        info = gpio_port_macros.get(orphan_prefix) or gpio_bit_macros.get(orphan_prefix) or gpio_mask_macros.get(orphan_prefix)
        ln = info[0] if info else 1
        errors.append(
            f"UNVERIFIED_GPIO_MACRO: 第 {ln} 行 GPIO 派生宏前缀 {orphan_prefix} 未绑定有效 @pinbridge 物理脚宏"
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


def _find_sdcc_compiler() -> str | None:
    path = shutil.which("sdcc")
    if path:
        return path
    sdcc_win = Path(r"C:\Program Files\SDCC\bin\sdcc.exe")
    if sdcc_win.is_file():
        return str(sdcc_win)
    return None


def _clock_ports(expr: str) -> set[str]:
    """Only positive OR terms count as clock enables (never an AND/negation)."""
    raw = _unwrap_c_parens(expr)
    if not re.fullmatch(r"[\s()\w|]+", raw) or "||" in raw:
        return set()
    return {m[1] for part in re.sub(r"[()]", "", raw).split("|")
            if (m := re.fullmatch(r"RCC_APB2Periph_(GPIO[A-E])", part.strip()))}


def _check_ch32_clocks(lines: list[str], summary: str | None, used: set[str],
                       row_clocks: set[str], errors: list[str]) -> None:
    enabled = set()
    forwards_entry = False
    forwards_clock = False
    for _, _, fn, args in _bringup_calls(lines):
        if fn == "pinbridge_enable_gpio_clock":
            forwards_entry |= re.sub(r"\s+", "", args[0]) == "entry->apb2_clock"
        if fn == "RCC_APB2PeriphClockCmd" and len(args) == 2 and args[1] == "ENABLE":
            enabled.update(_clock_ports(args[0]))
            forwards_clock |= args[0] == "apb2_clock"
    if forwards_entry and forwards_clock:
        enabled.update(row_clocks)
    if summary is not None:
        enabled &= _clock_ports(summary)
    missing = sorted(used - enabled)
    if missing:
        errors.append(f"HAL_CH32_MISSING_PORT_CLOCK: 未使能映射端口时钟 {', '.join(missing)}")


def _check_hal_rows(code: str, target: str, model: str, pins: dict[str, dict[str, Any]],
                    protected: dict[str, str], input_only: dict[str, str],
                    errors: list[str]) -> tuple[set[str], set[str]]:
    """Validate each mapping's package key, port and complete mask, including cast/alias forms."""
    used: set[str] = set()
    row_clocks: set[str] = set()
    fields = {
        "ch32": ("package_pin_num", "port", "pin_mask", "apb2_clock"),
        "stm32": ("package_pin_num", "port", "pin_mask"),
        "esp32": ("package_pin_num", "gpio_num", "can_output"),
        "stc51": ("package_pin_num", "port_id", "bit_mask"),
    }
    if target not in fields:
        return used, row_clocks
    for row in re.finditer(r"\{([^{};]+)\}", code):
        cells, _ = _split_c(row[1])
        if len(cells) < 2:
            continue
        designated = {m[1]: m[2] for cell in cells if (m := re.match(r"\.(\w+)\s*=\s*(.*)", cell, re.S))}
        values = [_simple_c_arg(designated.get(field, cells[i] if i < len(cells) else ""))
                  for i, field in enumerate(fields[target])]
        key, port, mask = values[:3]
        line = code.count("\n", 0, row.start()) + 1
        if key.endswith("_PACKAGE_PIN"):
            key = key.removesuffix("_PACKAGE_PIN") + "_NUM"
        number = _parse_gpio_bit_literal(key)
        if number is not None:
            key = next((k for k, p in pins.items() if str(p["pin_num"]) == str(number)), key)
        pin = pins.get(key)
        if pin is None:
            if re.fullmatch(r"PIN_\w+_NUM", key) or (number is not None and port.startswith("GPIO")):
                errors.append(f"HAL_UNKNOWN_PIN_MACRO: 第 {line} 行映射键 {key} 与网表不一致")
            continue
        if key in protected:
            errors.append(f"HAL_FORBIDDEN_PIN_REF: 第 {line} 行禁止映射{protected[key]}")
        name = str(pin.get("pin_name") or "")
        if target == "esp32":
            expected = _esp_gpio_bit(name, classic=key in input_only)
            bit = _parse_gpio_bit_literal(port.removeprefix("GPIO_NUM_"))
            matches = expected is not None and expected == bit
            if key in input_only and _mask_value(mask) != 0:
                errors.append(f"HAL_ESP32_INPUT_ONLY_OUTPUT_ENABLED: 纯输入脚 {input_only[key]} 的 can_output 必须为 0")
        else:
            expected = parse_gpio_port_bit(name)
            if target == "stc51":
                expected = parse_8051_port_bit(name, pin_num=str(pin["pin_num"]), mcu_name=model)
                port = f"P{_parse_gpio_bit_literal(port)}"
            matches = expected and port == expected[0] and _mask_value(mask) == (1 << expected[1])
            if target == "ch32" and re.fullmatch(r"GPIO[A-E]", port):
                used.add(port)
                if values[3] == f"RCC_APB2Periph_{port}":
                    row_clocks.add(port)
                elif values[3] or "k_ch32_gpio_map" in code:
                    errors.append(f"HAL_CH32_MISSING_PORT_CLOCK: 第 {line} 行 {port} 的时钟映射不匹配")
        if not matches:
            errors.append(f"HAL_PORT_BIT_MISMATCH: 第 {line} 行 {key} 映射为 {port}/{mask}，预期 {expected}")
    return used, row_clocks


_TARGET_TOOLS = {
    "stm32": ("arm-none-eabi-gcc",),
    "ch32": ("riscv-none-elf-gcc", "riscv64-unknown-elf-gcc", "riscv-none-embed-gcc"),
    "esp32": ("xtensa-esp32-elf-gcc", "xtensa-esp32s3-elf-gcc", "riscv32-esp-elf-gcc", "idf.py"),
    "stc51": ("sdcc",),
    "generic": ("sdcc",),
}


def infer_compile_target(mcu_name, hal_target=None):
    if hal_target:
        return hal_target.lower()
    model = str(mcu_name).lower()
    for prefix in ("stm32", "ch32", "esp32"):
        if prefix in model:
            return prefix
    return "stc51" if "stc" in model or "8051" in model else "generic"


def probe_target_cross_compiler(target):
    probed = []
    for name in _TARGET_TOOLS[target]:
        probed.append(name)
        path = shutil.which(name)
        if path:
            return path, probed
    return None, probed


_SDK_HEADER = re.compile(
    r"(?:^|[\s:/\\<'\x22])(?:(?:stm32|ch32|esp_)[\w.-]*|(?:driver|freertos)[/\\][\w./\\-]+|8051)\.h\b", re.I
)


def _missing_sdk(output):
    errors = [line.lower() for line in output.splitlines() if "error" in line.lower()
              or "no such file or directory" in line.lower() or "cannot open source file" in line.lower()]
    return bool(errors) and all(_SDK_HEADER.search(line) and any(
        reason in line for reason in ("no such file or directory", "cannot open source file", "file not found")
    ) for line in errors)


def run_target_cross_compile(target, source, *, requested=True, include_dirs=()):
    result = dict(requested=requested, target=target, status="skipped", compiler=None, probed=[],
                  message="未请求目标编译" if not requested else "无待编译源文件")
    if not requested or source is None:
        return result
    compiler, probed = probe_target_cross_compiler(target)
    result.update(compiler=compiler, probed=probed)
    limited = "仅完成宿主/静态校验，未完成目标芯片交叉编译"
    if not compiler:
        return dict(result, status="toolchain_missing", message="缺少目标工具链，" + limited)
    if probed[-1] == "idf.py":
        return dict(result, status="sdk_headers_missing", message="仅发现 idf.py，缺少 IDF 工程环境，" + limited)
    with tempfile.TemporaryDirectory() as tmp:
        obj = "target.rel" if probed[-1] == "sdcc" else "target.o"
        defines = ["-DPINBRIDGE_HAL_STC51"] if target == "stc51" else []
        cmd = [compiler, "-c", *defines, *(f"-I{Path(d).resolve()}" for d in include_dirs),
               str(Path(source).resolve()), "-o", str(Path(tmp) / obj)]
        try:
            proc = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return dict(result, status="compile_failed", message=f"目标编译执行失败 ({type(exc).__name__})")
        if proc.returncode == 0:
            return dict(result, status="compiled", message="目标工具链单文件编译通过，未验证具体型号配置、链接或硬件")
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        if _missing_sdk(output):
            return dict(result, status="sdk_headers_missing", message="缺少 SDK 头文件，" + limited)
        return dict(result, status="compile_failed", message=f"目标编译失败 (code={proc.returncode}): {output.strip()[:1500]}")


def verify_hal_source(
    hal_text: str,
    hal_target: str,
    analysis: dict[str, Any],
    *,
    header_text: str | None = None,
    hal_file_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    hal_header_text: str | None = None,
    target_compile: bool = False,
) -> dict[str, Any]:
    """核验独立 HAL 适配层源码（generic / stm32 / stc51 / esp32 / ch32）的安全门禁与宿主编译。"""
    from .firmware_gen import _all_signal_pins, _build_pin_ident_map
    from .l4_pin_constraints import is_pin_input_only

    target = str(hal_target or "generic").strip().lower()
    errors: list[str] = []
    warnings: list[str] = []
    compiler_checked = False
    compiler_name: str | None = None

    if target not in {"generic", "stm32", "stc51", "esp32", "ch32"}:
        return {
            "ok": False,
            "hal_target": target,
            "errors": [f"HAL_UNKNOWN_TARGET: 不支持的 HAL 目标 '{hal_target}'"],
            "warnings": [],
            "compiler_checked": False,
            "compiler": None,
        }

    # 1. 静态括号与未闭合块注释平衡
    errors.extend(_check_balanced_delimiters(hal_text))

    # 去注释/去字符串视图用于安全检查
    code_lines, _, _ = _scan_c(hal_text, hide_literals=True)
    cleaned_code = "\n".join(code_lines)
    raw_code_lines, _, _ = _scan_c(hal_text, hide_literals=False)

    mcu = (analysis or {}).get("mcu") or {}
    mcu_name = str(mcu.get("name") or "")
    pins = _all_signal_pins(mcu)
    ident_map = _build_pin_ident_map(pins)

    # 2. 检查专用脚与已排除脚绝不得出现在 HAL 映射表或代码宏引用中
    protected_macros: dict[str, str] = {}
    input_only_macros: dict[str, str] = {}
    macro_to_pin: dict[str, dict[str, Any]] = {}
    valid_pin_num_macros: set[str] = set()
    for p in pins:
        pnum = str(p.get("pin_num") or "")
        net = str(p.get("net") or "")
        pname = str(p.get("pin_name") or "")
        prefix = ident_map[(pnum, net)]
        num_macro = f"{prefix}_NUM"
        valid_pin_num_macros.add(num_macro)
        macro_to_pin[num_macro] = p
        is_sw = bool(p["software_gpio"]) if "software_gpio" in p else p.get("role") not in {
            "POWER", "RESET_BOOT", "CLOCK", "SWD", "USB", "RF", "ANALOG"
        }
        if not is_sw or _ch32_swio(mcu_name, pname):
            protected_macros[num_macro] = f"专用硬件脚 {pnum}/{pname} ({net})"
        elif p.get("exclude_from_bringup") is True:
            protected_macros[num_macro] = f"人工排除脚 {pnum}/{pname} ({net})"
        if is_pin_input_only(mcu_name, pname):
            input_only_macros[num_macro] = f"{pnum}/{pname} ({net})"

    # 若提供了 board_pins.h 文本，补充验证被引用宏真实存在
    header_defined_macros: set[str] = set()
    if header_text:
        h_lines, _, _ = _scan_c(header_text)
        h_inactive = _inactive_lines(h_lines)
        for ln, h_line in enumerate(h_lines, 1):
            if ln in h_inactive:
                continue
            dm = _DEFINE_LINE_RE.match(h_line)
            if dm:
                header_defined_macros.add(dm.group(1))

    referenced_pin_macros = set(re.findall(r"\bPIN_[A-Za-z0-9_]+_NUM\b", cleaned_code))
    for ref_m in sorted(referenced_pin_macros):
        if ref_m in protected_macros:
            errors.append(f"HAL_FORBIDDEN_PIN_REF: HAL 源码禁止引用{protected_macros[ref_m]}宏 {ref_m}")
        if header_text and ref_m not in header_defined_macros:
            errors.append(f"HAL_UNDEFINED_PIN_MACRO: HAL 源码引用的宏 {ref_m} 未在 board_pins.h 中定义")
        elif not header_text and pins and ref_m not in valid_pin_num_macros:
            errors.append(f"HAL_UNKNOWN_PIN_MACRO: HAL 源码引用的宏 {ref_m} 与当前网表不一致")

    # 2b. Expand active mapping rows, preserving board pin keys for netlist lookup.
    inactive = _inactive_lines(raw_code_lines)
    aliases = _build_local_macro_aliases(raw_code_lines, inactive)
    functions = _function_macros(raw_code_lines, inactive)
    if header_text:
        aliases = {**_build_local_macro_aliases(h_lines, h_inactive), **aliases}
        functions = {**_function_macros(h_lines, h_inactive), **functions}
    for key in macro_to_pin:
        aliases.pop(key, None)
        aliases.pop(key.removesuffix("_NUM") + "_PACKAGE_PIN", None)
    active = _active_code(raw_code_lines, inactive, aliases, functions)
    active_hidden, _, _ = _scan_c("\n".join(active), hide_literals=True)
    used, row_clocks = _check_hal_rows("\n".join(active_hidden), target, mcu_name, macro_to_pin,
                                       protected_macros, input_only_macros, errors)
    if target == "ch32":
        summary = aliases.get("PINBRIDGE_CH32_USED_APB2_CLOCKS")
        if summary:
            summary = _expand_c(summary, aliases, functions)
        _check_ch32_clocks(active_hidden, summary, used, row_clocks, errors)

    # 3. ESP32 纯输入脚硬拦截核验
    if target == "esp32":
        if "can_output" not in cleaned_code or "PINBRIDGE_ERR_INVALID_PIN" not in cleaned_code:
            errors.append("HAL_ESP32_MISSING_INPUT_ONLY_GUARD: ESP32 HAL 缺少 can_output 纯输入脚输出拦截逻辑")

    # 4. 未实现/未绑定外设诚实返回码核验
    if "PINBRIDGE_ERR_NOT_IMPLEMENTED" not in cleaned_code and "PINBRIDGE_STATUS_UNSUPPORTED" not in cleaned_code:
        errors.append("HAL_MISSING_UNIMPLEMENTED_STATUS: 未对接/未绑定外设分支必须返回 PINBRIDGE_ERR_NOT_IMPLEMENTED 或 PINBRIDGE_STATUS_UNSUPPORTED")

    # 5. 对 generic 与 stc51 在本机有 sdcc 时执行真实 8051 目标编译检查
    if not target_compile and not errors and target in {"generic", "stc51"}:
        sdcc_exe = _find_sdcc_compiler()
        if sdcc_exe is not None:
            can_compile = False
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                src_path: Path | None = None
                inc_dirs: list[Path] = []
                if out_dir is not None:
                    out_p = Path(out_dir)
                    if out_p.is_dir():
                        inc_dirs.append(out_p)
                if hal_file_path is not None and Path(hal_file_path).is_file():
                    src_path = Path(hal_file_path)
                    if src_path.parent.parent not in inc_dirs:
                        inc_dirs.append(src_path.parent.parent)
                if (header_text is not None or hal_header_text is not None):
                    inc_dirs.insert(0, tmp_dir)
                    if header_text is not None:
                        (tmp_dir / "board_pins.h").write_text(header_text, encoding="utf-8")
                    if hal_header_text is not None:
                        (tmp_dir / "pinbridge_hal.h").write_text(hal_header_text, encoding="utf-8")
                    if src_path is None:
                        src_path = tmp_dir / (f"{target}_hal.c" if target == "stc51" else "generic.c")
                        src_path.write_text(hal_text, encoding="utf-8")
                if src_path is not None:
                    has_hal_h = any((d / "pinbridge_hal.h").is_file() for d in inc_dirs)
                    has_bp_h = (target == "generic") or any((d / "board_pins.h").is_file() for d in inc_dirs)
                    can_compile = has_hal_h and has_bp_h
                if can_compile and src_path is not None:
                    cmd = [sdcc_exe, "-c"]
                    if target == "stc51":
                        cmd.append("-DPINBRIDGE_HAL_STC51")
                    for d in inc_dirs:
                        cmd.append(f"-I{d}")
                    cmd.extend([str(src_path), "-o", str(tmp_dir / "hal_check.rel")])
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=20,
                        check=False,
                    )
                    compiler_name = "sdcc"
                    if proc.returncode != 0:
                        out_msg = (proc.stdout + "\n" + proc.stderr).strip()
                        errors.append(f"HAL_SDCC_COMPILE_FAILED: sdcc 编译 {src_path.name} 失败 (code={proc.returncode}): {out_msg}")
                    else:
                        compiler_checked = True
        else:
            warnings.append("本机未检测到 sdcc，已跳过宿主 8051 编译器实测")

    extra = {}
    if target_compile:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "hal.c"
            src.write_text(hal_text, encoding="utf-8")
            for name, text in (("board_pins.h", header_text), ("pinbridge_hal.h", hal_header_text)):
                if text is not None:
                    (root / name).write_text(text, encoding="utf-8")
            dirs = [Path(hal_file_path).parent] if hal_file_path else []
            if out_dir:
                dirs.append(out_dir)
            cross = run_target_cross_compile(target, src, include_dirs=dirs)
            extra["target_compile"] = cross
            status = cross.get("status") if isinstance(cross, dict) else None
            if target in {"generic", "stc51"} and status == "compiled":
                compiler_checked, compiler_name = True, "sdcc"
            if status == "compile_failed":
                errors.append("TARGET_COMPILE_FAILED: " + str(cross.get("message") or "目标编译失败"))
    elif target in {"esp32", "ch32"}:
        warnings.append(f"{target} HAL 未在当前离线校验中执行目标交叉编译器构建")

    return {
        "ok": len(errors) == 0,
        "hal_target": target,
        "errors": errors,
        "warnings": warnings,
        "compiler_checked": compiler_checked,
        **extra,
        "compiler": compiler_name,
    }
