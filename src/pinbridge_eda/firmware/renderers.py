"""渲染引脚头文件、自检 C 源码和诊断报告。"""

from __future__ import annotations

from typing import Any

from ._facade_deps import facade_function, resolve_facade_attr
from .topology_plan import (
    _all_signal_pins,
    _bringup_gpio_targets,
    _build_pin_ident_map,
    _c_comment_text,
    _c_string_literal,
    _is_pin_software_gpio,
    _parse_gpio_port_bit,
    _resolve_led_active_level,
    _sanitize_c_ident,
    build_verification_breakdown,
    summarize_bringup_topology,
)


def render_board_pins_h(analysis: dict[str, Any]) -> str:
    """根据主控真实网表拓扑生成带 @pinbridge 校验标记的 ANSI C 头文件。"""
    c_string = facade_function(_c_string_literal)
    parse_gpio = resolve_facade_attr("_parse_gpio_port_bit", _parse_gpio_port_bit)
    mcu = analysis["mcu"]
    proj_name = analysis.get("project_name") or "PinBridgeBoard"
    guard = f"PINBRIDGE_{facade_function(_sanitize_c_ident)(proj_name)}_BOARD_PINS_H"

    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "/*",
        f" * PinBridge-EDA 自动生成硬件引脚映射头文件",
        f" * 生成来源: 本机按原理图网表提取（非大模型生成）",
        _c_comment_text(f" * 目标工程: {proj_name}"),
        _c_comment_text(f" * 主控芯片: {mcu['designator']} ({mcu['name']}, {mcu.get('footprint', '')})"),
        " * 规范: 封装物理脚号 (*_NUM / *_PACKAGE_PIN) 与 MCU GPIO 端口位号 (*_GPIO_PORT / *_GPIO_BIT / *_GPIO_MASK) 严格分离，严禁将封装脚号直接传给 HAL GPIO 位掩码参数",
        " * 警告: 本文件由真实原理图网表自动提取并经引脚网表一致性门禁核对，请勿手工伪造 @pinbridge 标记",
        " */",
        "",
        f"#define BOARD_MCU_DESIGNATOR {c_string(mcu['designator'])}",
        f"#define BOARD_MCU_PART_NAME {c_string(mcu['name'])}",
        "",
    ]

    all_signal_pins = facade_function(_all_signal_pins)(mcu)
    ident_map = facade_function(_build_pin_ident_map)(all_signal_pins)

    for p in all_signal_pins:
        net = str(p["net"])
        pin_num = str(p["pin_num"])
        pin_name = str(p["pin_name"])
        role = str(p["role"])

        prefix = ident_map[(pin_num, net)]

        peers_desc = ", ".join(
            f"{peer['designator']}.{peer['pin_num']}({peer['name']})" for peer in (p.get("peers") or [])[:4]
        )
        pin_literal = pin_num if pin_num.isdigit() else c_string(pin_num)

        is_sw_gpio = facade_function(_is_pin_software_gpio)(p)
        hw_note = "" if is_sw_gpio else " 【专用硬件脚，禁止软件 GPIO 操作】"
        desc = f"[{role}] {mcu['designator']}.{pin_num} ({pin_name}) -> 对端: {peers_desc or '无'}{hw_note}"
        lines.append(f"/* {_c_comment_text(desc)} */")
        tag = _c_comment_text(f"@pinbridge pin={pin_num} net={net}")
        lines.append(f"#define {prefix}_NUM {pin_literal} /* {tag} */")
        lines.append(f"#define {prefix}_PACKAGE_PIN {pin_literal}")
        if is_sw_gpio:
            gpio_info = parse_gpio(pin_name)
            if gpio_info is not None:
                gpio_port, gpio_bit = gpio_info
                lines.append(f"#define {prefix}_GPIO_PORT {c_string(gpio_port)}")
                lines.append(f"#define {prefix}_GPIO_BIT {gpio_bit}U")
                mask_expr = f"(1ULL << {gpio_bit})" if gpio_bit >= 32 else f"(1U << {gpio_bit})"
                lines.append(f"#define {prefix}_GPIO_MASK {mask_expr}")
        lines.append(f"#define {prefix}_NET {c_string(net)}")
        lines.append(f"#define {prefix}_MCU_PIN {c_string(pin_name)}")
        lines.append("")

    lines.append(f"#endif /* {guard} */")
    lines.append("")
    return "\n".join(lines)


