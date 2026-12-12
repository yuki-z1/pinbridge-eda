"""引脚网表一致性校验门禁与 C 语法静态/编译器检查器。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

_GUARD_IFNDEF_RE = re.compile(r"^\s*#ifndef\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", re.MULTILINE)
_GUARD_DEFINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.MULTILINE)
_ENDIF_RE = re.compile(r"^\s*#endif\b", re.MULTILINE)
_DEFINE_LINE_RE = re.compile(r"^\s*#define\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?$")
_TAG_RE = re.compile(r"/\*\s*@pinbridge\s+pin=([^\s]+)\s+net=([^\s*]+)\s*\*/")
_COMMENT_STR_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
)


def verify_generated_header(header_text: str, mcu_pinmap: dict[str, Any] | None) -> dict[str, Any]:
    """反向核验生成的 board_pins.h：校验守护宏、重复宏名以及每条引脚/网络映射与网表真值的一致性。"""
    errors: list[str] = []

    if not mcu_pinmap or not mcu_pinmap.get("pins"):
        return {
            "ok": False,
            "checked_pins": 0,
            "expected_signal_pins": 0,
            "signal_coverage": 0.0,
            "errors": ["缺少主控 MCU 引脚拓扑数据，无法执行一致性校验"],
        }

    # 1. 头文件守卫检查
    ifndef_match = _GUARD_IFNDEF_RE.search(header_text)
    if not ifndef_match:
        errors.append("缺少头文件 #ifndef 守卫宏")
    else:
        guard_name = ifndef_match.group(1)
        if not re.search(rf"^\s*#define\s+{re.escape(guard_name)}\b", header_text, re.MULTILINE):
            errors.append(f"头文件守卫宏 {guard_name} 缺少对应的 #define")
    if not _ENDIF_RE.search(header_text):
        errors.append("缺少匹配的 #endif")

    # 2. 建立真实主控引脚真值索引（保留同编号多记录，避免跨页/重复脚号静默覆盖）
    truth_pins_multi: dict[str, list[dict[str, Any]]] = {}
    expected_signal_pins: set[str] = set()
    for p in mcu_pinmap["pins"]:
        pnum = str(p["pin_num"])
        truth_pins_multi.setdefault(pnum, []).append(p)
        if p.get("net") is not None and p.get("role") != "POWER":
            expected_signal_pins.add(pnum)

    # 3. 逐行检查宏定义重复与 @pinbridge 校验标记
    seen_macros: set[str] = set()
    guard_macro = ifndef_match.group(1) if ifndef_match else None
    matched_signal_pins: set[str] = set()
    checked_pins = 0

    for line_no, line in enumerate(header_text.splitlines(), start=1):
        def_m = _DEFINE_LINE_RE.match(line)
        if def_m:
            macro_name = def_m.group(1)
            if macro_name != guard_macro:
                if macro_name in seen_macros:
                    errors.append(f"第 {line_no} 行重复定义宏 {macro_name}")
                seen_macros.add(macro_name)

        tag_m = _TAG_RE.search(line)
        if tag_m:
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

            # 若同行定义了 *_NUM 或 *_PACKAGE_PIN 宏，则进一步核对宏值是否等于 claimed_pin（兼容 10u/10UL 后缀）
            if def_m and def_m.group(1).endswith(("_NUM", "_PACKAGE_PIN")) and def_m.group(2):
                val_raw = _TAG_RE.sub("", def_m.group(2)).strip().strip('"')
                if claimed_pin.isdigit() and re.fullmatch(r"\d+[uUlL]*", val_raw):
                    val_cmp = re.sub(r"[uUlL]+$", "", val_raw)
                else:
                    val_cmp = val_raw
                if val_cmp != claimed_pin:
                    errors.append(
                        f"MACRO_PIN_MISMATCH: 第 {line_no} 行宏 {def_m.group(1)} 值为 '{val_raw}'，与标注 pin={claimed_pin} 不符"
                    )
                    continue

            if claimed_pin in expected_signal_pins:
                matched_signal_pins.add(claimed_pin)

    if expected_signal_pins and checked_pins == 0:
        errors.append("MISSING_PINBRIDGE_ANNOTATIONS: 未发现任何 @pinbridge 一致性校验标注")

    exp_count = len(expected_signal_pins)
    coverage = round(len(matched_signal_pins) / exp_count, 4) if exp_count > 0 else 1.0
    if exp_count > 0 and coverage < 1.0:
        missing = sorted(expected_signal_pins - matched_signal_pins)
        errors.append(f"INCOMPLETE_SIGNAL_COVERAGE: 尚有 {len(missing)} 个已连信号引脚未覆盖: {', '.join(missing[:8])}")

    return {
        "ok": len(errors) == 0,
        "checked_pins": checked_pins,
        "expected_signal_pins": exp_count,
        "signal_coverage": coverage,
        "errors": errors,
    }


def _check_balanced_delimiters(code_text: str) -> list[str]:
    """忽略注释和字符串后检查 () 与 {} 是否配对平衡。"""
    cleaned = _COMMENT_STR_RE.sub(" ", code_text)
    stack: list[str] = []
    pairs = {")": "(", "}": "{"}
    errors: list[str] = []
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

    compiler_info = _detect_c_compiler()
    compiler_checked = False
    compiler_name = None
    compiler_output = ""

    if not errors and compiler_info is not None:
        compiler_name, compiler_exe = compiler_info
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            target_src = src
            if target_src is None or not target_src.is_file():
                target_src = tmp_dir / "_hdr_syntax_probe.c"
                target_src.write_text(
                    f'#include "{hdr.name}"\nint main(void) {{ return 0; }}\n',
                    encoding="utf-8",
                )
            if compiler_name in ("gcc", "clang"):
                cmd = [compiler_exe, "-fsyntax-only", "-Wall", f"-I{hdr.parent}", str(target_src)]
            else:
                out_rel = tmp_dir / "check.rel"
                cmd = [compiler_exe, "-c", str(target_src), f"-I{hdr.parent}", "-o", str(out_rel)]

            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            compiler_output = (completed.stdout + "\n" + completed.stderr).strip()
            if completed.returncode == 0:
                compiler_checked = True
            else:
                errors.append(f"{compiler_name} 编译语法校验失败 (code={completed.returncode}): {compiler_output}")

    verification_level = "failed" if errors else ("compiled" if compiler_checked else "static_only")
    return {
        "ok": len(errors) == 0,
        "verification_level": verification_level,
        "compiler": compiler_name,
        "compiler_checked": compiler_checked,
        "compiler_output": compiler_output,
        "errors": errors,
    }
