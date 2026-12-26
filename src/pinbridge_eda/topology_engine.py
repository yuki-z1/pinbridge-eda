"""确定性原理图网表拓扑恢复、主控引脚映射提取与假连接体检引擎。"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from pinbridge_eda.eprj3_parser import _parse_device_name_json, parse_eprj3_project

# 保留旧模块的显式导入路径，包括历史调用方使用的私有函数、正则与常量。
from pinbridge_eda.topology.diagnostics_rules import (
    _CAP_DES_RE,
    _CAP_VALUE_RE,
    _CONNECTOR_NAME_TOKENS,
    _MOUNTING_HOLE_DES_RE,
    _MOUNTING_HOLE_KEYWORDS,
    _PKG_PIN_PATTERNS,
    _SCREW_HOLE_TEXT_RE,
    _extract_expected_package_pin_count,
    _is_decoupling_capacitor,
    _is_mechanical_mounting_hole,
    _is_typec_connector,
    run_schematic_diagnostics,
)
from pinbridge_eda.topology.mcu_classifier import (
    _MCU_DEBUG_PIN_TOKENS,
    _MCU_KEYWORDS,
    _NON_MCU_IC_KEYWORDS,
    _extract_mcu_text_signals,
    _has_mcu_pin_evidence,
    _is_explicit_non_mcu_ic,
    _score_mcu_component,
    extract_mcu_pinmap,
    list_mcu_candidates,
)
from pinbridge_eda.topology.netlist_builder import (
    _EPS,
    _SNAP_GRID_SIZE,
    _UnionFind,
    _point_to_segment_dist,
    _pt_key,
    build_project_topology,
    extract_sheet_netlist,
    transform_pin_tip,
)
from pinbridge_eda.topology.polarity_analyzer import (
    _RESERVED_COMP_TOKENS,
    _analyze_pin_polarity,
    _classify_component_kind,
    _component_label,
    _get_component_supply_rails,
    _get_two_pin_other_net,
    _is_ignored_reserved_component,
    _parse_resistance_ohms,
    _resolve_two_hop_termination,
)
from pinbridge_eda.topology.project_analysis import (
    PCB_MISMATCH_DISPLAY_LIMIT,
    _FUSE_NAME_RE,
    _POWER_IC_NAME_RE,
    _build_layout_preview,
    _build_power_on_review,
    _build_review_summaries,
    _check_pcb_net_consistency,
    _detect_pcb_layers,
    analyze_project,
)
from pinbridge_eda.topology.signal_rules import (
    _AUX_POWER_PIN_TOKENS,
    _CHIP_RESET_TOKENS,
    _CLOCK_DIGIT_TOKEN_GROUPS,
    _CLOCK_HW_TOKENS,
    _COMPLEMENTARY_CH_RE,
    _CORE_GND_PIN_RE,
    _CORE_POWER_PIN_RE,
    _DEBUG_HW_TOKENS,
    _DIGITS_RE,
    _ESP_MCU_NAME_RE,
    _FREQ_TOKEN_RE,
    _GND_TOKENS,
    _GPIO_ALIAS_RE,
    _MCU_ALPHA_PORT_PIN_RE,
    _MCU_PIN_PORT_RE,
    _PAIRED_TOKEN_GROUPS,
    _PAIRED_TOKEN_SWAPS,
    _PERIPH_NET_TOKENS,
    _POWER_PREFIX_TOKEN_RE,
    _PWR_EXCLUDE_RE,
    _PWR_TOKENS,
    _PWR_VOLTAGE_RE,
    _RESET_BOOT0_TOKENS,
    _STRICT_PWR_PIN_EXACT,
    _THREE_PHASE_SUFFIX_TOKENS,
    _USB_CONNECTOR_PIN_TOKENS,
    _USB_DIFF_NET_RE,
    _USB_HW_TOKENS,
    _VCAP_PIN_RE,
    _VREF_ANALOG_PIN_RE,
    _classify_signal_role,
    _damerau_levenshtein_le1,
    _has_gpio_alias,
    _has_hw_token,
    _has_signal_token,
    _is_crystal_peer,
    _is_debug_header_peer,
    _is_esp_chip_enable_pin,
    _is_ground_net,
    _is_multibit_bus_name,
    _is_paired_or_indexed_variant,
    _is_power_rail_net,
    _is_software_gpio,
    _is_strict_power_or_gnd_pin,
    _is_usb_connector_peer,
    _select_canonical_net_name,
    _split_net_tokens,
    _split_pin_segments,
    _strip_auto_net_scope_prefix,
)

# 原模块未定义 __all__，星号导入只包含以下非私有名称。
__all__ = [
    "annotations",
    "argparse",
    "json",
    "math",
    "re",
    "sys",
    "defaultdict",
    "Path",
    "Any",
    "parse_eprj3_project",
    "transform_pin_tip",
    "extract_sheet_netlist",
    "build_project_topology",
    "list_mcu_candidates",
    "extract_mcu_pinmap",
    "run_schematic_diagnostics",
    "PCB_MISMATCH_DISPLAY_LIMIT",
    "analyze_project",
    "main",
]


def main(argv: list[str] | None = None) -> int:
    """命令行入口：分析 .eprj3 工程并打印结构化摘要或完整 JSON。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="分析 .eprj3 原理图网表拓扑与假连接体检")
    parser.add_argument("project_dir", help=".eprj3 工程目录或工程索引文件路径")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args(argv)

    summary = analyze_project(args.project_dir)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    print(
        f"工程: {summary['project_name'] or args.project_dir} | "
        f"器件: {summary['component_count']} | 网络: {summary['net_count']} | "
        f"未连引脚: {summary['unconnected_pin_count']} | 解析告警: {len(summary['parse_warnings'])}"
    )
    mcu = summary.get("mcu")
    if mcu:
        print(
            f"识别主控: {mcu['designator']} ({mcu['name']}, {mcu['footprint']}, {mcu['lcsc_id']}) "
            f"— 已连 {mcu['connected_pins']}/{mcu['total_pins']} 脚"
        )
        for p in mcu["pins"]:
            if p["net"] and p["role"] != "POWER":
                peer_str = ", ".join(f"{x['designator']}.{x['pin_num']}({x['name']})" for x in p["peers"][:3])
                print(f"  Pin {p['pin_num']:>2} ({p['pin_name']:<12}) [{p['role']:<10}] -> {p['net']} :: {peer_str}")
    diag = summary["diagnostics"]
    print(f"体检问题 ({diag['issue_count']}): 物料分类 {diag['part_class_summary']}")
    for item in diag["issues"]:
        print(f"  [{item['severity'].upper()}] {item['code']}: {item['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
