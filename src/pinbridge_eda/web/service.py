"""PinBridge-EDA 本地网页工作台纯 JSON 业务聚合层（严禁拼接任何 HTML/CSS）。"""

from __future__ import annotations

import atexit
import difflib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import sys
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from pinbridge_eda.cli_probe import find_lceda_cli, run_cli_command
from pinbridge_eda.diff_engine import diff_projects, render_diff_markdown
from pinbridge_eda.eda_bridge import (
    LcedaBridgeError,
    bring_lceda_window_to_front,
    close_session,
    ensure_schematic_open,
    fetch_netlist_and_drc,
    find_matching_session,
    has_client_project_profile,
    highlight_targets,
    list_sessions,
    open_project,
    resolve_project_file,
)
from pinbridge_eda.eprj3_parser import parse_eprj3_project
from pinbridge_eda.epro2_loader import Epro2FormatError, MAX_EPRO2_ARCHIVE_BYTES, is_epro2_path
from pinbridge_eda.firmware_gen import (
    _classify_blocking_gate,
    generate_firmware_bundle,
    prepend_llm_source_banner,
    render_board_pins_h,
    translate_drc_violations,
)
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.llm_client import (
    MULTIMODAL_NOT_EXECUTED_NOTICE_ZH,
    NON_MULTIMODAL_NOTICE_ZH,
    resolve_model_vision_capability,
    ADVANCED_FEATURES,
    LlmClientError,
    PROVIDER_PRESETS,
    SUBSCRIPTION_ENDPOINTS,
    _extract_code_block,
    _unwrap_markdown_fence,
    build_advanced_feature_prompt,
    check_subscription_endpoint_mismatch,
    dedupe_model_ids,
    discover_models,
    make_openai_client,
)
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.pin_overrides import (
    apply_pin_overrides_to_analysis,
    build_pin_review_rows,
    normalize_project_key,
    sanitize_override_entries,
)
from pinbridge_eda.verifier import _detect_c_compiler
from pinbridge_eda.web.storage import (
    clear_pin_overrides,
    get_data_dir,
    load_models_store,
    load_pin_overrides,
    load_recent_projects,
    record_recent_project,
    save_models_store,
    save_pin_overrides,
    to_public_models_view,
)

# 显式保留原有函数、异常、常量和可替换的外部依赖。
from .services import environment as _environment
from .services.environment import (
    MAX_PROJECT_FILES,
    MAX_PROJECT_BYTES,
    _SAFE_SLUG_RE,
    _VER_RE,
    _repo_root,
    _slugify,
    validate_project_path,
    _example_catalog,
    _friendly_display_name,
    _read_recent_projects,
    _normalize_recent_projects,
    list_public_examples,
    _EDA_PROBE_LOCK,
    _EDA_PROBE_TTL_SEC,
    _copy_eda_status,
    probe_eda_status,
    get_status,
    _bring_explorer_window_to_front,
    open_app_dir,
    pick_project_dialog,
)
from .services.models_store import (
    _preset_templates,
    _public_models,
    get_models_state,
    _saved_model_key,
    discover_models_for_web,
    _MODELS_LOCK,
    mutate_models,
    _apply_model_action,
)
from .services.analysis_pcb import (
    _build_smt_summary,
    _split_diag_title_and_why,
    _enrich_diagnostics,
    _resolve_client_sync_capability,
    _PCB_VIEW_SESSIONS,
    _PCB_VIEW_LOCK,
    _PCB_FILENAME,
    cleanup_pcb_view_sessions,
    _checked_svg,
    resolve_pcb_svg_file,
    _active_vision,
    _empty_layout,
    _web_layout_result,
    _run_pcb_layout_for_web,
    run_analyze,
    _build_crop_region,
    run_layout_check,
)
from .services.firmware_pipeline import (
    _resolve_override_key,
    StaleAiArtifactError,
    _PROJECT_AI_CACHE_LOCK,
    _PROJECT_AI_CACHE,
    _cache_bucket_key,
    _overrides_fingerprint,
    _compute_config_version,
    _get_or_init_ai_cache_locked,
    _entry_has_cached_ai,
    invalidate_project_ai_cache,
    clear_project_ai_cache,
    _resolve_cache_project_key,
    save_project_pin_overrides,
    _build_verify_trace,
    run_generate,
)
from .services.export_diff_bridge import (
    _safe_zip_part,
    build_export_zip,
    run_advanced_feature,
    _build_bom_csv_lines,
    run_diff,
    run_highlight,
)

from .services.gate_supervision import gate_overview, gate_requirements, gate_verify_evidence, gate_run_stage
from .services.report_convergence import (
    record_analysis_snapshot, clear_session_snapshots, get_session_convergence, export_html_report_for_web,
)


def __getattr__(name: str) -> Any:
    # 每次探测都会重新赋值，直接导入会让门面永久保留初始值 None。
    if name == "_EDA_PROBE_CACHE":
        return _environment._EDA_PROBE_CACHE
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# 沿用原模块星号导入的公开范围，私有符号仍可按名称显式导入。
__all__ = [
    "gate_overview", "gate_requirements", "gate_verify_evidence", "gate_run_stage",
    "record_analysis_snapshot", "clear_session_snapshots", "get_session_convergence", "export_html_report_for_web",
    "annotations", "atexit", "difflib", "hashlib", "io", "json", "os", "re", "secrets", "shutil",
    "subprocess", "tempfile", "threading", "sys", "time", "urllib", "zipfile", "Path", "Any",
    "find_lceda_cli", "run_cli_command", "diff_projects", "render_diff_markdown",
    "LcedaBridgeError", "bring_lceda_window_to_front", "close_session", "ensure_schematic_open",
    "fetch_netlist_and_drc", "find_matching_session", "has_client_project_profile",
    "highlight_targets", "list_sessions", "open_project", "resolve_project_file",
    "parse_eprj3_project", "Epro2FormatError", "MAX_EPRO2_ARCHIVE_BYTES", "is_epro2_path",
    "generate_firmware_bundle", "prepend_llm_source_banner", "render_board_pins_h",
    "translate_drc_violations", "inspect_and_render_pcb_layout",
    "MULTIMODAL_NOT_EXECUTED_NOTICE_ZH", "NON_MULTIMODAL_NOTICE_ZH",
    "resolve_model_vision_capability", "ADVANCED_FEATURES", "LlmClientError", "PROVIDER_PRESETS",
    "SUBSCRIPTION_ENDPOINTS", "build_advanced_feature_prompt",
    "check_subscription_endpoint_mismatch", "dedupe_model_ids", "discover_models",
    "make_openai_client", "analyze_project", "apply_pin_overrides_to_analysis",
    "build_pin_review_rows", "normalize_project_key", "sanitize_override_entries",
    "clear_pin_overrides", "get_data_dir", "load_models_store", "load_pin_overrides",
    "load_recent_projects", "record_recent_project", "save_models_store", "save_pin_overrides",
    "to_public_models_view", "MAX_PROJECT_FILES", "MAX_PROJECT_BYTES", "validate_project_path",
    "list_public_examples", "probe_eda_status", "get_status", "open_app_dir",
    "pick_project_dialog", "get_models_state", "discover_models_for_web", "mutate_models",
    "cleanup_pcb_view_sessions", "resolve_pcb_svg_file", "run_analyze", "run_layout_check",
    "StaleAiArtifactError", "invalidate_project_ai_cache", "clear_project_ai_cache",
    "save_project_pin_overrides", "run_generate", "build_export_zip", "run_advanced_feature",
    "run_diff", "run_highlight",
]