def render_bringup_test_c(analysis: dict[str, Any], *, use_hal_header: bool = False) -> str:
    """生成严格 ANSI C / SDCC 兼容的板级最小硬件自检（Bring-up）代码。"""
    c_string = facade_function(_c_string_literal)
    mcu = analysis["mcu"]
    all_signal_pins = facade_function(_all_signal_pins)(mcu)
    ident_map = facade_function(_build_pin_ident_map)(all_signal_pins)
    summary = facade_function(summarize_bringup_topology)(analysis)

    bringup_pins = [p for p in all_signal_pins if not p.get("exclude_from_bringup")]
    gpio_targets = facade_function(_bringup_gpio_targets)(bringup_pins)
    has_led = any(p.get("role") == "LED" for p in gpio_targets)
    has_button = any(p.get("role") == "BUTTON" for p in gpio_targets)
    manual_target_label = "LED/KEY" if has_led and has_button else (
        "LED" if has_led else "KEY" if has_button else "manual-check stages"
    )

    def comment(text: str) -> str:
        return f"/* {_c_comment_text(text)} */"

    lines = [
        "/* 生成来源: 本机按原理图网表提取（非大模型生成） */",
        '#include "board_pins.h"',
        *(('#include "pinbridge_hal.h"',) if use_hal_header else ()),
        "",
        comment(f"自检范围摘要: {summary['summary_line_zh']}"),
    ]
    if not use_hal_header:
        lines.extend([
            "/*",
            " * HAL 桩状态隔离说明:",
            " * 1) 接入真实 MCU SDK 时，定义 PINBRIDGE_HAL_PROVIDED 并提供以下底层函数;",
            " * 2) 默认未对接真实驱动时，严禁伪报通过，所有桩函数返回 PINBRIDGE_ERR_NOT_IMPLEMENTED (-100);",
            " * 3) 如仅需纯软件模拟演示，请显式传入编译宏 -DPINBRIDGE_SIMULATION_ONLY。",
            " */",
            "#define PINBRIDGE_OK 0",
            "#define PINBRIDGE_TEST_PASS 0",
            "#define PINBRIDGE_TEST_FAIL 1",
            "#define PINBRIDGE_TEST_MANUAL 2",
            "#define PINBRIDGE_TEST_NOT_RUN 3",
            "#define PINBRIDGE_TEST_UNSUPPORTED 4",
            "#define PINBRIDGE_STATUS_MANUAL_CHECK PINBRIDGE_TEST_MANUAL",
            "#define PINBRIDGE_ERR_NACK (-2)",
            "#define PINBRIDGE_ERR_NOT_IMPLEMENTED (-100)",
            "",
            "#ifndef PINBRIDGE_HAL_PROVIDED",
            "#ifdef PINBRIDGE_SIMULATION_ONLY",
            "static void pinbridge_log(const char *msg) { (void)msg; }",
            "static int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_OK; }",
            "static int pinbridge_gpio_read(int pin_num) { (void)pin_num; return 1; }",
            "static int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_OK; }",
            "static int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return PINBRIDGE_OK; }" if summary["i2c_buses"] else "",
            "static int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_OK; }" if summary["spi_buses"] else "",
            "static void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
            "#else",
            "static void pinbridge_log(const char *msg) { (void)msg; }",
            "static int pinbridge_gpio_init(int pin_num, int is_output) { (void)pin_num; (void)is_output; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_gpio_read(int pin_num) { (void)pin_num; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_gpio_write(int pin_num, int level) { (void)pin_num; (void)level; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }",
            "static int pinbridge_i2c_probe(const char *bus_name) { (void)bus_name; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }" if summary["i2c_buses"] else "",
            "static int pinbridge_spi_probe(int cs_pin) { (void)cs_pin; return PINBRIDGE_ERR_NOT_IMPLEMENTED; }" if summary["spi_buses"] else "",
            "static void pinbridge_delay_ms(unsigned int ms) { (void)ms; }",
            "#endif",
            "#endif",
            "",
        ])
    else:
        lines.append("")

    test_calls: list[str] = []

    excluded_pins = [
        f"{p['pin_num']}/{p['net']}"
        for p in all_signal_pins
        if p.get("exclude_from_bringup")
    ]
    if excluded_pins:
        lines.append(comment(f"已按用户确认排除自检引脚: {', '.join(excluded_pins)}"))
        lines.append("")

    for kind in ("i2c", "spi"):
        for skipped in summary[f"skipped_{kind}_buses"]:
            lines.append(comment(f"跳过 {kind.upper()} 总线 {skipped['label']}: {skipped['reason_zh']}"))
    for bus in summary["spi_buses"]:
        if bus["excluded_cs_nets"]:
            lines.append(comment(f"{bus['bus']} 跳过已排除的 SPI 片选: {', '.join(bus['excluded_cs_nets'])}"))

    if gpio_targets:
        lines.append("static int bringup_test_gpio_and_keys(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int failed = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int manual_pending = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for p in gpio_targets:
            net = str(p["net"])
            pin_num = str(p["pin_num"])
            ident = ident_map[(pin_num, net)]
            if p["role"] == "BUTTON":
                lines.append(f"    rc = pinbridge_gpio_init({ident}_NUM, 0); {comment(net)}")
                lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                lines.append("        unsupported += 1;")
                lines.append("    } else if (rc != PINBRIDGE_OK) {")
                lines.append("        failed += 1;")
                lines.append("    } else {")
                lines.append(f"        rc = pinbridge_gpio_read({ident}_NUM);")
                lines.append("        if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                lines.append("            unsupported += 1;")
                lines.append("        } else if (rc < 0) {")
                lines.append("            failed += 1;")
                lines.append("        } else {")
                lines.append("            checked += 1;")
                lines.append("        }")
                lines.append("    }")
            else:
                from ..l4_pin_constraints import is_pin_input_only

                pin_name = str(p.get("pin_name") or "")
                if is_pin_input_only(str(mcu.get("name") or ""), pin_name):
                    lines.append("    " + comment(f"{net} ({pin_name}): input-only pin cannot drive LED output."))
                    lines.append(f"    pinbridge_log({c_string('Input-only pin cannot drive output [MANUAL_CHECK]: ' + net)});")
                    lines.append("    manual_pending += 1;")
                else:
                    active_level = facade_function(_resolve_led_active_level)(p)
                    if active_level is None:
                        lines.append("    " + comment(f"{net}: LED polarity unknown. Confirm schematic before enabling output."))
                        lines.append(f"    pinbridge_log({c_string('LED polarity unknown [MANUAL_CHECK]: ' + net)});")
                        lines.append("    manual_pending += 1;")
                    else:
                        lines.append(f"    rc = pinbridge_gpio_init({ident}_NUM, 1); {comment(net)}")
                        lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                        lines.append("        unsupported += 1;")
                        lines.append("    } else if (rc != PINBRIDGE_OK) {")
                        lines.append("        failed += 1;")
                        lines.append("    } else {")
                        lines.append(f"        rc = pinbridge_gpio_write({ident}_NUM, {active_level});")
                        lines.append("        if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) {")
                        lines.append("            unsupported += 1;")
                        lines.append("        } else if (rc != PINBRIDGE_OK) {")
                        lines.append("            failed += 1;")
                        lines.append("        } else {")
                        lines.append("            checked += 1;")
                        lines.append("        }")
                        lines.append("    }")
        lines.append(f'    pinbridge_log("GPIO/KEY bring-up checked [MANUAL_CHECK: verify {manual_target_label} physically]");')
        lines.append("    if (failed > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    if (checked > 0 || manual_pending > 0) { return PINBRIDGE_STATUS_MANUAL_CHECK; }")
        lines.append("    return PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_gpio_and_keys();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    if summary["i2c_bus_count"] > 0:
        lines.append("static int bringup_test_i2c_buses(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int err = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for bus_info in summary["i2c_buses"]:
            probe_target = bus_info.get("scl") or bus_info.get("sda") or bus_info["bus"]
            bus_label = str(bus_info.get("label") or bus_info["bus"])
            lines.append("    " + comment(bus_label))
            lines.append(f"    rc = pinbridge_i2c_probe({c_string(probe_target)});")
            lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) { unsupported += 1; }")
            lines.append("    else if (rc == PINBRIDGE_ERR_NACK) {")
            lines.append(f"        pinbridge_log({c_string('I2C probe FAIL [NACK]: ' + bus_label)});")
            lines.append("        err += 1;")
            lines.append("    } else if (rc != PINBRIDGE_OK) {")
            lines.append(f"        pinbridge_log({c_string('I2C probe FAIL [ERR]: ' + bus_label)});")
            lines.append("        err += 1;")
            lines.append("    } else { checked += 1; }")
        lines.append("    pinbridge_log(\"I2C bus bring-up checked\");")
        lines.append("    if (err > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    return (checked > 0) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_i2c_buses();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    if summary["spi_bus_count"] > 0:
        lines.append("static int bringup_test_spi_devices(void) {")
        lines.append("    int checked = 0;")
        lines.append("    int err = 0;")
        lines.append("    int unsupported = 0;")
        lines.append("    int rc = PINBRIDGE_OK;")
        for bus in summary["spi_buses"]:
            targets = []
            for pin_num, net in zip(bus["cs_pin_nums"], bus["cs_nets"]):
                targets.append((f"SPI CS: {net}", ident_map[(pin_num, net)] + "_NUM"))
            if not targets:
                targets.append((f"{bus['bus']} 原图无片选，按总线默认通道触发自检", "-1"))
            for label, target in targets:
                lines.append("    " + comment(label))
                lines.append(f"    rc = pinbridge_spi_probe({target});")
                lines.append("    if (rc == PINBRIDGE_ERR_NOT_IMPLEMENTED) { unsupported += 1; }")
                lines.append("    else if (rc != PINBRIDGE_OK) { err += 1; }")
                lines.append("    else { checked += 1; }")
        lines.append("    pinbridge_log(\"SPI device bring-up checked\");")
        lines.append("    if (err > 0) { return PINBRIDGE_TEST_FAIL; }")
        lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
        lines.append("    return (checked > 0) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_NOT_RUN;")
        lines.append("}")
        lines.append("")
        test_calls.extend([
            "    stage_rc = bringup_test_spi_devices();",
            "    if (stage_rc == PINBRIDGE_TEST_PASS) { passed += 1; }",
            "    else if (stage_rc == PINBRIDGE_STATUS_MANUAL_CHECK) { manual_checks += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_UNSUPPORTED) { unsupported += 1; }",
            "    else if (stage_rc == PINBRIDGE_TEST_FAIL) { failed += 1; }",
        ])

    total_stages = len(test_calls) // 5
    lines.append("int pinbridge_bringup_run(void) {" if use_hal_header else "int main(void) {")
    lines.append("    int passed = 0;")
    lines.append("    int failed = 0;")
    lines.append("    int manual_checks = 0;")
    lines.append("    int unsupported = 0;")
    lines.append("    int stage_rc = PINBRIDGE_TEST_NOT_RUN;")
    lines.append(f"    int total_stages = {total_stages};")
    lines.append("#ifdef PINBRIDGE_SIMULATION_ONLY")
    lines.append(f"    pinbridge_log({c_string('[SIMULATION] PinBridge Bring-Up Demo: ' + mcu['name'])});")
    lines.append("#else")
    lines.append(f"    pinbridge_log({c_string('PinBridge Bring-Up Start: ' + mcu['name'])});")
    lines.append("#endif")
    lines.extend(test_calls)
    lines.append("    pinbridge_log(\"Bring-up summary: check exit code (0=PASS, 1=FAIL, 2=MANUAL, 3=NOT_RUN, 4=UNSUPPORTED)\");")
    lines.append("    if (failed > 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: FAIL (at least one stage failed)\");")
    lines.append("    } else if (unsupported > 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: UNSUPPORTED (HAL driver not implemented)\");")
    lines.append("    } else if (manual_checks > 0) {")
    lines.append(f'        pinbridge_log("Bring-up result: MANUAL (visual/physical confirmation required for {manual_target_label})");')
    lines.append("    } else if (total_stages <= 0) {")
    lines.append("        pinbridge_log(\"Bring-up result: NOT_RUN (no runnable test stage)\");")
    lines.append("    } else if (passed == total_stages) {")
    lines.append("        pinbridge_log(\"Bring-up result: PASS (all runnable stages passed)\");")
    lines.append("    }")
    lines.append("    pinbridge_delay_ms(10);")
    lines.append("    if (total_stages <= 0) { return PINBRIDGE_TEST_NOT_RUN; }")
    lines.append("    if (failed > 0) { return PINBRIDGE_TEST_FAIL; }")
    lines.append("    if (unsupported > 0) { return PINBRIDGE_TEST_UNSUPPORTED; }")
    lines.append("    if (manual_checks > 0) { return PINBRIDGE_TEST_MANUAL; }")
    lines.append("    return (passed == total_stages) ? PINBRIDGE_TEST_PASS : PINBRIDGE_TEST_FAIL;")
    lines.append("}")
    if use_hal_header:
        lines.extend([
            "",
            "#ifndef PINBRIDGE_NO_MAIN",
            "int main(void) {",
            "    return pinbridge_bringup_run();",
            "}",
            "#endif",
        ])
    lines.append("")
    return "\n".join(lines)


def _format_part_class_summary_zh(part_summary: dict[str, Any]) -> str:
    """将立创库分类计数格式化为可读中文描述。"""
    if not part_summary:
        return "暂无统计"
    label_map = {
        "Basic Part": "基础库",
        "Extended Part": "扩展库",
    }
    ordered_keys: list[str] = [k for k in ("Basic Part", "Extended Part") if int(part_summary.get(k) or 0) > 0]
    for k, v in part_summary.items():
        if k not in label_map and int(v or 0) > 0:
            ordered_keys.append(k)
    parts: list[str] = []
    for k in ordered_keys:
        cnt = int(part_summary.get(k) or 0)
        label = label_map.get(k, str(k))
        parts.append(f"{label} {cnt} 个")
    return "、".join(parts) if parts else "暂无统计"


def _layout_report(analysis, layout_check=None, vision_info=None, section_no=None):
    check = layout_check if layout_check is not None else analysis.get("layout_check")
    if check is None and (not analysis.get("has_pcb") or analysis.get("pcb_skipped")):
        return ""
    from ..llm_client import MULTIMODAL_NOT_EXECUTED_NOTICE_ZH, NON_MULTIMODAL_NOTICE_ZH

    heading = f"## {section_no}. PCB 图面排版体检与视觉复核状态" if section_no is not None else "## PCB 图面排版体检与视觉复核状态"
    lines = ["", heading, ""]
    if check and check.get("pcb_skipped"):
        return "\n".join(lines + ["无有效板图，已跳过坐标初筛与视觉复核。", ""])
    if check:
        stats = check.get("stats", {})
        counts = check["issue_counts"]
        lines.extend([
            f"- 器件 {stats.get('components', 0)}，焊盘 {stats.get('pads', 0)}，"
            f"丝印文字 {stats.get('silk_texts', 0)}，丝印线 {stats.get('silk_lines', 0)}",
            f"- 疑似重叠 {counts['overlap']} 项，丝印压盘 {counts['silkscreen_on_pad']} 项",
        ])
        for i, issue in enumerate(check["issues"], 1):
            b = issue["bbox"]
            lines.append(f"- #{i} {issue['side']} {issue['message']} "
                         f"({b['x1']:.2f}, {b['y1']:.2f}) 至 ({b['x2']:.2f}, {b['y2']:.2f}) mil")
        for warning in check.get("warnings", []):
            lines.append(f"- {warning}")
        if check.get("overview_svg"):
            lines.append(f"- 总览 `{check['overview_svg']}`")
        for crop in check.get("crops", []):
            lines.append(f"- 局部 #{crop['index']} `{crop['path']}`")
    vision = vision_info or (check or {}).get("visual_review") or analysis.get("visual_review") or {}
    executed = (check or {}).get("visual_review_executed",
                                 vision.get("visual_review_executed", vision.get("visual_reviewed")))
    if executed is not True:
        if not check:
            if vision.get("supports_vision") is True:
                lines.append("当前模型支持看图，但本次未运行排版初筛，尚未执行 AI 实图视觉复核。"
                             "请用 --pcb-view-dir 生成 SVG 后人工查看。")
            else:
                lines.append("本次未运行排版初筛，未执行 PCB 局部实图视觉复核。请用 --pcb-view-dir 生成 SVG 后人工查看。")
        elif vision.get("supports_vision") is True:
            lines.append(MULTIMODAL_NOT_EXECUTED_NOTICE_ZH)
        else:
            lines.append(NON_MULTIMODAL_NOTICE_ZH)
    return "\n".join(lines + [""])


def render_markdown_report(
    analysis: dict[str, Any],
    drc_zh: list[dict[str, Any]],
    verify_res: dict[str, Any] | None = None,
    syntax_res: dict[str, Any] | None = None,
    blocking_reasons: list[str] | None = None,
    block_category: str | None = None,
    llm_meta: dict[str, Any] | None = None,
    layout_check: dict[str, Any] | None = None,
    vision_info: dict[str, Any] | None = None,
    preserved_previous_files: list[str] | None = None,
    verification_breakdown: dict[str, Any] | None = None,
) -> str:
    """生成可读中文工程诊断与固件桥接报告（章节编号动态连续）。"""
    mcu = analysis.get("mcu")
    diag = analysis.get("diagnostics") or {}
    pcb_cons = analysis.get("pcb_consistency") or {}
    if analysis.get("pcb_skipped"):
        pcb_note = "未包含 .epcb2 板图，已跳过 PCB 图面检查"
        if not blocking_reasons:
            pcb_note = "未包含 .epcb2 板图，已正常完成原理图体检与代码生成，仅跳过 PCB 图面检查"
    elif pcb_cons.get("summary_zh"):
        pcb_note = f"已识别 {analysis.get('pcb_count', 0)} 个 PCB 文档（{pcb_cons['summary_zh']}）"
    else:
        pcb_note = f"已识别 {analysis.get('pcb_count', 0)} 个 PCB 文档"
    section_no = 1
    lines = [
        f"# PinBridge-EDA 工程分析与固件桥接报告：{analysis.get('project_name') or '未命名工程'}",
        "",
        "> **能力边界声明**：本报告中的网表覆盖率与离线 0 报错仅证明产物与当前解析的原理图网表一致，"
        "不替代原生原理图/PCB ERC/DRC、原厂数据手册物理脚号核验、PCB 走线连通性、电源载流及热设计人工签核；"
        "未联网核验原厂数据手册，待人工确认。打样与首次上电前请务必人工复核。",
        "",
        f"## {section_no}. 工程总览",
        f"- **有效器件总数**：{analysis.get('component_count', 0)}",
        f"- **电气网络总数**：{analysis.get('net_count', 0)}",
        f"- **未连接引脚数**：{analysis.get('unconnected_pin_count', 0)}",
        f"- **`.eprj3` 解析告警**：{len(analysis.get('parse_warnings') or [])}",
        f"- **PCB 图面状态**：{pcb_note}",
        f"- **立创库分布**：{facade_function(_format_part_class_summary_zh)(diag.get('part_class_summary') or {})}",
    ]
    if llm_meta and llm_meta.get("used"):
        model_label = str(llm_meta.get("model") or "已配置大模型")
        attempts_used = int(llm_meta.get("attempts_used") or 1)
        targets = list(llm_meta.get("generated_files") or llm_meta.get("targets") or [])
        if targets and "report" not in targets:
            lines.append(
                f"- **生成来源**：混合生成（本机模板渲染报告；大模型辅助生成 `{', '.join(targets)}`，"
                f"模型：`{model_label}`，核验 `{attempts_used}` 轮，仅供参考）"
            )
        else:
            lines.append(
                f"- **生成来源**：大模型辅助生成（模型：`{model_label}`，核验 `{attempts_used}` 轮，仅供参考）"
            )
    else:
        lines.append("- **生成来源**：本机按原理图网表提取（非大模型生成）")
    lines.append("")
    section_no += 1

    if blocking_reasons:
        if block_category == "NO_MCU_FOUND":
            lines.extend([f"## {section_no}. 固件生成跳过说明（已保留网表与 BOM 体检结果）", ""])
            lines.append("- ℹ️ 未检测到主控 MCU，已保留网表与 BOM 体检结果并自动跳过固件生成；如为冷门主控可通过 `--mcu <位号>` 手动指定。")
            for reason in blocking_reasons:
                if "未检测到主控 MCU" not in reason:
                    lines.append(f"- 说明：{reason}")
        else:
            lines.extend([f"## {section_no}. 安全阻断警告（已拒绝生成误导性固件代码）", ""])
            for reason in blocking_reasons:
                lines.append(f"- ❌ {reason}")
        lines.append("")
        section_no += 1

    if mcu:
        bringup_summary = facade_function(summarize_bringup_topology)(analysis)
        lines.extend(
            [
                f"## {section_no}. 主控 MCU 引脚映射表",
                f"- **主控器件**：`{mcu['designator']}` (`{mcu['name']}`, `{mcu.get('footprint', '')}`, `{mcu.get('lcsc_id', '')}`)",
                f"- **已连引脚**：{mcu['connected_pins']} / {mcu['total_pins']}",
                f"- **识别总线与外设**：{bringup_summary['summary_line_zh']}",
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
        section_no += 1

    lines.extend([f"## {section_no}. 电气体检与 DRC 建议", ""])
    if not drc_zh:
        lines.append("- ✅ 未发现假连接、位号冲突或 DRC 异常。")
    else:
        for item in drc_zh:
            lines.append(f"- **[{item['severity'].upper()}] `{item['code']}`**：{item['summary_zh']}")
            lines.append(f"  - 建议操作：{item['fix_hint_zh']}")
    lines.append("")
    section_no += 1

    if verify_res is not None or syntax_res is not None:
        lines.extend([f"## {section_no}. 引脚网表一致性与 C 语法检查", ""])
        if verify_res is not None:
            cov_val = verify_res.get("signal_coverage")
            if cov_val is None or verify_res.get("coverage_applicable") is False:
                cov_desc = str(verify_res.get("coverage_display") or "无可核验信号脚 (0/0)")
            else:
                cov_desc = f"信号引脚覆盖率 {cov_val * 100:.1f}%"
            lines.append(
                f"- **网表一致性校验**：`{'PASS' if verify_res['ok'] else 'FAIL'}` "
                f"（核验 {verify_res['checked_pins']} 脚，{cov_desc}）"
            )
            gpio_map = verify_res.get("gpio_mapping")
            if isinstance(gpio_map, dict) and any(gpio_map.values()):
                lines.append(
                    f"- **GPIO 派生宏核验**：已校验 `{gpio_map.get('checked', 0)}` 项 ｜ "
                    f"残缺 {gpio_map.get('incomplete', 0)} 项 ｜ 省略未核验 {gpio_map.get('omitted', 0)} 项 ｜ "
                    f"冲突 `{gpio_map.get('errors', 0)}` 项 ｜ 未映射跳过 `{gpio_map.get('skipped_unmapped', 0)}` 项"
                )
        if preserved_previous_files:
            lines.append(
                f"- **⚠️ 历史产物防误用提醒**：本次生成/校验未通过，输出目录中保留的已有文件（`{', '.join(preserved_previous_files)}`）"
                "属于上一次成功生成，请勿误当作本次结果编译或烧录。"
            )
        if syntax_res is not None:
            if not syntax_res.get("ok"):
                comp_tag = "校验失败"
            elif syntax_res.get("compiler_checked"):
                comp_tag = f"宿主编译器 `{syntax_res['compiler']}` 实测通过（仍需目标 SDK 编译）"
            else:
                comp_tag = "仅静态语法通过（未执行 C 编译器）"
            lines.append(f"- **C 语言语法检查**：`{'PASS' if syntax_res['ok'] else 'FAIL'}`（{comp_tag}）")

        bd = verification_breakdown or facade_function(build_verification_breakdown)(
            analysis, verify_res=verify_res, syntax_res=syntax_res,
        )
        status_label_map = {
            "pass": "通过",
            "fail": "失败",
            "manual_check": "待人工确认",
            "static_only": "仅静态检查",
            "not_applicable": "不适用",
            "not_executed": "未执行",
        }

        def _bd_label(dim: dict[str, Any]) -> str:
            return status_label_map.get(str(dim.get("status") or ""), str(dim.get("status") or "未知"))

        lines.extend([
            "",
            "### 分项验证结果",
            "",
            "| 验证维度 | 状态 | 详细证据 |",
            "| :--- | :--- | :--- |",
            f"| 网表覆盖 | `{_bd_label(bd['netlist_coverage'])}` | {bd['netlist_coverage']['display']}（MCU：`{bd['netlist_coverage']['mcu_designator'] or '-'} {bd['netlist_coverage']['mcu_name'] or ''}`） |",
            f"| GPIO 映射校验 | `{_bd_label(bd['gpio_mapping'])}` | {bd['gpio_mapping']['display']} |",
            *(
                [f"| 硬件约束初筛 (L4) | `{_bd_label(bd['hardware_constraints'])}` | {bd['hardware_constraints']['display']} |"]
                if bd.get("hardware_constraints")
                else []
            ),
            f"| 极性及外设复用 | `{_bd_label(bd['polarity_and_mux'])}` | {bd['polarity_and_mux']['display']} |",
            f"| C 语法检查 | `{_bd_label(bd['c_syntax'])}` | {bd['c_syntax']['display']} |",
            f"| 目标 SDK 构建 | `{_bd_label(bd['target_sdk_build'])}` | {bd['target_sdk_build']['display']} |",
            f"| 实板验证 | `{_bd_label(bd['hardware_validation'])}` | {bd['hardware_validation']['display']} |",
            "",
        ])
        l4 = bd.get("hardware_constraints") or {}
        for err in l4.get("errors") or []:
            lines.append(f"- **❌ L4 约束冲突（`{err['code']}`）**：{err['message_zh']}")
        for warn in l4.get("warnings") or []:
            lines.append(f"- **⚠️ L4 约束提醒（`{warn['code']}`）**：{warn['message_zh']}")
        bms = bd["bringup_mode_summary"]
        lines.append(f"- **自检运行模式**：{bms['note_zh']}")
        if bms.get("enabled_stages"):
            lines.append(f"- **已生成自检阶段**：`{', '.join(bms['enabled_stages'])}`")
        if bms.get("skipped_stages"):
            skip_desc = "；".join(f"`{s['stage']}`（{s['reason']}）" for s in bms["skipped_stages"])
            lines.append(f"- **已跳过自检阶段**：{skip_desc}")
        if bms.get("unknown_polarity_skipped"):
            lines.append(f"- **未知极性已跳过驱动**：`{', '.join(bms['unknown_polarity_skipped'])}`（请核对原理图后在引脚确认表标注极性）")
        lines.append("")
        section_no += 1

    # 嘉立创 BOM / SMT 贴片友好度摘要
    part_summary = diag.get("part_class_summary") or {}
    total_comps = sum(part_summary.values()) if part_summary else analysis.get("component_count", 0)
    basic_cnt = int(part_summary.get("Basic Part", 0))
    ext_cnt = int(part_summary.get("Extended Part", 0))
    other_cnt = max(0, total_comps - basic_cnt - ext_cnt)
    lines.extend([f"## {section_no}. 嘉立创 BOM / SMT 贴片友好度摘要", ""])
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

    return "\n".join(lines) + facade_function(_layout_report)(analysis, layout_check, vision_info, section_no=section_no + 1)
