"""嵌入式引脚头文件、板级自检代码（Bring-up）生成与中文 DRC 诊断引擎。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import Any, Callable

from pinbridge_eda.hal_adapters import (
    SUPPORTED_HAL_TARGETS,
    render_ch32_hal_c,
    render_ch32_makefile_example,
    render_esp32_cmake_example,
    render_esp32_hal_c,
    render_generic_hal_c,
    render_pinbridge_hal_h,
    render_stc51_hal_c,
    render_stm32_hal_c,
    render_stm32_makefile_example,
    write_hal_file_protected,
)
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.pin_overrides import apply_pin_overrides_to_analysis
from pinbridge_eda.llm_client import (
    LlmClientError,
    _extract_code_block,
    _unwrap_markdown_fence,
    build_bringup_source_prompt,
    build_engineering_report_prompt,
    enhance_with_verification_loop,
    sanitize_secrets_in_obj,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax,
    parse_gpio_port_bit,
    resolve_verification_level,
    verify_bringup_source_constraints,
    verify_generated_header,
    verify_hal_source,
)

from .firmware.storage_and_gate import (
    FirmwareStorageError,
    _cleanup_stage,
    _FirmwareStage,
    _atomic_write_text,
    _write_output,
    _commit_files_transactional,
    prepend_llm_source_banner,
    translate_drc_violations,
    _classify_blocking_gate,
    _collect_blocking_reasons,
)
from .firmware.topology_plan import (
    _NON_IDENT_RE,
    _sanitize_c_ident,
    _c_string_literal,
    _match_signal_keyword,
    _extract_i2c_bus_name,
    _extract_spi_bus_name,
    _is_pin_software_gpio,
    _parse_gpio_port_bit,
    _resolve_led_active_level,
    _build_pin_ident_map,
    _all_signal_pins,
    _bringup_gpio_targets,
    _build_bringup_bus_plan,
    summarize_bringup_topology,
    _MUX_REVIEW_ROLES,
    _evaluate_l4_for_breakdown,
    build_verification_breakdown,
)
from .firmware.renderers import (
    render_board_pins_h,
    render_bringup_test_c,
    _format_part_class_summary_zh,
    _layout_report,
    render_markdown_report,
)
from .firmware.pipeline import (
    _generate_bringup_with_llm,
    generate_firmware_bundle,
    main,
)

# 保留原模块隐式星号导出的范围，新增的 HAL 等依赖仅供显式导入和替换。
__all__ = [
    "annotations", "argparse", "json", "os", "re", "sys", "tempfile", "time",
    "ExitStack", "suppress", "Path", "Any", "Callable", "LlmClientError",
    "build_bringup_source_prompt", "build_engineering_report_prompt",
    "enhance_with_verification_loop", "sanitize_secrets_in_obj", "analyze_project",
    "check_c_syntax", "parse_gpio_port_bit", "resolve_verification_level",
    "verify_bringup_source_constraints", "verify_generated_header", "FirmwareStorageError",
    "prepend_llm_source_banner", "translate_drc_violations", "summarize_bringup_topology",
    "build_verification_breakdown", "render_board_pins_h", "render_bringup_test_c",
    "render_markdown_report", "generate_firmware_bundle", "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
