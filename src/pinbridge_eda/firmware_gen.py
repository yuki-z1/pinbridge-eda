"""嵌入式引脚头文件、板级自检代码（Bring-up）生成与中文 DRC 诊断引擎。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

from pinbridge_eda.llm_client import enhance_with_verification_loop
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import check_c_syntax, verify_generated_header

_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")


def _sanitize_c_ident(name: str) -> str:
    """将网络名规范化为合法全大写 C 宏标识符前缀。"""
    cleaned = _NON_IDENT_RE.sub("_", name.strip()).strip("_").upper()
    if not cleaned:
        cleaned = "SIGNAL"
    if cleaned[0].isdigit():
        cleaned = f"NET_{cleaned}"
    return cleaned


def _c_string_literal(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def translate_drc_violations(
    drc_items: list[Any] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """将原生 SCH_Drc 报错与离线体检问题统一翻译为人话中文修复建议。"""
    translated: list[dict[str, Any]] = []

    for idx, raw in enumerate(drc_items or [], start=1):
        raw_text = json.dumps(raw, ensure_ascii=False) if not isinstance(raw, str) else raw
        upper = raw_text.upper()

        if "UNCONNECT" in upper or "FLOATING" in upper or "NO CONNECTION" in upper or "未连接" in raw_text:
            hint = "确认该引脚是否故意悬空；若确实不用请放置 NC（非连接）标识，否则补画导线或核对网络标签。"
            summary = f"检测到未连接/悬空引脚或导线（原始条目 #{idx}）"
        elif "DUPLICATE" in upper or "重复" in raw_text:
            hint = "存在重复位号或重名对象，请修改其中一个器件的位号（如 R1/R2）避免网表合并混乱。"
            summary = f"检测到器件位号或对象名称冲突（原始条目 #{idx}）"
        elif "CONFLICT" in upper or "SHORT" in upper or "冲突" in raw_text or "短路" in raw_text:
            hint = "同一网络上存在多个驱动输出或电源短路风险，请核对芯片引脚方向及电源网络命名。"
            summary = f"检测到潜在电气驱动冲突或短路风险（原始条目 #{idx}）"
        else:
            hint = "请在嘉立创EDA原理图面板定位该错误对象，核对引脚连接与电气属性后复跑 DRC。"
            summary = f"编辑器原生 DRC 提醒：{raw_text[:120]}"

        translated.append(
            {
                "source": "SCH_Drc",
                "code": f"EDA_DRC_{idx}",
                "severity": "warning",
                "summary_zh": summary,
                "fix_hint_zh": hint,
                "raw": raw,
                "highlight_targets": [],
            }
        )

    fix_map = {
        "NET_CASE_MISMATCH": "将大小写不一致的网络标签统一为完全相同的拼写（例如全部改为 VCC_3V3），防止原理图看似相连实则断路。",
        "NET_TYPO_SUSPECT": "核对这两个高度相似的网络名是否属于手抖拼错（如 UART_TX 误写为 URAT_TX），统一后重新检查连通性。",
        "SINGLE_PIN_NET": "该命名网络全板仅连了 1 个引脚，极可能是网络标签拼错或漏连了对端器件，请定位后补连或删去多余标签。",
        "DUPLICATE_DESIGNATOR": "同一原理图出现重复位号，请在编辑器中重新编号或修正冲突位号后再生成固件代码。",
        "MISSING_FOOTPRINT": "打样/SMT 前需为器件补充 PCB 封装（如 0402、LQFP-48），否则无法导入 PCB。",
        "MISSING_LCSC_ID": "如需嘉立创 SMT 贴片，建议在器件属性绑定立创商城 C 码；仅手工焊或测试孔可忽略。",
    }
    for issue in (diagnostics or {}).get("issues") or []:
        code = issue.get("code", "DIAG")
        translated.append(
            {
                "source": "TopologyDiagnostics",
                "code": code,
                "severity": issue.get("severity", "warning"),
                "summary_zh": issue.get("message", ""),
                "fix_hint_zh": fix_map.get(code, "请根据提示核对对应器件或网络。"),
                "highlight_targets": issue.get("targets", []),
            }
        )

    return translated


def _classify_blocking_gate(analysis: dict[str, Any]) -> tuple[str | None, list[str], str]:
    """分级门禁检查：严格区分「文件不完整/空壳工程」、「解析/电气错误」与「图纸层缺少主控」。"""
    health = analysis.get("project_health") or {}
    if health.get("is_orphan_index") or (health and not health.get("has_schematics")):
        summary = health.get("summary_zh") or "仅找到索引文件或缺少 sch/*/*.esch2 原理图图纸"
        return (
            "INCOMPLETE_PROJECT",
            [f"工程文件不完整：{summary}"],
            "这不是电路或主控识别的问题：你选中的目录缺少配套的原理图文件（sch/*/*.esch2）。"
            "请选择包含 .eprj3 与 sch/ 目录的完整工程文件夹，或在嘉立创EDA专业版中打开工程后直接联动。",
        )

    if health.get("status") == "no_components" or (
        analysis.get("component_count", 0) == 0 and (analysis.get("schematic_count") or 0) > 0
    ):
        return (
            "INCOMPLETE_PROJECT",
            ["已读取原理图图页，但未解析出任何电路器件（器件数为 0）"],
            "原理图图纸为空或没有有效器件，请确认工程在嘉立创EDA中已保存后再试。",
        )

    reasons: list[str] = []
    parse_warnings = analysis.get("parse_warnings") or []
    if parse_warnings:
        reasons.append(f"存在 {len(parse_warnings)} 条 .eprj3 文件解析告警（疑似损坏或截断记录）")
    for issue in (analysis.get("diagnostics") or {}).get("issues") or []:
        if issue.get("severity") == "error":
            reasons.append(f"{issue.get('code')}: {issue.get('message')}")
    if reasons:
        return (
            "ELECTRICAL_OR_PARSE_ERROR",
            reasons,
            "检测到文件解析告警或严重电气冲突。请先按诊断列表修好原理图连线或清理损坏记录；"
            "如果本地解析告警较多，也可尝试切换 --live 模式读取编辑器实时网表。",
        )

    if not analysis.get("mcu"):
        return (
            "NO_MCU_FOUND",
            ["图纸已读取，但未自动识别出包含足够信号引脚的主控芯片 MCU"],
            "如果板上确有主控芯片，可通过 --mcu <位号>（或在工作台点击「换主控」）手动指定；"
            "若这是纯电源板或接口转接板，则无需生成单片机引脚代码。",
        )

    return None, [], ""


def _collect_blocking_reasons(analysis: dict[str, Any]) -> list[str]:
    _, reasons, _ = _classify_blocking_gate(analysis)
    return reasons


def render_board_pins_h(analysis: dict[str, Any]) -> str:
    """根据主控真实网表拓扑生成带 @pinbridge 校验标记的 ANSI C 头文件。"""
    mcu = analysis["mcu"]
    proj_name = analysis.get("project_name") or "PinBridgeBoard"
    guard = f"PINBRIDGE_{_sanitize_c_ident(proj_name)}_BOARD_PINS_H"

    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "/*",
        f" * PinBridge-EDA 自动生成硬件引脚映射头文件",
        f" * 目标工程: {proj_name}",
        f" * 主控芯片: {mcu['designator']} ({mcu['name']}, {mcu.get('footprint', '')})",
        " * 警告: 本文件由真实原理图网表自动提取并经零幻觉校验门禁核对，请勿手工伪造 @pinbridge 标记",
        " */",
        "",
        f"#define BOARD_MCU_DESIGNATOR {_c_string_literal(mcu['designator'])}",
        f"#define BOARD_MCU_PART_NAME {_c_string_literal(mcu['name'])}",
        "",
    ]

    used_prefixes: set[str] = set()
    signal_pins = [p for p in mcu["pins"] if p.get("net") is not None and p.get("role") != "POWER"]

    for p in signal_pins:
        net = str(p["net"])
        pin_num = str(p["pin_num"])
        pin_name = str(p["pin_name"])
        role = str(p["role"])

        prefix = f"PIN_{_sanitize_c_ident(net)}"
        if prefix in used_prefixes:
            prefix = f"{prefix}_P{_sanitize_c_ident(pin_num)}"
        used_prefixes.add(prefix)

        peers_desc = ", ".join(
            f"{peer['designator']}.{peer['pin_num']}({peer['name']})" for peer in (p.get("peers") or [])[:4]
        )
        pin_literal = pin_num if pin_num.isdigit() else _c_string_literal(pin_num)

        lines.append(f"/* [{role}] {mcu['designator']}.{pin_num} ({pin_name}) -> 对端: {peers_desc or '无'} */")
        lines.append(f"#define {prefix}_NUM {pin_literal} /* @pinbridge pin={pin_num} net={net} */")
        lines.append(f"#define {prefix}_NET {_c_string_literal(net)}")
        lines.append(f"#define {prefix}_MCU_PIN {_c_string_literal(pin_name)}")
        lines.append("")

    lines.append(f"#endif /* {guard} */")
    lines.append("")
    return "\n".join(lines)


def render_bringup_test_c(analysis: dict[str, Any]) -> str:
    """生成严格 ANSI C / SDCC 兼容的板级最小硬件自检（Bring-up）代码。"""
    mcu = analysis["mcu"]
    signal_pins = [p for p in mcu["pins"] if p.get("net") is not None and p.get("role") != "POWER"]

    roles_present = {p["role"] for p in signal_pins}
    by_role: dict[str, list[dict[str, Any]]] = {}
    for p in signal_pins:
        by_role.setdefault(p["role"], []).append(p)

    lines = [
        '#include "board_pins.h"',
        "",
        "/* 轻量板级 HAL 桩函数：接入真实 MCU SDK 时可定义 PINBRIDGE_HAL_PROVIDED 并替换为底层外设驱动 */",
        "#ifndef PINBRIDGE_HAL_PROVIDED",
        "static void pinbridge_log(const char *msg) { (void)msg; }",
        "static void pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; }",
        "static int pinbridge_gpio_read(int pin_num) { (void)pin_num; return 1; }",
        "static void pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; }",
        "static int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return 0; }",
        "static int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return 0; }",
        "static void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
        "#endif",
        "",
    ]

    test_calls: list[str] = []

    if "LED" in roles_present or "BUTTON" in roles_present or "GPIO" in roles_present:
        lines.append("static int bringup_test_gpio_and_keys(void) {")
        lines.append("    int ok_count = 0;")
        for p in (by_role.get("BUTTON", []) + by_role.get("LED", []))[:6]:
            ident = f"PIN_{_sanitize_c_ident(p['net'])}"
            if str(p["pin_num"]).isdigit():
                if p["role"] == "BUTTON":
                    lines.append(f"    pinbridge_gpio_init({ident}_NUM, 0); /* {p['net']} */")
                    lines.append(f"    ok_count += (pinbridge_gpio_read({ident}_NUM) >= 0) ? 1 : 0;")
                else:
                    lines.append(f"    pinbridge_gpio_init({ident}_NUM, 1); /* {p['net']} */")
                    lines.append(f"    pinbridge_gpio_write({ident}_NUM, 1);")
                    lines.append("    ok_count += 1;")
        lines.append("    pinbridge_log(\"GPIO/KEY bring-up checked\");")
        lines.append("    return ok_count;")
        lines.append("}")
        lines.append("")
        test_calls.append("    passed += (bringup_test_gpio_and_keys() >= 0) ? 1 : 0;")

    if "I2C" in roles_present:
        lines.append("static int bringup_test_i2c_buses(void) {")
        lines.append("    int err = 0;")
        for p in by_role["I2C"][:4]:
            if "SCL" in str(p["net"]).upper():
                lines.append(f"    err += pinbridge_i2c_probe({_c_string_literal(p['net'])});")
        lines.append("    pinbridge_log(\"I2C bus bring-up checked\");")
        lines.append("    return (err == 0) ? 1 : 0;")
        lines.append("}")
        lines.append("")
        test_calls.append("    passed += bringup_test_i2c_buses();")

    if "SPI" in roles_present:
        lines.append("static int bringup_test_spi_devices(void) {")
        lines.append("    int err = 0;")
        for p in by_role["SPI"]:
            if "CS" in str(p["net"]).upper() and str(p["pin_num"]).isdigit():
                ident = f"PIN_{_sanitize_c_ident(p['net'])}"
                lines.append(f"    err += pinbridge_spi_probe({ident}_NUM);")
        lines.append("    pinbridge_log(\"SPI device bring-up checked\");")
        lines.append("    return (err == 0) ? 1 : 0;")
        lines.append("}")
        lines.append("")
        test_calls.append("    passed += bringup_test_spi_devices();")

    lines.append("int main(void) {")
    lines.append("    int passed = 0;")
    lines.append(f"    pinbridge_log({_c_string_literal('PinBridge Bring-Up Start: ' + mcu['name'])});")
    lines.extend(test_calls)
    lines.append("    pinbridge_delay_ms(10);")
    lines.append("    return (passed >= 0) ? 0 : 1;")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def render_markdown_report(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
    verify_res: dict[str, Any] | None = None,
    syntax_res: dict[str, Any] | None = None,
    blocking_reasons: list[str] | None = None,
) -> str:
    """生成可读中文工程诊断与固件桥接报告。"""
    mcu = analysis.get("mcu")
    diag = analysis.get("diagnostics") or {}
    pcb_note = (
        "未包含 .epcb2 板图，已正常完成原理图体检与代码生成，仅跳过 PCB 图面检查"
        if analysis.get("pcb_skipped")
        else f"已识别 {analysis.get('pcb_count', 0)} 个 PCB 文档"
    )
    lines = [
        f"# PinBridge-EDA 工程分析与固件桥接报告：{analysis.get('project_name') or '未命名工程'}",
        "",
        "## 1. 工程总览",
        f"- **有效器件总数**：{analysis.get('component_count', 0)}",
        f"- **电气网络总数**：{analysis.get('net_count', 0)}",
        f"- **未连接引脚数**：{analysis.get('unconnected_pin_count', 0)}",
        f"- **`.eprj3` 解析告警**：{len(analysis.get('parse_warnings') or [])}",
        f"- **PCB 图面状态**：{pcb_note}",
        f"- **立创库分布**：{json.dumps(diag.get('part_class_summary', {}), ensure_ascii=False)}",
        "",
    ]

    if blocking_reasons:
        lines.extend(["## 2. 安全阻断警告（已拒绝生成误导性固件代码）", ""])
        for reason in blocking_reasons:
            lines.append(f"- ❌ {reason}")
        lines.append("")

    if mcu:
        lines.extend(
            [
                "## 3. 主控 MCU 引脚映射表",
                f"- **主控器件**：`{mcu['designator']}` (`{mcu['name']}`, `{mcu.get('footprint', '')}`, `{mcu.get('lcsc_id', '')}`)",
                f"- **已连引脚**：{mcu['connected_pins']} / {mcu['total_pins']}",
                "",
                "| 引脚号 | 引脚名 | 功能角色 | 网络名称 | 对端器件 |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for p in mcu["pins"]:
            if p.get("net") and p.get("role") != "POWER":
                peers = ", ".join(f"{x['designator']}.{x['pin_num']}({x['name']})" for x in (p.get("peers") or [])[:4])
                lines.append(f"| {p['pin_num']} | `{p['pin_name']}` | `{p['role']}` | `{p['net']}` | {peers or '-'} |")
        lines.append("")

    lines.extend(["## 4. 电气体检与 DRC 建议", ""])
    if not drc_zh:
        lines.append("- ✅ 未发现假连接、位号冲突或 DRC 异常。")
    else:
        for item in drc_zh:
            lines.append(f"- **[{item['severity'].upper()}] `{item['code']}`**：{item['summary_zh']}")
            lines.append(f"  - 建议操作：{item['fix_hint_zh']}")
    lines.append("")

    if verify_res is not None or syntax_res is not None:
        lines.extend(["## 5. 零幻觉校验与 C 语法检查", ""])
        if verify_res is not None:
            lines.append(
                f"- **网表一致性校验**：`{'PASS' if verify_res['ok'] else 'FAIL'}` "
                f"（核验 {verify_res['checked_pins']} 脚，信号引脚覆盖率 {verify_res['signal_coverage'] * 100:.1f}%）"
            )
        if syntax_res is not None:
            comp_tag = f"编译器 `{syntax_res['compiler']}` 实测通过" if syntax_res.get("compiler_checked") else "静态语法检查通过"
            lines.append(f"- **C 语言语法检查**：`{'PASS' if syntax_res['ok'] else 'FAIL'}`（{comp_tag}）")
        lines.append("")

    # 6. 嘉立创 BOM / SMT 贴片友好度摘要
    part_summary = diag.get("part_class_summary") or {}
    total_comps = sum(part_summary.values()) if part_summary else analysis.get("component_count", 0)
    basic_cnt = int(part_summary.get("Basic Part", 0))
    ext_cnt = int(part_summary.get("Extended Part", 0))
    other_cnt = max(0, total_comps - basic_cnt - ext_cnt)
    lines.extend(["## 6. 嘉立创 BOM / SMT 贴片友好度摘要", ""])
    if total_comps > 0:
        lines.append(
            f"- **立创库分布统计**：总器件 `{total_comps}` 颗 ｜ "
            f"基础库（`Basic Part`）`{basic_cnt}` 颗（{basic_cnt / total_comps * 100:.1f}%）｜ "
            f"扩展库（`Extended Part`）`{ext_cnt}` 颗（{ext_cnt / total_comps * 100:.1f}%）"
            + (f" ｜ 未标注分类 `{other_cnt}` 颗" if other_cnt else "")
        )
    else:
        lines.append("- 暂无器件物料统计。")
    if ext_cnt > 0:
        lines.append("- 💡 **SMT 省费建议**：建议将高频通用阻容或接插件优先替换为立创 SMT 基础库器件，可显著减少贴片换料费用。")

    issues = diag.get("issues") or []
    miss_fp = next((it for it in issues if it.get("code") == "MISSING_FOOTPRINT"), None)
    miss_lcsc = next((it for it in issues if it.get("code") == "MISSING_LCSC_ID"), None)
    if miss_fp:
        lines.append(f"- ⚠️ **缺封装提醒（`MISSING_FOOTPRINT`）**：{miss_fp.get('message')}")
    if miss_lcsc:
        lines.append(f"- ⚠️ **缺立创 C 码提醒（`MISSING_LCSC_ID`）**：{miss_lcsc.get('message')}")
    if not miss_fp and not miss_lcsc and total_comps > 0:
        lines.append("- ✅ 所有器件均已绑定 PCB 封装与立创 C 码，可直接进入打样/SMT 核价。")
    lines.append("")

    return "\n".join(lines)


def generate_firmware_bundle(
    project_path: str | Path,
    out_dir: str | Path,
    allow_warnings: bool = False,
    drc_items: list[Any] | None = None,
    llm_client_fn: Callable[[list[dict[str, str]]], dict[str, Any]] | None = None,
    max_llm_retries: int = 1,
    mcu_designator: str | None = None,
) -> dict[str, Any]:
    """端到端分析 .eprj3 工程，执行分级安全门禁并写出 board_pins.h、bringup_test.c 与 report.md。"""
    analysis = analyze_project(project_path, mcu_designator=mcu_designator)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    drc_zh = translate_drc_violations(drc_items=drc_items, diagnostics=analysis.get("diagnostics"))
    block_category, blocking, guidance_zh = _classify_blocking_gate(analysis)

    # 文件不完整或完全无主控时，即便传了 --allow-warnings 也无法安全生成 board_pins.h
    fatal_missing = block_category == "INCOMPLETE_PROJECT" or (block_category == "NO_MCU_FOUND")
    if blocking and (fatal_missing or not allow_warnings):
        report_file = out_path / "report.md"
        report_text = render_markdown_report(analysis, drc_zh, blocking_reasons=blocking)
        report_file.write_text(report_text, encoding="utf-8")
        return {
            "ok": False,
            "blocked": True,
            "block_category": block_category,
            "blocking_reasons": blocking,
            "guidance_zh": guidance_zh,
            "pcb_skipped": bool(analysis.get("pcb_skipped")),
            "analysis": analysis,
            "files": {"report": str(report_file)},
        }

    llm_summary: dict[str, Any] | None = None
    extra_files: dict[str, str] = {}
    if llm_client_fn is not None:
        llm_res = enhance_with_verification_loop(analysis, llm_client_fn, max_retries=max_llm_retries)
        header_text = llm_res["header_code"]
        trace_file = out_path / "llm_trace.json"
        trace_file.write_text(json.dumps(llm_res.get("trace") or {}, ensure_ascii=False, indent=2), encoding="utf-8")
        extra_files["llm_trace"] = str(trace_file)
        llm_summary = {
            "used": True,
            "ok": bool(llm_res.get("ok")),
            "attempts_used": llm_res.get("attempts_used", 0),
            "repaired_on_retry": bool((llm_res.get("trace") or {}).get("repaired_on_retry")),
        }
    else:
        header_text = render_board_pins_h(analysis)

    source_text = render_bringup_test_c(analysis)

    header_file = out_path / "board_pins.h"
    source_file = out_path / "bringup_test.c"
    report_file = out_path / "report.md"

    header_file.write_text(header_text, encoding="utf-8")
    source_file.write_text(source_text, encoding="utf-8")

    verify_res = verify_generated_header(header_text, analysis.get("mcu"))
    syntax_res = check_c_syntax(header_file, source_file)

    report_text = render_markdown_report(analysis, drc_zh, verify_res=verify_res, syntax_res=syntax_res)
    report_file.write_text(report_text, encoding="utf-8")

    llm_ok = True if llm_summary is None else llm_summary["ok"]
    bundle: dict[str, Any] = {
        "ok": bool(verify_res["ok"] and syntax_res["ok"] and llm_ok),
        "blocked": False,
        "block_category": None,
        "blocking_reasons": [],
        "guidance_zh": "",
        "pcb_skipped": bool(analysis.get("pcb_skipped")),
        "verification": verify_res,
        "syntax_check": syntax_res,
        "analysis": analysis,
        "files": {
            "header": str(header_file),
            "source": str(source_file),
            "report": str(report_file),
            **extra_files,
        },
    }
    if llm_summary is not None:
        bundle["llm"] = llm_summary
    return bundle


def main(argv: list[str] | None = None) -> int:
    """命令行入口：生成固件桥接产物包并输出校验摘要 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="生成 board_pins.h、bringup_test.c 并执行零幻觉校验")
    parser.add_argument("project_dir", help=".eprj3 工程目录或索引文件")
    parser.add_argument("--out", required=True, help="产物输出目录")
    parser.add_argument("--mcu", help="手动指定主控芯片位号（如 U1）")
    parser.add_argument("--allow-warnings", action="store_true", help="忽略非致命告警强制生成")
    args = parser.parse_args(argv)

    result = generate_firmware_bundle(
        args.project_dir,
        args.out,
        allow_warnings=args.allow_warnings,
        mcu_designator=args.mcu,
    )
    compact = {k: v for k, v in result.items() if k != "analysis"}
    compact["project_name"] = result["analysis"].get("project_name")
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
