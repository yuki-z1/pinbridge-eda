"""零第三方依赖标准 stdio MCP Server（JSON-RPC 2.0，兼容 NDJSON 与 Content-Length 双帧格式）。"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from pinbridge_eda.cli import _compact_analyze_payload
from pinbridge_eda.cli_probe import probe_environment
from pinbridge_eda.diff_engine import diff_projects, render_diff_markdown, write_diff_bundle
from pinbridge_eda.eprj3_parser import _resolve_project_root
from pinbridge_eda.epro2_loader import Epro2FormatError, is_epro2_path, is_legacy_eprj2_path, is_legacy_epro_path
from pinbridge_eda.firmware.storage_and_gate import _guard_pcb_outputs, _is_linked_output, _path_is_link_or_junction
from pinbridge_eda.firmware_gen import (
    generate_firmware_bundle,
    translate_drc_violations,
)
from pinbridge_eda.hal_adapters import SUPPORTED_HAL_TARGETS
from pinbridge_eda.l4_pin_constraints import evaluate_l4_pin_constraints
from pinbridge_eda.pcb_deep_rules import (
    validate_clearance_mil, validate_min_power_mil, validate_min_signal_mil)
from pinbridge_eda.pcb_layout import inspect_and_render_pcb_layout
from pinbridge_eda.repair_brief import build_repair_brief
from pinbridge_eda.sch_render import inspect_and_render_schematic
from pinbridge_eda.topology_engine import analyze_project
from pinbridge_eda.verifier import (
    check_c_syntax,
    resolve_verification_level,
    verify_generated_header,
    verify_hal_source,
)

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "pinbridge-eda"
SERVER_VERSION = "0.3.0"
MAX_FRAME_BYTES = 8 * 1024 * 1024
MAX_HEADER_LINE_BYTES = 8192
MAX_HEADER_LINES = 64

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


class McpProtocolError(Exception):
    """标准 JSON-RPC 2.0 错误载体。"""

    def __init__(self, code: int, message: str, data: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _strip_win_ext_prefix(p: str) -> str:
    win = p.replace("/", "\\")
    if win.startswith(("\\\\?\\", "\\\\.\\", "\\??\\")):
        p = "\\\\" + win[8:] if win[4:8].lower() == "unc\\" else p[4:]
    if os.name != "nt" and not (p.startswith("\\\\") or p[1:2] == ":"):
        return p
    # Win32 非扩展路径会忽略分量末尾的点和空格，保留导航分量交给 abspath。
    parts = p.replace("/", "\\").split("\\")
    return "\\".join(part if part in (".", "..") else part.rstrip(" .") or part for part in parts)


def _norm_real_path(path: Path) -> str:
    raw = _strip_win_ext_prefix(str(path))
    resolved = _strip_win_ext_prefix(os.path.realpath(raw))
    return os.path.normcase(resolved)


def _is_same_or_inside(candidate: str, root: str) -> bool:
    c = os.path.normcase(_strip_win_ext_prefix(candidate))
    r = os.path.normcase(_strip_win_ext_prefix(root))
    try:
        return os.path.commonpath([c, r]) == r
    except ValueError:
        return False


def _validate_raw_path_arg(raw: Any, name: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"参数 '{name}' 必须为非空路径字符串", {"code": "INVALID_PATH"})
    if "\x00" in raw:
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"参数 '{name}' 含非法空字符", {"code": "INVALID_PATH"})
    return Path(raw.strip())


def _project_readonly_roots(project_path: Path) -> list[str]:
    """解析受只读保护的原工程根目录（兼容 .eprj3 目录/索引/子文件与 .epro2/.epru 压缩包）。"""
    roots: list[str] = []
    if project_path.is_symlink() and project_path.is_file():
        roots.append(_norm_real_path(project_path.resolve().parent))
    if is_epro2_path(project_path) or is_legacy_epro_path(project_path) or is_legacy_eprj2_path(project_path):
        roots.append(_norm_real_path(project_path))
        roots.append(_norm_real_path(project_path.parent))
        return list(dict.fromkeys(roots))
    if project_path.is_file():
        if project_path.suffix.lower() == ".eprj3":
            roots.append(_norm_real_path(project_path.parent))
        else:
            try:
                resolved, _ = _resolve_project_root(project_path)
                roots.append(_norm_real_path(resolved))
            except Exception:
                roots.append(_norm_real_path(project_path.parent))
        return list(dict.fromkeys(roots))
    if project_path.is_dir():
        try:
            resolved, _ = _resolve_project_root(project_path)
            roots.append(_norm_real_path(resolved))
        except Exception:
            roots.append(_norm_real_path(project_path))
        return list(dict.fromkeys(roots))
    roots.append(_norm_real_path(project_path))
    return roots


def _enforce_isolated_out_dir(out_dir_raw: Any, project_paths: list[Path]) -> Path:
    """强制输出目录独立于原工程目录之外（含符号链接/Junction 检查，拦截前绝不创建目录）。"""
    out_path = _validate_raw_path_arg(out_dir_raw, "out_dir")
    raw_abs = Path(_strip_win_ext_prefix(str(out_path))).absolute()
    out_abs = Path(os.path.abspath(raw_abs))

    # 在折叠 .. 前检查各级目录，拒绝断链以及指向其他目录的联接。
    if any(_path_is_link_or_junction(p) for p in (*reversed(raw_abs.parents), raw_abs)):
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS,
            "out_dir 及父目录禁止使用符号链接或目录联接",
            {"code": "READONLY_PROJECT_GUARD_VIOLATION"},
        )
    if out_abs.is_file():
        raise McpProtocolError(
            JSONRPC_INVALID_PARAMS,
            "out_dir 不能指向已存在的普通文件",
            {"code": "INVALID_OUT_DIR"},
        )

    protected_roots: list[str] = []
    for pp in project_paths:
        protected_roots.extend(_project_readonly_roots(pp))
    protected_roots = list(dict.fromkeys(protected_roots))

    out_real = _norm_real_path(out_abs)
    for root in protected_roots:
        if _is_same_or_inside(out_real, root):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS,
                "out_dir 不得指向或嵌套于原工程目录内（原工程只读保护）",
                {"code": "READONLY_PROJECT_GUARD_VIOLATION"},
            )
    return out_abs


def _tool_definitions() -> list[dict[str, Any]]:
    hal_enum = list(SUPPORTED_HAL_TARGETS)
    return [
        {
            "name": "pinbridge_probe",
            "description": "只读探测本机 PinBridge-EDA 离线环境、C 编译器与可选嘉立创EDA CLI 状态。",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "pinbridge_analyze",
            "description": "只读解析 .eprj3 / .epro2 工程拓扑、识别主控引脚、诊断假连接并附带 L4 硬件引脚约束初筛结果。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string", "description": "工程目录、.eprj3 或 .epro2 路径"},
                    "mode": {"type": "string", "enum": ["compact", "review", "full"], "default": "compact"},
                    "mcu": {"type": "string", "description": "可选手动指定主控位号"},
                    "board": {"type": "string", "description": "多板工程中可选板名"},
                    "sch_view_dir": {"type": "string", "description": "可选隔离输出目录，传入时渲染原理图 SVG"},
                    "min_power_mil": {"type": "number", "minimum": 0.5, "maximum": 100.0},
                    "min_signal_mil": {"type": "number", "minimum": 0.5, "maximum": 100.0},
                    "clearance_mil": {"type": "number", "minimum": 0.5, "maximum": 50.0,
                                      "description": "指定最小铜间距并附加只读 PCB 初筛结果"},
                    "include_repair_brief": {
                        "type": "boolean", "default": False,
                        "description": "是否附加脱敏结构化上游画板返工单 repair_brief",
                    },
                },
                "required": ["project_path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pinbridge_verify",
            "description": "只读校验 board_pins.h、配套 .c 及可选 HAL 适配层源码与原理图网表真值的一致性与 C 语法。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "header_path": {"type": "string"},
                    "source_path": {"type": "string"},
                    "hal": {"type": "string", "enum": hal_enum},
                    "hal_source_path": {"type": "string"},
                    "mcu": {"type": "string"},
                    "board": {"type": "string"},
                },
                "required": ["project_path", "header_path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pinbridge_diff",
            "description": "对比 V1/V2 工程语义变更（默认纯只读；若传 out_dir 则强制校验与双原工程目录隔离）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "v1_path": {"type": "string"},
                    "v2_path": {"type": "string"},
                    "v1_header_path": {"type": "string"},
                    "board": {"type": "string"},
                    "report_only": {"type": "boolean", "default": False},
                    "out_dir": {"type": "string", "description": "可选隔离输出目录"},
                },
                "required": ["v1_path", "v2_path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pinbridge_pcb_view",
            "description": "离线 PCB 图面初筛并渲染总览与局部 SVG 到独立隔离输出目录。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "out_dir": {"type": "string"},
                    "board": {"type": "string"},
                    "max_crops": {"type": "integer", "minimum": 1, "maximum": 32, "default": 8},
                    "min_power_mil": {"type": "number", "minimum": 0.5, "maximum": 100.0},
                    "min_signal_mil": {"type": "number", "minimum": 0.5, "maximum": 100.0},
                    "clearance_mil": {"type": "number", "minimum": 0.5, "maximum": 50.0},
                },
                "required": ["project_path", "out_dir"],
                "additionalProperties": False,
            },
        },
        {
            "name": "pinbridge_generate_draft",
            "description": "生成 board_pins.h、bringup_test.c、report.md 及指定 HAL 适配骨架到强制隔离的独立 out_dir（严禁写入原工程）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_path": {"type": "string"},
                    "out_dir": {"type": "string"},
                    "hal": {"type": "string", "enum": hal_enum, "default": "generic"},
                    "mcu": {"type": "string"},
                    "board": {"type": "string"},
                    "allow_warnings": {"type": "boolean", "default": False},
                },
                "required": ["project_path", "out_dir"],
                "additionalProperties": False,
            },
        },
    ]


def _prompt_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "pinbridge_audit_and_generate",
            "description": "先做工程网表体检与 L4 硬件约束核验，再在隔离输出目录生成固件草稿并复跑 verify。",
            "arguments": [
                {"name": "project_path", "description": "工程路径", "required": True},
                {"name": "out_dir", "description": "隔离输出目录", "required": True},
                {"name": "hal", "description": "可选 HAL 目标（generic/stm32/stc51/esp32/ch32）", "required": False},
            ],
        },
        {
            "name": "pinbridge_review_revision",
            "description": "对比 V1 与 V2 改版工程语义差异，聚焦脚位换网、封装/LCSC 错配与头文件补丁影响。",
            "arguments": [
                {"name": "v1_path", "description": "V1 工程路径", "required": True},
                {"name": "v2_path", "description": "V2 工程路径", "required": True},
            ],
        },
        {
            "name": "pinbridge_pcb_triage",
            "description": "执行 PCB 坐标初筛并输出 SVG 供人工视觉复核（诚实区分坐标初筛与 AI 实图复核）。",
            "arguments": [
                {"name": "project_path", "description": "工程路径", "required": True},
                {"name": "out_dir", "description": "SVG 隔离输出目录", "required": True},
            ],
        },
    ]


def _build_prompt_messages(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "pinbridge_audit_and_generate":
        proj = str(args.get("project_path") or "").strip()
        out_dir = str(args.get("out_dir") or "").strip()
        hal = str(args.get("hal") or "generic").strip()
        if not proj or not out_dir:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "缺少必填参数 project_path 或 out_dir")
        if hal not in SUPPORTED_HAL_TARGETS:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"不支持的 hal 参数: {hal}")
        return {
            "description": "工程体检、L4 约束核验与隔离草稿生成流程",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"请对工程 {proj} 执行以下只读优先闭环：\n"
                            f"1. 调用 pinbridge_analyze(project_path={proj!r}, mode='review') 检查网表、电源链、diagnostics 与 l4_constraints；\n"
                            f"2. 若无 error 级阻断，调用 pinbridge_generate_draft(project_path={proj!r}, out_dir={out_dir!r}, hal={hal!r}) 生成草稿；\n"
                            "3. 明确区分「草稿生成/编译通过」与「硬件安全上电放行」，提醒未联网核验原厂数据手册。"
                        ),
                    },
                }
            ],
        }
    if name == "pinbridge_review_revision":
        v1 = str(args.get("v1_path") or "").strip()
        v2 = str(args.get("v2_path") or "").strip()
        if not v1 or not v2:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "缺少必填参数 v1_path 或 v2_path")
        return {
            "description": "V1 -> V2 改版语义差异审阅流程",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"请调用 pinbridge_diff(v1_path={v1!r}, v2_path={v2!r}, report_only=True) "
                            "审阅改版器件变更、同脚换网与 FOOTPRINT_LCSC_MISMATCH，并说明对既有固件头文件的影响。"
                        ),
                    },
                }
            ],
        }
    if name == "pinbridge_pcb_triage":
        proj = str(args.get("project_path") or "").strip()
        out_dir = str(args.get("out_dir") or "").strip()
        if not proj or not out_dir:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "缺少必填参数 project_path 或 out_dir")
        return {
            "description": "PCB 坐标初筛与 SVG 人工复核流程",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"请调用 pinbridge_pcb_view(project_path={proj!r}, out_dir={out_dir!r}) 生成整板与局部 SVG，"
                            "按告警优先级整理同面重叠与丝印压盘问题，并声明是否执行了实图视觉复核。"
                        ),
                    },
                }
            ],
        }
    raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"未知 Prompt: {name}", {"code": "UNKNOWN_PROMPT"})


def _opt_str(args: dict[str, Any], key: str) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"参数 '{key}' 必须为字符串")
    s = val.strip()
    return s or None


def _build_l4_summary(l4_constraints: dict[str, Any] | None) -> dict[str, Any]:
    l4 = l4_constraints or {}
    errors = l4.get("errors") or []
    warnings = l4.get("warnings") or []
    counts = Counter(
        (hit["rule_id"], hit["code"], hit["severity"])
        for findings in (errors, warnings)
        for hit in findings
    )
    keys = sorted(counts, key=lambda key: (0 if key[2] == "error" else 1, key[0], key[1]))
    return {
        "status": str(l4.get("status") or "not_applicable"),
        "profile_id": str(l4.get("profile_id") or "none"),
        "checked_pins": int(l4.get("checked_pins") or 0),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "total_hits": len(errors) + len(warnings),
        "rules": [
            {"rule_id": rule_id, "code": code, "severity": severity, "count": counts[rule_id, code, severity]}
            for rule_id, code, severity in keys
        ],
    }


def _build_diff_buckets(diff_res: dict[str, Any]) -> dict[str, int]:
    counts = diff_res.get("summary_counts") or {}
    return {
        key: int(counts.get(key, 0))
        for key in (
            "high_risk_remaps",
            "lcsc_mismatches",
            "lcsc_changes",
            "footprint_changes",
            "passive_value_changes",
            "ignored_movements",
        )
    }


def _pcb_rules(args: dict[str, Any]) -> dict[str, float]:
    rules = {}
    for key, validate in (("clearance_mil", validate_clearance_mil), ("min_power_mil", validate_min_power_mil),
                          ("min_signal_mil", validate_min_signal_mil)):
        if key in args:
            if args[key] is None:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"{key} 必须为数值")
            try:
                rules[key] = validate(args[key])
            except ValueError as exc:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, str(exc)) from None
    return rules


def _opt_bool(args: dict[str, Any], key: str) -> bool:
    value = args.get(key, False)
    if not isinstance(value, bool):
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"参数 '{key}' 必须为布尔值")
    return value


def _read_utf8(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"{path.name} 不是有效的 UTF-8 文件",
                               {"code": "INVALID_ENCODING"}) from None


def _execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    with contextlib.redirect_stdout(sys.stderr):
        if name == "pinbridge_probe":
            return probe_environment()

        if name == "pinbridge_analyze":
            proj = _validate_raw_path_arg(args.get("project_path"), "project_path")
            mode = str(args.get("mode") or "compact").strip().lower()
            if mode not in {"compact", "review", "full"}:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"非法 mode 参数: {mode}")
            mcu = _opt_str(args, "mcu")
            board = _opt_str(args, "board")
            include_repair_brief = _opt_bool(args, "include_repair_brief")
            rules = _pcb_rules(args)
            analysis = analyze_project(
                proj,
                mcu_designator=mcu,
                include_layout_preview=(mode == "full"),
                include_review_summary=(mode in {"review", "full"}),
                board=board,
            )
            l4 = evaluate_l4_pin_constraints(analysis.get("mcu"))
            payload = {
                **analysis,
                "drc_zh": translate_drc_violations(diagnostics=analysis.get("diagnostics")),
                "l4_constraints": l4,
                "l4_summary": _build_l4_summary(l4),
            }
            if rules:
                payload["layout_check"] = inspect_and_render_pcb_layout(
                    proj, out_dir=None, board=board, analysis=analysis, **rules
                )
            if include_repair_brief:
                payload["repair_brief"] = build_repair_brief(
                    {**analysis, "l4_constraints": l4}, layout_check=payload.get("layout_check")
                )
            if mode in {"compact", "review"}:
                payload = _compact_analyze_payload(payload, keep_review=(mode == "review"))
            if args.get("sch_view_dir") is not None:
                out_dir = _enforce_isolated_out_dir(args["sch_view_dir"], [proj])
                try:
                    payload["sch_view"] = inspect_and_render_schematic(proj, out_dir, board=board)
                except PermissionError as exc:
                    raise McpProtocolError(JSONRPC_INVALID_PARAMS, str(exc),
                                           {"code": "READONLY_PROJECT_GUARD_VIOLATION"}) from None
            return payload

        if name == "pinbridge_verify":
            proj = _validate_raw_path_arg(args.get("project_path"), "project_path")
            hdr = _validate_raw_path_arg(args.get("header_path"), "header_path")
            if not hdr.is_file():
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"头文件不存在: {hdr}", {"code": "FILE_NOT_FOUND"})
            src_arg = _opt_str(args, "source_path")
            src = _validate_raw_path_arg(src_arg, "source_path") if src_arg else None
            if src is not None and not src.is_file():
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"源文件不存在: {src}", {"code": "FILE_NOT_FOUND"})
            hal = _opt_str(args, "hal")
            if hal is not None and hal not in SUPPORTED_HAL_TARGETS:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"不支持的 hal 参数: {hal}")
            hal_src_arg = _opt_str(args, "hal_source_path")
            hal_src = _validate_raw_path_arg(hal_src_arg, "hal_source_path") if hal_src_arg else None
            if hal_src is not None and not hal_src.is_file():
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"HAL 源文件不存在: {hal_src}", {"code": "FILE_NOT_FOUND"})

            header_text = _read_utf8(hdr)
            hal_text = _read_utf8(hal_src) if hal_src is not None else None
            analysis = analyze_project(proj, mcu_designator=_opt_str(args, "mcu"), board=_opt_str(args, "board"))
            ver = verify_generated_header(header_text, analysis.get("mcu"))
            try:
                syn = check_c_syntax(hdr, src)
            except UnicodeDecodeError:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "源文件不是有效的 UTF-8 文件",
                                       {"code": "INVALID_ENCODING"}) from None
            hal_ver = None
            if hal_text is not None:
                hal_ver = verify_hal_source(
                    hal_text,
                    hal or "generic",
                    analysis,
                    header_text=header_text,
                    hal_file_path=hal_src,
                    out_dir=hdr.parent,
                )
            ok = bool(ver.get("ok") and syn.get("ok") and (hal_ver is None or hal_ver.get("ok")))
            level = resolve_verification_level(ver, syn)
            if hal_ver is not None and not hal_ver.get("ok"):
                level = "failed"
            out: dict[str, Any] = {
                "ok": ok,
                "verification_level": level,
                "project_name": analysis.get("project_name"),
                "mcu": (analysis.get("mcu") or {}).get("designator"),
                "l4_constraints": evaluate_l4_pin_constraints(analysis.get("mcu")),
                "verification": ver,
                "syntax_check": syn,
            }
            if hal_ver is not None:
                out["hal_verification"] = hal_ver
            return out

        if name == "pinbridge_diff":
            v1 = _validate_raw_path_arg(args.get("v1_path"), "v1_path")
            v2 = _validate_raw_path_arg(args.get("v2_path"), "v2_path")
            v1_hdr = _opt_str(args, "v1_header_path")
            board = _opt_str(args, "board")
            report_only = _opt_bool(args, "report_only")
            if args.get("out_dir") is not None:
                out_dir = _enforce_isolated_out_dir(args.get("out_dir"), [v1, v2])
                targets = ["diff_report.md", "diff_summary.json"]
                if not report_only:
                    targets.append("board_pins.patch")
                if any(_is_linked_output(out_dir / name) for name in targets):
                    raise McpProtocolError(JSONRPC_INVALID_PARAMS, "Diff 输出文件禁止使用符号链接、硬链接或目录联接",
                                           {"code": "READONLY_PROJECT_GUARD_VIOLATION"})
                res = write_diff_bundle(v1, v2, out_dir, v1_header_path=v1_hdr, report_only=report_only, board=board)
            else:
                res = diff_projects(v1, v2, v1_header_path=v1_hdr, report_only=report_only, board=board)
            return {**res, "markdown_summary": render_diff_markdown(res), "diff_buckets": _build_diff_buckets(res)}

        if name == "pinbridge_pcb_view":
            rules = _pcb_rules(args)
            proj = _validate_raw_path_arg(args.get("project_path"), "project_path")
            out_dir = _enforce_isolated_out_dir(args.get("out_dir"), [proj])
            max_crops = args.get("max_crops", 8)
            if not isinstance(max_crops, int) or isinstance(max_crops, bool) or not (1 <= max_crops <= 32):
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "max_crops 必须为 1..32 的整数")
            try:
                _guard_pcb_outputs(out_dir, max_crops)
                return inspect_and_render_pcb_layout(proj, out_dir, board=_opt_str(args, "board"),
                                                     max_crops=max_crops, **rules)
            except PermissionError as exc:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, str(exc),
                                       {"code": "READONLY_PROJECT_GUARD_VIOLATION"}) from None

        if name == "pinbridge_generate_draft":
            proj = _validate_raw_path_arg(args.get("project_path"), "project_path")
            out_dir = _enforce_isolated_out_dir(args.get("out_dir"), [proj])
            hal = str(args.get("hal") or "generic").strip().lower()
            if hal not in SUPPORTED_HAL_TARGETS:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"不支持的 hal 参数: {hal}")
            bundle = generate_firmware_bundle(
                proj,
                out_dir,
                allow_warnings=_opt_bool(args, "allow_warnings"),
                mcu_designator=_opt_str(args, "mcu"),
                board=_opt_str(args, "board"),
                hal_target=hal,
            )
            compact = {k: v for k, v in bundle.items() if k != "analysis"}
            compact["project_name"] = (bundle.get("analysis") or {}).get("project_name")
            return compact

    raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"未知工具: {name}", {"code": "UNKNOWN_TOOL"})


def handle_rpc_request(msg: Any) -> dict[str, Any] | None:
    """处理单条已解析的 JSON-RPC 2.0 对象；通知类消息返回 None。"""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": JSONRPC_INVALID_REQUEST, "message": "Invalid JSON-RPC 2.0 request"},
        }
    req_id = msg.get("id")
    has_id = "id" in msg
    if has_id and req_id is not None and (not isinstance(req_id, (str, int)) or isinstance(req_id, bool)):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": JSONRPC_INVALID_REQUEST, "message": "Invalid request id type"},
        }
    method = msg.get("method")
    if not isinstance(method, str) or not method.strip():
        return {
            "jsonrpc": "2.0",
            "id": req_id if has_id else None,
            "error": {"code": JSONRPC_INVALID_REQUEST, "message": "Missing or invalid method"},
        }
    params = msg.get("params", {})
    if not isinstance(params, dict):
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": JSONRPC_INVALID_PARAMS, "message": "params must be an object"},
        }

    # 通知消息无需返回响应
    if method.startswith("notifications/") or not has_id:
        return None

    try:
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": _tool_definitions()}
        elif method == "tools/call":
            t_name = params.get("name")
            t_args = params.get("arguments", {})
            if not isinstance(t_name, str) or not t_name:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "tools/call 缺少有效 name")
            if not isinstance(t_args, dict):
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "tools/call arguments 必须为对象")
            tool_out = _execute_tool(t_name, t_args)
            is_err = (
                isinstance(tool_out, dict)
                and tool_out.get("ok") is False
                and t_name in {"pinbridge_verify", "pinbridge_generate_draft"}
            )
            result = {
                "content": [{"type": "text", "text": json.dumps(tool_out, ensure_ascii=False)}],
                "isError": bool(is_err),
            }
        elif method == "prompts/list":
            result = {"prompts": _prompt_definitions()}
        elif method == "prompts/get":
            p_name = params.get("name")
            p_args = params.get("arguments", {})
            if not isinstance(p_name, str) or not p_name:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "prompts/get 缺少有效 name")
            if not isinstance(p_args, dict):
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, "prompts/get arguments 必须为对象")
            result = _build_prompt_messages(p_name, p_args)
        else:
            raise McpProtocolError(JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except McpProtocolError as exc:
        err: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.data is not None:
            err["data"] = exc.data
        return {"jsonrpc": "2.0", "id": req_id, "error": err}
    except Epro2FormatError as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": JSONRPC_INVALID_PARAMS, "message": str(exc), "data": {"code": exc.code}},
        }
    except (ValueError, FileNotFoundError, OSError) as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": JSONRPC_INVALID_PARAMS, "message": str(exc)},
        }
    except Exception as exc:  # noqa: BLE001
        print(f"[pinbridge-mcp] internal error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": JSONRPC_INTERNAL_ERROR, "message": f"Internal error: {type(exc).__name__}"},
        }


def _read_exact(stream: Any, size: int) -> bytes | None:
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


def _read_message_frame(stream: Any) -> tuple[bytes | None, str, dict[str, Any] | None]:
    """读取一帧；仅在确认是 NDJSON 后才放宽首行的大小限制。"""
    def error(message: str, code: int = JSONRPC_PARSE_ERROR, framing: str = "content-length"):
        return None, framing, {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}

    while True:
        line = stream.readline(MAX_HEADER_LINE_BYTES + 1)
        if not line:
            return None, "ndjson", None
        if re.match(rb"[a-zA-Z0-9_-]+[ \t]*:", line.lstrip()):
            break
        if len(line) > MAX_HEADER_LINE_BYTES and not line.endswith(b"\n"):
            line += stream.readline(MAX_FRAME_BYTES + 1 - len(line))
        if len(line) > MAX_FRAME_BYTES:
            while line and not line.endswith(b"\n"):
                line = stream.readline(65536)
            return error(f"Frame exceeds {MAX_FRAME_BYTES} bytes", JSONRPC_INVALID_REQUEST, "ndjson")
        if line.strip():
            return line.strip(), "ndjson", None

    content_len = None
    count = 0
    while line not in (b"\r\n", b"\n"):
        if not line:
            return error("Incomplete frame headers")
        count += 1
        if count > MAX_HEADER_LINES or len(line) > MAX_HEADER_LINE_BYTES:
            return error("Frame headers exceed limits", JSONRPC_INVALID_REQUEST)
        name, sep, value = line.partition(b":")
        if not sep or not name.strip():
            return error("Invalid frame header")
        if name.strip().lower() == b"content-length":
            if content_len is not None:
                return error("Duplicate Content-Length header")
            value = value.strip()
            if value.startswith(b"-") and value[1:].isdigit():
                return error("Content-Length out of range", JSONRPC_INVALID_REQUEST)
            if not value.isdigit():
                return error("Invalid Content-Length header")
            digits = value.lstrip(b"0") or b"0"
            if len(digits) > len(str(MAX_FRAME_BYTES)) or not 0 < int(digits) <= MAX_FRAME_BYTES:
                return error("Content-Length out of range", JSONRPC_INVALID_REQUEST)
            content_len = int(digits)
        line = stream.readline(MAX_HEADER_LINE_BYTES + 1)
    if content_len is None:
        return error("Missing Content-Length header")
    body = _read_exact(stream, content_len)
    if body is None:
        return error("Incomplete frame body")
    return body, "content-length", None


def _write_message_frame(stream: Any, payload: dict[str, Any] | list[dict[str, Any]], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace")
    if framing == "content-length":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_mcp_stdio(*, framing_mode: str = "auto") -> int:
    """运行零依赖标准 stdio MCP Server 主循环。"""
    in_buf = getattr(sys.stdin, "buffer", sys.stdin)
    out_buf = getattr(sys.stdout, "buffer", sys.stdout)
    forced_framing = framing_mode if framing_mode in {"ndjson", "content-length"} else None

    while True:
        body, detected_framing, immediate_err = _read_message_frame(in_buf)
        reply_framing = forced_framing or detected_framing
        if immediate_err is not None:
            _write_message_frame(out_buf, immediate_err, reply_framing)
            if detected_framing == "content-length":
                # 帧界已不可信，不能把其余帧体作为新请求执行。
                return 0
            continue
        if body is None:
            return 0
        try:
            decoded = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            _write_message_frame(
                out_buf,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": JSONRPC_PARSE_ERROR, "message": f"Parse error: {exc}"},
                },
                reply_framing,
            )
            continue
        if isinstance(decoded, list):
            if not decoded:
                _write_message_frame(
                    out_buf,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": JSONRPC_INVALID_REQUEST, "message": "Empty batch request"},
                    },
                    reply_framing,
                )
                continue
            responses = []
            for item in decoded:
                resp = handle_rpc_request(item)
                if resp is not None:
                    responses.append(resp)
            if responses:
                _write_message_frame(out_buf, responses, reply_framing)
            continue

        resp = handle_rpc_request(decoded)
        if resp is not None:
            _write_message_frame(out_buf, resp, reply_framing)
